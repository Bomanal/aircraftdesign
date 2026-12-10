"""Wave 3 multi-fidelity surrogate, UQ, DEP, coupled aeroelastic, 6-DOF JSBSim, and QA/Research solvers.

Runs inside ``DesignTeam/.venv_physics`` via stdin/stdout JSON, keeping ``WPPestimation/eacsize``
strictly standard-library only.

Commands:
  mfk_surrogate         SMT Multi-Fidelity Kriging (eacsize LF + Wave 1/2 physics HF) + SLSQP optimum
  coupled_p90_optimise  SALib Sobol sensitivity + P10/P50/P90 reliability + SLSQP P90-safe optimisation
  dep_slipstream        Actuator-disk + AeroSandbox VLM blown-wing DEP lift, OEI V_MC, and drag/mass trade
  aeroelastic_coupled   Coupled static aeroelastic VLM + composite beam twist, aileron reversal V_R & flutter
  flight_sim_6dof       JSBSim 6-DOF time-domain takeoff (15 m) & landing (15 m) verification
  discrepancy_audit     MultiFidelityDiscrepancyAuditor: eacsize vs Wave 1+2 first-principles delta ledger
  corner_stress_audit   CornerStressAndLedgerAudit: adverse-corner snowball + cross-ledger contradictions
  correlated_priors     OpenTURNS Gaussian-copula correlated battery/powertrain priors & plausibility check
  fleet_analog_query    Structured nearest-neighbor search over fleet_clusters.csv & electric_aircraft.json
"""
from __future__ import annotations
import copy, csv, json, math, os, sys, tempfile
import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
DESIGNTEAM_DIR = os.path.dirname(HERE)
REPO_DIR = os.path.dirname(DESIGNTEAM_DIR)
WPP_DIR = os.path.join(REPO_DIR, "WPPestimation")
for _p in (HERE, WPP_DIR):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import wave1_solvers as w1  # noqa: E402
import wave2_solvers as w2  # noqa: E402

G = 9.80665
KT = 0.514444
FT = 3.28084


def _run_eac(eac_inp: dict) -> dict:
    from eacsize.sizing import run_from_dict
    return run_from_dict(eac_inp)["results"]


def _payload_from_eac(eac_inp: dict, res: dict, base_payload: dict) -> dict:
    """Build a Wave 1/2 solver payload directly from an eacsize input + results dict."""
    return dict(
        geometry=res["design"]["geometry"],
        performance=res["performance"],
        summary=res["summary"],
        design=res["design"],
        mass_kg=res.get("mass_kg", {}),
        mission_results=res.get("mission", {}),
        requirements=eac_inp.get("requirements", base_payload["requirements"]),
        mission=eac_inp.get("mission", base_payload["mission"]),
        assumptions=eac_inp.get("assumptions", base_payload["assumptions"]),
        category=eac_inp.get("inputs", {}).get("category", base_payload.get("category", "MOSAIC-LSA")),
        seats=eac_inp.get("inputs", {}).get("seats", base_payload.get("seats", 2)),
        target_range_km=eac_inp.get("inputs", {}).get("target_range_km", base_payload.get("target_range_km", 400.0)),
    )


def _eval_hf_calibrated(eac_inp: dict, base_payload: dict) -> dict:
    """One high-fidelity evaluation: run eacsize -> Wave 1+2 physics -> re-close eacsize with physics deltas."""
    res_lf = _run_eac(eac_inp)
    if not res_lf["closure"].get("converged", True):
        return dict(mtom_lf=float("nan"), mtom_hf=float("nan"), converged=False)
    p = _payload_from_eac(eac_inp, res_lf, base_payload)
    aero = w1.cmd_wing_aero_3d(p)
    prop = w1.cmd_propeller_map(p)
    ess = w2.cmd_ess_packaging(p)
    therm = w2.cmd_powertrain_thermal(p)
    wbx = w2.cmd_wing_box_sizing(p)
    hl = w2.cmd_high_lift_sizing(p)

    # Apply physics deltas into a calibrated eacsize re-closure (without mutating input)
    cal = copy.deepcopy(eac_inp)
    ass = cal.setdefault("assumptions", {})
    # 1. BEMT cruise propeller efficiency (blended conservative 70% credit to allow installation losses)
    eta_cr_eac = float(ass.get("eta_prop_cruise", 0.80))
    eta_cr_bemt = float(prop["cruise"]["eta_prop"])
    eta_cr_cal = min(0.88, max(0.70, eta_cr_eac + 0.70 * (eta_cr_bemt - eta_cr_eac)))
    ass["eta_prop_cruise"] = round(eta_cr_cal, 4)
    # 2. VLM Oswald factor via e_override (clamped physically)
    ass["e_override"] = round(min(0.92, max(0.60, float(aero["oswald_e_vlm"]))), 4)
    # 3. Real ESS 18 g retention + DO-311A containment install fraction
    ass["battery_install_frac"] = round(max(float(ass.get("battery_install_frac", 0.0)),
                                            float(ess["implied_battery_install_frac"])), 4)
    # 4. Cooling drag increment via misc_drag_frac
    cd0_eac = max(float(res_lf["summary"]["cd0"]), 0.005)
    dcd0_cool = float(hl["cooling_drag"]["delta_cd0_cooling"])
    ass["misc_drag_frac"] = round(float(ass.get("misc_drag_frac", 0.05)) + dcd0_cool / cd0_eac, 4)
    # 5. Net unbooked structural delta (cooling hardware mass + wingbox physics delta) via uncalibrated mass offset
    delta_wing_kg = float(wbx["mass_kg"]["total_physics"]) - float(wbx["mass_kg"]["eacsize_wing"])
    cool_kg = float(therm["cooling_system_mass_kg"])
    net_airframe_delta = max(-25.0, min(60.0, cool_kg + 0.5 * delta_wing_kg))
    base_pay = float(res_lf["summary"]["payload_kg"])
    cal.setdefault("inputs", {})["payload_override_kg"] = round(max(50.0, base_pay + net_airframe_delta), 2)

    res_hf = _run_eac(cal)
    conv = bool(res_hf["closure"].get("converged", False))
    return dict(
        converged=conv,
        mtom_lf=float(res_lf["summary"]["mtom_kg"]),
        mtom_hf=float(res_hf["summary"]["mtom_kg"]) if conv else float("nan"),
        deltas=dict(
            eta_prop_cruise=round(eta_cr_cal, 4),
            oswald_e_vlm=round(float(aero["oswald_e_vlm"]), 4),
            battery_install_frac=round(float(ass["battery_install_frac"]), 4),
            cooling_mass_kg=round(cool_kg, 1),
            wing_box_delta_kg=round(delta_wing_kg, 1),
        ),
    )


