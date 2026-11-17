"""The design process (architecture doc, sections 8 and 9): design loop, change control board, budgets,
concept exploration and down-select. This is plain code; agents are called at fixed steps.

Loop, per concept:
  1. close the baseline (evaluate), report against budgets
  2. discipline reviews in parallel -> change requests, findings
  3. checker -> a verdict on every change request, findings
  4. change control board (rules below) -> accepted changes applied
  5. numeric optimisation of the continuous variables inside their (possibly narrowed) bounds
  6. new baseline; stop when converged or at the loop limit

Board rules, in order. A change request is
  - parked    if it needs an unreviewed ledger value;
  - rejected  if its recorded effect does not reproduce, the checker objects, or a blocker finding names it;
  - rejected  if it leaves the design infeasible (unless the baseline is infeasible and it reduces the violation);
  - accepted  as a credibility change if the checker endorsed it;
  - accepted  as an improvement if, applied on top of the changes already accepted, it still gains more than the
              threshold; improvements are tried in order of computed gain.
Open blocker findings against the baseline are never decided here: they go to the human.
"""
from __future__ import annotations
import copy, datetime, json, os
from concurrent.futures import ThreadPoolExecutor

from .agents import AgentError
from .agents.discipline import DISCIPLINES, run_checker, run_review
from .fieldmap import from_eacsize
from .optimise import assess
from .reviews import Reviews, compute_effect
from .tools import ToolAPI

OPT_VARIABLES = ("aspect_ratio", "taper", "t_c")
GAIN_THRESHOLD_PCT = 0.1
BUDGET_LINES = {        # owner -> eacsize mass groups
    "structures_weights": ("wing", "htail", "vtail", "fuselage", "main_gear", "nose_gear", "flight_controls",
                           "furnishings_seats", "rescue_system", "avionics", "electrical_lv"),
    "propulsion_energy": ("e_powertrain", "propeller", "battery_pack", "battery_installation"),
}


def budget_actuals(results):
    m, s = results["mass_kg"], results["summary"]
    out = {f"{owner}.mass_kg": sum(m.get(k, 0.0) for k in keys) for owner, keys in BUDGET_LINES.items()}
    out.update({"aerodynamics.cd0": s["cd0"], "aerodynamics.ld_max": s["ld_max"],
                "propulsion_energy.installed_power_kw": s["installed_power_kw"],
                "propulsion_energy.battery_kwh": s["battery_kwh"], "integrator.mtom_kg": s["mtom_kg"]})
    return out


def budget_report(targets, actuals):
    """Actual against target per line. The target is the previous baseline's value: a line that grew must be
    explained by its owner."""
    return [dict(line=k, target=targets.get(k), actual=v,
                 change_pct=None if not targets.get(k) else (v - targets[k]) / targets[k] * 100)
            for k, v in actuals.items()]


# ------------------------------------------------------------------------------------------------------------------
# change control board
# ------------------------------------------------------------------------------------------------------------------
def _merge(a, b):
    out = copy.deepcopy(a)
    for k, v in b.items():
        out.setdefault(k, {}).update(v)
    return out


