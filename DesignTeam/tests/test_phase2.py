"""Phase 2: agent runtime, researcher, integrator, tickets, review gate. The model is replaced by a scripted
stand-in, so these tests check the plumbing and the rules the code enforces, not what a real model would do."""
import json, os, sys, threading, urllib.error, urllib.request
from types import SimpleNamespace as NS

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from designteam import kernel, tickets as tk, validation                 # noqa: E402
from designteam.agents import AgentError, ToolSpec, run_agent            # noqa: E402
from designteam.agents.integrator import run_integrator                  # noqa: E402
from designteam.agents.researcher import check_dossier, run_researcher   # noqa: E402
from designteam.agents.runtime import compact, obj                       # noqa: E402
from designteam.fieldmap import from_eacsize                             # noqa: E402
from designteam.tools import ToolAPI, ToolError                          # noqa: E402
from designteam.ui import make_handler                                   # noqa: E402

PACK = "assumptions.pack_wh_kg"
URL = "https://example.org/pack-report"
MIN_MTOM = dict(metric="summary.mtom_kg", sense="min", kernel_checks=True, constraints=[])


def use(name, **inp):
    return NS(type="tool_use", id=f"tu_{name}_{len(json.dumps(inp))}", name=name, input=inp)


def text(t):
    return NS(type="text", text=t)


def searched(*urls):
    return NS(type="web_search_tool_result", tool_use_id="srv_1", content=[NS(type="web_search_result", url=u) for u in urls])


class FakeClient:
    """Replays a script. Each step is a list of content blocks, or a function of the messages so far."""

    def __init__(self, script, stops=None):
        self.script, self.stops, self.requests = list(script), dict(stops or {}), []
        self.messages = self.beta = NS(create=self._create)
        self.beta.messages = self.messages

    def _create(self, **kw):
        i = len(self.requests)
        kw = dict(kw, messages=list(kw["messages"]))         # snapshot: the runtime keeps appending to its list
        self.requests.append(kw)
        step = self.script[i]
        blocks = step(kw["messages"]) if callable(step) else step
        stop = self.stops.get(i) or ("tool_use" if any(b.type == "tool_use" for b in blocks) else "end_turn")
        return NS(content=blocks, stop_reason=stop, usage=NS(input_tokens=100, output_tokens=20))


def last_result(messages, key):
    """Value of ``key`` in the latest tool result."""
    for m in reversed(messages):
        if m["role"] == "user" and isinstance(m["content"], list):
            for r in m["content"]:
                if not r.get("is_error") and key in r["content"]:
                    return json.loads(r["content"])[key]
    raise AssertionError(f"no tool result with {key}")


@pytest.fixture
def api(tmp_path):
    a = ToolAPI(str(tmp_path), role="human", use_cache=False)
    a.ledger.seed()
    return a


@pytest.fixture
def sid(api):
    st, _ = from_eacsize(kernel.preset("four_seat_solve_200km"), api.ledger, source="t", objective=MIN_MTOM)
    return api.states.put(st)


# --- runtime ---------------------------------------------------------------------------------------------------
def _echo_tools():
    done = ToolSpec("submit", "finish", obj(["answer"], answer={"type": "number"}),
                    lambda _run, answer: (_ for _ in ()).throw(ValueError("answer must be 42")) if answer != 42 else dict(answer=answer))
    add = ToolSpec("add", "add", obj(["a", "b"], a={"type": "number"}, b={"type": "number"}), lambda a, b: dict(sum=a + b))
    return [add], done