# ------------------------------------------------------------------------------------------------------------------
# 1. mfk_surrogate (SMT Multi-Fidelity Kriging fusing eacsize LF + Wave 1/2 physics HF + SLSQP optimum)
# ------------------------------------------------------------------------------------------------------------------
def cmd_mfk_surrogate(payload: dict) -> dict:
    from scipy.optimize import minimize
    from smt.applications import MFK

    eac_inp = payload["eac_input"]
    ar0 = float(payload["geometry"]["AR"])
    ws0 = float(payload["summary"]["wing_loading_kgm2"])

    ar_lo, ar_hi = max(6.5, round(0.75 * ar0, 2)), min(15.0, round(1.30 * ar0, 2))
    ws_lo, ws_hi = max(48.0, round(0.78 * ws0, 1)), min(105.0, round(1.22 * ws0, 1))
    if ar_hi - ar_lo < 1.5:
        ar_lo, ar_hi = 7.5, 13.5
    if ws_hi - ws_lo < 10.0:
        ws_lo, ws_hi = 55.0, 95.0

    def _make_inp(ar_v: float, ws_v: float) -> dict:
        c = copy.deepcopy(eac_inp)
        c.setdefault("assumptions", {})["aspect_ratio"] = float(ar_v)
        c.setdefault("inputs", {})["geometry_mode"] = "constraint"
        c["inputs"]["wing_loading_kgm2"] = float(ws_v)
        return c

    # 20 LF grid points (5 AR x 4 W/S) + 5 nested HF physics points (4 corners + center)
    ars = np.linspace(ar_lo, ar_hi, 5)
    wss = np.linspace(ws_lo, ws_hi, 4)
    x_lf_list, y_lf_list = [], []
    for a_v in ars:
        for w_v in wss:
            r = _run_eac(_make_inp(a_v, w_v))
            if r["closure"].get("converged", False) and r["summary"]["mtom_kg"] < 6000.0:
                x_lf_list.append([float(a_v), float(w_v)])
                y_lf_list.append([float(r["summary"]["mtom_kg"])])

    hf_pts = [
        (ar0, ws0),
        (ar_lo, ws_lo),
        (ar_hi, ws_lo),
        (ar_lo, ws_hi),
        (ar_hi, ws_hi),
    ]
    x_hf_list, y_hf_list = [], []
    base_hf = None
    for idx, (a_v, w_v) in enumerate(hf_pts):
        ev = _eval_hf_calibrated(_make_inp(a_v, w_v), payload)
        if idx == 0:
            base_hf = ev
        if ev["converged"] and not math.isnan(ev["mtom_hf"]) and ev["mtom_hf"] < 6000.0:
            x_hf_list.append([float(a_v), float(w_v)])
            y_hf_list.append([float(ev["mtom_hf"])])

    # Normalize to [0, 1]^2 for numerical conditioning in MFK
    lb = np.array([ar_lo, ws_lo], dtype=float)
    ub = np.array([ar_hi, ws_hi], dtype=float)
    span = np.maximum(ub - lb, 1e-6)
    X_lf = (np.array(x_lf_list, dtype=float) - lb) / span
    Y_lf = np.array(y_lf_list, dtype=float)

    used_mfk = len(x_hf_list) >= 3 and len(x_lf_list) >= 8
    if used_mfk:
        X_hf = (np.array(x_hf_list, dtype=float) - lb) / span
        Y_hf = np.array(y_hf_list, dtype=float)
        # Ensure HF points are not exact duplicates in LF with conflicting noise; MFK expects nested or general sets
        sm = MFK(theta0=[1.0, 1.0], print_global=False, print_training=False,
                 print_prediction=False, print_problem=False, print_solver=False)
        sm.set_training_values(X_lf, Y_lf, name=0)
        sm.set_training_values(X_hf, Y_hf)
        sm.train()

        def _pred(u):
            arr = np.atleast_2d(np.clip(u, 0.0, 1.0))
            return float(sm.predict_values(arr)[0, 0])

        def _std(u):
            arr = np.atleast_2d(np.clip(u, 0.0, 1.0))
            return float(math.sqrt(max(0.0, float(sm.predict_variances(arr)[0, 0]))))

        # Multi-start SLSQP on the trained MFK surrogate
        best_res = None
        for u0 in ([0.5, 0.5], [0.8, 0.3], [0.2, 0.7], [0.9, 0.5]):
            res_opt = minimize(_pred, x0=np.array(u0), method="SLSQP", bounds=[(0.0, 1.0), (0.0, 1.0)])
            if best_res is None or res_opt.fun < best_res.fun:
                best_res = res_opt
        u_opt = np.clip(best_res.x, 0.0, 1.0)
        x_opt = lb + u_opt * span
        mtom_opt = _pred(u_opt)
        sigma_opt = _std(u_opt)
        u_base = (np.array([ar0, ws0]) - lb) / span
        mtom_base_pred = _pred(u_base)
        sigma_base = _std(u_base)
        rho_scale = float(np.asarray(sm.optimal_theta).ravel()[0]) if getattr(sm, "optimal_theta", None) is not None else None
    else:
        # Fallback if high-fidelity corner evaluations diverged (e.g. heavy fixed-gear snowball)
        valid = [(x, y[0]) for x, y in zip(x_lf_list, y_lf_list)]
        x_opt_raw, mtom_opt = min(valid, key=lambda t: t[1])
        x_opt = np.array(x_opt_raw, dtype=float)
        sigma_opt, sigma_base = 0.0, 0.0
        mtom_base_pred = float(payload["summary"]["mtom_kg"])
        rho_scale = None

    mtom_lf0 = float(payload["summary"]["mtom_kg"])
    hf_gap_kg = (mtom_base_pred - mtom_lf0)
    hf_gap_pct = (hf_gap_kg / max(mtom_lf0, 1.0)) * 100.0
    flags = []
    if not used_mfk:
        flags.append(f"HF physics closure diverged at {5 - len(x_hf_list)}/5 DOE points (snowball sensitivity too steep); fell back to LF surface")
    elif abs(hf_gap_pct) > 10.0:
        flags.append(f"MFK high-fidelity MTOM ({mtom_base_pred:.1f} kg) diverges from eacsize ({mtom_lf0:.1f} kg) by {hf_gap_pct:+.1f}% once ESS install + BEMT + VLM + cooling are booked")

    return dict(
        solver="SMT Multi-Fidelity Kriging (MFK: eacsize LF + Wave 1/2 physics HF) + SLSQP",
        design_box=dict(aspect_ratio=[ar_lo, ar_hi], wing_loading_kgm2=[ws_lo, ws_hi]),
        doe_samples=dict(lf_converged=len(x_lf_list), hf_converged=len(x_hf_list), hf_attempted=len(hf_pts)),
        baseline=dict(
            aspect_ratio=round(ar0, 2), wing_loading_kgm2=round(ws0, 1),
            mtom_lf_eacsize_kg=round(mtom_lf0, 1),
            mtom_hf_mfk_kg=round(mtom_base_pred, 1),
            mfk_std_kg=round(sigma_base, 1),
            hf_vs_lf_delta_kg=round(hf_gap_kg, 1),
            hf_vs_lf_delta_pct=round(hf_gap_pct, 1),
            physics_calibration=base_hf.get("deltas") if base_hf else None,
        ),
        slsqp_optimum=dict(
            aspect_ratio=round(float(x_opt[0]), 2),
            wing_loading_kgm2=round(float(x_opt[1]), 1),
            mtom_hf_pred_kg=round(float(mtom_opt), 1),
            mfk_std_kg=round(float(sigma_opt), 1),
            potential_gain_vs_baseline_hf_pct=round((mtom_base_pred - mtom_opt) / max(mtom_base_pred, 1.0) * 100.0, 1),
        ),
        mfk_active=used_mfk,
        flags=flags,
    )


# ------------------------------------------------------------------------------------------------------------------
# 2. coupled_p90_optimise (SALib Sobol sensitivity + P10/P50/P90 reliability + SLSQP P90-safe optimum)
# ------------------------------------------------------------------------------------------------------------------
def cmd_coupled_p90_optimise(payload: dict) -> dict:
    from SALib.analyze import sobol as sobol_analyze
    from SALib.sample import sobol as sobol_sample
    from scipy.optimize import minimize

    eac_inp = payload["eac_input"]
    req = eac_inp.get("requirements", payload["requirements"])
    ass0 = eac_inp.get("assumptions", payload["assumptions"])
    pack0 = float(ass0.get("pack_wh_kg", 262.5))
    eta0 = float(ass0.get("eta_prop_cruise", 0.80))
    misc0 = float(ass0.get("misc_drag_frac", 0.05))
    k_oew0 = float(ass0.get("k_oew_cal", 1.0)) if "k_oew_cal" in ass0 else 1.0

    oew0 = float(payload["summary"]["oew_excl_battery_kg"])
    pay0 = float(payload["summary"]["payload_kg"])

    # 4 core epistemic/aleatory uncertainties for conceptual electric aircraft
    problem = {
        "num_vars": 4,
        "names": ["pack_wh_kg", "misc_drag_frac", "eta_prop_cruise", "oew_growth_kg"],
        "bounds": [
            [pack0 * 0.92, pack0 * 1.05],
            [max(0.01, misc0 - 0.02), misc0 + 0.12],
            [max(0.72, eta0 - 0.03), min(0.88, eta0 + 0.05)],
            [-0.03 * oew0, +0.08 * oew0],
        ],
    }
    # N=32 -> 32*(2*4+2) = 320 Sobol samples (~0.35 s in eacsize)
    X = sobol_sample.sample(problem, 32, calc_second_order=False, seed=42)
    mtoms, tos, lds, vs0s, convs = [], [], [], [], []
    s_to_lim = float(req.get("s_to50_max_m", 500.0)) * 0.90  # 10% margin policy
    s_ld_lim = float(req.get("s_ld50_max_m", 500.0)) * 0.90
    vs0_lim = 61.0 * 0.95

    def _eval_uncertain(base_inp: dict, row) -> tuple[float, float, float, float, bool]:
        c = copy.deepcopy(base_inp)
        a = c.setdefault("assumptions", {})
        a["pack_wh_kg"] = float(row[0])
        a["misc_drag_frac"] = float(row[1])
        a["eta_prop_cruise"] = float(row[2])
        # Apply uncancelled OEW mass growth via payload_override_kg (bypasses k_struct/k_sys anchor cancellation)
        c.setdefault("inputs", {})["payload_override_kg"] = max(50.0, pay0 + float(row[3]))
        r = _run_eac(c)
        ok = bool(r["closure"].get("converged", False)) and r["summary"]["mtom_kg"] < 8000.0
        if not ok:
            return 5000.0, 999.0, 999.0, 90.0, False
        p = r["performance"]
        return (float(r["summary"]["mtom_kg"]), float(p["takeoff_15m_m"]),
                float(p["landing_15m_m"]), float(p["vs0_kcas"]), True)

    for row in X:
        m_v, to_v, ld_v, vs_v, ok = _eval_uncertain(eac_inp, row)
        mtoms.append(m_v)
        tos.append(to_v)
        lds.append(ld_v)
        vs0s.append(vs_v)
        convs.append(ok)

    Y = np.array(mtoms, dtype=float)
    Si = sobol_analyze.analyze(problem, Y, calc_second_order=False, print_to_console=False, seed=42)
    sobol_rank = sorted(
        [dict(parameter=name, S1=round(float(max(0.0, s1)), 3), ST=round(float(max(0.0, st)), 3))
         for name, s1, st in zip(problem["names"], Si["S1"], Si["ST"])],
        key=lambda d: d["ST"], reverse=True,
    )

    valid_m = [m for m, ok in zip(mtoms, convs) if ok]
    n_pass = sum(ok and to <= s_to_lim and ld <= s_ld_lim and vs <= vs0_lim
                 for ok, to, ld, vs in zip(convs, tos, lds, vs0s))
    p_feas = n_pass / max(len(convs), 1)
    q = lambda arr: dict(p10=round(float(np.percentile(arr, 10)), 1),
                         p50=round(float(np.percentile(arr, 50)), 1),
                         p90=round(float(np.percentile(arr, 90)), 1))

    # SLSQP P90-safe optimisation over (AR, W/S, P_kW) evaluated at the 90th-percentile adverse quantile corner
    ar0 = float(payload["geometry"]["AR"])
    ws0 = float(payload["summary"]["wing_loading_kgm2"])
    p0 = float(payload["summary"]["installed_power_kw"])
    # Adverse P90 corner (~1.28 sigma in each unfavorable direction)
    adv_row = [pack0 * 0.94, misc0 + 0.08, max(0.74, eta0 - 0.015), 0.05 * oew0]

    def _p90_obj(u):
        ar_v, ws_v, pw_v = float(u[0]), float(u[1]), float(u[2])
        c = copy.deepcopy(eac_inp)
        c.setdefault("assumptions", {})["aspect_ratio"] = ar_v
        c.setdefault("inputs", {})["geometry_mode"] = "constraint"
        c["inputs"]["wing_loading_kgm2"] = ws_v
        c["inputs"]["installed_power_kw"] = pw_v
        m_v, to_v, ld_v, vs_v, ok = _eval_uncertain(c, adv_row)
        pen = 0.0 if ok else 5000.0
        pen += 12.0 * max(0.0, to_v - s_to_lim)
        pen += 12.0 * max(0.0, ld_v - s_ld_lim)
        pen += 80.0 * max(0.0, vs_v - vs0_lim)
        return m_v + pen

    bounds = [(max(7.5, ar0 - 2.5), min(13.5, ar0 + 2.5)),
              (max(50.0, ws0 - 15.0), min(92.0, ws0 + 10.0)),
              (max(70.0, 0.70 * p0), min(280.0, 1.45 * p0))]
    res_opt = minimize(_p90_obj, x0=np.array([min(13.0, max(8.0, ar0)), min(80.0, max(55.0, ws0)), p0]),
                       method="SLSQP", bounds=bounds, options=dict(maxiter=25, eps=0.05))
    x_p90 = res_opt.x
    c_opt = copy.deepcopy(eac_inp)
    c_opt.setdefault("assumptions", {})["aspect_ratio"] = float(x_p90[0])
    c_opt.setdefault("inputs", {})["geometry_mode"] = "constraint"
    c_opt["inputs"]["wing_loading_kgm2"] = float(x_p90[1])
    c_opt["inputs"]["installed_power_kw"] = float(x_p90[2])
    r_nom = _run_eac(c_opt)
    m_adv, to_adv, ld_adv, vs_adv, ok_adv = _eval_uncertain(c_opt, adv_row)

    flags = []
    if p_feas < 0.90:
        flags.append(f"baseline P(all 10% field & 5% stall margins met) = {p_feas*100:.1f}% < 90% reliability target")
    if valid_m and (np.percentile(valid_m, 90) - float(payload["summary"]["mtom_kg"])) / max(float(payload["summary"]["mtom_kg"]), 1.0) > 0.15:
        flags.append(f"P90 MTOM ({np.percentile(valid_m, 90):.0f} kg) exceeds nominal by >15% — steep snowball sensitivity")

    return dict(
        solver="CoupledP90Optimiser (SALib Sobol global sensitivity + Scipy SLSQP P90-safe design)",
        samples=len(convs),
        convergence_rate_pct=round(sum(convs) / max(len(convs), 1) * 100.0, 1),
        baseline_reliability=dict(
            p_margins_met_pct=round(p_feas * 100.0, 1),
            mtom_kg=q(valid_m) if valid_m else None,
            takeoff_15m_m=q(tos),
            landing_15m_m=q(lds),
            vs0_kcas=q(vs0s),
        ),
        sobol_sensitivity_mtom=sobol_rank,
        p90_safe_slsqp_design=dict(
            aspect_ratio=round(float(x_p90[0]), 2),
            wing_loading_kgm2=round(float(x_p90[1]), 1),
            installed_power_kw=round(float(x_p90[2]), 1),
            nominal_mtom_kg=round(float(r_nom["summary"]["mtom_kg"]), 1) if r_nom["closure"].get("converged") else None,
            adverse_p90_mtom_kg=round(m_adv, 1),
            adverse_p90_takeoff_m=round(to_adv, 1),
            adverse_p90_landing_m=round(ld_adv, 1),
            adverse_p90_pass=bool(ok_adv and to_adv <= s_to_lim + 1.0 and ld_adv <= s_ld_lim + 1.0 and vs_adv <= vs0_lim),
        ),
        flags=flags,
    )


