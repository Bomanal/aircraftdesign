"""Discipline, certification and checker agents in review mode (architecture doc, sections 6 and 8).

A discipline agent reviews a fixed baseline from its own point of view and raises change requests and findings.
The checker then attacks the baseline and gives a verdict on every open change request.
"""
from __future__ import annotations

from ..reviews import Reviews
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
    path = {**STR, "description": 'e.g. "variables.aspect_ratio" or "assumptions.assumptions.pack_wh_kg"'}
    specs = [
        ToolSpec("get_state", "The baseline: requirements, objective, architecture, variables with bounds, budgets, "
                 "and every assumption with its value and owner.", obj(), state),
        ToolSpec("evaluate", "The kernel's analysis of the baseline: summary, masses, drivers, performance, mission, "
                 "every check.", obj(), lambda: out(api.evaluate(sid))),
        ToolSpec("exchange_rates", "Elasticities (% output per % input) of summary outputs to every variable and "
                 "assumption of the baseline.", obj(), lambda: out(api.exchange_rates(sid))),
        ToolSpec("sweep", "Summary outputs against several trial values of one variable or assumption.",
                 obj(["path", "values"], path=path, values={"type": "array", "items": NUM, "minItems": 2, "maxItems": 7}),
                 lambda path, values: out(api.sweep(sid, path, values))),
    ]
    for name, desc in (("polar", "Drag polar: zero-lift drag by component, Oswald factor, maximum lift-to-drag."),
                       ("mission", "Mission energy breakdown and what sizes the pack."),
                       ("constraint_diagram", "Wing-loading limits and power required by each requirement."),
                       ("stability", "Tail volumes, neutral point and the aft CG limit for the minimum static margin.")):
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
                                                         assumptions=assumptions), rationale, version)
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
    open_crs = {c["id"]: c for c in reviews.change_requests(state_id, "open")}
    verdicts, found = {}, []

    def list_crs():
        return [dict(id=c["id"], proposer=c["proposer"], kind=c["kind"], changes=c["changes"], rationale=c["rationale"],
                     computed_effect={k: c["effect"][k] for k in ("metric", "before", "after", "gain_pct", "feasible_after",
                                                                   "failed_after")}) for c in open_crs.values()]

    def give_verdict(change_request, verdict, reason):
        if change_request not in open_crs:
            raise ValueError(f"open change requests: {sorted(open_crs)}")
        if not reason.strip():
            raise ValueError("give the reason")
        verdicts[change_request] = dict(verdict=verdict, reason=reason)
        reviews.update_cr(change_request, verdict=verdicts[change_request])
        return dict(change_request=change_request, verdict=verdict)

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
    return run_agent("checker", task, tools, submit, data_dir, client=client, label=state_id, **{"max_turns": 25, **kw})
