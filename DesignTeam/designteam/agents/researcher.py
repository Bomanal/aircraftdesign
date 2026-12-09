"""Researcher agent: takes one research ticket to an evidence dossier and, where justified, a ledger proposal."""
from __future__ import annotations
import os

from ..kernel import REPO
from ..tickets import Tickets, TicketError
from ..tools import ToolAPI
from . import webtools
from .runtime import ToolSpec, obj, run_agent

TIERS = ("A", "B", "C")
RECOMMENDATIONS = ("change", "keep", "insufficient_evidence")
NUM = {"type": "number"}
STR = {"type": "string"}


def _norm(url):
    return url.strip().rstrip("/").lower()


REPO_EVIDENCE = (
    "WPPestimation/eacsize/data/electric_aircraft.json",
    "WeightEstimation/data/fleet/fleet_clusters.csv",
    "WeightEstimation/data/sources.csv",
    "WeightEstimation/data/aircraft_candidates.csv",
    "WPPestimation/eacsize/README.md",
    "WPPestimation/risen_eas.py",
)


def read_repo_file(path, offset=0):
    if path not in REPO_EVIDENCE:
        raise ValueError(f"readable repository evidence files: {list(REPO_EVIDENCE)}")
    with open(os.path.join(REPO, path), encoding="utf-8") as f:
        text = f.read()
    more = offset + webtools.WINDOW < len(text)
    return dict(path=path, total_characters=len(text), offset=offset, text=text[offset:offset + webtools.WINDOW],
                next_offset=offset + webtools.WINDOW if more else None)


def check_dossier(d, entry, seen_urls, pages=None):
    """Raise ValueError naming what to fix. A source must be a URL opened in this run, or a file in the
    repository. Where the page text is held (pages fetched by this process, and repository files), the quote
    must appear in it."""
    pages = pages or {}
    if d["recommendation"] not in RECOMMENDATIONS:
        raise ValueError(f"recommendation must be one of {RECOMMENDATIONS}")
    if not d["summary"].strip():
        raise ValueError("the dossier needs a summary")
    if not d["evidence"] and d["recommendation"] != "insufficient_evidence":
        raise ValueError("a 'change' or 'keep' recommendation needs evidence")
    seen = {_norm(u) for u in seen_urls}
    for i, e in enumerate(d["evidence"], 1):
        if e["tier"] not in TIERS:
            raise ValueError(f"evidence {i}: tier must be A, B or C")
        q = e["quote"].strip()
        if not q or len(q.split()) > 25:
            raise ValueError(f"evidence {i}: give a verbatim quote of at most 25 words")
        src = e["source"].strip()
        if src.startswith(("http://", "https://")):
            if _norm(src) not in seen:
                raise ValueError(f"evidence {i}: {src} was not opened in this session. "
                                 f"Cite only pages you opened, with their exact URL.")
            if src in pages and not webtools.quote_in(q, pages[src]):
                raise ValueError(f"evidence {i}: the quote does not appear on {src}. Quote the page verbatim.")
        elif not os.path.isfile(os.path.join(REPO, src)):
            raise ValueError(f"evidence {i}: {src!r} is neither a URL nor a file in the repository")
        else:
            with open(os.path.join(REPO, src), encoding="utf-8", errors="replace") as f:
                if not webtools.quote_in(q, f.read()):
                    raise ValueError(f"evidence {i}: the quote does not appear in {src}. Quote the file verbatim.")
    if d["recommendation"] == "change":
        if d.get("proposed_value") is None:
            raise ValueError("a 'change' recommendation needs proposed_value")
        if not any(e["tier"] in ("A", "B") for e in d["evidence"]):
            raise ValueError("a change needs at least one Tier A or B source; Tier C alone cannot justify it")
    r = d.get("plausible_range")
    if r is not None and not (len(r) == 2 and r[0] < r[1]):
        raise ValueError("plausible_range must be [low, high] with low < high")
    return d