# ------------------------------------------------------------------------------------------------------------------
# 3. dep_slipstream (Actuator-disk + AeroSandbox VLM blown-wing DEP lift, OEI V_MC & cruise drag/mass trade)
# ------------------------------------------------------------------------------------------------------------------
def cmd_dep_slipstream(payload: dict) -> dict:
    g = payload["geometry"]
    a = payload["assumptions"]
    p = payload["performance"]
    summary = payload["summary"]

    n_props = int(payload.get("n_props", 6))
    blown_span_frac = float(payload.get("blown_span_frac", 0.65))
    M = float(summary["mtom_kg"])
    W = M * G
    S = float(g["S"])
    b = float(g["b"])
    AR = float(g["AR"])
    P_inst_w = float(summary["installed_power_kw"]) * 1e3
    rho0, _, _, _ = w1._isa_hot(0.0)

    # Prop diameter sized to fit n_props across blown span with 12% tip clearance
    d_hl = min(1.1, max(0.35, (blown_span_frac * b) / (n_props * 1.12)))
    a_disk_single = 0.25 * math.pi * d_hl * d_hl
    a_disk_total = n_props * a_disk_single

    # Approach condition: V_app = 1.20 * V_S0, high-lift props running at 65% installed power
    v_s0_unblown = float(p["vs0_kcas"]) * KT
    v_app = max(20.0, 1.20 * v_s0_unblown)
    p_blow = 0.65 * P_inst_w * 0.78  # shaft-to-fluid power (prop efficiency ~0.78 in high-lift blow)

    # Momentum theory actuator disk: P = T * (V + v_i), T = 2 * rho * A_d * (V + v_i) * v_i
    # Solve cubic 2*rho*A_d * v_i * (V + v_i)^2 = P_blow via Newton-Raphson
    v_i = 6.0
    for _ in range(30):
        f_val = 2.0 * rho0 * a_disk_total * v_i * ((v_app + v_i) ** 2) - p_blow
        df_val = 2.0 * rho0 * a_disk_total * (((v_app + v_i) ** 2) + 2.0 * v_i * (v_app + v_i))
        v_i = max(0.1, v_i - f_val / max(df_val, 1e-3))
    t_total = 2.0 * rho0 * a_disk_total * (v_app + v_i) * v_i
    t_single = t_total / n_props

    # Slipstream jet velocity in wing wake (fully contracted V_j = V + 2*v_i; finite jet height knockdown beta_j)
    v_jet = v_app + 2.0 * v_i
    mu_j = v_jet / v_app
    # Patterson & German (NASA X-57 Maxwell) finite-jet blown lift augmentation factor
    h_over_c = d_hl / max(float(g["mac"]), 0.5)
    beta_patterson = min(1.0, 0.55 + 0.45 * math.tanh(1.1 * h_over_c))
    cl_unblown_land = float(a.get("cl_max_land", 2.0))
    cl_blown_local = cl_unblown_land * (1.0 + beta_patterson * (mu_j * mu_j - 1.0) * 0.55)
    # Area-weighted 3D blown CL_max across blown_span_frac
    cl_max_blown = (1.0 - blown_span_frac) * cl_unblown_land + blown_span_frac * cl_blown_local
    vs0_blown_kt = math.sqrt(2.0 * W / (rho0 * S * cl_max_blown)) / KT
    cl_gain_pct = (cl_max_blown / cl_unblown_land - 1.0) * 100.0

    # OEI (critical outboard motor failure) yaw moment vs VLM vertical tail rudder authority -> V_MC
    stab = w1.cmd_stability_avl(payload)
    cn_dr_deg = abs(float(stab["lateral_directional"]["Cn_dr_per_deg"]))
    y_outboard = 0.5 * blown_span_frac * b
    # Asymmetric thrust + differential blown drag (15% extra yaw from dead prop windmilling/loss of blow)
    n_oei = 1.15 * t_single * y_outboard
    # Rudder control moment at 25 deg max deflection: N_r = 0.5 * rho * V^2 * S * b * (cn_dr_deg * 25)
    denom = max(0.5 * rho0 * S * b * cn_dr_deg * 25.0, 1e-3)
    v_mc_kt = math.sqrt(n_oei / denom) / KT
    v_mc_pass = v_mc_kt <= 1.20 * (float(p["vs1_kcas"]))

    # Cruise trade: folding high-lift nacelles add wetted drag + extra motors/inverters/HV bus mass
    s_wet_nacelles = n_props * (math.pi * (0.14 * d_hl) * (0.75 * d_hl))
    dcd0_nacelles = 0.0045 * (s_wet_nacelles / max(S, 1.0)) * 1.25  # folded blades + pylon interference
    extra_dep_mass_kg = n_props * 2.8 + 0.015 * float(summary["mtom_kg"])  # distributed inverters/harnesses/folding hubs
    # Potential cruise wing-area reduction if wing was landing-sized (capped by power-idle MOSAIC stall!)
    ws_power_idle_lim = 0.5 * rho0 * ((59.0 * 0.95 * KT) ** 2) * float(a.get("cl_max_clean", 1.6)) / G
    ws_now = float(summary["wing_loading_kgm2"])
    ws_headroom_pct = (ws_power_idle_lim / max(ws_now, 1.0) - 1.0) * 100.0

    flags = []
    if not v_mc_pass:
        flags.append(f"DEP OEI V_MC ({v_mc_kt:.1f} kt) exceeds 1.2 x V_S1 ({1.2*float(p['vs1_kcas']):.1f} kt); enlarge vertical tail")
    flags.append(f"MOSAIC/FAR 23 requires unblown power-idle stall compliance: blown V_S0={vs0_blown_kt:.1f} kt cannot replace unblown V_S1={float(p['vs1_kcas']):.1f} kt")

    return dict(
        solver="DEPSlipstreamModel (Actuator-disk + Patterson/German blown-wing + VLM OEI V_MC)",
        configuration=dict(n_props=n_props, blown_span_frac=blown_span_frac, prop_diameter_m=round(d_hl, 3)),
        high_lift_blowing=dict(
            v_approach_kt=round(v_app / KT, 1),
            induced_velocity_ms=round(v_i, 2),
            jet_velocity_ratio=round(mu_j, 3),
            cl_max_unblown=round(cl_unblown_land, 3),
            cl_max_blown=round(cl_max_blown, 3),
            cl_max_gain_pct=round(cl_gain_pct, 1),
            vs0_unblown_kt=round(v_s0_unblown / KT, 1),
            vs0_blown_kt=round(vs0_blown_kt, 1),
        ),
        oei_control=dict(
            outboard_arm_m=round(y_outboard, 2),
            single_motor_thrust_N=round(t_single, 1),
            oei_yaw_moment_Nm=round(n_oei, 1),
            v_mc_kt=round(v_mc_kt, 1),
            v_mc_pass=v_mc_pass,
        ),
        cruise_trade=dict(
            delta_cd0_nacelles=round(dcd0_nacelles, 5),
            nacelle_drag_counts=round(dcd0_nacelles * 1e4, 2),
            est_extra_dep_mass_kg=round(extra_dep_mass_kg, 1),
            unblown_stall_ws_headroom_pct=round(ws_headroom_pct, 1),
        ),
        flags=flags,
    )


