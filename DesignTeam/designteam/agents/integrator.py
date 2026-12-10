"""Integrator agent. In Phase 2 it works alone with every tool (Ablation B: one agent with all tools)."""
from __future__ import annotations

from ..optimise import assess
from ..tickets import Tickets
from ..tools import ToolAPI
from .runtime import ToolSpec, obj, run_agent

STR, NUM, OBJ = {"type": "string"}, {"type": "number"}, {"type": "object"}
SID = {**STR, "description": "A design state id"}


def run_integrator(data_dir, start_state_id, client=None, allow_tickets=True, **kw):
    """Run the integrator from a start state to a submitted baseline. Returns the agent run; its deliverable is
    dict(state_id, feasible, failed_checks, metric, rationale, risks)."""
    api = ToolAPI(data_dir, role="integrator", agent="integrator")
    tickets = Tickets(data_dir)
    start = api.states.get(start_state_id)
    obj_spec = start["objective"]

    def view(sid):
        s = api.states.get(sid)
        entries = api.ledger.entries()
        return dict(state_id=sid, parent=s["meta"]["parent"], requirements=s["requirements"], objective=s["objective"],
                    architecture=s["architecture"], variables=s["variables"],
                    assumptions={e: dict(version=v, value=entries[e]["versions"][v]["value"], unit=entries[e]["unit"],
                                         label=entries[e]["label"]) for e, v in s["assumptions"].items()})

    def out(r):
        return dict(call_id=r["call_id"], **r["output"]) if isinstance(r["output"], dict) else r

    def options(entry_id):
        e = api.ledger.entry(entry_id)
        return dict(entry_id=entry_id, label=e["label"], unit=e["unit"], kernel_range=[e["lo"], e["hi"]],
                    options=e["options"], usable_versions=[dict(version=v["version"], value=v["value"], status=v["status"])
                                                           for v in e["versions"] if v["status"] in ("default", "reviewed")])

    def derive(state_id, note="", variables=None, architecture=None, assumptions=None):
        return out(api.derive_state(state_id, note=note, variables=variables, architecture=architecture,
                                    assumptions={k: int(v) for k, v in (assumptions or {}).items()}))

    def submit_baseline(_run, state_id, rationale, risks):
        s = api.states.get(state_id)
        if start_state_id not in api.states.lineage(state_id):
            raise ValueError("the submitted state must descend from the state you were given")
        if s["requirements"] != start["requirements"] or s["objective"] != start["objective"]:
            raise ValueError("requirements and objective are fixed; submit a state that keeps them")
        if not api.is_baseline_eligible(state_id):
            raise ValueError("the state references unreviewed ledger versions and cannot be a baseline")
        if not rationale.strip():
            raise ValueError("give the reasoning behind the main choices")
        ev = api.evaluate(state_id)
        metric, feasible, _, violated = assess(ev["output"], obj_spec)
        return dict(state_id=state_id, feasible=feasible, failed_checks=violated, metric=metric,
                    evaluate_call=ev["call_id"], rationale=rationale, risks=risks)

    def eval_state(state_id):
        r = out(api.evaluate(state_id))
        obj_s = api.states.get(state_id).get("objective") or obj_spec
        if obj_s:
            m, feas, _, failed = assess(r, obj_s)
            r["objective_assessment"] = dict(metric=obj_s.get("metric"), value=m, feasible=feas,
                                             failed_checks=failed, margins=obj_s.get("margins") or {})
        return r

    path = {**STR, "description": 'A state value, e.g. "variables.aspect_ratio" or "assumptions.assumptions.pack_wh_kg"'}
    tools = [
        ToolSpec("get_state", "A design state: requirements, objective, architecture, variables with bounds, and "
                 "assumptions with their current values.", obj(["state_id"], state_id=SID), lambda state_id: view(state_id)),
        ToolSpec("evaluate", "Size and analyse a state with the kernel: summary, masses, design drivers, performance, "
                 "mission, every check, and objective_assessment (including compliance margin violations).",
                 obj(["state_id"], state_id=SID), eval_state),
        ToolSpec("exchange_rates", "Elasticities (% change in output per % change in input) of the summary outputs "
                 "to every variable and assumption.", obj(["state_id"], state_id=SID),
                 lambda state_id: out(api.exchange_rates(state_id))),
        ToolSpec("sweep", "Summary outputs against several values of one state value. A sweep over an assumption is "
                 "a what-if and cannot become a baseline.",
                 obj(["state_id", "path", "values"], state_id=SID, path=path,
                     values={"type": "array", "items": NUM, "minItems": 2, "maxItems": 9}),
                 lambda state_id, path, values: out(api.sweep(state_id, path, values))),
        ToolSpec("constraint_diagram", "Wing-loading limits and power-to-weight required by each performance "
                 "requirement, and which one governs.", obj(["state_id"], state_id=SID),
                 lambda state_id: out(api.constraint_diagram(state_id))),
        ToolSpec("polar", "Drag polar: zero-lift drag by component, Oswald factor, maximum lift-to-drag, and off-design range/speed summary.",
                 obj(["state_id"], state_id=SID), lambda state_id: out(api.polar(state_id))),
        ToolSpec("mission", "Mission energy breakdown, payload-range summary, and what sizes the battery pack.",
                 obj(["state_id"], state_id=SID), lambda state_id: out(api.mission(state_id))),
        ToolSpec("operating_cost", "Direct operating cost (USD/h, USD/seat-km), pack life, and turnaround.",
                 obj(["state_id"], state_id=SID), lambda state_id: out(api.operating_cost(state_id))),
        ToolSpec("stability", "Tail volumes, neutral point, and aft CG limit for minimum static margin.",
                 obj(["state_id"], state_id=SID), lambda state_id: out(api.stability(state_id))),
        ToolSpec("cg", "Multi-case CG envelope (%MAC, empty, 2-pax, light pilot, bay-removed) from hs1_weights.",
                 obj(["state_id"], state_id=SID), lambda state_id: out(api.cg(state_id))),
        ToolSpec("cert_envelope", "Dual-basis ASTM F2245 / FAR 23 load envelope, stall areas, and rules C1-C9.",
                 obj(["state_id"], state_id=SID), lambda state_id: out(api.cert_envelope(state_id))),
        ToolSpec("analogs", "Component weight comparison (P10/P50/P90 vs eacsize), fleet analogs, and Sobol indices.",
                 obj(["state_id"], state_id=SID), lambda state_id: out(api.analogs(state_id))),
        ToolSpec("airfoil_polar", "NeuralFoil 2D viscous polar (clean vs bug-contaminated) at cruise & stall Re.",
                 obj(["state_id"], state_id=SID), lambda state_id: out(api.airfoil_polar(state_id))),
        ToolSpec("wing_aero_3d", "3D VLM + NeuralFoil spanwise lift, Oswald e(lambda, AR), and tip-stall risk.",
                 obj(["state_id"], state_id=SID), lambda state_id: out(api.wing_aero_3d(state_id))),
        ToolSpec("stability_avl", "3D VLM 6-DOF stability/control derivatives, neutral point, and roll helix.",
                 obj(["state_id"], state_id=SID), lambda state_id: out(api.stability_avl(state_id))),
        ToolSpec("propeller_map", "BEMT propeller static thrust, climb/cruise eta_p, and helical tip Mach.",
                 obj(["state_id"], state_id=SID), lambda state_id: out(api.propeller_map(state_id))),
        ToolSpec("wb_trim_envelope", "Forward flare-trim and aft static-margin CG envelope combining VLM + hs1_weights CG.",
                 obj(["state_id"], state_id=SID), lambda state_id: out(api.wb_trim_envelope(state_id))),
        ToolSpec("hot_and_high", "Hot-and-high (1500 m, ISA+20C) and wet-runway field/climb performance with BEMT thrust.",
                 obj(["state_id"], state_id=SID), lambda state_id: out(api.hot_and_high(state_id))),
        ToolSpec("battery_electrothermal", "PyBaMM SPMe sortie + low-SOC go-around voltage sag, heating, and cycle life.",
                 obj(["state_id"], state_id=SID), lambda state_id: out(api.battery_electrothermal(state_id))),
        ToolSpec("powertrain_thermal", "CoolProp + 4-node transient hot-day climb thermal verification for motor/inverter/radiator.",
                 obj(["state_id"], state_id=SID), lambda state_id: out(api.powertrain_thermal(state_id))),
        ToolSpec("propeller_acoustics", "Gutin + BPM 300 m flyover noise (dBA) vs ICAO Annex 16 Ch. 10.",
                 obj(["state_id"], state_id=SID), lambda state_id: out(api.propeller_acoustics(state_id))),
        ToolSpec("high_lift_sizing", "NeuralFoil-anchored 3D flap CL_max/CD0/Cm0 + cruise cooling drag.",
                 obj(["state_id"], state_id=SID), lambda state_id: out(api.high_lift_sizing(state_id))),
        ToolSpec("wing_box_sizing", "Composite/metal wing-box V-n/gust structural mass, deflection, and flutter V_F.",
                 obj(["state_id"], state_id=SID), lambda state_id: out(api.wing_box_sizing(state_id))),
        ToolSpec("ess_packaging", "3D fuselage bay volumetric fit + 18 g forward retention & DO-311A containment mass.",
                 obj(["state_id"], state_id=SID), lambda state_id: out(api.ess_packaging(state_id))),
        ToolSpec("fleet_ops_doc", "Multi-mission EoL dispatchability + 12 h daily turnaround (1C/2C/quick-swap) & DOC.",
                 obj(["state_id"], state_id=SID), lambda state_id: out(api.fleet_ops_doc(state_id))),
        ToolSpec("compliance_matrix", "Clause-by-clause certification compliance matrix across Wave 1+2 physics.",
                 obj(["state_id"], state_id=SID), lambda state_id: out(api.compliance_matrix(state_id))),
        ToolSpec("mfk_surrogate", "SMT Multi-Fidelity Kriging (eacsize LF + Wave 1/2 physics HF) + SLSQP calibrated optimum.",
                 obj(["state_id"], state_id=SID), lambda state_id: out(api.mfk_surrogate(state_id))),
        ToolSpec("coupled_p90_optimise", "SALib Sobol sensitivity + P10/P50/P90 reliability + SLSQP P90-safe design.",
                 obj(["state_id"], state_id=SID), lambda state_id: out(api.coupled_p90_optimise(state_id))),
        ToolSpec("dep_slipstream", "Actuator-disk + VLM blown-wing DEP lift gain, OEI V_MC, and cruise drag/mass trade.",
                 obj(["state_id"], state_id=SID), lambda state_id: out(api.dep_slipstream(state_id))),
        ToolSpec("aeroelastic_coupled", "Coupled static aeroelastic VLM <-> composite beam twist, aileron reversal V_R & flutter.",
                 obj(["state_id"], state_id=SID), lambda state_id: out(api.aeroelastic_coupled(state_id))),
        ToolSpec("flight_sim_6dof", "JSBSim 6-DOF time-domain takeoff (15 m) & landing (15 m) verification.",
                 obj(["state_id"], state_id=SID), lambda state_id: out(api.flight_sim_6dof(state_id))),
        ToolSpec("discrepancy_audit", "MultiFidelityDiscrepancyAuditor: eacsize vs Wave 1+2 first-principles delta ledger.",
                 obj(["state_id"], state_id=SID), lambda state_id: out(api.discrepancy_audit(state_id))),
        ToolSpec("corner_stress_audit", "CornerStressAndLedgerAudit: adverse-corner snowball + cross-ledger contradictions.",
                 obj(["state_id"], state_id=SID), lambda state_id: out(api.corner_stress_audit(state_id))),
        ToolSpec("correlated_priors", "OpenTURNS Gaussian-copula correlated battery/powertrain priors & plausibility check.",
                 obj(["state_id"], state_id=SID), lambda state_id: out(api.correlated_priors(state_id))),
        ToolSpec("fleet_analog_query", "Nearest-neighbor search over fleet_clusters.csv & electric_aircraft.json.",
                 obj(["state_id"], state_id=SID), lambda state_id: out(api.fleet_analog_query(state_id))),
        ToolSpec("set_budgets", "Set per-owner budget targets on a child state; returns the new state id.",
                 obj(["state_id", "budgets"], state_id=SID, budgets=OBJ, note=STR),
                 lambda state_id, budgets, note="cascade budgets": out(api.set_budgets(state_id, budgets, note=note))),
        ToolSpec("optimise", "Numerically optimise the named continuous variables for the state's objective, within "
                 "their bounds and subject to all checks. Stores the result as a child state and returns its id. "
                 "Takes about 20 seconds per call for three variables.",
                 obj(["state_id", "variables"], state_id=SID, variables={"type": "array", "items": STR, "minItems": 1}),
                 lambda state_id, variables: out(api.optimise(state_id, variables))),
        ToolSpec("derive_state", "Create a child state with some values changed; returns the new state id. "
                 "variables: {name: value}. architecture: {name: choice}. assumptions: {ledger entry id: version}.",
                 obj(["state_id"], state_id=SID, note=STR, variables=OBJ, architecture=OBJ, assumptions=OBJ), derive),
        ToolSpec("ledger_options", "The reviewed versions of one assumption that a state may use.",
                 obj(["entry_id"], entry_id=STR), options),
    ]
    if allow_tickets:
        tools.append(ToolSpec(
            "open_research_ticket", "Ask the researcher to find evidence on one assumption. Use it for an assumption "
            "that drives the design and looks weakly supported.",
            obj(["entry_id", "hypothesis", "decision"], entry_id=STR, hypothesis=STR,
                decision={**STR, "description": "What result would change the design"}),
            lambda entry_id, hypothesis, decision: tickets.open(entry_id, hypothesis, "integrator", "integrator request",
                                                                state_id=start_state_id, decision=decision)))
    submit = ToolSpec("submit_baseline", "Submit the state you recommend as the baseline. Ends your work when accepted.",
                      obj(["state_id", "rationale", "risks"], state_id=SID, rationale=STR,
                          risks={"type": "array", "items": STR}), submit_baseline)
    task = (f"Design brief: state {start_state_id}.\n\nObjective: {obj_spec['sense']}imise {obj_spec['metric']}, "
            f"subject to every kernel check.\n\nStart with get_state and evaluate on this state.")
    return run_agent("integrator", task, tools, submit, data_dir, client=client, label=start_state_id, **kw)
