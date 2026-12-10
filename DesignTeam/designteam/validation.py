"""Reconstruction cases and the no-agent baseline, Ablation A (architecture doc, section 12).

A reconstruction case takes a reference aircraft whose as-built description is already in this repository,
turns it into a requirements brief that hides its size, and asks the sizing process to design an aircraft for
that brief. The result is compared with the real aircraft.

No reference value is typed in here: the as-built description is an eacsize preset, whose values are sourced in
the repository (see each case's ``sources``).

The brief is derived, not published: the as-built aircraft is run through the kernel at its real geometry and
masses, and the performance the kernel computes for it (range, stall, field lengths, climb) becomes the
requirement set. Reconstruction therefore tests the sizing logic and the weight methods, not the kernel's
absolute performance prediction. Where the as-built aircraft exceeds the kernel's default pack limits (take-off
C-rate, specific power), the brief raises those limits to what the aircraft demonstrates.
"""
from __future__ import annotations
import copy, datetime, json, os

from . import kernel
from .fieldmap import coerce_inputs, from_eacsize
from .tools import ToolAPI

CASES = {
    "velis_electro": dict(
        title="Pipistrel Velis Electro", kind="flown, type certified", preset="velis_electro_check",
        regression_name="Pipistrel Velis Electro",
        sources=["WPPestimation/eacsize/presets.py (velis_electro_check)",
                 "WPPestimation/eacsize/data/electric_aircraft.json (EASA TCDS A.573, Pipistrel)",
                 "WeightEstimation/data/fleet/fleet_clusters.csv (pip_velis_electro: wing area, span)"]),
    "e_hansa_950": dict(
        title="E-Hansa conversion, 950 kg", kind="design study, not flown", preset="hansa_ng_e950",
        regression_name=None,
        sources=["WPPestimation/eacsize/presets.py (hansa_ng_e950, from the E-Hansa study)"]),
}
WEIGHT_METHODS = ("raymer_calibrated", "roskam_calibrated", "electric_regression")
OPT_VARIABLES = ("aspect_ratio", "taper", "t_c")
OBJECTIVE = dict(metric="summary.mtom_kg", sense="min", kernel_checks=True, constraints=[])
COMPARE = ("mtom_kg", "oew_excl_battery_kg", "battery_kg", "battery_kwh", "wing_area_m2", "span_m", "aspect_ratio",
           "installed_power_kw")


def as_built(case):
    full, _ = coerce_inputs(kernel.preset(CASES[case]["preset"]))
    res = kernel.run_from_dict(copy.deepcopy(full))["results"]
    return full, res


def brief(case, weight_method=None, closure_check=False):
    """eacsize inputs for the reconstruction brief. With ``closure_check`` the real geometry and empty mass are
    kept and only the mass closure is solved: it must return the as-built aircraft, which proves the brief asks
    for exactly what the as-built aircraft does."""
    full, res = as_built(case)
    s, perf = res["summary"], res["performance"]
    d = copy.deepcopy(full)
    d["inputs"].update(mode="solve_mtom", target="range", target_range_km=s["range_cruise_km"], size_at_eol=False,
                       payload_override_kg=s["payload_kg"])
    d["requirements"].update(vs0_max_kt=perf["vs0_kcas"], s_to50_max_m=perf["takeoff_15m_m"],
                             s_ld50_max_m=perf["landing_15m_m"], roc_min_ms=perf["roc_sl_cont_ms"])
    # the reference pack demonstrably delivers its own take-off current: do not size the pack for a stricter limit
    A = d["assumptions"]
    A["c_rate_max"] = max(A["c_rate_max"], perf["c_rate_takeoff"])
    A["pack_w_kg_max"] = max(A["pack_w_kg_max"], perf["pack_w_per_kg_takeoff"])
    if not closure_check:
        d["inputs"].update(geometry_mode="constraint", wing_loading_kgm2=0.0, installed_power_kw=0.0,
                           oew_override_kg=0.0)
        d["assumptions"]["weight_method"] = weight_method
        name = CASES[case]["regression_name"]
        if weight_method == "electric_regression" and name:      # hold the case aircraft out of the fit
            d["assumptions"]["regression_exclude"] = name
    return d


