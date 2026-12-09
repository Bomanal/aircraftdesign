"""Tests for Phase 1 (governance, ownership, margins, cost, heuristics, Tavily search, hs1 slices)
and Phase 2 (Wave 1 first-principles physics bridge: NeuralFoil, AeroSandbox VLM, BEMT, W&B trim, hot-and-high)."""
import io, json, os, sys
import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from designteam import kernel, process                                          # noqa: E402
from designteam.agents import webtools                                          # noqa: E402
from designteam.agents.discipline import DISCIPLINES, run_checker, run_review   # noqa: E402
from designteam.agents.researcher import run_researcher                         # noqa: E402
from designteam.agents.runtime import compact, load_profile                     # noqa: E402
from designteam.fieldmap import from_eacsize, locate                             # noqa: E402
from designteam.ledger import ROLES                                             # noqa: E402
from designteam.optimise import DEFAULT_MARGINS, assess, with_default_margins   # noqa: E402
from designteam.reviews import ReviewError, Reviews                             # noqa: E402
from designteam.tickets import Tickets                                          # noqa: E402
from designteam.tools import ToolAPI, ToolError                                 # noqa: E402
from test_phase2 import FakeClient, use                                         # noqa: E402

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


def test_laminar_fraction_sign_is_physical():
    b_clean = kernel.preset("velis_electro_check")
    r_clean = kernel.run_from_dict(b_clean)["results"]
    b_turb = kernel.preset("velis_electro_check")
    b_turb.setdefault("assumptions", {})["lam_frac_wing"] = 0.0
    r_turb = kernel.run_from_dict(b_turb)["results"]
    assert r_clean["summary"]["ld_max"] > r_turb["summary"]["ld_max"]
    assert r_clean["summary"]["cd0"] < r_turb["summary"]["cd0"]


def test_operating_cost_and_curve_summaries(api, sid):
    c = api.operating_cost(sid)["output"]
    assert c["doc_usd_per_h"] > 30 and c["doc_inr_per_h"] > 1000
    assert 0 < c["battery_share_of_doc_pct"] < 90 and c["pack_life_yr"] > 0
    with pytest.raises(ToolError, match="may not call"):
        ToolAPI(api.data_dir, role="aerodynamics").operating_cost(sid)
    assert ToolAPI(api.data_dir, role="requirements_operations").operating_cost(sid)["output"]["doc_usd_per_h"] > 0

    for tool, key in (("polar", "range_speed_summary"), ("mission", "payload_range_summary"),
                      ("constraint_diagram", "constraint_summary")):
        out = getattr(api, tool)(sid)["output"]
        text, err = compact(out)
        assert err is None
        parsed = json.loads(text)
        assert key in parsed["result"] and parsed["result"][key]


def test_cr_ownership_enforcement(api, sid):
    rv = Reviews(api.data_dir)
    # Allowed: aerodynamics owns t_c/taper, structures owns wing stiffness bounds
    cr = rv.raise_cr(sid, "aerodynamics", "credibility", dict(bounds={"t_c": [0.10, 0.16]}), "drag",
                     enforce_ownership=True)
    assert cr["status"] == "open"
    # Blocked: propulsion, certification, requirements cannot submit wing t_c/taper CRs
    for role in ("propulsion_energy", "certification", "requirements_operations"):
        with pytest.raises(ReviewError, match="owned by"):
            rv.raise_cr(sid, role, "credibility", dict(bounds={"t_c": [0.10, 0.16]}), "not mine",
                        enforce_ownership=True)
    # Blocked: aerodynamics cannot change propulsion assumption
    ver = api.propose_ledger_change("assumptions.pack_wh_kg", 250, [dict(source="s", quote="q", tier="B")])["output"]["version"]
    with pytest.raises(ReviewError, match="owned by"):
        rv.raise_cr(sid, "aerodynamics", "improvement", dict(assumptions={"assumptions.pack_wh_kg": ver}), "nope",
                    enforce_ownership=True)


