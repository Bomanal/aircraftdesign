"""Phase 0: design state, ledger gate, tool API, tool-call log. Run from DesignTeam/: python3 -m pytest"""
import json, os, sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from designteam import kernel, verify                                  # noqa: E402
from designteam.fieldmap import HOME, from_eacsize, to_eacsize         # noqa: E402
from designteam.ledger import LedgerError                              # noqa: E402
from designteam.state import StateError, state_id                      # noqa: E402
from designteam.tools import ToolAPI, ToolError                        # noqa: E402

PACK = "assumptions.pack_wh_kg"
EVIDENCE = [dict(source="test source", quote="pack-level 250 Wh/kg", tier="C")]


@pytest.fixture
def api(tmp_path):
    a = ToolAPI(str(tmp_path), role="human", use_cache=False)
    a.ledger.seed()
    return a


@pytest.fixture
def sid(api):
    state, _ = from_eacsize(kernel.preset("e750_new_design"), api.ledger, source="preset:e750_new_design")
    return api.states.put(state)


def test_every_eacsize_field_has_one_home():
    from dataclasses import fields
    n = sum(len(fields(c)) for c in kernel.eac_model.SECTIONS.values())
    assert len(HOME) == n


@pytest.mark.parametrize("name", sorted(kernel.PRESETS))
def test_preset_round_trips_and_reproduces(api, name):
    c = verify.check_case(api, f"preset:{name}", kernel.preset(name))
    assert c["inputs_ok"] and c["results_ok"], c["detail"]


def test_stored_runs_reproduce(api):
    path = os.path.join(kernel.WPP_DIR, "runs", "runs.json")
    if not os.path.exists(path):
        pytest.skip("no stored runs")
    for r in json.load(open(path)):
        c = verify.check_case(api, f"run:{r['id']}", {s: r.get(s, {}) for s in verify.INPUT_SECTIONS}, r["results"])
        assert c["inputs_ok"] and c["results_ok"] and c["stored_ok"], (r["id"], c["detail"], c["stored_detail"][:3])


def test_state_holds_references_not_values(api, sid):
    state = api.states.get(sid)
    assert state["assumptions"][PACK] == 0 and "results" not in state
    bad = json.loads(json.dumps(state))
    bad["assumptions"][PACK] = 300.0
    with pytest.raises(StateError):
        api.states.put(bad)


def test_state_is_content_addressed_and_tamper_evident(api, sid):
    state = api.states.get(sid)
    assert api.states.put(state) == sid == state_id(state)
    path = os.path.join(api.states.dir, sid + ".json")
    state["variables"]["mtom_kg"]["value"] = 760.0
    json.dump(state, open(path, "w"))
    with pytest.raises(StateError):
        api.states.get(sid)


def test_ledger_gate(api, sid):
    integ = ToolAPI(api.data_dir, role="integrator", use_cache=False)
    ver = api.propose_ledger_change(PACK, 250, EVIDENCE)["output"]["version"]
    child = integ.derive_state(sid, note="250 Wh/kg", assumptions={PACK: ver})["output"]["state_id"]
    assert not api.is_baseline_eligible(child)
    with pytest.raises(ToolError, match="proposed"):
        api.evaluate(child)                                   # proposed value cannot reach a baseline run
    w = api.what_if(child)
    assert w["what_if"] and w["output"]["proposed_entries"] == [PACK]
    base = api.evaluate(sid)["output"]["summary"]["range_cruise_km"]
    assert w["output"]["results"]["summary"]["range_cruise_km"] < base
    api.ledger.review(PACK, ver, "Test Reviewer", accept=True)
    assert api.is_baseline_eligible(child)
    assert api.evaluate(child)["output"] == w["output"]["results"]


def test_rejected_value_is_never_evaluated(api, sid):
    integ = ToolAPI(api.data_dir, role="integrator", use_cache=False)
    ver = api.propose_ledger_change(PACK, 400, EVIDENCE)["output"]["version"]
    child = integ.derive_state(sid, assumptions={PACK: ver})["output"]["state_id"]
    api.ledger.review(PACK, ver, "Test Reviewer", accept=False)
    for call in (api.evaluate, api.what_if):
        with pytest.raises(ToolError, match="rejected"):
            call(child)