def _failed(results):
    return [f"{c['name']} ({c['value']:.6g} against {c['limit']:.6g})" for c in results["checks"]
            if c["severity"] == "fail"]


def _row(label, summary, truth, extra=None):
    vals = {k: summary.get(k) for k in COMPARE}
    err = {k: None if not truth.get(k) or vals[k] is None else (vals[k] - truth[k]) / truth[k] * 100 for k in COMPARE}
    return dict(label=label, values=vals, error_pct=err, **(extra or {}))


def run_case(api, case, max_evals=300, seed=0):
    full, res = as_built(case)
    truth = {k: res["summary"][k] for k in COMPARE}
    rows = []

    def state_for(d, note):
        st, _ = from_eacsize(d, api.ledger, source=f"{case}", note=note, objective=OBJECTIVE, origin="reference",
                             concept=case)
        return api.states.put(st)

    sid = state_for(brief(case, closure_check=True), f"{case}: closure check")
    out = api.evaluate(sid)
    rows.append(_row("closure check (real geometry and empty mass)", out["output"]["summary"], truth,
                     dict(state_id=sid, status=out["output"]["status"], output_hash=out["output_hash"],
                          failed=_failed(out["output"]))))
    for wm in WEIGHT_METHODS:
        sid = state_for(brief(case, wm), f"{case}: brief, {wm}")
        out = api.evaluate(sid)
        r = out["output"]
        common = dict(weight_method=wm, battery_driver=r["closure"].get("battery_driver"),
                      wing_loading_driver=r["design"]["wing_loading_driver"], power_driver=r["design"]["power_driver"])
        rows.append(_row(f"kernel sizing, default variables ({wm})", r["summary"], truth,
                         dict(common, state_id=sid, status=r["status"], output_hash=out["output_hash"],
                              failed=_failed(r))))
        opt = api.optimise(sid, list(OPT_VARIABLES), max_evals=max_evals, seed=seed)
        o = opt["output"]
        best_sid = o["child_state_id"] or sid
        r2 = api.evaluate(best_sid)
        rows.append(_row(f"kernel + optimiser ({wm})", r2["output"]["summary"], truth,
                         dict(common, state_id=best_sid, status=r2["output"]["status"], output_hash=r2["output_hash"],
                              optimised=o["best"]["values"], feasible=o["best"]["feasible"], improved=o["improved"],
                              at_bounds=o["at_bounds"], evaluations=o["evaluations"],
                              failed=o["best"]["violated"])))
    return dict(case=case, title=CASES[case]["title"], kind=CASES[case]["kind"], sources=CASES[case]["sources"],
                truth=truth, brief={k: brief(case, "raymer_calibrated")[s][k] for s, k in (
                    ("inputs", "target_range_km"), ("inputs", "payload_override_kg"), ("mission", "v_cruise_kmh"),
                    ("requirements", "vs0_max_kt"), ("requirements", "s_to50_max_m"),
                    ("requirements", "s_ld50_max_m"), ("requirements", "roc_min_ms"),
                    ("assumptions", "pack_wh_kg"))}, rows=rows)


def run(data_dir, cases=None, max_evals=300, seed=0):
    api = ToolAPI(data_dir, role="integrator", agent="ablation-A", use_cache=False)
    api.ledger.seed()
    return dict(ablation="A: kernel and numeric optimiser, no agents", date=datetime.date.today().isoformat(),
                kernel_commit=kernel.commit(), objective=OBJECTIVE, optimised_variables=list(OPT_VARIABLES),
                max_evals=max_evals, seed=seed, cases=[run_case(api, c, max_evals, seed) for c in cases or CASES])