# ------------------------------------------------------------------------------------------------------------------
# 4. aeroelastic_coupled (Coupled static aeroelastic VLM + 20-station composite beam twist & aileron reversal)
# ------------------------------------------------------------------------------------------------------------------
def cmd_aeroelastic_coupled(payload: dict) -> dict:
    import aerosandbox as asb

    g = payload["geometry"]
    summary = payload["summary"]
    wbx = w2.cmd_wing_box_sizing(payload)

    S = float(g["S"])
    b = float(g["b"])
    semi = 0.5 * b
    lam = float(g["taper"])
    t_c = float(g["t_c"])
    c_root = float(g["c_root"])
    mac = float(g["mac"])
    vc_kt = float(wbx["load_basis"]["vc_design_kt"])
    vd_kt = float(wbx["load_basis"]["vd_kt"])
    rho0, _, _, _ = w1._isa_hot(0.0)
    _, af = w1._airfoil_from_spec(t_c, payload.get("airfoil"))

    # Reconstruct 20-station GJ(y) from wing_box_sizing material & geometry
    material = str(payload.get("material", "composite_carbon")).lower()
    G_skin = 27e9 if ("metal" in material or "alum" in material) else 18e9
    t_min = 0.0008 if ("metal" in material or "alum" in material) else 0.0011
    n_st = 20
    ys = np.linspace(0.0, semi, n_st + 1)
    dy = semi / n_st
    eta = ys / semi
    chords = c_root * (1.0 - (1.0 - lam) * eta)
    h_box = 0.84 * t_c * chords
    w_box = 0.42 * chords
    a_cell = h_box * w_box
    p_cell = 2.0 * (h_box + w_box)
    t_skin = np.full_like(chords, t_min * (max(float(g["AR"]), 11.0) / 11.0) ** 0.7 if float(g["AR"]) > 11.0 else t_min)
    GJ = 4.0 * G_skin * (a_cell ** 2) / np.maximum(p_cell / t_skin, 1e-3)

    def _run_vlm_twist(v_ms: float, alpha_deg: float, twist_deg_arr: np.ndarray):
        # 5 spanwise VLM sections sampling twist_deg_arr at eta = [0, 0.25, 0.5, 0.75, 1.0]
        idx_s = [0, 5, 10, 15, 20]
        xsecs = []
        for idx in idx_s:
            y_v = float(ys[idx])
            c_v = float(chords[idx])
            tw = -2.0 * float(eta[idx]) + float(twist_deg_arr[idx])
            xsecs.append(asb.WingXSec(xyz_le=[0.25 * (c_root - c_v), y_v, 0.0], chord=c_v, twist=tw, airfoil=af))
        wing = asb.Wing(name="MainWing", symmetric=True, xsecs=xsecs)
        ap = asb.Airplane(name="AeroElastic", xyz_ref=[0.25 * mac, 0.0, 0.0], s_ref=S, c_ref=mac, b_ref=b, wings=[wing])
        vlm = asb.VortexLatticeMethod(airplane=ap, op_point=asb.OperatingPoint(velocity=v_ms, alpha=alpha_deg, atmosphere=asb.Atmosphere(altitude=0.0)),
                                      spanwise_resolution=6, chordwise_resolution=4, spanwise_spacing_function=np.linspace)
        res = vlm.run()
        return float(res["CL"]), float(res["CD"])

    # Compute rigid vs coupled flexible lift-curve slope & tip twist at V_D
    vd_ms = vd_kt * KT
    vc_ms = vc_kt * KT
    q_d = 0.5 * rho0 * vd_ms * vd_ms
    q_c = 0.5 * rho0 * vc_ms * vc_ms

    cl_r0, _ = _run_vlm_twist(vd_ms, 0.0, np.zeros(n_st + 1))
    cl_r4, _ = _run_vlm_twist(vd_ms, 4.0, np.zeros(n_st + 1))
    cl_alpha_rigid = (cl_r4 - cl_r0) / math.radians(4.0)

    def _solve_coupled_twist(v_ms: float, q_dyn: float, alpha_deg: float):
        twist_rad = np.zeros(n_st + 1)
        e_ac = 0.12  # elastic axis at 37% c, aero center at 25% c -> nose-up twisting arm
        cm0_sec = -0.055
        cl_cur = 0.0
        for _ in range(8):
            cl_cur, _ = _run_vlm_twist(v_ms, alpha_deg, np.degrees(twist_rad))
            # Spanwise local cl approximated via elliptic+planform modulated by elastic twist
            ell = np.sqrt(np.maximum(1.0 - eta * eta, 0.05))
            cl_y = cl_cur * (0.6 + 0.5 * ell) + cl_alpha_rigid * twist_rad
            m_y = q_dyn * (chords ** 2) * (cm0_sec + e_ac * cl_y)  # N*m per unit span
            # Integrate torque from tip to root, then twist from root to tip
            T_y = np.zeros(n_st + 1)
            for i in range(n_st - 1, -1, -1):
                T_y[i] = T_y[i + 1] + 0.5 * (m_y[i] + m_y[i + 1]) * dy
            new_twist = np.zeros(n_st + 1)
            for i in range(n_st):
                new_twist[i + 1] = new_twist[i] + 0.5 * (T_y[i] / GJ[i] + T_y[i + 1] / GJ[i + 1]) * dy
            err = float(np.max(np.abs(np.degrees(new_twist - twist_rad))))
            twist_rad = 0.6 * new_twist + 0.4 * twist_rad
            if err < 0.01:
                break
        return cl_cur, float(np.degrees(twist_rad[-1]))

    cl_f0, tip_tw_d0 = _solve_coupled_twist(vd_ms, q_d, 0.0)
    cl_f4, tip_tw_d4 = _solve_coupled_twist(vd_ms, q_d, 4.0)
    _, tip_tw_c2 = _solve_coupled_twist(vc_ms, q_c, 2.0)
    cl_alpha_flex = (cl_f4 - cl_f0) / math.radians(4.0)

    # Aileron reversal dynamic pressure q_rev = GJ_eff * Cl_da / (semi^2 * c_75^2 * Cl_alpha * |Cm_da|)
    idx75 = int(0.70 * n_st)
    gj_70 = float(GJ[idx75])
    c_70 = float(chords[idx75])
    # Typical 25%-chord aileron: cl_da / |cm_da| ~ 4.2 (ESDU / Bisplinghoff)
    q_rev = ((math.pi / 2.0) ** 2) * gj_70 * 4.2 / max((semi ** 2) * (c_70 ** 2) * cl_alpha_rigid * 1.4, 1e-3)
    v_rev_kt = math.sqrt(2.0 * q_rev / rho0) / KT
    req_12vd = 1.20 * vd_kt
    rev_pass = v_rev_kt >= req_12vd

    flags = list(wbx.get("flags", []))
    if not rev_pass:
        flags.append(f"aileron reversal speed ({v_rev_kt:.0f} kt) below 1.2 x V_D ({req_12vd:.0f} kt); stiffen outer D-box")
    if abs(tip_tw_d4) > 3.0:
        flags.append(f"elastic tip twist at V_D ({tip_tw_d4:+.2f} deg) exceeds +/-3 deg guideline")

    return dict(
        solver="CoupledStaticAeroelastic (AeroSandbox VLM <-> 20-station Composite Beam)",
        velocities_kt=dict(vc=round(vc_kt, 1), vd=round(vd_kt, 1), required_1p2_vd=round(req_12vd, 1)),
        static_aeroelastic=dict(
            cl_alpha_rigid_per_rad=round(cl_alpha_rigid, 3),
            cl_alpha_flex_vd_per_rad=round(cl_alpha_flex, 3),
            flex_to_rigid_lift_ratio=round(cl_alpha_flex / max(cl_alpha_rigid, 0.1), 3),
            tip_twist_vc_deg=round(tip_tw_c2, 2),
            tip_twist_vd_4deg_deg=round(tip_tw_d4, 2),
            tip_deflection_pct_semispan=wbx["aeroelastic"]["tip_deflection_pct_semispan"],
        ),
        speeds_kt=dict(
            v_aileron_reversal=round(v_rev_kt, 1),
            v_divergence=wbx["aeroelastic"]["v_divergence_kt"],
            v_flutter=wbx["aeroelastic"]["v_flutter_kt"],
            aileron_reversal_pass=rev_pass,
            flutter_pass=wbx["aeroelastic"]["flutter_pass"],
        ),
        flags=flags,
    )