def test_board_intersects_overlapping_bounds_and_rejects_disjoint(api, sid):
    rv = Reviews(api.data_dir)
    c1 = rv.raise_cr(sid, "aerodynamics", "credibility", dict(bounds={"t_c": [0.10, 0.16]}), "aero")
    c2 = rv.raise_cr(sid, "structures_weights", "credibility", dict(bounds={"t_c": [0.11, 0.17]}), "struct")
    c3 = rv.raise_cr(sid, "structures_weights", "credibility", dict(bounds={"t_c": [0.17, 0.20]}), "disjoint")
    for c in (c1, c2, c3):
        rv.update_cr(c["id"], verdict=dict(verdict="endorse", reason="ok"))
    new, decisions = process.board(api.data_dir, sid)
    d = {x["change_request"]: x for x in decisions}
    assert d[c1["id"]]["status"] == "accepted"
    assert d[c2["id"]]["status"] == "accepted"
    assert d[c3["id"]]["status"] == "rejected" and "disjoint" in d[c3["id"]]["reason"]
    v = api.states.get(new)["variables"]["t_c"]
    assert (v["lo"], v["hi"]) == (0.11, 0.16)


def test_checker_deduplicates_identical_crs(api, sid):
    rv = Reviews(api.data_dir)
    c1 = rv.raise_cr(sid, "aerodynamics", "credibility", dict(bounds={"t_c": [0.10, 0.16]}), "r1")
    c2 = rv.raise_cr(sid, "structures_weights", "credibility", dict(bounds={"t_c": [0.10, 0.16]}), "r2")
    chk = FakeClient([
        [use("list_change_requests")],
        [use("give_verdict", change_request=c1["id"], verdict="endorse", reason="valid bound")],
        [use("submit_review", summary="Endorsed cluster.")],
    ])
    out = run_checker(api.data_dir, sid, client=chk)
    listed = json.loads(chk.requests[1]["messages"][-1]["content"][0]["content"])
    assert len(listed) == 1 and listed[0]["identical_duplicates"] == [c2["id"]]
    assert set(out["deliverable"]["verdicts"]) == {c1["id"], c2["id"]}
    assert Reviews(api.data_dir).get_cr(c2["id"])["verdict"]["verdict"] == "endorse"


def test_margin_policy_and_endurance_check(api, sid):
    res = api.evaluate(sid)["output"]
    # Baseline four_seat_solve_200km sits at 500.0 m / 500.0 m landing -> passes raw, fails 10% margin policy
    _, ok_raw, _, _ = assess(res, MIN_MTOM)
    assert ok_raw
    obj_m = with_default_margins(MIN_MTOM, DEFAULT_MARGINS, enforce_endurance=True)
    obj_m["target_endurance_h"] = 2.0
    _, ok_m, viol_m, failed_m = assess(res, obj_m)
    assert not ok_m and viol_m > 0
    assert any("10% margin" in f for f in failed_m)
    assert any("Endurance" in f for f in failed_m)


def test_all_roles_load_discipline_heuristics():
    for role in ROLES:
        text, ver = load_profile(role)
        assert len(ver) == 12
        assert '<memory file="methods/' in text, f"{role} missing methods memory"