def test_runtime_loops_to_a_validated_submission_and_writes_a_transcript(tmp_path):
    tools, done = _echo_tools()
    c = FakeClient([[use("add", a=40, b=2), use("nope")], [use("submit", answer=41)], [use("submit", answer=42)]])
    run = run_agent("integrator", "task", tools, done, str(tmp_path), client=c)
    assert run["deliverable"] == {"answer": 42} and run["turns"] == 3 and run["usage"]["input_tokens"] == 300
    assert [(t["tool"], t["ok"]) for t in run["tool_calls"]] == [("add", True), ("nope", False), ("submit", False), ("submit", True)]
    second = c.requests[1]["messages"][-1]["content"]         # both results of turn 1 go back in one message
    assert len(second) == 2 and second[1]["is_error"] and json.loads(second[0]["content"]) == {"sum": 42}
    req = c.requests[0]
    assert req["model"] == "claude-opus-5-5" and req["thinking"] == {"type": "adaptive"}
    assert req["output_config"] == {"effort": "high"} and req["extra_body"] == {"fallbacks": "default"}
    assert {t["name"] for t in req["tools"]} == {"add", "submit"}
    rec = json.load(open(run["transcript_path"]))
    assert rec["messages"][0]["content"].startswith("task") and rec["completed"] and rec["profile_version"] == run["profile_version"] and len(rec["messages"]) == 7


def test_runtime_stops_cleanly(tmp_path):
    tools, done = _echo_tools()
    with pytest.raises(AgentError, match="stopped without calling submit"):
        run_agent("integrator", "t", tools, done, str(tmp_path), client=FakeClient([[text("done")], [text("really")]]))
    with pytest.raises(AgentError, match="within 2 turns"):
        run_agent("integrator", "t", tools, done, str(tmp_path), max_turns=2,
                  client=FakeClient([[use("add", a=1, b=1)], [use("add", a=1, b=1)]]))
    with pytest.raises(AgentError, match="declined"):
        run_agent("integrator", "t", tools, done, str(tmp_path), client=FakeClient([[text("no")]], {0: "refusal"}))
    c = FakeClient([[text("searching")], [use("submit", answer=42)]], {0: "pause_turn"})
    assert run_agent("integrator", "t", tools, done, str(tmp_path), client=c)["turns"] == 2
    assert c.requests[1]["messages"][-1]["role"] == "assistant"   # a paused turn is resumed, not answered


def test_compact_names_what_it_drops_and_refuses_oversize():
    t, err = compact(dict(summary=dict(x=1.23456789), charts=dict(a=[1] * 1000)))
    assert err is None and json.loads(t) == {"result": {"summary": {"x": 1.234568}}, "omitted_chart_data": ["charts"]}
    assert compact(dict(rows=["x" * 100] * 1000))[0] is None


# --- tickets and the researcher ---------------------------------------------------------------------------------
def test_leverage_opens_tickets_for_unreviewed_drivers(api, sid):
    lev = tk.leverage(api, sid)
    assert lev["metric"] == "mtom_kg" and lev["rows"][0]["leverage"] >= lev["rows"][-1]["leverage"]
    opened = tk.open_from_leverage(api, sid, top_n=2)
    assert len(opened) == 2 and opened[0]["entry_id"] == lev["rows"][0]["entry_id"] and opened[0]["status"] == "open"
    assert tk.open_from_leverage(api, sid, top_n=2)[0]["entry_id"] not in {t["entry_id"] for t in opened}
    with pytest.raises(tk.TicketError, match="already open"):
        tk.Tickets(api.data_dir).open(opened[0]["entry_id"], "h", "x", "manual")


def _ev(source=URL, tier="B", quote="pack-level specific energy of 250 Wh/kg"):
    return dict(source=source, quote=quote, tier=tier, finding="250 Wh/kg at pack level, 2024")


