"""Discipline, certification and checker agents in review mode (architecture doc, sections 6 and 8).

A discipline agent reviews a fixed baseline from its own point of view and raises change requests and findings.
The checker then attacks the baseline and gives a verdict on every open change request.
"""
from __future__ import annotations

from ..optimise import assess
from ..reviews import Reviews, deduplicate_crs
from ..tickets import Tickets, TicketError
from ..tools import PERMISSIONS, ToolAPI
from .runtime import ToolSpec, load_profile, obj, run_agent

DISCIPLINES = ("aerodynamics", "structures_weights", "propulsion_energy", "flight_mechanics",
               "requirements_operations", "certification")
STR, NUM, OBJ = {"type": "string"}, {"type": "number"}, {"type": "object"}
MAX_CRS = 3


def _analysis_tools(api, sid, role):
    """Read-only tools on the baseline, limited to what the role is permitted."""
    entries = api.ledger.entries()

    def state():
        s = api.states.get(sid)
        return dict(state_id=sid, requirements=s["requirements"], objective=s["objective"], architecture=s["architecture"],
                    variables=s["variables"], budgets=s["budgets"],
                    assumptions={e: dict(version=v, value=entries[e]["versions"][v]["value"], unit=entries[e]["unit"],
                                         owner=entries[e]["owner"], label=entries[e]["label"])
                                 for e, v in s["assumptions"].items()})

    def out(r):
        return dict(call_id=r["call_id"], **r["output"])

    def eval_with_objective():
        r = out(api.evaluate(sid))
        obj_spec = api.states.get(sid).get("objective")
        if obj_spec:
            m, feas, _, failed = assess(r, obj_spec)
            r["objective_assessment"] = dict(metric=obj_spec.get("metric"), value=m, feasible=feas,
                                             failed_checks=failed, margins=obj_spec.get("margins") or {})
        return r
    path = {**STR, "description": 'e.g. "variables.aspect_ratio" or "assumptions.assumptions.pack_wh_kg"'}
    specs = [
        ToolSpec("get_state", "The baseline: requirements, objective, architecture, variables with bounds, budgets, "
                 "and every assumption with its value and owner.", obj(), state),
        ToolSpec("evaluate", "The kernel's analysis of the baseline: summary, masses, drivers, performance, mission, "
                 "every check, and objective_assessment (including any compliance margin policy violations).",
                 obj(), eval_with_objective),
        ToolSpec("exchange_rates", "Elasticities (% output per % input) of summary outputs to every variable and "
                 "assumption of the baseline.", obj(), lambda: out(api.exchange_rates(sid))),
        ToolSpec("sweep", "Summary outputs against several trial values of one variable or assumption.",
                 obj(["path", "values"], path=path, values={"type": "array", "items": NUM, "minItems": 2, "maxItems": 7}),
                 lambda path, values: out(api.sweep(sid, path, values))),
    ]
    for name, desc in (("polar", "Drag polar: zero-lift drag by component, Oswald factor, maximum lift-to-drag, and off-design range/speed summary."),
                       ("mission", "Mission energy breakdown, payload-range summary, and what sizes the pack."),
                       ("operating_cost", "Direct operating cost (USD/h, INR/h, USD/seat-km), battery wear share, pack life, and turnaround."),
                       ("constraint_diagram", "Wing-loading limits, power required by each requirement, and constraint curve summary."),
                       ("stability", "Tail volumes, neutral point and the aft CG limit for the minimum static margin."),
                       ("cg", "Multi-case CG envelope (%MAC, x/z stations, empty, 2-pax, light pilot, bay-removed) from hs1_weights."),
                       ("cert_envelope", "Dual-basis ASTM F2245 / FAR 23 load envelope, power-idle stall areas, rules C1-C9, and unverified criteria."),
                       ("analogs", "Component weight comparison (P10/P50/P90 vs eacsize), fleet analogs, Sobol variance indices, and C1-C9 rules."),
                       ("airfoil_polar", "NeuralFoil 2D viscous polar (clean vs bug-contaminated) at cruise & stall Re for the wing t/c."),
                       ("wing_aero_3d", "AeroSandbox 3D VLM + NeuralFoil spanwise lift distribution, Oswald e(lambda, AR), and tip-stall risk."),
                       ("stability_avl", "3D VLM 6-DOF static & dynamic stability derivatives, exact neutral point, control powers, and roll helix."),
                       ("propeller_map", "First-principles BEMT propeller analysis: static thrust, climb/cruise eta_p, advance ratio curve, tip Mach."),
                       ("wb_trim_envelope", "Forward flare-trim and aft static-margin CG envelope combining 3D VLM with hs1_weights CG loading cases."),
                       ("hot_and_high", "Hot-and-high (1500 m, ISA+20C) and wet-runway (mu=0.18) takeoff, climb, and landing using BEMT thrust."),
                       ("battery_electrothermal", "PyBaMM SPMe electrochemical-thermal sortie + low-SOC go-around voltage sag, heating, and cycle life."),
                       ("powertrain_thermal", "CoolProp + 4-node transient stator/magnet/SiC-inverter/radiator hot-day climb thermal verification."),
                       ("propeller_acoustics", "Gutin rotational + BPM broadband 300 m flyover noise (dBA) vs ICAO Annex 16 Chapter 10 limit."),
                       ("high_lift_sizing", "NeuralFoil-anchored 2D->3D flap CL_max/CD0/Cm0 (plain/slotted/Fowler) + Kuchemann-Weber cooling drag."),
                       ("wing_box_sizing", "20-station composite/metal wing-box V-n/gust mass, tip deflection, divergence, and flutter V_F >= 1.2 V_D."),
                       ("ess_packaging", "3D fuselage bay volumetric fit + 18 g forward crash rails & DO-311A thermal-runaway containment mass."),
                       ("fleet_ops_doc", "Multi-mission EoL dispatchability + 12 h daily turnaround simulator (1C, 2C, quick-swap) & battery DOC."),
                       ("compliance_matrix", "Executable clause-by-clause certification rulebook (MTOM, stall, V_C, field, CG, roll, flutter, ESS, PyBaMM, thermal, noise)."),
                       ("mfk_surrogate", "SMT Multi-Fidelity Kriging fusing eacsize LF + Wave 1/2 physics HF + SLSQP physics-calibrated optimum."),
                       ("coupled_p90_optimise", "SALib Sobol variance indices + P10/P50/P90 reliability + SLSQP P90-safe optimisation."),
                       ("dep_slipstream", "Actuator-disk + VLM blown-wing DEP lift gain, OEI V_MC, and nacelle drag/mass trade."),
                       ("aeroelastic_coupled", "Coupled static aeroelastic VLM <-> composite beam twist, flexible CL_alpha, aileron reversal V_R & flutter."),
                       ("flight_sim_6dof", "JSBSim 6-DOF time-domain takeoff (15 m) & landing (15 m) verification using VLM aero + BEMT thrust."),
                       ("discrepancy_audit", "MultiFidelityDiscrepancyAuditor: structured delta ledger comparing eacsize vs Wave 1+2 first-principles."),
                       ("corner_stress_audit", "CornerStressAndLedgerAudit: simultaneous adverse-corner snowball test + cross-ledger contradiction detector."),
                       ("correlated_priors", "OpenTURNS Gaussian-copula correlated battery/powertrain priors & joint plausibility check."),
                       ("fleet_analog_query", "Structured nearest-neighbor search over fleet_clusters.csv & electric_aircraft.json.")):
        if role in PERMISSIONS[name]:
            specs.append(ToolSpec(name, desc, obj(), lambda n=name: out(getattr(api, n)(sid))))
    return specs