def test_tavily_search_guards_and_mocked_call(api, sid, monkeypatch):
    monkeypatch.delenv("TAVILY_API_KEY", raising=False)
    with pytest.raises(ValueError, match="TAVILY_API_KEY"):
        webtools.tavily_search("Velis Electro TCDS")

    monkeypatch.setenv("TAVILY_API_KEY", "tvly-test-key")
    fake_resp = json.dumps(dict(results=[dict(title="EASA TCDS", url="https://easa.europa.eu/velis",
                                              content="Pipistrel Velis Electro 24.8 kWh", score=0.95)])).encode()

    class _Resp:
        def read(self, _n=-1): return fake_resp
        def __enter__(self): return self
        def __exit__(self, *a): return False

    monkeypatch.setattr(webtools.urllib.request, "urlopen", lambda req, timeout=25: _Resp())
    run_state = {}
    out = webtools.tavily_search("Velis Electro TCDS", _run=run_state)
    assert out["provider"] == "tavily" and len(out["results"]) == 1
    assert out["results"][0]["url"] == "https://easa.europa.eu/velis"

    # Verify OpenRouter researcher gets web_search + web_fetch tools
    t = Tickets(api.data_dir).open("assumptions.pack_wh_kg", "check pack Wh/kg", "integrator", "test", state_id=sid)
    client = FakeClient([[use("submit_dossier", summary="Insufficient.", evidence=[], recommendation="insufficient_evidence", confidence="low")]])
    client.provider = "openrouter"
    run_researcher(api.data_dir, t["id"], client=client)
    tool_names = {x["name"] for x in client.requests[0]["tools"]}
    assert "web_search" in tool_names and "web_fetch" in tool_names


def test_wave1_physics_tools(api, sid):
    if not api.physics.available():
        pytest.skip("DesignTeam/.venv_physics not installed")

    af = api.airfoil_polar(sid)["output"]
    assert af["cruise_bug_dirty"]["cd"] > af["cruise_clean"]["cd"]
    assert 1.1 < af["stall"]["cl_max_2d_clean"] < 2.2

    w3d = api.wing_aero_3d(sid)["output"]
    assert 0.60 < w3d["oswald_e_vlm"] < 1.05
    assert 0.0 <= w3d["stall_origin_eta"] <= 1.0

    stab = api.stability_avl(sid)["output"]
    assert 0.25 < stab["longitudinal"]["neutral_point_frac_mac"] < 0.85
    assert stab["longitudinal"]["Cm_de_per_deg"] < -0.005
    assert stab["lateral_directional"]["Cn_beta_per_rad"] > 0
    assert 0.04 < stab["lateral_directional"]["roll_helix_pb_2v_max"] < 0.45

    prop = api.propeller_map(sid)["output"]
    assert prop["static_thrust_N"] > 500
    assert 0.55 < prop["cruise"]["eta_prop"] < 0.92
    assert 0.30 < prop["climb_cs"]["eta_prop"] < 0.90

    wb = api.wb_trim_envelope(sid, use_hs1_cg=False)["output"]
    assert wb["fwd_cg_limit_flare_frac_mac"] < wb["aft_cg_limit_sm_frac_mac"]

    hh = api.hot_and_high(sid)["output"]
    sl = api.hot_and_high(sid, elevation_m=0.0, isa_delta_c=0.0, mu_brake_wet=0.35)["output"]
    assert hh["takeoff_15m_m"] > sl["takeoff_15m_m"]
    assert hh["landing_15m_wet_m"] > sl["landing_15m_wet_m"]
    assert hh["roc_cont_ms"] < sl["roc_cont_ms"]

    # Permission checks on Wave 1 tools
    with pytest.raises(ToolError, match="may not call"):
        ToolAPI(api.data_dir, role="propulsion_energy").airfoil_polar(sid)
    with pytest.raises(ToolError, match="may not call"):
        ToolAPI(api.data_dir, role="aerodynamics").propeller_map(sid)


def test_locate_shorthand_and_infeasible_credibility_cr(api, sid):
    # Bug #4 regression: locate() accepts both full and shorthand assumption paths
    assert locate("assumptions.assumptions.c_ht") == locate("assumptions.c_ht") == ("assumptions", "c_ht", "assumptions")
    assert locate("assumptions.mission.reserve_min") == locate("mission.reserve_min") == ("mission", "reserve_min", "assumptions")
    # Bug #5 regression: endorsed zero-cost credibility CR accepted even when baseline fails margin policy
    obj_m = with_default_margins(MIN_MTOM, DEFAULT_MARGINS)
    st, _ = from_eacsize(kernel.preset("two_seat_solve_400km"), api.ledger, source="m", objective=obj_m)
    msid = api.states.put(st)
    rv = Reviews(api.data_dir)
    cr = rv.raise_cr(msid, "aerodynamics", "credibility", dict(bounds={"t_c": [0.12, 0.16]}), "bound")
    rv.update_cr(cr["id"], verdict=dict(verdict="endorse", reason="valid"))
    _, decisions = process.board(api.data_dir, msid)
    assert decisions[0]["status"] == "accepted"