def test_dossier_rules():
    base = dict(summary="s", evidence=[_ev()], recommendation="change", proposed_value=250, confidence="medium")
    check_dossier(dict(base), {}, [URL + "/"])
    for bad, msg in ((dict(base, evidence=[_ev("https://example.org/invented")]), "was not opened"),
                     (dict(base, evidence=[_ev(tier="C")]), "Tier A or B"),
                     (dict(base, evidence=[_ev(quote="word " * 26)]), "25 words"),
                     (dict(base, evidence=[_ev("no/such/file.json")]), "neither a URL nor a file"),
                     (dict(base, proposed_value=None), "proposed_value"),
                     (dict(base, evidence=[], recommendation="keep"), "needs evidence"),
                     (dict(base, plausible_range=[300, 200]), "low < high")):
        with pytest.raises(ValueError, match=msg):
            check_dossier(bad, {}, [URL])
    repo = "WPPestimation/eacsize/data/electric_aircraft.json"
    check_dossier(dict(base, evidence=[_ev(repo, quote="~70 kg per pack x 2")]), {}, [])
    with pytest.raises(ValueError, match="does not appear in"):
        check_dossier(dict(base, evidence=[_ev(repo)]), {}, [])
    with pytest.raises(ValueError, match="does not appear on"):
        check_dossier(dict(base), {}, [URL], {URL: "a page about something else"})
    check_dossier(dict(summary="thin", evidence=[], recommendation="insufficient_evidence", confidence="low"), {}, [])


def test_research_ticket_end_to_end(api, sid):
    ticket = tk.Tickets(api.data_dir).open(PACK, "250 Wh/kg at pack level is achievable", "human", "manual", state_id=sid,
                                           decision="MTOM is sensitive to pack specific energy")
    dossier = dict(summary="Flown packs are below 250 Wh/kg.", evidence=[_ev()], recommendation="change",
                   proposed_value=250, plausible_range=[200, 280], confidence="medium", conflicts="")
    client = FakeClient([
        [searched(URL), use("get_ledger_entry")],
        [use("what_if", value=250)],
        [use("submit_dossier", **dict(dossier, evidence=[_ev("https://example.org/never-opened")]))],
        [use("submit_dossier", **dossier)],
    ])
    run = run_researcher(api.data_dir, ticket["id"], client=client)
    assert {t["type"] for t in client.requests[0]["tools"] if "type" in t} == {"web_search_20260209", "web_fetch_20260209"}
    assert [c["ok"] for c in run["tool_calls"]] == [True, True, False, True]      # the invented source was refused
    ver = run["deliverable"]["ledger_version"]
    t = tk.Tickets(api.data_dir).get(ticket["id"])
    assert t["status"] == "dossier_submitted" and t["ledger_version"] == ver and t["agent_run"] == run["run_id"]
    v = api.ledger.version(PACK, ver)
    assert v["status"] == "proposed" and v["value"] == 250.0 and v["distribution"] == dict(kind="uniform", lo=200, hi=280)
    assert v["evidence"][0]["source"] == URL and v["proposer"] == "researcher"

    p = tk.pending(api.data_dir)                              # what the review screen shows
    assert len(p) == 1 and p[0]["ticket"]["id"] == ticket["id"] and p[0]["proposed_value"] == 250.0
    child = api.derive_state(sid, assumptions={PACK: ver})["output"]["state_id"]
    with pytest.raises(ToolError, match="proposed"):          # the gate holds until the human decides
        api.evaluate(child)
    out = tk.review(api.data_dir, PACK, ver, "Test Reviewer", True, "source checked")
    assert out["ticket"] == ticket["id"] and tk.Tickets(api.data_dir).get(ticket["id"])["outcome"] == "accepted"
    assert api.evaluate(child)["output"]["summary"]["mtom_kg"] > api.evaluate(sid)["output"]["summary"]["mtom_kg"]
    assert tk.pending(api.data_dir) == []


def test_keep_recommendation_closes_the_ticket_without_a_proposal(api, sid):
    ticket = tk.Tickets(api.data_dir).open(PACK, "h", "human", "manual", state_id=sid)
    client = FakeClient([[searched(URL), use("submit_dossier", summary="Supported.", evidence=[_ev(tier="C")],
                                              recommendation="keep", confidence="low")]])
    run = run_researcher(api.data_dir, ticket["id"], client=client)
    t = tk.Tickets(api.data_dir).get(ticket["id"])
    assert run["deliverable"]["ledger_version"] is None and t["status"] == "closed" and t["outcome"] == "keep"
    assert len(api.ledger.entry(PACK)["versions"]) == 1