def run_ablation_b(data_dir, client=None, cases=None, weight_method="raymer_calibrated", **agent_kw):
    """Ablation B: one agent (the integrator) with every tool, no other agents. The agent gets the brief under a
    neutral name; it is never shown the reference aircraft. Research tickets are disabled so the run is
    self-contained."""
    from .agents.integrator import run_integrator
    if client is None:
        from .agents.providers import make_client
        client = make_client()[0]
    api = ToolAPI(data_dir, role="integrator", agent="ablation-B", use_cache=False)
    api.ledger.seed()
    out = []
    for i, case in enumerate(cases or CASES, 1):
        _, res = as_built(case)
        truth = {k: res["summary"][k] for k in COMPARE}
        st, _ = from_eacsize(brief(case, weight_method), api.ledger, source=f"case-{i}", note=f"design brief {i}",
                             objective=OBJECTIVE, origin="reference", concept=f"case-{i}")
        sid = api.states.put(st)
        start = api.evaluate(sid)["output"]
        run = run_integrator(data_dir, sid, client=client, allow_tickets=False, **agent_kw)
        d = run["deliverable"]
        final = api.evaluate(d["state_id"])
        fs = api.states.get(d["state_id"])
        rows = [_row(f"start: kernel sizing, default variables ({weight_method})", start["summary"], truth,
                     dict(state_id=sid, status=start["status"])),
                _row("single agent with all tools", final["output"]["summary"], truth,
                     dict(state_id=d["state_id"], status=final["output"]["status"], output_hash=final["output_hash"],
                          feasible=d["feasible"], failed=d["failed_checks"],
                          variables={k: fs["variables"][k]["value"] for k in OPT_VARIABLES},
                          battery_driver=final["output"]["closure"].get("battery_driver")))]
        out.append(dict(case=case, title=CASES[case]["title"], kind=CASES[case]["kind"], truth=truth, rows=rows,
                        rationale=d["rationale"], risks=d["risks"], agent_run=run["run_id"], turns=run["turns"],
                        usage=run["usage"], tool_calls=len(run["tool_calls"]),
                        profile_version=run["profile_version"]))
    return dict(ablation="B: one agent with all tools", date=datetime.date.today().isoformat(),
                kernel_commit=kernel.commit(), model=agent_kw.get("model") or getattr(client, "model", None) or "claude-opus-5-5",
                objective=OBJECTIVE, weight_method=weight_method, cases=out)


def run_team(data_dir, client=None, cases=None, weight_method="raymer_calibrated", max_loops=2, log=print, **agent_kw):
    if client is None:
        from .agents.providers import make_client
        client = make_client()[0]
    """The full team (discipline agents, checker, change board, optimiser) on the reconstruction cases, from the
    same brief Ablation B starts from."""
    from .process import design_loop
    api = ToolAPI(data_dir, role="integrator", agent="team", use_cache=False)
    api.ledger.seed()
    out = []
    for i, case in enumerate(cases or CASES, 1):
        _, res = as_built(case)
        truth = {k: res["summary"][k] for k in COMPARE}
        st, _ = from_eacsize(brief(case, weight_method), api.ledger, source=f"case-{i}", note=f"design brief {i}",
                             objective=OBJECTIVE, origin="reference", concept=f"case-{i}")
        sid = api.states.put(st)
        start = api.evaluate(sid)["output"]
        log(f"case {i}: {sid}")
        rep = design_loop(data_dir, sid, client=client, max_loops=max_loops, log=log, **agent_kw)
        rows = [_row(f"start: kernel sizing, default variables ({weight_method})", start["summary"], truth,
                     dict(state_id=sid, status=start["status"])),
                _row("agent team", rep["summary"], truth, dict(state_id=rep["final_state_id"], status=rep["status"]))]
        out.append(dict(case=case, title=CASES[case]["title"], kind=CASES[case]["kind"], truth=truth, rows=rows, report=rep))
    return dict(ablation="team: discipline agents, checker, change board and optimiser", date=datetime.date.today().isoformat(),
                kernel_commit=kernel.commit(), objective=OBJECTIVE, weight_method=weight_method, max_loops=max_loops,
                model=agent_kw.get("model") or getattr(client, "model", None) or "claude-opus-5-5", cases=out)