def run_review(data_dir, role, state_id, client=None, **kw):
    """One discipline's review of a baseline. Returns the agent run; change requests and findings are in the
    review store."""
    if role not in DISCIPLINES:
        raise ValueError(f"unknown discipline {role}")
    api = ToolAPI(data_dir, role=role, agent=role)
    reviews, tickets = Reviews(data_dir), Tickets(data_dir)
    version = load_profile(role)[1]
    raised = dict(crs=[], findings=[])

    def raise_change_request(kind, rationale, variables=None, bounds=None, architecture=None, assumptions=None):
        if len(raised["crs"]) >= MAX_CRS:
            raise ValueError(f"at most {MAX_CRS} change requests per review; submit your review")
        cr = reviews.raise_cr(state_id, role, kind, dict(variables=variables, bounds=bounds, architecture=architecture,
                                                         assumptions=assumptions), rationale, version,
                              enforce_ownership=True)
        raised["crs"].append(cr["id"])
        e = cr["effect"]
        return dict(change_request=cr["id"], status=cr["status"], computed_effect=dict(
            metric=e["metric"], before=e["before"], after=e["after"], gain_pct=e["gain_pct"],
            feasible_after=e["feasible_after"], failed_checks=e["failed_after"]))

    def raise_finding(severity, text):
        f = reviews.raise_finding(state_id, role, severity, text)
        raised["findings"].append(f["id"])
        return dict(finding=f["id"], severity=f["severity"])

    def open_ticket(entry_id, hypothesis, decision):
        try:
            return tickets.open(entry_id, hypothesis, role, "discipline request", state_id=state_id, decision=decision)
        except TicketError as exc:
            raise ValueError(str(exc)) from None

    def submit_review(_run, summary, budget_status=""):
        if not summary.strip():
            raise ValueError("give a summary of your review")
        return dict(role=role, summary=summary, budget_status=budget_status, change_requests=raised["crs"],
                    findings=raised["findings"])

    sev = ["info", "concern", "blocker"] if role == "certification" else ["info", "concern"]
    tools = _analysis_tools(api, state_id, role) + [
        ToolSpec("raise_change_request",
                 "Propose a change to the baseline. The kernel computes its effect and returns it; you do not claim "
                 "one. kind 'improvement': a change that should do better on the objective. kind 'credibility': a "
                 "change that keeps the design inside what the kernel models correctly (usually narrower bounds on a "
                 "variable), even at a cost to the objective. variables: {name: value}. bounds: {name: [low, high]} "
                 "(narrowing only). architecture: {name: choice}. assumptions: {ledger id: reviewed version number}.",
                 obj(["kind", "rationale"], kind={"type": "string", "enum": ["improvement", "credibility"]}, rationale=STR,
                     variables=OBJ, bounds=OBJ, architecture=OBJ, assumptions=OBJ), raise_change_request),
        ToolSpec("raise_finding", "Record an observation or objection about the baseline.",
                 obj(["severity", "text"], severity={"type": "string", "enum": sev}, text=STR), raise_finding),
        ToolSpec("open_research_ticket", "Ask the researcher for evidence on one assumption you own or depend on.",
                 obj(["entry_id", "hypothesis", "decision"], entry_id=STR, hypothesis=STR, decision=STR), open_ticket),
    ]
    submit = ToolSpec("submit_review", "Finish your review.",
                      obj(["summary"], summary=STR, budget_status={**STR, "description": "Where you stand against your budget lines"}),
                      submit_review)
    task = (f"Review baseline {state_id} from your discipline's point of view. Start with get_state and evaluate. "
            f"Raise at most {MAX_CRS} change requests, only where a tool result supports them, then submit_review.")
    return run_agent(role, task, tools, submit, data_dir, client=client, label=state_id, **{"max_turns": 25, **kw})