# --- the integrator ---------------------------------------------------------------------------------------------
def test_integrator_submits_a_child_baseline_and_cannot_move_the_goalposts(api, sid):
    relaxed = api.derive_state(sid, requirements={"roc_min_ms": 1.0})["output"]["state_id"]
    client = FakeClient([
        [use("get_state", state_id=sid), use("evaluate", state_id=sid)],
        [use("derive_state", state_id=sid, note="higher aspect ratio", variables={"aspect_ratio": 11.0})],
        [use("submit_baseline", state_id=relaxed, rationale="relaxed climb", risks=[])],
        lambda m: [use("submit_baseline", state_id=last_result(m[:-2], "state_id"), rationale="AR 11 lowers MTOM",
                       risks=["no stability check"])],
    ])
    run = run_integrator(api.data_dir, sid, client=client)
    d = run["deliverable"]
    assert [c["ok"] for c in run["tool_calls"]] == [True, True, True, False, True]
    assert "fixed" in run["tool_calls"][3]["error"]
    assert d["feasible"] and api.states.get(d["state_id"])["variables"]["aspect_ratio"]["value"] == 11.0
    assert d["metric"] == api.evaluate(d["state_id"])["output"]["summary"]["mtom_kg"]
    names = {t["name"] for t in client.requests[0]["tools"]}
    assert {"optimise", "exchange_rates", "open_research_ticket", "submit_baseline"} <= names
    first = json.loads(client.requests[1]["messages"][-1]["content"][0]["content"])
    assert first["assumptions"][PACK]["value"] == 300.0 and "meta" not in first


def test_integrator_cannot_submit_unreviewed_assumptions(api, sid):
    ver = api.propose_ledger_change(PACK, 400, [_ev()])["output"]["version"]
    child = api.derive_state(sid, assumptions={PACK: ver})["output"]["state_id"]
    client = FakeClient([[use("submit_baseline", state_id=child, rationale="r", risks=[])],
                         [use("submit_baseline", state_id=sid, rationale="r", risks=[])]])
    run = run_integrator(api.data_dir, sid, client=client)
    assert "unreviewed" in run["tool_calls"][0]["error"] and run["deliverable"]["state_id"] == sid


def test_ablation_b_records_a_comparison(tmp_path):
    client = FakeClient([lambda m: [use("submit_baseline", state_id=m[0]["content"].split("state ")[1].split(".")[0],
                                        rationale="kept the start", risks=["none checked"])]])
    res = validation.run_ablation_b(str(tmp_path), client=client, cases=["velis_electro"])
    c = res["cases"][0]
    assert c["rows"][1]["values"] == c["rows"][0]["values"] and c["truth"]["mtom_kg"] == 600.0
    assert "velis" not in json.dumps(client.requests[0]["messages"][0]).lower()      # the agent is not told the answer
    md = validation.markdown_b(res)
    assert "single agent with all tools" in md and "kept the start" in md


# --- review screen ----------------------------------------------------------------------------------------------
def test_review_screen_api(api):
    from http.server import ThreadingHTTPServer
    ver = api.propose_ledger_change(PACK, 250, [_ev()])["output"]["version"]
    srv = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(api.data_dir))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"

    def post(body):
        req = urllib.request.Request(base + "/api/review", json.dumps(body).encode(), {"Content-Type": "application/json"})
        return json.load(urllib.request.urlopen(req))
    try:
        assert b"Ledger review" in urllib.request.urlopen(base + "/").read()
        assert json.load(urllib.request.urlopen(base + "/api/pending"))["pending"][0]["version"] == ver
        with pytest.raises(urllib.error.HTTPError) as e:
            post(dict(entry_id=PACK, version=ver, reviewer="", accept=True))
        assert e.value.code == 400 and api.ledger.version(PACK, ver)["status"] == "proposed"
        assert post(dict(entry_id=PACK, version=ver, reviewer="Test Reviewer", accept=False))["status"] == "rejected"
        assert json.load(urllib.request.urlopen(base + "/api/pending"))["pending"] == []
    finally:
        srv.shutdown()