# ------------------------------------------------------------------------------------------------------------------
# 5. flight_sim_6dof (JSBSim 6-DOF time-domain takeoff to 15 m & landing from 15 m verification)
# ------------------------------------------------------------------------------------------------------------------
def _build_jsbsim_xml(tmpdir: str, payload: dict, stab: dict, prop: dict) -> tuple[str, dict]:
    """Generate a self-contained JSBSim 2.0 aircraft + direct-thruster XML model from the design state."""
    g = payload["geometry"]
    a = payload["assumptions"]
    summary = payload["summary"]
    perf = payload["performance"]

    M_kg = float(summary["mtom_kg"])
    M_lbs = M_kg * 2.20462
    S_ft2 = float(g["S"]) * (FT ** 2)
    b_ft = float(g["b"]) * FT
    c_ft = float(g["mac"]) * FT
    # Roskam light-GA radii of gyration (Rx=0.25*b/2, Ry=0.32*L/2, Rz=0.38*b/2) -> slug*ft^2
    L_ft = float(g.get("fus_len", 7.2)) * FT
    slug = M_lbs / 32.174
    ixx = max(150.0, slug * ((0.24 * 0.5 * b_ft) ** 2))
    iyy = max(250.0, slug * ((0.30 * 0.5 * L_ft) ** 2))
    izz = max(350.0, slug * ((0.36 * 0.5 * b_ft) ** 2))

    cd0 = float(summary["cd0"])
    k_ind = 1.0 / (math.pi * float(g["AR"]) * float(summary["oswald_e"]))
    cl_a = float(stab["longitudinal"]["CL_alpha_per_rad"])
    cm_a = float(stab["longitudinal"]["Cm_alpha_per_rad"])
    cm_q = float(stab["longitudinal"]["Cm_q_per_rad"])
    cm_de = float(stab["longitudinal"]["Cm_de_per_deg"]) * (180.0 / math.pi)  # per rad
    cl_de = float(stab["longitudinal"]["CL_de_per_deg"]) * (180.0 / math.pi)
    cl_max_to = float(a.get("cl_max_to", 1.8))
    cl_max_ld = float(a.get("cl_max_land", 2.0))
    mu_roll = float(a.get("mu_roll", 0.03))
    mu_brake = float(a.get("mu_brake", 0.35))

    # Max static thrust from BEMT (lbs) with linear velocity decay calibrated to BEMT climb thrust
    t_static_n = float(prop["static_thrust_N"])
    t_climb_n = float(prop["climb_cs"]["thrust_N"])
    v_cl_fps = (float(prop["climb_cs"]["v_kmh"]) / 3.6) * FT
    t_max_lbs = t_static_n * 0.224809
    t_cl_lbs = t_climb_n * 0.224809
    # Thrust factor table vs VTAS (ft/s)
    f_cl = max(0.35, min(0.95, t_cl_lbs / max(t_max_lbs, 1.0)))

    ac_dir = os.path.join(tmpdir, "aircraft", "dt_eval")
    eng_dir = os.path.join(tmpdir, "engine")
    os.makedirs(ac_dir, exist_ok=True)
    os.makedirs(eng_dir, exist_ok=True)

    # Turbine/electric thrust engine with exact BEMT thrust-vs-airspeed curve via JSBSim rocket/electric?
    # Simplest & 100% deterministic in JSBSim: <turbine_engine> or <rocket_engine> with <direct> thruster + throttle scaling!
    # Use <rocket_engine> with negligible fuel flow (isp=1e9) and exact <direct> thruster -> instant exact thrust = throttle * thrust_max!
    with open(os.path.join(eng_dir, "dt_motor.xml"), "w") as f:
        f.write(f"""<?xml version="1.0"?>
<rocket_engine name="dt_motor">
  <isp> 10000000.0 </isp>
  <maxthrottle> 1.0 </maxthrottle>
  <minthrottle> 0.0 </minthrottle>
  <slfuelflowmax unit="LBS/SEC"> 0.0001 </slfuelflowmax>
  <sloxiflowmax unit="LBS/SEC"> 0.0000 </sloxiflowmax>
</rocket_engine>
""")
    with open(os.path.join(eng_dir, "dt_direct.xml"), "w") as f:
        f.write("""<?xml version="1.0"?>
<direct name="dt_direct"/>
""")

    # Aircraft XML using aerodynamic external thrust scaling via <external_reactions> or throttle command
    # Actually even cleaner: JSBSim <external_reactions> force for BEMT thrust(V) gives exact zero-fuel-burn electric propulsion!
    cg_x_in = 100.0
    gear_z_in = -42.0
    ac_xml = f"""<?xml version="1.0"?>
<fdm_config name="dt_eval" version="2.0" release="PRODUCTION">
  <metrics>
    <wingarea unit="FT2"> {S_ft2:.2f} </wingarea>
    <wingspan unit="FT"> {b_ft:.2f} </wingspan>
    <chord unit="FT"> {c_ft:.2f} </chord>
    <htailarea unit="FT2"> {S_ft2 * 0.16:.2f} </htailarea>
    <htailarm unit="FT"> {0.45 * L_ft:.2f} </htailarm>
    <vtailarea unit="FT2"> {S_ft2 * 0.09:.2f} </vtailarea>
    <vtailarm unit="FT"> {0.45 * L_ft:.2f} </vtailarm>
    <location name="AERORP" unit="IN"> <x> {cg_x_in + 3.0:.1f} </x> <y> 0 </y> <z> 0 </z> </location>
    <location name="EYEPOINT" unit="IN"> <x> {cg_x_in - 15.0:.1f} </x> <y> 0 </y> <z> 20 </z> </location>
    <location name="VRP" unit="IN"> <x> {cg_x_in:.1f} </x> <y> 0 </y> <z> 0 </z> </location>
  </metrics>

  <mass_balance>
    <ixx unit="SLUG*FT2"> {ixx:.1f} </ixx>
    <iyy unit="SLUG*FT2"> {iyy:.1f} </iyy>
    <izz unit="SLUG*FT2"> {izz:.1f} </izz>
    <emptywt unit="LBS"> {M_lbs:.1f} </emptywt>
    <location name="CG" unit="IN"> <x> {cg_x_in:.1f} </x> <y> 0 </y> <z> 0 </z> </location>
  </mass_balance>

  <ground_reactions>
    <contact type="BOGEY" name="NOSE">
      <location unit="IN"> <x> {cg_x_in - 55.0:.1f} </x> <y> 0 </y> <z> {gear_z_in:.1f} </z> </location>
      <static_friction> {mu_brake:.3f} </static_friction>
      <dynamic_friction> {mu_brake:.3f} </dynamic_friction>
      <rolling_friction> {mu_roll:.3f} </rolling_friction>
      <spring_coeff unit="LBS/FT"> {M_lbs * 1.4:.1f} </spring_coeff>
      <damping_coeff unit="LBS/FT/SEC"> {M_lbs * 0.45:.1f} </damping_coeff>
      <max_steer unit="DEG"> 0 </max_steer>
      <brake_group> NONE </brake_group>
      <retractable> 0 </retractable>
    </contact>
    <contact type="BOGEY" name="LEFT_MAIN">
      <location unit="IN"> <x> {cg_x_in + 10.0:.1f} </x> <y> -42.0 </y> <z> {gear_z_in:.1f} </z> </location>
      <static_friction> {mu_brake:.3f} </static_friction>
      <dynamic_friction> {mu_brake:.3f} </dynamic_friction>
      <rolling_friction> {mu_roll:.3f} </rolling_friction>
      <spring_coeff unit="LBS/FT"> {M_lbs * 2.2:.1f} </spring_coeff>
      <damping_coeff unit="LBS/FT/SEC"> {M_lbs * 0.75:.1f} </damping_coeff>
      <max_steer unit="DEG"> 0 </max_steer>
      <brake_group> LEFT </brake_group>
      <retractable> 0 </retractable>
    </contact>
    <contact type="BOGEY" name="RIGHT_MAIN">
      <location unit="IN"> <x> {cg_x_in + 10.0:.1f} </x> <y> 42.0 </y> <z> {gear_z_in:.1f} </z> </location>
      <static_friction> {mu_brake:.3f} </static_friction>
      <dynamic_friction> {mu_brake:.3f} </dynamic_friction>
      <rolling_friction> {mu_roll:.3f} </rolling_friction>
      <spring_coeff unit="LBS/FT"> {M_lbs * 2.2:.1f} </spring_coeff>
      <damping_coeff unit="LBS/FT/SEC"> {M_lbs * 0.75:.1f} </damping_coeff>
      <max_steer unit="DEG"> 0 </max_steer>
      <brake_group> RIGHT </brake_group>
      <retractable> 0 </retractable>
    </contact>
  </ground_reactions>

  <external_reactions>
    <property value="0.0"> external_reactions/thrust-lbs </property>
    <force name="electric_prop" frame="BODY">
      <function> <property> external_reactions/thrust-lbs </property> </function>
      <location unit="IN"> <x> {cg_x_in - 60.0:.1f} </x> <y> 0 </y> <z> 0 </z> </location>
      <direction> <x> 1 </x> <y> 0 </y> <z> 0 </z> </direction>
    </force>
  </external_reactions>

  <flight_control name="FCS">
    <channel name="Pitch">
      <fcs_function name="fcs/elevator-pos-rad">
        <function>
          <product>
            <property> fcs/elevator-cmd-norm </property>
            <value> 0.35 </value>
          </product>
        </function>
      </fcs_function>
    </channel>
    <channel name="Flaps">
      <fcs_function name="fcs/flap-pos-norm">
        <function> <property> fcs/flap-cmd-norm </property> </function>
      </fcs_function>
    </channel>
  </flight_control>

  <aerodynamics>
    <function name="aero/cl_total">
      <min>
        <value> {cl_max_ld:.3f} </value>
        <sum>
          <value> 0.28 </value>
          <product> <value> {cl_a:.3f} </value> <property> aero/alpha-rad </property> </product>
          <product> <value> {max(0.45, cl_max_to - 1.20):.3f} </value> <property> fcs/flap-pos-norm </property> </product>
          <product> <value> {cl_de:.3f} </value> <property> fcs/elevator-pos-rad </property> </product>
        </sum>
      </min>
    </function>

    <axis name="LIFT">
      <function name="aero/force/Lift_total">
        <product>
          <property> aero/qbar-psf </property>
          <property> metrics/Sw-sqft </property>
          <property> aero/cl_total </property>
        </product>
      </function>
    </axis>

    <axis name="DRAG">
      <function name="aero/force/Drag_total">
        <product>
          <property> aero/qbar-psf </property>
          <property> metrics/Sw-sqft </property>
          <sum>
            <value> {cd0 + 0.008:.5f} </value>
            <product> <value> 0.025 </value> <property> fcs/flap-pos-norm </property> </product>
            <product> <value> {k_ind:.5f} </value> <property> aero/cl_total </property> <property> aero/cl_total </property> </product>
          </sum>
        </product>
      </function>
    </axis>

    <axis name="PITCH">
      <function name="aero/moment/Pitch_alpha">
        <product>
          <property> aero/qbar-psf </property>
          <property> metrics/Sw-sqft </property>
          <property> metrics/cbarw-ft </property>
          <sum>
            <value> -0.04 </value>
            <product> <value> {cm_a:.3f} </value> <property> aero/alpha-rad </property> </product>
            <product> <value> {cm_de:.3f} </value> <property> fcs/elevator-pos-rad </property> </product>
          </sum>
        </product>
      </function>
      <function name="aero/moment/Pitch_q">
        <product>
          <property> aero/qbar-psf </property>
          <property> metrics/Sw-sqft </property>
          <property> metrics/cbarw-ft </property>
          <property> aero/ci2vel </property>
          <value> {cm_q:.3f} </value>
          <property> velocities/q-aero-rad_sec </property>
        </product>
      </function>
    </axis>

    <axis name="ROLL">
      <function name="aero/moment/Roll_damp">
        <product>
          <property> aero/qbar-psf </property>
          <property> metrics/Sw-sqft </property>
          <property> metrics/bw-ft </property>
          <property> aero/bi2vel </property>
          <value> -0.55 </value>
          <property> velocities/p-aero-rad_sec </property>
        </product>
      </function>
    </axis>

    <axis name="YAW">
      <function name="aero/moment/Yaw_damp">
        <product>
          <property> aero/qbar-psf </property>
          <property> metrics/Sw-sqft </property>
          <property> metrics/bw-ft </property>
          <property> aero/bi2vel </property>
          <value> -0.10 </value>
          <property> velocities/r-aero-rad_sec </property>
        </product>
      </function>
    </axis>
  </aerodynamics>
</fdm_config>
"""
    with open(os.path.join(ac_dir, "dt_eval.xml"), "w") as f:
        f.write(ac_xml)
    return ac_dir, dict(t_max_lbs=t_max_lbs, f_cl=f_cl, v_cl_fps=v_cl_fps,
                        v_s0_fps=float(perf["vs0_kcas"]) * KT * FT,
                        v_s1_fps=float(perf["vs1_kcas"]) * KT * FT)