def test_ledger_rejects_bad_proposals(api):
    with pytest.raises(ToolError, match="evidence"):
        api.propose_ledger_change(PACK, 250, [])
    with pytest.raises(ToolError, match="outside"):
        api.propose_ledger_change(PACK, 900, EVIDENCE)
    with pytest.raises(ToolError, match="not one of"):
        api.propose_ledger_change("assumptions.weight_method", "guess", EVIDENCE)
    with pytest.raises(LedgerError):
        api.ledger.review(PACK, 0, "Test Reviewer", accept=True)      # a default is not reviewable
    with pytest.raises(LedgerError):
        api.ledger.review(PACK, 0, "", accept=True)


def test_seed_is_idempotent(api):
    before = json.dumps(api.ledger.entries(), sort_keys=True)
    assert api.ledger.seed() == []
    assert json.dumps(api.ledger.entries(), sort_keys=True) == before


def test_permissions(api, sid):
    aero = ToolAPI(api.data_dir, role="aerodynamics", use_cache=False)
    assert aero.polar(sid)["output"]["cd0"] > 0
    for call in (lambda: aero.weights(sid), lambda: aero.derive_state(sid, variables={"mtom_kg": 700.0}),
                 lambda: aero.mission(sid)):
        with pytest.raises(ToolError, match="may not call"):
            call()


def test_derive_state_checks_bounds_and_links_parent(api, sid):
    child = api.derive_state(sid, note="lighter", variables={"mtom_kg": 700.0})["output"]["state_id"]
    assert api.states.lineage(child) == [child, sid]
    assert api.evaluate(child)["output"]["summary"]["mtom_kg"] == 700.0
    with pytest.raises(ToolError, match="bounds"):
        api.derive_state(sid, variables={"mtom_kg": 50.0})


def test_every_result_traces_to_a_logged_call(api, sid):
    out = api.evaluate(sid)
    call = api.log.get(out["call_id"])
    assert call["state_id"] == sid and call["tool"] == "evaluate" and call["kernel_commit"]
    assert api.log.output(call) == out["output"]
    with pytest.raises(ToolError):
        api.evaluate("S0000000000000000")
    assert not api.log.calls()[-1]["ok"]                      # failures are logged too


def test_cache_reuses_and_records(tmp_path, monkeypatch):
    monkeypatch.setattr(kernel, "_commit", "testcommit")
    a = ToolAPI(str(tmp_path), use_cache=True)
    a.ledger.seed()
    state, _ = from_eacsize(kernel.preset("velis_electro_check"), a.ledger, source="t")
    sid = a.states.put(state)
    first, second = a.evaluate(sid), a.evaluate(sid)
    assert first["output"] == second["output"] and first["output_hash"] == second["output_hash"]
    assert a.log.get(second["call_id"])["reused_from"] == first["call_id"]


def test_sweep_and_exchange_rates(api, sid):
    s = api.sweep(sid, "assumptions." + PACK, [200.0, 300.0])
    assert s["what_if"] and s["output"]["rows"][0]["range_cruise_km"] < s["output"]["rows"][1]["range_cruise_km"]
    assert not api.sweep(sid, "variables.mtom_kg", [700.0, 750.0])["what_if"]
    r = api.exchange_rates(sid)["output"]["rates"]
    rows = api.sweep(sid, "assumptions." + PACK, [297.0, 300.0, 303.0])["output"]["rows"]
    by_sweep = (rows[2]["range_cruise_km"] - rows[0]["range_cruise_km"]) / (0.02 * rows[1]["range_cruise_km"])
    assert r["assumptions." + PACK]["elasticity"]["range_cruise_km"] == pytest.approx(by_sweep, rel=1e-9)
    assert by_sweep > 1.0                                     # above 1: the reserve is held back from the range
    assert r["assumptions.assumptions.eta_prop_cruise"]["elasticity"]["range_cruise_km"] > 0.5


def test_weights_tool(api, sid):
    if not os.path.isfile(os.path.join(kernel.HS1_DIR, ".venv", "bin", "python")):
        pytest.skip("WeightEstimation environment not installed")
    out = api.weights(sid, coupling="partial", mc=False, n=200)
    assert out["output"]["options"]["structure"] == "default overlay"
    assert api.log.get(out["call_id"])["args"]["coupling"] == "partial"