def test_wave2_electric_aircraft_physics_tools(api, sid):
    if not api.physics.available():
        pytest.skip("DesignTeam/.venv_physics not installed")
    vers = api.physics.versions()
    if not vers.get("pybamm") or not vers.get("CoolProp"):
        pytest.skip("Wave 2 packages (pybamm, CoolProp) not installed")

    batt = api.battery_electrothermal(sid)["output"]
    assert batt["voltage_v"]["min_takeoff"] < batt["voltage_v"]["start"]
    assert batt["thermal"]["t_cell_peak_c"] > batt["ambient_c"]
    assert batt["est_cycle_life_to_80pct_soh"] > 100

    therm = api.powertrain_thermal(sid)["output"]
    assert therm["peak_temperatures_c"]["winding"] > therm["condition"]["climb_ambient_c"]
    assert 0.4 < therm["max_sustainable_cont_power_frac"] <= 1.0
    assert therm["cooling_system_mass_kg"] > 2.0

    acoust = api.propeller_acoustics(sid)["output"]
    assert 45.0 < acoust["spl_total_dba"] < 95.0
    assert 76.0 <= acoust["icao_ch10_limit_dba"] <= 88.0

    hl = api.high_lift_sizing(sid)["output"]
    assert hl["flap_options"]["fowler"]["cl_max_land"] > hl["flap_options"]["single_slotted"]["cl_max_land"] > hl["flap_options"]["plain"]["cl_max_land"]
    assert hl["cooling_drag"]["delta_cd0_cooling"] > 0

    wbx = api.wing_box_sizing(sid)["output"]
    assert wbx["mass_kg"]["total_physics"] > 20.0
    assert wbx["aeroelastic"]["v_flutter_kt"] > 100.0

    ess = api.ess_packaging(sid)["output"]
    assert ess["install_mass_kg"]["total"] > 10.0
    assert 0.05 < ess["implied_battery_install_frac"] < 0.35

    ops = api.fleet_ops_doc(sid)["output"]
    assert len(ops["missions"]) == 3
    assert ops["turnaround_strategies"]["quick_swap_2packs"]["max_sorties_per_12h_day"] >= ops["turnaround_strategies"]["charge_1C"]["max_sorties_per_12h_day"]

    cm = api.compliance_matrix(sid, use_hs1_cg=False)["output"]
    assert cm["summary"]["total_clauses"] >= 10
    assert any("PyBaMM" in c["basis"] for c in cm["clauses"])

    # Permission checks on Wave 2 tools
    with pytest.raises(ToolError, match="may not call"):
        ToolAPI(api.data_dir, role="aerodynamics").battery_electrothermal(sid)
    with pytest.raises(ToolError, match="may not call"):
        ToolAPI(api.data_dir, role="propulsion_energy").compliance_matrix(sid)


def test_takeoff_margin_unlocks_installed_power_in_design_loop(tmp_path):
    """Bug #6 regression: auto-sized installed_power_kw==0 should unlock in design_loop when takeoff fails 10% margin."""
    api = ToolAPI(str(tmp_path), role="human", use_cache=False)
    api.ledger.seed()
    obj = with_default_margins(MIN_MTOM)
    st, _ = from_eacsize(kernel.preset("two_seat_solve_400km"), api.ledger, source="t", objective=obj)
    st["architecture"]["gear"] = "retractable"
    sid0 = api.states.put(st)

    # Empty reviews (no LLM calls needed): pass roles=() and FakeClient that submits Checker review immediately
    client = FakeClient([[use("submit_review", summary="No findings")]])

    res = process.design_loop(str(tmp_path), sid0, max_loops=1, roles=(), client=client, parallel=False)
    ev_final = api.evaluate(res["final_state_id"])["output"]
    # Unlocked power lets Nelder-Mead satisfy BOTH takeoff and landing 10% margins (<= 450 m) cleanly!
    assert ev_final["performance"]["takeoff_15m_m"] <= 450.5
    assert ev_final["performance"]["landing_15m_m"] <= 450.5
    assert res["feasible"] is True
    assert "installed_power_kw" in res["variables"] and res["variables"]["installed_power_kw"]["value"] > 0


