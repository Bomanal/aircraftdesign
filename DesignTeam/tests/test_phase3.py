"""Phases 3 to 5: stability tool, change requests, the change board's rules, the design loop and the project
pipeline. The model is a scripted stand-in; these tests cover the code's rules, not model judgement."""
import json, os, sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from designteam import kernel, process                                   # noqa: E402
from designteam.agents.discipline import run_checker, run_review         # noqa: E402
from designteam.agents.providers import OpenRouterClient, to_openai_messages, to_openai_tools  # noqa: E402
from designteam.agents import webtools                                   # noqa: E402
from designteam.fieldmap import from_eacsize                             # noqa: E402
from designteam.reviews import ReviewError, Reviews, compute_effect      # noqa: E402
from designteam.state import StateError                                  # noqa: E402
from designteam.tools import ToolAPI, ToolError                          # noqa: E402
from test_phase2 import FakeClient, use, text                            # noqa: E402

MIN_MTOM = dict(metric="summary.mtom_kg", sense="min", kernel_checks=True, constraints=[])


@pytest.fixture
def api(tmp_path):
    a = ToolAPI(str(tmp_path), role="human", use_cache=False)
    a.ledger.seed()
    return a


@pytest.fixture
def sid(api):
    st, _ = from_eacsize(kernel.preset("four_seat_solve_200km"), api.ledger, source="t", objective=MIN_MTOM)
    return api.states.put(st)


def test_stability_tool(api, sid):
    s = api.stability(sid)["output"]
    g = api.evaluate(sid)["output"]["design"]["geometry"]
    assert s["tail_volume_horizontal"] == pytest.approx(g["S_ht"] * g["tail_arm"] / (g["S"] * g["mac"]))
    assert 0.25 < s["neutral_point_frac_mac"] < 0.8
    assert s["aft_cg_limit_frac_mac"] == pytest.approx(s["neutral_point_frac_mac"] - 0.10)
    assert s["assumptions"]["stability.static_margin_min"] == dict(version=0, value=0.10)
    assert api.ledger.entry("stability.tail_efficiency")["versions"][0]["evidence"][0]["source"].startswith("placeholder")
    with pytest.raises(ToolError, match="may not call"):
        ToolAPI(api.data_dir, role="aerodynamics").stability(sid)


def test_bounds_can_only_be_narrowed(api, sid):
    child = api.derive_state(sid, bounds={"t_c": [0.10, 0.14]})["output"]["state_id"]
    v = api.states.get(child)["variables"]["t_c"]
    assert (v["lo"], v["hi"], v["value"]) == (0.10, 0.14, 0.14)              # the value follows the bound
    opt = api.optimise(child, ["t_c"], max_evals=40)["output"]
    assert opt["best"]["values"]["t_c"] <= 0.14 + 1e-9
    with pytest.raises(ToolError, match="bounds"):
        api.derive_state(sid, bounds={"t_c": [0.05, 0.30]})


def test_change_request_effect_is_computed_and_reproducible(api, sid):
    rv = Reviews(api.data_dir)
    cr = rv.raise_cr(sid, "aerodynamics", "improvement", dict(variables={"aspect_ratio": 11.0}), "higher AR")
    e = cr["effect"]
    assert cr["status"] == "open" and e["gain_pct"] > 0 and e["feasible_after"]
    assert e["after"] == api.evaluate(e["child_state_id"])["output"]["summary"]["mtom_kg"]
    again = compute_effect(api.data_dir, sid, cr["changes"])
    assert again["after"] == e["after"] and again["output_hash_after"] == e["output_hash_after"]
    ver = api.propose_ledger_change("assumptions.pack_wh_kg", 400, [dict(source="x", quote="q", tier="B")])["output"]["version"]
    parked = rv.raise_cr(sid, "propulsion_energy", "improvement", dict(assumptions={"assumptions.pack_wh_kg": ver}), "better cells")
    assert parked["status"] == "parked" and parked["effect"]["what_if"]
    for bad in (dict(kind="tweak", changes=dict(variables={"taper": 0.4}), rationale="r"),
                dict(kind="improvement", changes={}, rationale="r"),
                dict(kind="improvement", changes=dict(variables={"taper": 0.4}), rationale=" ")):
        with pytest.raises(ReviewError):
            rv.raise_cr(sid, "aerodynamics", **bad)
    with pytest.raises(ReviewError, match="version number"):
        rv.raise_cr(sid, "structures_weights", "credibility", dict(assumptions={"assumptions.battery_install_frac": 0.06}), "r")
    with pytest.raises(ReviewError, match="only"):
        rv.raise_finding(sid, "aerodynamics", "blocker", "x")