def cmd_flight_sim_6dof(payload: dict) -> dict:
    import jsbsim

    stab = w1.cmd_stability_avl(payload)
    prop = w1.cmd_propeller_map(payload)
    perf = payload["performance"]
    req = payload["requirements"]

    # Silence C++ JSBSim banner printed directly to OS fd 1 (stdout)
    saved_stdout_fd = os.dup(1)
    devnull_fd = os.open(os.devnull, os.O_WRONLY)
    os.dup2(devnull_fd, 1)
    os.close(devnull_fd)
    try:
        with tempfile.TemporaryDirectory() as tmpdir:
            _, meta = _build_jsbsim_xml(tmpdir, payload, stab, prop)
            t_max_lbs = meta["t_max_lbs"]
            f_cl = meta["f_cl"]
            v_cl_fps = max(meta["v_cl_fps"], 30.0)
            v_rot_fps = 1.05 * meta["v_s0_fps"]

            # --- Simulation 1: 6-DOF Takeoff ground roll -> rotation -> liftoff -> 15 m (49.21 ft) obstacle ---
            fdm = jsbsim.FGFDMExec(tmpdir)
            fdm.set_debug_level(0)
            fdm.load_model("dt_eval")
            fdm.set_dt(0.02)
            fdm["ic/h-agl-ft"] = 3.6
            fdm["ic/vt-fps"] = 0.5
            fdm["ic/psi-true-deg"] = 0.0
            fdm["ic/theta-deg"] = 0.0
            fdm["ic/phi-deg"] = 0.0
            fdm["fcs/flap-cmd-norm"] = 0.65
            fdm.run_ic()

            dist_ft = 0.0
            ground_roll_m = None
            to_15m_m = None
            v_liftoff_kt = None
            max_pitch_deg = 0.0
            max_alpha_deg = 0.0
            t_to_s = 0.0
            for _ in range(2500):  # up to 50 s
                vt = float(fdm["velocities/vt-fps"])
                h_agl = float(fdm["position/h-agl-ft"])
                theta = float(fdm["attitude/theta-deg"])
                alpha = float(fdm["aero/alpha-deg"])
                # BEMT thrust lapse with speed
                t_frac = max(0.30, 1.0 - (1.0 - f_cl) * (vt / v_cl_fps))
                fdm["external_reactions/thrust-lbs"] = t_max_lbs * t_frac
                # Closed-loop rotation (target 13 deg climb pitch -> alpha ~ 10 deg for V_2 = 1.2 V_S0)
                if vt >= v_rot_fps:
                    pitch_tgt = 13.5 if h_agl < 55.0 else 10.0
                    err_th = pitch_tgt - theta
                    q_deg = math.degrees(float(fdm["velocities/q-rad_sec"]))
                    elev = max(-0.95, min(0.5, -(0.12 * err_th - 0.035 * q_deg)))
                    fdm["fcs/elevator-cmd-norm"] = elev
                else:
                    fdm["fcs/elevator-cmd-norm"] = 0.0
                fdm.run()
                dist_ft += float(fdm["velocities/v-north-fps"]) * 0.02
                max_pitch_deg = max(max_pitch_deg, theta)
                if vt > 25.0:
                    max_alpha_deg = max(max_alpha_deg, alpha)
                if ground_roll_m is None and h_agl > 4.6:
                    ground_roll_m = dist_ft / FT
                    v_liftoff_kt = vt / (KT * FT)
                if h_agl >= 3.6 + 15.0 * FT:
                    to_15m_m = dist_ft / FT
                    t_to_s = float(fdm["simulation/sim-time-sec"])
                    break

            # --- Simulation 2: 6-DOF Touchdown & dry braking rollout from V_td = 1.12 V_S0 + 15 m approach ---
            fdm2 = jsbsim.FGFDMExec(tmpdir)
            fdm2.set_debug_level(0)
            fdm2.load_model("dt_eval")
            fdm2.set_dt(0.02)
            v_td_fps = 1.12 * meta["v_s0_fps"]
            fdm2["ic/h-agl-ft"] = 3.55
            fdm2["ic/vt-fps"] = v_td_fps
            fdm2["ic/psi-true-deg"] = 0.0
            fdm2["ic/theta-deg"] = 0.0
            fdm2["fcs/flap-cmd-norm"] = 1.0
            fdm2["external_reactions/thrust-lbs"] = 0.0
            fdm2.run_ic()
            fdm2["fcs/left-brake-cmd-norm"] = 0.85
            fdm2["fcs/right-brake-cmd-norm"] = 0.85
            fdm2["fcs/elevator-cmd-norm"] = 0.25

            roll_ld_ft = 0.0
            for _ in range(1500):
                fdm2["external_reactions/thrust-lbs"] = 0.0
                fdm2.run()
                vn = float(fdm2["velocities/v-north-fps"])
                if vn <= 1.0:
                    break
                roll_ld_ft += vn * 0.02
            ld_roll_m = roll_ld_ft / FT
            ld_air_m = 15.0 / math.tan(math.radians(4.0))
            ld_15m_m = ld_air_m + ld_roll_m
    finally:
        os.dup2(saved_stdout_fd, 1)
        os.close(saved_stdout_fd)

    eac_to = float(perf["takeoff_15m_m"])
    eac_ld = float(perf["landing_15m_m"])
    to_delta_pct = ((to_15m_m - eac_to) / max(eac_to, 1.0) * 100.0) if to_15m_m else None
    ld_delta_pct = (ld_15m_m - eac_ld) / max(eac_ld, 1.0) * 100.0
    flags = []
    if to_15m_m is None:
        flags.append("6-DOF JSBSim takeoff failed to clear 15 m obstacle within 50 s")
    elif to_15m_m > float(req.get("s_to50_max_m", 500.0)):
        flags.append(f"JSBSim 6-DOF takeoff ({to_15m_m:.1f} m) exceeds {float(req['s_to50_max_m']):.0f} m requirement")
    if to_delta_pct is not None and abs(to_delta_pct) > 15.0:
        flags.append(f"JSBSim 6-DOF takeoff ({to_15m_m:.1f} m) differs from eacsize empirical ({eac_to:.1f} m) by {to_delta_pct:+.1f}%")

    return dict(
        solver=f"JSBSim {jsbsim.__version__} 6-DOF Time-Domain FDM (VLM aero + BEMT thrust)",
        takeoff_6dof=dict(
            ground_roll_m=round(ground_roll_m, 1) if ground_roll_m else None,
            distance_15m_m=round(to_15m_m, 1) if to_15m_m else None,
            v_liftoff_kt=round(v_liftoff_kt, 1) if v_liftoff_kt else None,
            time_to_15m_s=round(t_to_s, 1) if to_15m_m else None,
            max_pitch_deg=round(max_pitch_deg, 1),
            max_alpha_deg=round(max_alpha_deg, 1),
            vs_eacsize_m=round(eac_to, 1),
            delta_vs_eacsize_pct=round(to_delta_pct, 1) if to_delta_pct is not None else None,
        ),
        landing_6dof=dict(
            air_distance_15m_m=round(ld_air_m, 1),
            braking_roll_m=round(ld_roll_m, 1),
            distance_15m_m=round(ld_15m_m, 1),
            vs_eacsize_m=round(eac_ld, 1),
            delta_vs_eacsize_pct=round(ld_delta_pct, 1),
        ),
        flags=flags,
    )