def test_concept_matrix_generator():
    mat = process.generate_concept_matrix(include_fixed=True)
    assert len(mat) == 4
    names = [c["name"] for c in mat]
    assert len(set(names)) == 4
    assert any(c["architecture"]["gear"] == "fixed" for c in mat)
    assert any("variables" in c for c in mat)
    mat_no_fix = process.generate_concept_matrix(include_fixed=False)
    assert len(mat_no_fix) == 3


def test_wave3_surrogate_uq_dep_aeroelastic_jsbsim_qa_tools(api, sid):
    if not api.physics.available():
        pytest.skip("DesignTeam/.venv_physics not installed")
    vers = api.physics.versions()
    if not all(vers.get(k) for k in ("smt", "SALib", "openturns", "jsbsim")):
        pytest.skip("Wave 3 packages (smt, SALib, openturns, jsbsim) not installed")

    mfk = api.mfk_surrogate(sid)["output"]
    assert mfk["doe_samples"]["lf_converged"] >= 10
    assert mfk["slsqp_optimum"]["mtom_hf_pred_kg"] > 300.0

    p90 = api.coupled_p90_optimise(sid)["output"]
    assert len(p90["sobol_sensitivity_mtom"]) == 4
    assert p90["baseline_reliability"]["mtom_kg"]["p90"] >= p90["baseline_reliability"]["mtom_kg"]["p50"]
    assert p90["p90_safe_slsqp_design"]["adverse_p90_mtom_kg"] > 300.0

    dep = api.dep_slipstream(sid)["output"]
    assert dep["high_lift_blowing"]["cl_max_blown"] > dep["high_lift_blowing"]["cl_max_unblown"]
    assert dep["high_lift_blowing"]["vs0_blown_kt"] < dep["high_lift_blowing"]["vs0_unblown_kt"]
    assert dep["oei_control"]["v_mc_kt"] > 10.0

    ae = api.aeroelastic_coupled(sid)["output"]
    assert ae["static_aeroelastic"]["cl_alpha_rigid_per_rad"] > 3.0
    assert ae["speeds_kt"]["v_aileron_reversal"] > 100.0

    sim = api.flight_sim_6dof(sid)["output"]
    assert sim["takeoff_6dof"]["distance_15m_m"] is not None
    assert 150.0 < sim["takeoff_6dof"]["distance_15m_m"] < 1200.0
    assert 150.0 < sim["landing_6dof"]["distance_15m_m"] < 1200.0

    disc = api.discrepancy_audit(sid)["output"]
    assert disc["summary"]["total_checks"] >= 6

    cs = api.corner_stress_audit(sid)["output"]
    assert len(cs["stress_corners"]) >= 4

    cp = api.correlated_priors(sid)["output"]
    assert cp["unconditional_pack_wh_kg"]["p90"] > cp["unconditional_pack_wh_kg"]["p10"]
    assert 0.0 <= cp["joint_plausibility_pct"] <= 100.0

    faq = api.fleet_analog_query(sid)["output"]
    assert len(faq["nearest_analogs"]) >= 3

    # Permission checks on Wave 3 tools
    with pytest.raises(ToolError, match="may not call"):
        ToolAPI(api.data_dir, role="aerodynamics").corner_stress_audit(sid)
    with pytest.raises(ToolError, match="may not call"):
        ToolAPI(api.data_dir, role="requirements_operations").flight_sim_6dof(sid)