def run_researcher(data_dir, ticket_id, client=None, **kw):
    """Work one open ticket. Returns the agent run; the ticket then holds the dossier and, for a 'change', the
    proposed ledger version awaiting human review."""
    api = ToolAPI(data_dir, role="researcher", agent="researcher")
    tickets = Tickets(data_dir)
    ticket = tickets.get(ticket_id)
    if ticket["status"] != "open":
        raise TicketError(f"{ticket_id} is {ticket['status']}, not open")
    eid, sid = ticket["entry_id"], ticket["state_id"]
    entry = api.ledger.entry(eid)

    def summary(out):
        r = out["output"].get("results", out["output"])
        return dict(call_id=out["call_id"], what_if=out["what_if"], status=r["status"], summary=r["summary"])

    def submit_dossier(_run, **d):
        d.setdefault("conflicts", "")
        check_dossier(d, entry, _run["seen_urls"], _run.get("pages"))
        version = None
        if d["recommendation"] == "change":
            dist = dict(kind="uniform", lo=d["plausible_range"][0], hi=d["plausible_range"][1]) \
                if d.get("plausible_range") else None
            version = api.propose_ledger_change(
                eid, d["proposed_value"], [dict(source=e["source"], quote=e["quote"], tier=e["tier"],
                                                finding=e["finding"]) for e in d["evidence"]],
                note=f"{ticket_id}: {d['summary']}", distribution=dist)["output"]["version"]
        tickets.submit_dossier(ticket_id, d, version, agent_run=None)
        return dict(ticket_id=ticket_id, recommendation=d["recommendation"], ledger_version=version,
                    next="awaiting human review" if version is not None else "ticket closed")

    tools = [
        ToolSpec("get_ledger_entry", "The ledger entry under research: label, unit, kernel valid range, owner, and "
                 "every version with its value, status and evidence.", obj(), lambda: api.ledger.entry(eid)),
    ]
    tools.append(ToolSpec(
        "read_repo_file", f"Read a sourced data file from the repository. Files: {', '.join(REPO_EVIDENCE)}. The "
        "aircraft data file lists source URLs you can open.",
        obj(["path"], path=STR, offset={"type": "integer"}), read_repo_file))
    from .providers import ProviderError, make_client
    if client is None:
        try:
            client = make_client()[0]
        except ProviderError as exc:
            from .runtime import AgentError
            raise AgentError(str(exc)) from None
    if getattr(client, "provider", "anthropic") != "anthropic":   # no hosted web tools: Tavily search + client page fetch
        tools.append(ToolSpec(
            "web_search", "Search the public web via Tavily (requires TAVILY_API_KEY) to find authoritative "
            "TCDS, POH, NASA/NACA, or datasheet URLs. Open promising URLs with web_fetch before quoting them.",
            obj(["query"], query=STR, max_results={"type": "integer"},
                search_depth={"type": "string", "enum": ["basic", "advanced"]}),
            webtools.tavily_search, wants_run=True))
        tools.append(ToolSpec(
            "web_fetch", "Open a public web page by URL and read its text verbatim so quotes can be verified.",
            obj(["url"], url=STR, offset={"type": "integer"}), webtools.fetch, wants_run=True))
    if sid:
        tools += [
            ToolSpec("what_if", "Evaluate the reference design with this entry set to a trial value. Returns the "
                     "design summary. Use it to show how much the design moves.", obj(["value"], value=NUM),
                     lambda value: summary(api.what_if(sid, {f"assumptions.{eid}": value}))),
            ToolSpec("sweep", "Summary outputs of the reference design across several trial values of this entry.",
                     obj(["values"], values={"type": "array", "items": NUM, "minItems": 2, "maxItems": 9}),
                     lambda values: api.sweep(sid, f"assumptions.{eid}", values)["output"]),
            ToolSpec("correlated_priors", "OpenTURNS Gaussian-copula correlated battery/powertrain priors: verify "
                     "joint plausibility of cell Wh/kg, C-rate, cycle life, and c2p fraction and get P10/P50/P90.",
                     obj([], cell_wh_kg=NUM, c_rate_max=NUM, cycle_life_80pct=NUM, c2p_frac=NUM),
                     lambda cell_wh_kg=None, c_rate_max=None, cycle_life_80pct=None, c2p_frac=None:
                     api.correlated_priors(sid, cell_wh_kg=cell_wh_kg, c_rate_max=c_rate_max,
                                           cycle_life_80pct=cycle_life_80pct, c2p_frac=c2p_frac)["output"]),
            ToolSpec("fleet_analog_query", "Search fleet_clusters.csv and electric_aircraft.json for nearest real-world "
                     "aircraft analogs by seats, MTOM, and powertrain with primary source URLs.",
                     obj([], query_seats={"type": "integer"}, query_mtom_kg=NUM, powertrain=STR,
                         top_k={"type": "integer"}),
                     lambda query_seats=None, query_mtom_kg=None, powertrain=None, top_k=6:
                     api.fleet_analog_query(sid, query_seats=query_seats, query_mtom_kg=query_mtom_kg,
                                            powertrain=powertrain, top_k=top_k)["output"]),
        ]
    evidence_item = dict(type="object", additionalProperties=False, required=["source", "quote", "tier", "finding"],
                         properties=dict(source={**STR, "description": "Exact URL opened in this session, or a "
                                                                         "repository file path"},
                                         quote={**STR, "description": "Verbatim, at most 25 words, carrying the figure"},
                                         tier={"type": "string", "enum": list(TIERS)},
                                         finding={**STR, "description": "What this source establishes, with value, "
                                                                          "year, and level (e.g. cell or pack)"}))
    submit = ToolSpec(
        "submit_dossier", "Submit the evidence dossier for the ticket. Ends your work when accepted.",
        obj(["summary", "evidence", "recommendation", "confidence"],
            summary={**STR, "description": "Two to four sentences answering the hypothesis"},
            evidence={"type": "array", "items": evidence_item},
            conflicts={**STR, "description": "Disagreements between sources, or empty"},
            recommendation={"type": "string", "enum": list(RECOMMENDATIONS)},
            proposed_value={"type": ["number", "string", "boolean", "null"]},
            plausible_range={"type": ["array", "null"], "items": NUM},
            confidence={"type": "string", "enum": ["low", "medium", "high"]}),
        submit_dossier)
    current = entry["versions"][api.states.get(sid)["assumptions"][eid]] if sid else entry["versions"][0]
    task = (f"Research ticket {ticket_id}\n\nLedger entry: {eid} ({entry['label']}"
            f"{', ' + entry['unit'] if entry['unit'] else ''})\nValue in use: {current['value']}\n"
            f"Kernel valid range: {entry['lo']} to {entry['hi']}\n\nHypothesis: {ticket['hypothesis']}\n"
            f"Why it matters: {ticket['decision'] or 'not stated'}\n\n"
            f"Start with get_ledger_entry to see what evidence the value already has.")
    run = run_agent("researcher", task, tools, submit, data_dir, client=client, web=True, label=ticket_id, **kw)
    tickets._update(ticket_id, agent_run=run["run_id"])
    return run