def run_checker(data_dir, state_id, client=None, **kw):
    """The independent checker: a verdict on every open change request against the baseline, plus findings."""
    api = ToolAPI(data_dir, role="checker", agent="checker")
    reviews = Reviews(data_dir)
    open_list = reviews.change_requests(state_id, "open")
    open_crs = {c["id"]: c for c in open_list}
    clusters = deduplicate_crs(open_list)
    dup_map = {primary["id"]: dups for primary, dups in clusters}
    verdicts, found = {}, []

    def list_crs():
        rows = []
        for primary, dups in clusters:
            row = dict(id=primary["id"], proposer=primary["proposer"], kind=primary["kind"], changes=primary["changes"],
                       rationale=primary["rationale"],
                       computed_effect={k: primary["effect"][k] for k in ("metric", "before", "after", "gain_pct",
                                                                          "feasible_after", "failed_after")})
            if dups:
                row["identical_duplicates"] = dups
            rows.append(row)
        return rows

    def give_verdict(change_request, verdict, reason):
        if change_request not in open_crs:
            raise ValueError(f"open change requests: {sorted(open_crs)}")
        if not reason.strip():
            raise ValueError("give the reason")
        v = dict(verdict=verdict, reason=reason)
        targets = [change_request] + dup_map.get(change_request, [])
        for cid in targets:
            verdicts[cid] = v
            reviews.update_cr(cid, verdict=v)
        return dict(change_request=change_request, verdict=verdict, propagated_to=dup_map.get(change_request, []))

    def raise_finding(severity, text, subject="baseline"):
        f = reviews.raise_finding(state_id, "checker", severity, text, subject)
        found.append(f["id"])
        return dict(finding=f["id"], severity=severity)

    def submit_review(_run, summary):
        missing = sorted(set(open_crs) - set(verdicts))
        if missing:
            raise ValueError(f"give a verdict on every open change request; missing: {missing}")
        return dict(role="checker", summary=summary, verdicts=verdicts, findings=found)

    tools = _analysis_tools(api, state_id, "checker") + [
        ToolSpec("list_change_requests", "The open change requests against this baseline, with their computed effects.",
                 obj(), list_crs),
        ToolSpec("give_verdict", "Your verdict on one change request.",
                 obj(["change_request", "verdict", "reason"], change_request=STR,
                     verdict={"type": "string", "enum": ["endorse", "object"]}, reason=STR), give_verdict),
        ToolSpec("raise_finding", "Record a problem with the baseline, or with a change request (set subject to its id).",
                 obj(["severity", "text"], severity={"type": "string", "enum": ["info", "concern", "blocker"]}, text=STR,
                     subject=STR), raise_finding),
    ]
    submit = ToolSpec("submit_review", "Finish your check.", obj(["summary"], summary=STR), submit_review)
    task = (f"Check baseline {state_id}. There are {len(open_crs)} open change requests. Start with get_state, "
            f"evaluate and list_change_requests. Give a verdict on every change request, raise findings on anything "
            f"wrong with the baseline, then submit_review.")
    return run_agent("checker", task, tools, submit, data_dir, client=client, label=state_id, **{"max_turns": 30, **kw})