def comparison_markdown(team, out_dir):
    """The team against Ablations A and B, where their result files exist."""
    from .process import loop_markdown
    cols = [("mtom_kg", "MTOM kg", 0), ("oew_excl_battery_kg", "Empty excl. battery kg", 0), ("battery_kwh", "Pack kWh", 1),
            ("wing_area_m2", "Wing m2", 2), ("span_m", "Span m", 2), ("aspect_ratio", "Aspect ratio", 2),
            ("installed_power_kw", "Power kW", 1)]

    def load(name):
        p = os.path.join(out_dir, name)
        return json.load(open(p)) if os.path.exists(p) else None
    a, b = load("baseline_A.json"), load("baseline_B.json")

    def cells(r):
        return [f"{_f(r['values'][k], nd)} ({r['error_pct'][k]:+.0f}%)" if r["error_pct"].get(k) is not None
                else _f(r["values"].get(k), nd) for k, _, nd in cols]

    def mean_abs(r):
        e = [abs(r["error_pct"][k]) for k, _, _ in cols if r["error_pct"].get(k) is not None]
        return sum(e) / len(e)
    out = ["# Reconstruction: agent team against the ablations", "",
           f"Generated {team['date']} by `python3 -m designteam team`, model `{team.get('model', 'not recorded')}`, kernel commit `{team['kernel_commit']}`, weight method "
           f"`{team['weight_method']}`, up to {team['max_loops']} design loops. Objective: minimum MTOM subject to the "
           f"kernel's checks. Each cell shows the value and its error against the reference. The last column is the mean "
           f"absolute error over the columns shown.", ""]
    for c in team["cases"]:
        rows = [("Start: kernel sizing, default variables", c["rows"][0])]
        if a:
            ca = next((x for x in a["cases"] if x["case"] == c["case"]), None)
            ra = ca and next((r for r in ca["rows"] if r["label"] == f"kernel + optimiser ({team['weight_method']})"), None)
            if ra:
                rows.append(("Ablation A: kernel + optimiser", ra))
        if b:
            cb = next((x for x in b["cases"] if x["case"] == c["case"]), None)
            if cb:
                rows.append(("Ablation B: one agent with all tools", cb["rows"][-1]))
        rows.append(("Agent team", c["rows"][1]))
        out += [f"## {c['title']} ({c['kind']})", "", "| Run | " + " | ".join(h for _, h, _ in cols) + " | Status | Mean abs. error |",
                "|---|" + "---|" * (len(cols) + 2),
                "| **Reference** | " + " | ".join(f"**{_f(c['truth'][k], nd)}**" for k, _, nd in cols) + " | | |"]
        out += [f"| {label} | " + " | ".join(cells(r)) + f" | {r['status']} | {mean_abs(r):.0f}% |" for label, r in rows]
        out += ["", *loop_markdown(c["report"]), ""]
    return "\n".join(out)


def markdown_b(result):
    cols = [("mtom_kg", "MTOM kg", 0), ("oew_excl_battery_kg", "Empty excl. battery kg", 0), ("battery_kwh", "Pack kWh", 1),
            ("wing_area_m2", "Wing m2", 2), ("span_m", "Span m", 2), ("installed_power_kw", "Power kW", 1)]
    out = [f"# Reconstruction baseline, Ablation {result['ablation']}", "",
           f"Generated {result['date']} by `python3 -m designteam ablation-b`, model `{result['model']}`, kernel commit "
           f"`{result['kernel_commit']}`. Objective: minimum MTOM subject to the kernel's checks. The agent starts from "
           f"the brief with the `{result['weight_method']}` weight method and is not shown the reference aircraft. "
           f"Compare with [baseline_A.md](baseline_A.md).", ""]
    for c in result["cases"]:
        u = c["usage"]
        out += [f"## {c['title']} ({c['kind']})", "",
                "| Run | " + " | ".join(h for _, h, _ in cols) + " | Status |", "|---|" + "---|" * (len(cols) + 1),
                "| **Reference** | " + " | ".join(f"**{_f(c['truth'][k], nd)}**" for k, _, nd in cols) + " | |"]
        for r in c["rows"]:
            cells = [f"{_f(r['values'][k], nd)} ({r['error_pct'][k]:+.0f}%)" if r["error_pct"][k] is not None
                     else _f(r["values"][k], nd) for k, _, nd in cols]
            out.append(f"| {r['label']} | " + " | ".join(cells) + f" | {r['status']} |")
        v = c["rows"][-1]["variables"]
        out += ["", f"Chosen variables: {', '.join(f'{k} = {x:.3g}' for k, x in v.items())}. "
                    f"{c['turns']} model turns, {c['tool_calls']} tool calls, {u['input_tokens'] + u['cache_read_input_tokens'] + u['cache_creation_input_tokens']:,} "
                    f"input and {u['output_tokens']:,} output tokens. Agent run `{c['agent_run']}`, profile `{c['profile_version']}`.",
                "", "**Agent's reasoning.** " + c["rationale"], "", "**Risks it raised.**", *[f"- {r}" for r in c["risks"]], ""]
    return "\n".join(out)