def test_board_rules(api, sid):
    rv = Reviews(api.data_dir)
    good = rv.raise_cr(sid, "aerodynamics", "improvement", dict(variables={"aspect_ratio": 11.0}), "higher AR")
    same = rv.raise_cr(sid, "structures_weights", "improvement", dict(variables={"aspect_ratio": 11.0}), "same change")
    objected = rv.raise_cr(sid, "aerodynamics", "improvement", dict(variables={"t_c": 0.20}), "thicker wing")
    cred = rv.raise_cr(sid, "aerodynamics", "credibility", dict(bounds={"t_c": [0.10, 0.16]}), "no thick-section drag model")
    unendorsed = rv.raise_cr(sid, "aerodynamics", "credibility", dict(bounds={"taper": [0.4, 0.7]}), "tip stall")
    worse = rv.raise_cr(sid, "aerodynamics", "improvement", dict(variables={"aspect_ratio": 6.0}), "lower AR")
    blocked = rv.raise_cr(sid, "flight_mechanics", "improvement", dict(variables={"aspect_ratio": 12.0}), "more")
    tampered = rv.raise_cr(sid, "aerodynamics", "improvement", dict(variables={"aspect_ratio": 10.0}), "claimed")
    rv.update_cr(objected["id"], verdict=dict(verdict="object", reason="leans on a kernel gap"))
    rv.update_cr(cred["id"], verdict=dict(verdict="endorse", reason="matches the known gap"))
    rv.raise_finding(sid, "checker", "blocker", "span too large", subject=blocked["id"])
    rv.update_cr(tampered["id"], effect=dict(tampered["effect"], after=1.0, gain_pct=99.0))
    clash = rv.raise_cr(sid, "structures_weights", "credibility", dict(bounds={"t_c": [0.17, 0.20]}), "stiffness")
    rv.update_cr(clash["id"], verdict=dict(verdict="endorse", reason="ok"))
    parked_ver = api.propose_ledger_change("assumptions.pack_wh_kg", 400, [dict(source="x", quote="q", tier="B")])["output"]["version"]
    parked = rv.raise_cr(sid, "propulsion_energy", "improvement", dict(assumptions={"assumptions.pack_wh_kg": parked_ver}), "cells")

    new, decisions = process.board(api.data_dir, sid)
    d = {x["change_request"]: x for x in decisions}
    assert d[good["id"]]["status"] == "accepted" and d[cred["id"]]["status"] == "accepted"
    assert d[same["id"]]["status"] == "rejected" and "below" in d[same["id"]]["reason"]       # no gain once applied
    assert "checker objected" in d[objected["id"]]["reason"]
    assert "endorsement" in d[unendorsed["id"]]["reason"]
    assert d[worse["id"]]["status"] == "rejected"
    assert "blocker" in d[blocked["id"]]["reason"]
    assert "did not reproduce" in d[tampered["id"]]["reason"]
    assert d[parked["id"]]["status"] == "parked"
    assert d[clash["id"]]["status"] == "rejected" and "cannot be applied" in d[clash["id"]]["reason"]
    s = api.states.get(new)
    assert s["variables"]["aspect_ratio"]["value"] == 11.0 and s["variables"]["t_c"]["hi"] == 0.16
    assert s["requirements"] == api.states.get(sid)["requirements"] and api.is_baseline_eligible(new)
    assert Reviews(api.data_dir).get_cr(good["id"])["status"] == "accepted"


def _team_client(role_scripts):
    """One scripted client per role, chosen by the system prompt's first words."""
    class Router:
        provider = "anthropic"

        def __init__(self):
            self.clients = {k: FakeClient(v) for k, v in role_scripts.items()}
            self.messages = self.beta = type("M", (), {"create": staticmethod(self._create)})
            self.beta.messages = self.messages

        def _create(self, **kw):
            head = kw["system"][0]["text"][:160]
            key = next(k for k in self.clients if k in head)
            return self.clients[key].messages.create(**kw)
    return Router()


def test_review_and_checker_agents(api, sid):
    aero = FakeClient([
        [use("get_state"), use("polar")],
        [use("raise_change_request", kind="credibility", rationale="no thick-section drag penalty in the kernel",
             bounds={"t_c": [0.10, 0.15]}),
         use("raise_finding", severity="blocker", text="x")],                # only certification and checker may block
        [use("submit_review", summary="Thickness held to 15%.", budget_status="cd0 unchanged")],
    ])
    run = run_review(api.data_dir, "aerodynamics", sid, client=aero)
    assert [c["ok"] for c in run["tool_calls"]] == [True, True, True, False, True]
    names = {t["name"] for t in aero.requests[0]["tools"]}
    assert "polar" in names and "stability" not in names and "mission" not in names
    cr_id = run["deliverable"]["change_requests"][0]
    chk = FakeClient([[use("list_change_requests")], [use("submit_review", summary="early")],
                      [use("give_verdict", change_request=cr_id, verdict="endorse", reason="matches the known gap"),
                       use("raise_finding", severity="concern", text="range has no margin")],
                      [use("submit_review", summary="One change endorsed.")]])
    out = run_checker(api.data_dir, sid, client=chk)
    assert not out["tool_calls"][1]["ok"] and "missing" in out["tool_calls"][1]["error"]
    assert out["deliverable"]["verdicts"][cr_id]["verdict"] == "endorse"
    assert Reviews(api.data_dir).get_cr(cr_id)["verdict"]["verdict"] == "endorse"