def board(data_dir, base_state_id, threshold_pct=GAIN_THRESHOLD_PCT):
    """Decide every open change request against a baseline. Returns (new state id, decisions)."""
    api, reviews = ToolAPI(data_dir, role="integrator", agent="change-board"), Reviews(data_dir)
    blockers = {f["subject"] for f in reviews.findings(base_state_id, "open") if f["severity"] == "blocker"}
    decisions, candidates = [], []

    def decide(cr, status, reason):
        reviews.update_cr(cr["id"], status=status, decision=dict(reason=reason, date=datetime.date.today().isoformat()))
        decisions.append(dict(change_request=cr["id"], proposer=cr["proposer"], kind=cr["kind"], changes=cr["changes"],
                              status=status, reason=reason, gain_pct=cr["effect"]["gain_pct"]))

    for cr in reviews.change_requests(base_state_id):
        if cr["status"] == "parked":
            decisions.append(dict(change_request=cr["id"], proposer=cr["proposer"], kind=cr["kind"], changes=cr["changes"],
                                  status="parked", reason="needs a ledger value that has not been reviewed",
                                  gain_pct=cr["effect"]["gain_pct"]))
            continue
        if cr["status"] != "open":
            continue
        e, again = cr["effect"], compute_effect(data_dir, base_state_id, cr["changes"])
        if again["output_hash_after"] != e["output_hash_after"] or again["after"] != e["after"]:
            decide(cr, "rejected", "the recorded effect did not reproduce")
        elif cr["id"] in blockers:
            decide(cr, "rejected", "a blocker finding names this change request")
        elif (cr["verdict"] or {}).get("verdict") == "object":
            decide(cr, "rejected", f"checker objected: {cr['verdict']['reason']}")
        elif not e["feasible_after"] and not (not e["feasible_before"] and e["violation_after"] < e["violation_before"]):
            decide(cr, "rejected", f"fails checks: {', '.join(e['failed_after'])}")
        elif cr["kind"] == "credibility" and (cr["verdict"] or {}).get("verdict") != "endorse":
            decide(cr, "rejected", "a credibility change needs the checker's endorsement")
        else:
            candidates.append(cr)

    current, applied = base_state_id, {}
    base = api.states.get(base_state_id)
    obj, sign = base["objective"], 1.0 if base["objective"]["sense"] == "min" else -1.0
    ordered = [c for c in candidates if c["kind"] == "credibility"] + \
        sorted((c for c in candidates if c["kind"] == "improvement"), key=lambda c: -(c["effect"]["gain_pct"] or 0))
    for cr in ordered:
        try:
            eff = compute_effect(data_dir, current, cr["changes"])
        except (ValueError, RuntimeError) as exc:             # e.g. bounds no longer compatible with earlier changes
            decide(cr, "rejected", f"cannot be applied after earlier accepted changes: {exc}")
            continue
        m0, f0, v0, _ = assess(api.evaluate(current)["output"], obj)
        ok_feasible = eff["feasible_after"] or (not f0 and eff["violation_after"] < v0)
        if not ok_feasible:
            decide(cr, "rejected", f"after earlier accepted changes it fails checks: {', '.join(eff['failed_after'])}")
        elif cr["kind"] == "improvement" and f0 and (eff["gain_pct"] is None or eff["gain_pct"] <= threshold_pct):
            decide(cr, "rejected", f"gain {eff['gain_pct']:.2f}% after earlier accepted changes is below the "
                                   f"{threshold_pct}% threshold")
        else:
            current, applied = eff["child_state_id"], _merge(applied, cr["changes"])
            decide(cr, "accepted", "credibility change endorsed by the checker" if cr["kind"] == "credibility"
                   else f"gain {eff['gain_pct']:.2f}% with all checks passing")
    return current, decisions