def _f(v, nd=1):
    return "-" if v is None else f"{v:.{nd}f}"


def markdown(result):
    cols = [("mtom_kg", "MTOM kg", 0), ("oew_excl_battery_kg", "Empty excl. battery kg", 0), ("battery_kwh", "Pack kWh", 1),
            ("wing_area_m2", "Wing m2", 2), ("span_m", "Span m", 2), ("installed_power_kw", "Power kW", 1)]
    out = [f"# Reconstruction baseline, Ablation {result['ablation']}", "",
           f"Generated {result['date']} by `python3 -m designteam reconstruct`, kernel commit `{result['kernel_commit']}`. "
           f"Objective: minimum MTOM subject to the kernel's checks. Optimised variables: "
           f"{', '.join(result['optimised_variables'])}. Each cell shows the value and its error against the reference.", ""]
    for c in result["cases"]:
        b = c["brief"]
        out += [f"## {c['title']} ({c['kind']})", "",
                f"Brief, derived from the kernel's analysis of the as-built aircraft: range {b['target_range_km']:.0f} km "
                f"at {b['v_cruise_kmh']:.0f} km/h, payload {b['payload_override_kg']:.0f} kg, stall {b['vs0_max_kt']:.1f} KCAS, "
                f"take-off {b['s_to50_max_m']:.0f} m, landing {b['s_ld50_max_m']:.0f} m, climb {b['roc_min_ms']:.2f} m/s, "
                f"pack {b['pack_wh_kg']:.0f} Wh/kg.", "",
                "| Run | " + " | ".join(h for _, h, _ in cols) + " | Pack sized by | Status |",
                "|---|" + "---|" * (len(cols) + 2),
                "| **Reference** | " + " | ".join(f"**{_f(c['truth'][k], nd)}**" for k, _, nd in cols) + " | | |"]
        for r in c["rows"]:
            cells = [f"{_f(r['values'][k], nd)} ({r['error_pct'][k]:+.0f}%)" if r["error_pct"][k] is not None
                     else _f(r["values"][k], nd) for k, _, nd in cols]
            out.append(f"| {r['label']} | " + " | ".join(cells) + f" | {r.get('battery_driver') or ''} | {r['status']} |")
        notes = [f"- {r['label']}: optimum {', '.join(f'{k} = {v:.3g}' for k, v in r['optimised'].items())}"
                 + (f"; on a bound: {', '.join(r['at_bounds'])}" if r["at_bounds"] else "")
                 + ("" if r["feasible"] else f"; **infeasible**: {', '.join(r['failed'])}")
                 for r in c["rows"] if "optimised" in r]
        notes += [f"- {r['label']}: failed check: {', '.join(r['failed'])}" for r in c["rows"]
                  if "optimised" not in r and r.get("failed")]
        out += ["", *notes, "", "Sources: " + "; ".join(c["sources"]), ""]
    return "\n".join(out)


def write(result, out_dir):
    os.makedirs(out_dir, exist_ok=True)
    with open(os.path.join(out_dir, "baseline_A.json"), "w") as f:
        json.dump(result, f, indent=1)
    with open(os.path.join(out_dir, "baseline_A.md"), "w") as f:
        f.write(markdown(result))
