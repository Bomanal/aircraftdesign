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

    path = {**STR, "description": 'A state value, e.g. "variables.aspect_ratio" or "assumptions.assumptions.pack_wh_kg"'}
    tools = [
        ToolSpec("get_state", "A design state: requirements, objective, architecture, variables with bounds, and "
                 "assumptions with their current values.", obj(["state_id"], state_id=SID), lambda state_id: view(state_id)),
        ToolSpec("evaluate", "Size and analyse a state with the kernel: summary, masses, design drivers, performance, "
                 "mission and every check.", obj(["state_id"], state_id=SID), lambda state_id: out(api.evaluate(state_id))),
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
        ToolSpec("polar", "Drag polar: zero-lift drag by component, Oswald factor, maximum lift-to-drag.",
                 obj(["state_id"], state_id=SID), lambda state_id: out(api.polar(state_id))),
        ToolSpec("mission", "Mission energy breakdown and what sizes the battery pack.",
                 obj(["state_id"], state_id=SID), lambda state_id: out(api.mission(state_id))),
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