def test_design_loop_and_project_pipeline(tmp_path):
    quiet = [[use("submit_review", summary="No change needed.")]] * 4
    scripts = {
        "the aerodynamicist": [[use("raise_change_request", kind="credibility", rationale="thick sections are not penalised",
                                    bounds={"t_c": [0.10, 0.15]})],
                               [use("submit_review", summary="Held thickness.")]] + quiet,
        "structures and weights": quiet, "propulsion and energy": quiet, "flight mechanics": quiet,
        "requirements and operations": quiet,
        "certification engineer": [[text("thinking")], [text("still thinking")]] + quiet,      # one run fails cleanly
        "independent checker": [lambda m: [use("list_change_requests")],
                                lambda m: [use("give_verdict", change_request=json.loads(m[-1]["content"][0]["content"])[0]["id"],
                                               verdict="endorse", reason="known gap")],
                                [use("submit_review", summary="Endorsed.")]] + quiet,
    }
    p = process.run_project(str(tmp_path), "demo", kernel.preset("four_seat_solve_200km"), MIN_MTOM,
                            concepts=[dict(name="fixed gear", architecture={"gear": "fixed"})],
                            client=_team_client(scripts), max_loops=1, parallel=False, log=lambda *_: None)
    rep = p["concepts"][0]["report"]
    lp = rep["loops"][0]
    assert [d["status"] for d in lp["decisions"]] == ["accepted"]
    assert rep["variables"]["t_c"]["hi"] == 0.15 and rep["variables"]["t_c"]["value"] <= 0.15 + 1e-9
    assert rep["feasible"] and rep["metric"] <= lp["metric_before"]
    assert [r["ok"] for r in lp["reviews"]].count(False) == 1 and lp["checker"]["ok"]
    assert any(b["line"] == "aerodynamics.cd0" for b in lp["budgets"])
    assert p["recommended"] == "fixed gear" and "awaiting human" in p["gates"]["G1"] and "awaiting human" in p["gates"]["G2"]
    md = process.project_markdown(p)
    assert "CR0001" in md and "did not complete" in md and "(recommended)" in md


def test_openrouter_translation():
    blocks = [type("B", (), dict(type="text", text="hi"))(), type("B", (), dict(type="tool_use", id="c1", name="add", input={"a": 1}))()]
    msgs = to_openai_messages([{"type": "text", "text": "sys"}], [
        {"role": "user", "content": "go"}, {"role": "assistant", "content": blocks},
        {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "c1", "content": "boom", "is_error": True}]}])
    assert msgs[0] == {"role": "system", "content": "sys"} and msgs[2]["tool_calls"][0]["function"]["arguments"] == '{"a": 1}'
    assert msgs[3] == {"role": "tool", "tool_call_id": "c1", "content": "ERROR: boom"}
    tools = to_openai_tools([{"name": "add", "description": "d", "input_schema": {"type": "object"}},
                             {"type": "web_search_20260209", "name": "web_search"}])
    assert len(tools) == 1 and tools[0]["function"]["name"] == "add"
    c = OpenRouterClient("k", "m")
    c.post = lambda body: {"choices": [{"finish_reason": "tool_calls", "message": {"content": None, "tool_calls": [
        {"id": "x", "function": {"name": "add", "arguments": "{not json"}}]}}], "usage": {"prompt_tokens": 5, "completion_tokens": 2}}
    r = c.messages.create(messages=[{"role": "user", "content": "go"}], tools=[])
    assert r.stop_reason == "tool_use" and "invalid_json_arguments" in r.content[0].input and r.usage.input_tokens == 5


def test_webtools_guards_and_quote_check():
    for bad in ("file:///etc/passwd", "http://127.0.0.1:8765/", "http://localhost/x", "ftp://example.org"):
        with pytest.raises(ValueError):
            webtools.fetch(bad, _run=dict(seen_urls=[]))
    t = webtools.page_text(b"<html><script>x=1</script><p>Pack energy:&nbsp;24.8 kWh</p></html>", "text/html")
    assert "x=1" not in t and webtools.quote_in("pack energy: 24.8 KWH", t) and not webtools.quote_in("25 kWh", t)