# ------------------------------------------------------------------------------------------------------------------
# 6. discrepancy_audit (MultiFidelityDiscrepancyAuditor: eacsize vs Wave 1+2 first-principles delta ledger)
# ------------------------------------------------------------------------------------------------------------------
def cmd_discrepancy_audit(payload: dict) -> dict:
    a = payload["assumptions"]
    s = payload["summary"]
    p = payload["performance"]

    af = w1.cmd_airfoil_polar(payload)
    aero = w1.cmd_wing_aero_3d(payload)
    stab = w1.cmd_stability_avl(payload)
    prop = w1.cmd_propeller_map(payload)
    hh = w1.cmd_hot_and_high(payload)
    hl = w2.cmd_high_lift_sizing(payload)
    wbx = w2.cmd_wing_box_sizing(payload)
    ess = w2.cmd_ess_packaging(payload)
    therm = w2.cmd_powertrain_thermal(payload)

    rows = []

    def add(item, eac_v, phys_v, unit, pct_delta, direction_note):
        sev = "CRITICAL" if abs(pct_delta) > 10.0 else "WARN" if abs(pct_delta) > 5.0 else "OK"
        rows.append(dict(item=item, eacsize=round(eac_v, 4), physics=round(phys_v, 4), unit=unit,
                         delta_pct=round(pct_delta, 1), severity=sev, note=direction_note))

    e_eac, e_vlm = float(s["oswald_e"]), float(aero["oswald_e_vlm"])
    add("Oswald factor e", e_eac, e_vlm, "-", (e_vlm / max(e_eac, 1e-3) - 1.0) * 100.0,
        "eacsize conservative" if e_vlm > e_eac else "eacsize optimistic")

    eta_eac, eta_bemt = float(a.get("eta_prop_cruise", 0.80)), float(prop["cruise"]["eta_prop"])
    add("Cruise prop efficiency", eta_eac, eta_bemt, "-", (eta_bemt / max(eta_eac, 1e-3) - 1.0) * 100.0,
        "eacsize conservative" if eta_bemt > eta_eac else "eacsize optimistic")

    cl_eac, cl_hl = float(a.get("cl_max_land", 2.0)), float(hl["selected"]["cl_max_land"])
    add("Landing CL_max (single-slotted)", cl_eac, cl_hl, "-", (cl_hl / max(cl_eac, 1e-3) - 1.0) * 100.0,
        "eacsize conservative" if cl_hl > cl_eac else "eacsize optimistic")

    w_eac, w_phys = float(wbx["mass_kg"]["eacsize_wing"]), float(wbx["mass_kg"]["total_physics"])
    if w_eac > 0:
        add("Wing structural mass", w_eac, w_phys, "kg", (w_phys / w_eac - 1.0) * 100.0,
            "eacsize conservative" if w_phys < w_eac else "eacsize under-predicts wing mass")

    ess_bk = float(ess["install_mass_kg"]["currently_booked"])
    ess_req = float(ess["install_mass_kg"]["total"])
    add("ESS 18g/DO-311A install mass", ess_bk, ess_req, "kg",
        100.0 if ess_bk < 1.0 else (ess_req / ess_bk - 1.0) * 100.0,
        f"{ess_req - ess_bk:.1f} kg unbooked in eacsize")

    cool_kg = float(therm["cooling_system_mass_kg"])
    add("Liquid cooling hardware mass", 0.0, cool_kg, "kg", 100.0, "unmodeled separately in eacsize")

    to_sl, to_hh = float(p["takeoff_15m_m"]), float(hh["takeoff_15m_m"] or 999.0)
    add("Hot-and-high 15m takeoff", to_sl, to_hh, "m", (to_hh / max(to_sl, 1.0) - 1.0) * 100.0,
        "SL ISA vs 1500m ISA+20C")

    bug_pen = float(af["cruise_bug_dirty"]["cd_penalty_pct"])
    add("Airfoil bug-dirty Cd penalty", 0.0, bug_pen, "%", bug_pen,
        "service insect contamination vs clean laminar credit")

    n_crit = sum(r["severity"] == "CRITICAL" for r in rows)
    return dict(
        solver="MultiFidelityDiscrepancyAuditor (eacsize vs Wave 1+2 physics)",
        summary=dict(total_checks=len(rows), critical_gt10pct=n_crit,
                     warn_5to10pct=sum(r["severity"] == "WARN" for r in rows),
                     ok_count=sum(r["severity"] == "OK" for r in rows)),
        discrepancies=rows,
        vlm_neutral_point_mac=stab["longitudinal"]["neutral_point_frac_mac"],
        flags=[f"{r['item']}: {r['delta_pct']:+.1f}% ({r['note']})" for r in rows if r["severity"] == "CRITICAL"],
    )


# ------------------------------------------------------------------------------------------------------------------
# 7. corner_stress_audit (CornerStressAndLedgerAudit: adverse-corner snowball + cross-ledger contradictions)
# ------------------------------------------------------------------------------------------------------------------
def cmd_corner_stress_audit(payload: dict) -> dict:
    eac_inp = payload["eac_input"]
    ass0 = eac_inp.get("assumptions", payload["assumptions"])
    m0 = float(payload["summary"]["mtom_kg"])
    ess = w2.cmd_ess_packaging(payload)
    imp_inst = float(ess["implied_battery_install_frac"])

    def _run_case(label: str, mut_fn) -> dict:
        c = copy.deepcopy(eac_inp)
        mut_fn(c)
        r = _run_eac(c)
        conv = bool(r["closure"].get("converged", False))
        m_v = float(r["summary"]["mtom_kg"]) if conv else None
        return dict(
            case=label, converged=conv,
            mtom_kg=round(m_v, 1) if m_v is not None else None,
            delta_kg=round(m_v - m0, 1) if m_v is not None else None,
            delta_pct=round((m_v / m0 - 1.0) * 100.0, 1) if m_v is not None else None,
            takeoff_15m_m=round(float(r["performance"]["takeoff_15m_m"]), 1) if conv else None,
            landing_15m_m=round(float(r["performance"]["landing_15m_m"]), 1) if conv else None,
        )

    oew0 = float(payload["summary"]["oew_excl_battery_kg"])
    pay0 = float(payload["summary"]["payload_kg"])
    oew_plus5 = round(0.05 * oew0, 2)
    corners = [
        _run_case("pack_wh_kg -10%", lambda c: c["assumptions"].__setitem__("pack_wh_kg", float(ass0["pack_wh_kg"]) * 0.90)),
        _run_case("drag +10% (misc_drag_frac +0.10)", lambda c: c["assumptions"].__setitem__("misc_drag_frac", float(ass0.get("misc_drag_frac", 0.05)) + 0.10)),
        _run_case(f"OEW +5% (+{oew_plus5:.1f} kg empty mass)", lambda c: c["inputs"].__setitem__("payload_override_kg", pay0 + oew_plus5)),
        _run_case(f"book ESS install frac ({imp_inst:.3f})", lambda c: c["assumptions"].__setitem__("battery_install_frac", imp_inst)),
        _run_case("simultaneous adverse corner (-10% Wh/kg, +10% drag, +5% OEW)", lambda c: (
            c["assumptions"].__setitem__("pack_wh_kg", float(ass0["pack_wh_kg"]) * 0.90),
            c["assumptions"].__setitem__("misc_drag_frac", float(ass0.get("misc_drag_frac", 0.05)) + 0.10),
            c["inputs"].__setitem__("payload_override_kg", pay0 + oew_plus5),
        )),
    ]

    # Automated cross-ledger contradiction detector
    contradictions = []
    p_wh = float(ass0.get("pack_wh_kg", 0.0))
    reg_wh = float(ass0.get("regression_pack_wh_kg", 170.0))
    if abs(p_wh - reg_wh) / max(reg_wh, 1.0) > 0.25:
        contradictions.append(f"pack_wh_kg ({p_wh:.1f}) contradicts regression_pack_wh_kg ({reg_wh:.1f}) by {(p_wh/reg_wh - 1)*100:+.0f}%")
    if float(ass0.get("battery_install_frac", 0.0)) < 0.05:
        contradictions.append(f"battery_install_frac={ass0.get('battery_install_frac', 0.0)} ignores {ess['install_mass_kg']['total']:.1f} kg of 18g/DO-311A hardware (implied {imp_inst:.3f})")
    if float(ass0.get("battery_bay_l", 0.0)) == 0.0:
        contradictions.append("battery_bay_l=0.0 disables kernel volumetric fit check")
    if abs(float(ass0.get("cont_power_frac", 0.867)) - float(payload["mission"].get("climb_power_frac", 0.867))) < 1e-3:
        contradictions.append("cont_power_frac equals climb_power_frac identically (back-solved pair, verify thermal basis)")
    if float(eac_inp.get("inputs", {}).get("oew_override_kg", 0.0)) > 0:
        contradictions.append("oew_override_kg > 0 bypasses airframe component mass build-up")

    sim_corner = corners[-1]
    flags = list(contradictions)
    if not sim_corner["converged"]:
        flags.append("CRITICAL: simultaneous adverse corner (-10% Wh/kg, +10% drag, +5% OEW) DIVERGES (closure failure)")
    elif (sim_corner["delta_pct"] or 0.0) > 35.0:
        flags.append(f"CRITICAL: simultaneous adverse corner snowballs MTOM by {sim_corner['delta_pct']:+.1f}% to {sim_corner['mtom_kg']} kg")

    return dict(
        solver="CornerStressAndLedgerAudit (simultaneous adverse-corner snowball + cross-ledger check)",
        baseline_mtom_kg=round(m0, 1),
        stress_corners=corners,
        ledger_contradictions=contradictions,
        flags=flags,
    )