# ------------------------------------------------------------------------------------------------------------------
# design loop
# ------------------------------------------------------------------------------------------------------------------
def design_loop(data_dir, start_state_id, client=None, max_loops=2, roles=DISCIPLINES, opt_variables=OPT_VARIABLES,
                tol_pct=0.2, parallel=True, log=print, **agent_kw):
    """Run the team on one concept. Returns a report dict; the final baseline is ``report['final_state_id']``."""
    api, reviews = ToolAPI(data_dir, role="integrator", agent="orchestrator"), Reviews(data_dir)
    start = api.states.get(start_state_id)
    obj = start["objective"]
    baseline, loops, usage = start_state_id, [], dict(input_tokens=0, output_tokens=0, cost=0.0, agent_runs=0)
    targets = budget_actuals(api.evaluate(baseline)["output"])
    converged = False

    def run(fn, *a):
        try:
            r = fn(data_dir, *a, client=client, **agent_kw)
            for k in ("input_tokens", "output_tokens", "cost"):
                usage[k] += r["usage"].get(k, 0) or 0
            usage["agent_runs"] += 1
            return dict(r["deliverable"], role=r["role"], ok=True, run_id=r["run_id"], turns=r["turns"])
        except AgentError as exc:
            return dict(role=a[0] if isinstance(a[0], str) and a[0] in roles else "checker", ok=False, error=str(exc))

    for n in range(1, max_loops + 1):
        ev = api.evaluate(baseline)["output"]
        m0, f0, _, failed0 = assess(ev, obj)
        log(f"loop {n}: baseline {baseline}  {obj['metric']} = {m0:.4g}  feasible {f0}")
        budgets = budget_report(targets, budget_actuals(ev))
        if parallel:
            with ThreadPoolExecutor(max_workers=len(roles)) as pool:
                revs = list(pool.map(lambda role: run(run_review, role, baseline), roles))
        else:
            revs = [run(run_review, role, baseline) for role in roles]
        n_crs = len(reviews.change_requests(baseline))
        log(f"  reviews done: {sum(r['ok'] for r in revs)}/{len(revs)} completed, {n_crs} change requests")
        check = run(run_checker, baseline)
        after_board, decisions = board(data_dir, baseline)
        accepted = [d for d in decisions if d["status"] == "accepted"]
        log(f"  board: {len(accepted)} accepted, {sum(d['status'] == 'rejected' for d in decisions)} rejected, "
            f"{sum(d['status'] == 'parked' for d in decisions)} parked")
        opt = api.optimise(after_board, list(opt_variables))["output"]
        new = opt["child_state_id"] or after_board
        ev1 = api.evaluate(new)["output"]
        m1, f1, _, failed1 = assess(ev1, obj)
        blockers = [f for f in reviews.findings(baseline, "open") if f["severity"] == "blocker" and f["subject"] == "baseline"]
        loops.append(dict(loop=n, baseline=baseline, metric_before=m0, feasible_before=f0, budgets=budgets, reviews=revs,
                          checker=check, decisions=decisions, state_after_board=after_board,
                          optimiser=dict(improved=opt["improved"], at_bounds=opt["at_bounds"], values=opt["best"]["values"]),
                          new_baseline=new, metric_after=m1, feasible_after=f1, failed_after=failed1,
                          blockers=[dict(id=f["id"], raised_by=f["raised_by"], text=f["text"]) for f in blockers],
                          findings=[dict(id=f["id"], raised_by=f["raised_by"], severity=f["severity"], subject=f["subject"],
                                         text=f["text"]) for f in reviews.findings(baseline)]))
        log(f"  new baseline {new}  {obj['metric']} = {m1:.4g}  feasible {f1}")
        change = abs(m1 - m0) / abs(m0) * 100 if m0 else 0.0
        targets = budget_actuals(ev)
        if new != baseline:
            new = api.derive_state(new, note=f"baseline after loop {n}", next_loop=True)["output"]["state_id"]
        baseline = new
        if not accepted and change < tol_pct and f1:
            converged = True
            break
    final = api.evaluate(baseline)["output"]
    mf, ff, _, failedf = assess(final, obj)
    fs = api.states.get(baseline)
    all_blockers = [b for lp in loops for b in lp["blockers"]]
    return dict(start_state_id=start_state_id, final_state_id=baseline, objective=obj, loops=loops, converged=converged,
                metric=mf, feasible=ff, failed_checks=failedf, summary=final["summary"], status=final["status"],
                variables={k: v for k, v in fs["variables"].items() if k in opt_variables},
                open_blockers=all_blockers, usage=usage,
                gate_ready=ff and not all_blockers, date=datetime.date.today().isoformat())


# ------------------------------------------------------------------------------------------------------------------
# concepts, down-select, project
# ------------------------------------------------------------------------------------------------------------------
DEFAULT_CONCEPTS = (dict(name="retractable gear", architecture={"gear": "retractable"}),
                    dict(name="fixed gear", architecture={"gear": "fixed"}))


def risk_of(report):
    """Simple risk count for the down-select: open blockers, concerns, bounds the optimum sits on."""
    last = report["loops"][-1] if report["loops"] else {}
    concerns = sum(f["severity"] == "concern" for lp in report["loops"] for f in lp["findings"])
    return dict(open_blockers=len(report["open_blockers"]), concerns=concerns,
                variables_on_bounds=len(last.get("optimiser", {}).get("at_bounds", [])),
                score=10 * len(report["open_blockers"]) + concerns + 2 * len(last.get("optimiser", {}).get("at_bounds", [])))


def run_project(data_dir, name, brief, objective, concepts=DEFAULT_CONCEPTS, client=None, max_loops=1, log=print,
                **agent_kw):
    """A design brief from G0 to G2. ``brief`` is an eacsize-style input dict. Gates are recorded as awaiting the
    human: this function never approves anything on the human's behalf."""
    api = ToolAPI(data_dir, role="integrator", agent="orchestrator")
    api.ledger.seed()
    st, unknown = from_eacsize(brief, api.ledger, source=name, note=f"{name}: brief", objective=objective, concept=name)
    root = api.states.put(st)
    out = []
    for c in concepts:
        sid = api.derive_state(root, note=f"{name}: concept {c['name']}", architecture=c["architecture"])["output"]["state_id"]
        log(f"concept '{c['name']}': {sid}")
        rep = design_loop(data_dir, sid, client=client, max_loops=max_loops, log=log, **agent_kw)
        out.append(dict(concept=c["name"], architecture=c["architecture"], report=rep, risk=risk_of(rep)))
    sign = 1.0 if objective["sense"] == "min" else -1.0
    ready = [c for c in out if c["report"]["gate_ready"]]
    feasible = [c for c in out if c["report"]["feasible"]]
    pool = ready or feasible
    rec = min(pool, key=lambda c: sign * c["report"]["metric"])["concept"] if pool else None
    return dict(project=name, date=datetime.date.today().isoformat(), objective=objective, brief_state_id=root,
                dropped_brief_keys=unknown, concepts=out, recommended=rec,
                gates=dict(G0="requirements as given in the brief; awaiting human approval",
                           G1=f"recommended concept: {rec}; awaiting human choice" if rec else
                              "no feasible concept; awaiting human direction",
                           G2="awaiting human sign-off" + ("" if ready else "; open blocker findings must be answered first")))


