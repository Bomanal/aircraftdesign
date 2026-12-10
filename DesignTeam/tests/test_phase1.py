"""Phase 1: numeric optimiser, objective handling, reconstruction brief."""
import os, sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from designteam import kernel, validation                               # noqa: E402
from designteam.fieldmap import from_eacsize                            # noqa: E402
from designteam.optimise import ObjectiveError, assess, minimise, optimise  # noqa: E402
from designteam.tools import ToolAPI, ToolError                         # noqa: E402

MIN_MTOM = dict(metric="summary.mtom_kg", sense="min", kernel_checks=True)


def _fake(x, y):
    """A kernel-shaped result: metric (x-3)^2 + (y+1)^2, with a check that fails when x < 2."""
    return dict(summary=dict(m=(x - 3) ** 2 + (y + 1) ** 2, x=x), closure=dict(converged=True),
                checks=[dict(name="x at least 2", value=x, limit=2.0, severity="pass" if x >= 2 else "fail")])


def test_minimise_finds_interior_and_bound_optima():
    x, f, n = minimise(lambda p: (p[0] - 0.3) ** 2 + (p[1] - 0.7) ** 2, [0.9, 0.1], seed=1)
    assert x == pytest.approx([0.3, 0.7], abs=2e-3) and n <= 300
    x, _, _ = minimise(lambda p: p[0] + (p[1] - 0.5) ** 2, [0.5, 0.5])
    assert x[0] == pytest.approx(0.0, abs=1e-3)


def test_optimise_is_deterministic_and_respects_bounds_and_checks():
    ev = lambda v: _fake(v["x"], v["y"])                      # noqa: E731
    obj = dict(metric="summary.m", sense="min")
    a = optimise(ev, dict(x=(0.0, 10.0), y=(0.0, 5.0)), dict(x=8.0, y=4.0), obj, seed=3)
    b = optimise(ev, dict(x=(0.0, 10.0), y=(0.0, 5.0)), dict(x=8.0, y=4.0), obj, seed=3)
    assert a == b and a["improved"] and a["at_bounds"] == ["y"]
    assert a["best"]["values"]["x"] == pytest.approx(3.0, abs=0.02) and a["best"]["values"]["y"] == pytest.approx(0.0, abs=0.01)
    # a constraint that excludes the unconstrained optimum
    c = optimise(ev, dict(x=(0.0, 10.0), y=(0.0, 5.0)), dict(x=8.0, y=4.0),
                 dict(metric="summary.m", sense="min", constraints=[dict(metric="summary.x", min=5.0)]))
    assert c["best"]["feasible"] and c["best"]["values"]["x"] == pytest.approx(5.0, abs=0.05)
    # the kernel check (x >= 2) binds when maximising
    d = optimise(ev, dict(x=(0.0, 3.0), y=(0.0, 5.0)), dict(x=2.5, y=0.0), dict(metric="summary.m", sense="max"))
    assert d["best"]["feasible"] and d["best"]["values"]["x"] >= 2.0


def test_optimise_keeps_the_start_when_nothing_feasible_is_better():
    ev = lambda v: _fake(v["x"], 0.0)                         # noqa: E731
    r = optimise(ev, dict(x=(2.9, 3.1)), dict(x=3.0), dict(metric="summary.m", sense="min"))
    assert not r["improved"] and r["best"]["values"] == {"x": 3.0}


def test_optimise_from_an_infeasible_start_moves_towards_feasibility():
    ev = lambda v: _fake(v["x"], 0.0)                         # noqa: E731
    r = optimise(ev, dict(x=(0.0, 1.5)), dict(x=0.2), dict(metric="summary.m", sense="min"))
    assert r["improved"] and not r["best"]["feasible"] and r["best"]["values"]["x"] == pytest.approx(1.5, abs=0.01)
    r = optimise(ev, dict(x=(0.0, 4.0)), dict(x=0.2), dict(metric="summary.m", sense="min"))
    assert r["improved"] and r["best"]["feasible"] and r["best"]["values"]["x"] == pytest.approx(3.0, abs=0.02)


def test_objective_errors():
    with pytest.raises(ObjectiveError):
        optimise(lambda v: _fake(1, 1), dict(x=(0.0, 1.0)), dict(x=0.5), dict(metric="summary.m"))
    with pytest.raises(ObjectiveError):
        assess(_fake(3, 0), dict(metric="summary.nope", sense="min"))
    with pytest.raises(ObjectiveError):
        optimise(lambda v: _fake(1, 1), dict(x=(None, 1.0)), dict(x=0.5), dict(metric="summary.m", sense="min"))


@pytest.fixture
def api(tmp_path):
    a = ToolAPI(str(tmp_path), role="integrator", use_cache=False)
    a.ledger.seed()
    return a


def test_optimise_tool_stores_a_better_feasible_child(api):
    st, _ = from_eacsize(kernel.preset("e750_new_design"), api.ledger, source="t",
                         objective=dict(metric="summary.range_cruise_km", sense="max", kernel_checks=True))
    sid = api.states.put(st)
    out = api.optimise(sid, ["aspect_ratio"], max_evals=60)
    o = out["output"]
    child = o["child_state_id"]
    assert o["improved"] and child and api.states.get(child)["meta"]["parent"] == sid
    res = api.evaluate(child)["output"]
    assert res["status"] != "infeasible"
    assert res["summary"]["range_cruise_km"] == pytest.approx(o["best"]["metric"])
    assert res["summary"]["range_cruise_km"] > api.evaluate(sid)["output"]["summary"]["range_cruise_km"]
    assert api.log.get(out["call_id"])["seed"] == 0


def test_optimise_tool_refusals(api):
    st, _ = from_eacsize(kernel.preset("e750_new_design"), api.ledger, source="t")
    sid = api.states.put(st)
    with pytest.raises(ToolError, match="objective"):
        api.optimise(sid, ["aspect_ratio"])                   # the state has no objective
    with pytest.raises(ToolError, match="not design variables"):
        api.optimise(sid, ["pack_wh_kg"], MIN_MTOM)           # an assumption is not a design variable
    with pytest.raises(ToolError, match="may not call"):
        ToolAPI(api.data_dir, role="aerodynamics").optimise(sid, ["aspect_ratio"], MIN_MTOM)


@pytest.mark.parametrize("case", sorted(validation.CASES))
def test_brief_closure_check_returns_the_as_built_aircraft(case):
    """Solving the mass closure for the brief at the real geometry and empty mass must give back the real MTOM:
    the brief asks for exactly what the as-built aircraft does."""
    _, res = validation.as_built(case)
    back = kernel.run_from_dict(validation.brief(case, closure_check=True))["results"]
    assert back["closure"]["converged"]
    for k in ("mtom_kg", "battery_kg", "wing_area_m2", "installed_power_kw"):
        assert back["summary"][k] == pytest.approx(res["summary"][k], rel=2e-3), k


def test_brief_hides_the_size_and_holds_out_the_aircraft():
    d = validation.brief("velis_electro", "electric_regression")
    assert d["inputs"]["oew_override_kg"] == 0 and d["inputs"]["geometry_mode"] == "constraint"
    assert d["assumptions"]["regression_exclude"] == "Pipistrel Velis Electro"