# ------------------------------------------------------------------------------------------------------------------
# 8. correlated_priors (OpenTURNS Gaussian-copula correlated battery/powertrain priors & plausibility check)
# ------------------------------------------------------------------------------------------------------------------
def cmd_correlated_priors(payload: dict) -> dict:
    import openturns as ot

    a = payload["assumptions"]
    p = payload["performance"]

    pack_wh_cur = float(payload.get("pack_wh_kg") or a.get("pack_wh_kg", 262.5))
    c_rate_cur = float(payload.get("c_rate_max") or a.get("c_rate_max", 2.0))
    cell_wh_query = float(payload.get("cell_wh_kg") or (pack_wh_cur / 0.72))
    c2p_query = float(payload.get("c2p_frac") or (pack_wh_cur / max(cell_wh_query, 1.0)))
    cycles_query = float(payload.get("cycle_life_80pct") or 1000.0)

    # Aviation Li-ion 2026-2029 technology prior marginals:
    # X0: cell_wh_kg ~ Normal(290, 38) truncated [200, 420]
    # X1: c_rate_max ~ Normal(2.4, 0.7) truncated [1.0, 5.0]
    # X2: cycle_life ~ Normal(1100, 280) truncated [400, 2200]
    # X3: c2p_frac (DO-311A aviation pack) ~ Normal(0.70, 0.045) truncated [0.58, 0.80]
    ot.RandomGenerator.SetSeed(2026)
    marginals = [
        ot.TruncatedNormal(290.0, 38.0, 200.0, 420.0),
        ot.TruncatedNormal(2.4, 0.70, 1.0, 5.0),
        ot.TruncatedNormal(1100.0, 280.0, 400.0, 2200.0),
        ot.TruncatedNormal(0.70, 0.045, 0.58, 0.80),
    ]
    # Empirical negative trade-off correlations: higher Wh/kg -> lower max C-rate (-0.60) & fewer cycles (-0.55)
    R = ot.CorrelationMatrix(4)
    R[0, 1] = -0.60
    R[0, 2] = -0.55
    R[0, 3] = -0.25  # high-energy cells need heavier thermal-runaway containment
    R[1, 2] = 0.25
    copula = ot.NormalCopula(R)
    dist = ot.JointDistribution(marginals, copula) if hasattr(ot, "JointDistribution") else ot.ComposedDistribution(marginals, copula)
    sample = np.asarray(dist.getSample(4000), dtype=float)

    pack_wh_samp = sample[:, 0] * sample[:, 3]
    # Conditional distribution of c_rate_max and cycles given cell_wh_kg within +/-15 Wh/kg of query
    mask = np.abs(sample[:, 0] - cell_wh_query) <= 18.0
    if np.sum(mask) < 25:
        mask = np.argsort(np.abs(sample[:, 0] - cell_wh_query))[:60]
    c_cond = sample[mask, 1]
    cyc_cond = sample[mask, 2]
    c2p_cond = sample[mask, 3]
    pack_cond = pack_wh_samp[mask]

    # Joint Mahalanobis distance in standard normal copula space
    u_q = [float(m.computeCDF(val)) for m, val in zip(marginals, [cell_wh_query, c_rate_cur, cycles_query, c2p_query])]
    z_q = np.array([float(ot.Normal().computeQuantile(min(0.9999, max(0.0001, u)))[0]) for u in u_q])
    R_np = np.array([[R[i, j] for j in range(4)] for i in range(4)], dtype=float)
    maha_sq = float(z_q @ np.linalg.inv(R_np) @ z_q)
    # Chi-square(df=4) survival -> joint plausibility
    from scipy.stats import chi2
    joint_plaus_pct = float((1.0 - chi2.cdf(maha_sq, df=4)) * 100.0)

    flags = []
    if pack_wh_cur > float(np.percentile(pack_wh_samp, 90)):
        flags.append(f"pack_wh_kg ({pack_wh_cur:.1f} Wh/kg) exceeds P90 aviation prior ({np.percentile(pack_wh_samp, 90):.1f} Wh/kg); treat as next-gen/optimistic")
    if c_rate_cur > float(np.percentile(c_cond, 90)):
        flags.append(f"c_rate_max ({c_rate_cur:.2f}C) exceeds P90 conditional on {cell_wh_query:.0f} Wh/kg cells ({np.percentile(c_cond, 90):.2f}C)")
    if joint_plaus_pct < 5.0:
        flags.append(f"low joint plausibility ({joint_plaus_pct:.1f}%): incompatible brochure combination across Wh/kg, C-rate, cycle life, and c2p")

    return dict(
        solver=f"CorrelatedTechPriors (OpenTURNS {ot.__version__} Gaussian Copula, 4,000 samples)",
        evaluated_point=dict(cell_wh_kg=round(cell_wh_query, 1), c2p_frac=round(c2p_query, 3),
                             pack_wh_kg=round(pack_wh_cur, 1), c_rate_max=round(c_rate_cur, 2),
                             cycle_life_80pct=round(cycles_query, 0)),
        unconditional_pack_wh_kg=dict(
            p10=round(float(np.percentile(pack_wh_samp, 10)), 1),
            p50=round(float(np.percentile(pack_wh_samp, 50)), 1),
            p90=round(float(np.percentile(pack_wh_samp, 90)), 1),
        ),
        conditional_on_cell_wh_kg=dict(
            pack_wh_kg_p10_p50_p90=[round(float(np.percentile(pack_cond, q)), 1) for q in (10, 50, 90)],
            c_rate_max_p10_p50_p90=[round(float(np.percentile(c_cond, q)), 2) for q in (10, 50, 90)],
            cycle_life_p10_p50_p90=[round(float(np.percentile(cyc_cond, q)), 0) for q in (10, 50, 90)],
            c2p_frac_p10_p50_p90=[round(float(np.percentile(c2p_cond, q)), 3) for q in (10, 50, 90)],
        ),
        joint_mahalanobis_sq=round(maha_sq, 2),
        joint_plausibility_pct=round(joint_plaus_pct, 1),
        takeoff_c_rate_actual=round(float(p.get("c_rate_takeoff", 0.0)), 2),
        flags=flags,
    )


# ------------------------------------------------------------------------------------------------------------------
# 9. fleet_analog_query (Structured nearest-neighbor search over fleet_clusters.csv & electric_aircraft.json)
# ------------------------------------------------------------------------------------------------------------------
def cmd_fleet_analog_query(payload: dict) -> dict:
    s = payload["summary"]
    target_seats = int(payload.get("query_seats") or payload.get("seats", 2))
    target_mtom = float(payload.get("query_mtom_kg") or s["mtom_kg"])
    powertrain_filter = (payload.get("powertrain") or "").strip().lower()
    top_k = int(payload.get("top_k", 6))

    fleet_csv = os.path.join(REPO_DIR, "WeightEstimation", "data", "fleet", "fleet_clusters.csv")
    elec_json = os.path.join(REPO_DIR, "WPPestimation", "eacsize", "data", "electric_aircraft.json")

    def _f(v):
        try:
            return float(v)
        except (TypeError, ValueError):
            return None

    records = []
    if os.path.isfile(fleet_csv):
        with open(fleet_csv, encoding="utf-8") as f:
            for row in csv.DictReader(f):
                mtom = _f(row.get("mtow_kg"))
                seats = _f(row.get("seats"))
                if not mtom or not seats:
                    continue
                pt = (row.get("powertrain") or "").lower()
                if powertrain_filter and powertrain_filter not in pt:
                    continue
                oew = _f(row.get("empty_weight_kg"))
                d = math.hypot((mtom - target_mtom) / max(target_mtom, 200.0),
                               0.5 * (seats - target_seats) / max(target_seats, 1.0))
                if "electric" in pt:
                    d *= 0.80  # mild relevance boost for electric analogs
                records.append(dict(
                    source_db="fleet_clusters.csv",
                    name=row.get("type_name") or row.get("id"),
                    cluster=row.get("cluster_name"),
                    seats=int(seats),
                    powertrain=row.get("powertrain"),
                    material=row.get("material_primary"),
                    cert_basis=row.get("cert_expected"),
                    mtom_kg=round(mtom, 1),
                    empty_kg=round(oew, 1) if oew else None,
                    oew_mtom_ratio=round(oew / mtom, 3) if oew else None,
                    span_m=_f(row.get("span_m")),
                    aspect_ratio=_f(row.get("aspect_ratio")),
                    wing_loading_kgm2=_f(row.get("wing_loading_kg_m2")),
                    power_kw=_f(row.get("rated_power_kw_per_engine")),
                    battery_kwh=_f(row.get("battery_energy_kwh")),
                    distance=round(d, 3),
                    primary_sources=(row.get("primary_sources") or "")[:140],
                ))

    if os.path.isfile(elec_json) and (not powertrain_filter or "electric" in powertrain_filter):
        with open(elec_json, encoding="utf-8") as f:
            data = json.load(f)
        items = data.get("aircraft", data) if isinstance(data, dict) else data
        if isinstance(items, list):
            for ac in items:
                mtom = _f(ac.get("mtom_kg"))
                if not mtom:
                    continue
                seats = int(_f(ac.get("seats")) or 2)
                oew = _f(ac.get("oew_kg") or ac.get("airframe_kg"))
                d = math.hypot((mtom - target_mtom) / max(target_mtom, 200.0),
                               0.5 * (seats - target_seats) / max(target_seats, 1.0)) * 0.78
                records.append(dict(
                    source_db="electric_aircraft.json",
                    name=ac.get("name") or ac.get("id"),
                    cluster="Electric reference fleet",
                    seats=seats,
                    powertrain="battery_electric",
                    material=ac.get("material", "composite"),
                    cert_basis=ac.get("category", ""),
                    mtom_kg=round(mtom, 1),
                    empty_kg=round(oew, 1) if oew else None,
                    oew_mtom_ratio=round(oew / mtom, 3) if oew else None,
                    span_m=_f(ac.get("span_m")),
                    aspect_ratio=_f(ac.get("aspect_ratio")),
                    wing_loading_kgm2=_f(ac.get("wing_loading_kgm2")),
                    power_kw=_f(ac.get("power_kw")),
                    battery_kwh=_f(ac.get("battery_kwh")),
                    distance=round(d, 3),
                    primary_sources=str(ac.get("source") or ac.get("url") or "")[:140],
                ))

    records.sort(key=lambda r: r["distance"])
    # Deduplicate by lowercase name
    seen, out = set(), []
    for r in records:
        k = (r["name"] or "").strip().lower()
        if k and k not in seen:
            seen.add(k)
            out.append(r)
        if len(out) >= top_k:
            break

    return dict(
        solver="FleetAnalogQuery (fleet_clusters.csv + electric_aircraft.json)",
        query=dict(target_seats=target_seats, target_mtom_kg=round(target_mtom, 1),
                   powertrain_filter=powertrain_filter or "any"),
        total_candidates_scanned=len(records),
        nearest_analogs=out,
    )


COMMANDS = {
    "mfk_surrogate": cmd_mfk_surrogate,
    "coupled_p90_optimise": cmd_coupled_p90_optimise,
    "dep_slipstream": cmd_dep_slipstream,
    "aeroelastic_coupled": cmd_aeroelastic_coupled,
    "flight_sim_6dof": cmd_flight_sim_6dof,
    "discrepancy_audit": cmd_discrepancy_audit,
    "corner_stress_audit": cmd_corner_stress_audit,
    "correlated_priors": cmd_correlated_priors,
    "fleet_analog_query": cmd_fleet_analog_query,
}


def main():
    if len(sys.argv) < 2 or sys.argv[1] not in COMMANDS:
        sys.stderr.write(f"usage: wave3_solvers.py <{'|'.join(COMMANDS)}>\n")
        sys.exit(2)
    payload = json.loads(sys.stdin.read() or "{}")
    out = COMMANDS[sys.argv[1]](payload)
    sys.stdout.write("\n" + json.dumps(out) + "\n")


if __name__ == "__main__":
    main()