def project_markdown(p):
    o = p["objective"]
    lines = [f"# Design project: {p['project']}", "",
             f"Generated {p['date']}. Objective: {o['sense']}imise `{o['metric']}` subject to the kernel's checks. "
             f"Brief state `{p['brief_state_id']}`.", "", "## Gates", ""]
    lines += [f"- **{g}:** {t}" for g, t in p["gates"].items()]
    lines += ["", "## Concept comparison", "",
              "| Concept | Final baseline | Objective | Feasible | MTOM kg | Wing m2 | Span m | Power kW | Pack kWh | Range km | Open blockers | Concerns | On bounds |",
              "|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for c in p["concepts"]:
        r, s, k = c["report"], c["report"]["summary"], c["risk"]
        mark = " (recommended)" if c["concept"] == p["recommended"] else ""
        lines.append(f"| {c['concept']}{mark} | `{r['final_state_id']}` | {r['metric']:.4g} | {'yes' if r['feasible'] else 'no'} | "
                     f"{s['mtom_kg']:.0f} | {s['wing_area_m2']:.2f} | {s['span_m']:.2f} | {s['installed_power_kw']:.1f} | "
                     f"{s['battery_kwh']:.1f} | {s['range_cruise_km']:.0f} | {k['open_blockers']} | {k['concerns']} | {k['variables_on_bounds']} |")
    for c in p["concepts"]:
        lines += ["", f"## Concept: {c['concept']}", "", *loop_markdown(c["report"])]
    return "\n".join(lines)


def loop_markdown(rep):
    lines = []
    for lp in rep["loops"]:
        lines += [f"### Loop {lp['loop']}", "",
                  f"Baseline `{lp['baseline']}`: objective {lp['metric_before']:.4g}, feasible {lp['feasible_before']}. "
                  f"New baseline `{lp['new_baseline']}`: objective {lp['metric_after']:.4g}, feasible {lp['feasible_after']}.", ""]
        if lp["decisions"]:
            lines += ["| Change request | From | Kind | Change | Computed gain | Decision | Reason |", "|---|---|---|---|---|---|---|"]
            for d in lp["decisions"]:
                gain = "-" if d["gain_pct"] is None else f"{d['gain_pct']:+.2f}%"
                lines.append(f"| {d['change_request']} | {d['proposer']} | {d['kind']} | `{json.dumps(d['changes'])}` | {gain} | "
                             f"{d['status']} | {d['reason']} |")
        else:
            lines.append("No change requests were raised.")
        opt = lp["optimiser"]
        lines += ["", "Optimiser: " + ", ".join(f"{k} = {v:.3g}" for k, v in opt["values"].items())
                  + (f"; on a bound: {', '.join(opt['at_bounds'])}" if opt["at_bounds"] else "") + ".", ""]
        failed = [r for r in lp["reviews"] + [lp["checker"]] if not r["ok"]]
        if failed:
            lines += ["Agent runs that did not complete: " + "; ".join(f"{r['role']} ({r['error'][:90]})" for r in failed), ""]
        for r in lp["reviews"] + [lp["checker"]]:
            if r["ok"]:
                lines.append(f"- **{r['role']}:** {r['summary']}")
        if lp["findings"]:
            lines += ["", "Findings:"] + [f"- {f['id']} ({f['severity']}, {f['raised_by']}, on {f['subject']}): {f['text']}"
                                          for f in lp["findings"]]
        lines.append("")
    u = rep["usage"]
    lines.append(f"Converged: {'yes' if rep['converged'] else 'no (loop limit reached)'}. {u['agent_runs']} agent runs, "
                 f"{u['input_tokens']:,} input and {u['output_tokens']:,} output tokens"
                 + (f", cost ${u['cost']:.3f}" if u["cost"] else "") + ".")
    return lines
