"""Wave 2 first-principles electric-aircraft physics solvers for designteam.

Runs inside ``DesignTeam/.venv_physics`` via stdin/stdout JSON, keeping ``WPPestimation/eacsize``
strictly standard-library only.

Commands:
  battery_electrothermal  PyBaMM SPMe lumped-thermal mission + low-SOC go-around voltage sag & heat
  powertrain_thermal      CoolProp + 4-node transient stator/magnet/SiC-inverter/radiator hot-day climb
  propeller_acoustics     Gutin rotational + BPM broadband ICAO Annex 16 Ch. 10 300 m flyover noise (dBA)
  high_lift_sizing        NeuralFoil-anchored 2D->3D flap CL_max/CD0/Cm0 + Kuchemann-Weber cooling drag
  wing_box_sizing         1D composite/metal spar+D-box V-n/gust bending, torsion, buckling & flutter gate
  ess_packaging           3D tapered fuselage volume fit + 18 g forward crash rails & DO-311A containment
  fleet_ops_doc           Multi-mission + discrete-event daily turnaround/charging/swap & battery-life DOC
  compliance_matrix       Executable clause-by-clause cert rulebook (UL600/VLA/MOSAIC/FAR23/SC E-19)
"""
from __future__ import annotations
import json, math, os, sys
import numpy as np

# Allow importing shared helpers from wave1_solvers in the same directory
HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import wave1_solvers as w1  # noqa: E402

G = 9.80665
KT = 0.514444


# ------------------------------------------------------------------------------------------------------------------
# 1. battery_electrothermal (PyBaMM SPMe + lumped thermal over full sortie + low-SOC go-around)
# ------------------------------------------------------------------------------------------------------------------
def cmd_battery_electrothermal(payload: dict) -> dict:
    import pybamm

    pybamm.set_logging_level("ERROR")
    a = payload["assumptions"]
    msn = payload["mission"]
    summary = payload["summary"]
    perf = payload["performance"]
    m_res = payload.get("mission_results") or {}
    eta_elec = float(payload["design"].get("eta_elec", 0.88))

    e_nom_wh = max(float(summary["battery_kwh"]) * 1e3, 1000.0)
    soh = float(a.get("soh_eol", 0.80)) if payload.get("at_eol", True) else 1.0
    e_eff_wh = e_nom_wh * soh
    t_amb_c = float(payload.get("ambient_c", 30.0))

    p_inst_batt_w = float(summary["installed_power_kw"]) * 1e3 / max(eta_elec, 0.5)
    p_climb_batt_w = p_inst_batt_w * float(msn.get("climb_power_frac", 0.867))
    p_cruise_batt_w = float(perf.get("p_batt_cruise_kw", 25.0)) * 1e3
    p_taxi_batt_w = float(msn.get("taxi_kw_per_t", 5.0)) * float(summary["mtom_kg"])
    p_res_batt_w = float(m_res.get("e_reserve_kwh", 10.0)) * 1e3 / max(float(msn.get("reserve_min", 30.0)) / 60.0, 0.1)

    t_taxi_m = max(float(msn.get("taxi_min", 5.0)), 1.0)
    t_to_m = max(float(msn.get("takeoff_min", 1.0)), 0.5)
    t_cl_m = max(float(m_res.get("climb_time_min", 6.0)), 1.0)
    t_tot_h = float(m_res.get("time_cruise_h", 1.5))
    t_cr_m = max(t_tot_h * 60.0 - t_cl_m - 6.0, 10.0)
    t_res_m = max(float(msn.get("reserve_min", 30.0)), 5.0)
    t_ga_m = 1.0  # 1-min full-power balked-landing go-around after reserve

    # Scale sortie phases to cell C-rates relative to effective capacity (EoL or BoL)
    c_taxi = min(max(p_taxi_batt_w / e_eff_wh, 0.02), 1.0)
    c_to = min(max(p_inst_batt_w / e_eff_wh, 0.15), 5.0)
    c_cl = min(max(p_climb_batt_w / e_eff_wh, 0.10), 4.0)
    c_cr = min(max(p_cruise_batt_w / e_eff_wh, 0.08), 3.0)
    c_res = min(max(p_res_batt_w / e_eff_wh, 0.05), 2.5)
    # Cap cruise+reserve discharge duration to avoid exceeding 92% DoD before go-around so we measure true sag
    dod_target = float(a.get("dod", 0.90))
    ah_used_pre_cr = (c_taxi * t_taxi_m + c_to * t_to_m + c_cl * t_cl_m + c_res * t_res_m + c_to * t_ga_m) / 60.0
    max_cr_m = max(5.0, ((dod_target - ah_used_pre_cr) / max(c_cr, 0.05)) * 60.0)
    t_cr_sim_m = min(t_cr_m, max_cr_m)

    model = pybamm.lithium_ion.SPMe({"thermal": "lumped"})
    params = pybamm.ParameterValues("Chen2020")
    params.update({
        "Ambient temperature [K]": 273.15 + t_amb_c,
        "Initial temperature [K]": 273.15 + t_amb_c,
        "Total heat transfer coefficient [W.m-2.K-1]": 25.0,  # active aviation cold-plate cooling
    })

    steps = [
        f"Discharge at {c_taxi:.4f}C for {t_taxi_m:.2f} minutes",
        f"Discharge at {c_to:.4f}C for {t_to_m:.2f} minutes",
        f"Discharge at {c_cl:.4f}C for {t_cl_m:.2f} minutes",
        f"Discharge at {c_cr:.4f}C for {t_cr_sim_m:.2f} minutes",
        f"Discharge at {c_res:.4f}C for {t_res_m:.2f} minutes",
        f"Discharge at {c_to:.4f}C for {t_ga_m:.2f} minutes or until 2.5 V",
    ]
    exp = pybamm.Experiment(steps, period="30 seconds")
    sim = pybamm.Simulation(model, parameter_values=params, experiment=exp,
                            solver=pybamm.CasadiSolver(mode="fast"))
    sol = sim.solve(initial_soc=0.98)

    # Extract per-step telemetry safely (PyBaMM stops early if lower voltage cutoff hits)
    v_all = np.asarray(sol["Voltage [V]"].entries, dtype=float)
    t_all = np.asarray(sol["Time [s]"].entries, dtype=float)
    temp_k = np.asarray(sol["Cell temperature [K]"].entries, dtype=float)
    q_tot_w_m3 = np.asarray(sol["Volume-averaged total heating [W.m-3]"].entries, dtype=float)

    cell_cap_ah = float(params["Nominal cell capacity [A.h]"])
    v_nom_cell = 3.63
    cell_e_wh = cell_cap_ah * v_nom_cell
    n_cells_equiv = e_eff_wh / max(cell_e_wh, 1.0)
    # 21700 cylindrical cell volume ~ 2.42e-5 m^3
    cell_vol_m3 = math.pi * (0.0105 ** 2) * 0.070

    t_to_end = (t_taxi_m + t_to_m) * 60.0
    t_cl_end = t_to_end + t_cl_m * 60.0
    t_cr_end = t_cl_end + t_cr_sim_m * 60.0
    t_res_end = t_cr_end + t_res_m * 60.0

    def _slice_min(arr, t0, t1):
        m = (t_all >= t0 - 1.0) & (t_all <= t1 + 1.0)
        return float(np.min(arr[m])) if np.any(m) else float(arr[-1])

    def _slice_mean(arr, t0, t1):
        m = (t_all >= t0 - 1.0) & (t_all <= t1 + 1.0)
        return float(np.mean(arr[m])) if np.any(m) else float(arr[-1])

    v_start = float(v_all[0])
    v_min_to = _slice_min(v_all, t_taxi_m * 60.0, t_to_end)
    v_min_cr = _slice_min(v_all, t_cl_end, t_cr_end)
    v_min_ga = float(v_all[-1]) if t_all[-1] < t_res_end else _slice_min(v_all, t_res_end, t_all[-1])
    completed_all_steps = len(sol.sub_solutions) == len(steps) and t_all[-1] >= (t_res_end + 0.8 * t_ga_m * 60.0)
    go_around_pass = bool(completed_all_steps and v_min_ga >= 2.80)

    sag_to_pct = (v_start - v_min_to) / max(v_start, 1.0) * 100.0
    sag_ga_pct = (v_nom_cell - v_min_ga) / v_nom_cell * 100.0
    t_peak_c = float(np.max(temp_k)) - 273.15
    t_rise_c = t_peak_c - t_amb_c

    pack_heat_peak_kw = float(np.max(q_tot_w_m3)) * cell_vol_m3 * n_cells_equiv / 1e3
    pack_heat_cruise_kw = max(0.0, _slice_mean(q_tot_w_m3, t_cl_end, t_cr_end)) * cell_vol_m3 * n_cells_equiv / 1e3

    # Cooldown time estimate after sortie before 1C charging (cool to <= 35 C)
    cooldown_min = max(0.0, (t_peak_c - 35.0) * 1.4)
    # Cycle-life derating estimate (NMC811 baseline 1,200 cycles at 0.5C/25C, penalized by high C-rate & peak T)
    c_pen = 1.0 + 0.35 * max(c_to - 1.5, 0.0)
    t_pen = math.exp(0.035 * max(t_peak_c - 35.0, 0.0))
    est_cycles_80pct = round(1200.0 / (c_pen * t_pen), 0)

    flags = []
    if not go_around_pass:
        flags.append(f"FAIL: cell voltage hits cutoff ({v_min_ga:.2f} V < 2.80 V) during end-of-sortie balked-landing go-around at EoL")
    if t_peak_c > 55.0:
        flags.append(f"cell peak temperature {t_peak_c:.1f} C exceeds 55 C aviation thermal limit; active pack cooling required")
    if sag_to_pct > 12.0:
        flags.append(f"takeoff voltage sag {sag_to_pct:.1f}% > 12%; verify inverter minimum DC bus voltage")
    if est_cycles_80pct < 800:
        flags.append(f"estimated pack cycle life ({est_cycles_80pct:.0f} EFC) below 800-cycle commercial target")

    return dict(
        solver="PyBaMM SPMe (Chen2020 NMC811 + lumped thermal)",
        evaluated_at="EoL (SoH=" + f"{soh:.2f})" if soh < 0.99 else "BoL",
        ambient_c=t_amb_c,
        c_rates=dict(takeoff=round(c_to, 3), climb=round(c_cl, 3), cruise=round(c_cr, 3), reserve=round(c_res, 3)),
        voltage_v=dict(start=round(v_start, 3), min_takeoff=round(v_min_to, 3),
                       min_cruise=round(v_min_cr, 3), min_go_around=round(v_min_ga, 3)),
        voltage_sag_pct=dict(takeoff=round(sag_to_pct, 1), go_around_vs_nom=round(sag_ga_pct, 1)),
        go_around_cutoff_pass=go_around_pass,
        thermal=dict(t_cell_peak_c=round(t_peak_c, 1), t_cell_rise_c=round(t_rise_c, 1),
                     pack_heat_peak_kw=round(pack_heat_peak_kw, 2),
                     pack_heat_cruise_kw=round(pack_heat_cruise_kw, 2),
                     post_sortie_cooldown_min=round(cooldown_min, 1)),
        est_cycle_life_to_80pct_soh=est_cycles_80pct,
        flags=flags,
    )


# ------------------------------------------------------------------------------------------------------------------
# 2. powertrain_thermal (CoolProp + 4-node transient motor/inverter/coolant hot-day climb thermal network)
# ------------------------------------------------------------------------------------------------------------------
def cmd_powertrain_thermal(payload: dict) -> dict:
    from CoolProp.CoolProp import PropsSI

    a = payload["assumptions"]
    msn = payload["mission"]
    summary = payload["summary"]
    perf = payload["performance"]
    m_res = payload.get("mission_results") or {}

    isa_delta_c = float(payload.get("isa_delta_c", 20.0))
    elev_m = float(payload.get("elevation_m", 0.0))
    h_cr_m = float(msn.get("h_cruise_m", 1500.0))
    p_inst_w = float(summary["installed_power_kw"]) * 1e3
    cont_frac = float(a.get("cont_power_frac", 0.867))
    p_cont_w = p_inst_w * cont_frac
    eta_m = float(a.get("eta_motor", 0.95))
    eta_inv = float(a.get("eta_inverter", 0.98))

    # Thermophysical properties via CoolProp (50/50 glycol-water coolant at 60 C + hot-day climb air)
    rho_cool = float(PropsSI("D", "T", 333.15, "P", 150000.0, "INCOMP::MEG[0.5]"))
    cp_cool = float(PropsSI("C", "T", 333.15, "P", 150000.0, "INCOMP::MEG[0.5]"))
    rho_air_cl, T_air_k, _, _ = w1._isa_hot(0.5 * (elev_m + h_cr_m), isa_delta_c)
    cp_air = float(PropsSI("C", "T", T_air_k, "P", 101325.0 * (rho_air_cl / 1.225), "Air"))
    t_amb_c = T_air_k - 273.15

    # Component thermal masses (J/K) scaled with installed power (3.5 kW/kg bare motor, 10 kW/kg SiC inverter)
    m_motor_kg = p_inst_w / 1e3 / 3.5
    m_inv_kg = p_inst_w / 1e3 / 10.0
    c_wind = max(0.35 * m_motor_kg * 390.0, 2000.0)     # copper winding
    c_mag = max(0.45 * m_motor_kg * 460.0, 2500.0)      # rotor + magnets + steel
    c_junc = max(0.15 * m_inv_kg * 700.0, 350.0)        # SiC power module + baseplate
    m_cool_kg = max(0.035 * (p_inst_w / 1e3), 2.5)
    c_cool = m_cool_kg * cp_cool

    # Heat rejection losses at full takeoff, continuous climb, and cruise
    def _losses(p_shaft_w):
        p_in_m = p_shaft_w / max(eta_m, 0.7)
        q_m = p_in_m - p_shaft_w
        p_in_inv = p_in_m / max(eta_inv, 0.8)
        q_inv = p_in_inv - p_in_m
        return 0.65 * q_m, 0.35 * q_m, q_inv            # stator copper, rotor/iron, SiC inverter

    q_w_to, q_m_to, q_i_to = _losses(p_inst_w)
    q_w_cl, q_m_cl, q_i_cl = _losses(p_cont_w)
    p_cr_shaft = float(perf.get("p_batt_cruise_kw", 25.0)) * 1e3 * float(payload["design"].get("eta_elec", 0.88))
    q_w_cr, q_m_cr, q_i_cr = _losses(p_cr_shaft)

    q_reject_cl_w = q_w_cl + q_m_cl + q_i_cl
    q_reject_cr_w = q_w_cr + q_m_cr + q_i_cr
    q_reject_to_w = q_w_to + q_m_to + q_i_to

    # Thermal conductances (W/K) for liquid-cooled aviation PMSM + SiC cold plate
    # Sized for ~75% continuous rating at ISA+20C; raising cont_power_frac pushes temperatures past limits!
    p_ref_kw = max(p_inst_w / 1e3, 30.0)
    g_w_cool = 1.65 * p_ref_kw        # stator-to-jacket conductance (W/K)
    g_m_w = 0.45 * p_ref_kw           # rotor-to-stator airgap conductance (W/K)
    g_m_cool = 0.55 * p_ref_kw        # rotor-to-coolant/housing conductance (W/K)
    g_i_cool = 0.90 * p_ref_kw        # SiC junction-to-coldplate conductance (W/K)

    # Ducted liquid-to-air radiator sized for reference 0.80 continuous power at climb V_cl, deltaT_cool_air = 35 K
    v_cl = max(float(perf.get("v_mp_kmh", 130.0)) / 3.6, 32.0)
    q_rad_design = (p_inst_w * 0.80) * ((1.0 / (eta_m * eta_inv)) - 1.0)
    ua_rad_cl = q_rad_design / 35.0   # W/K at climb airspeed
    # Core face area (typical compact aviation brazed-aluminum core: ~38 kW/m^2 at 35 K dT & 35 m/s)
    rad_area_m2 = q_rad_design / max(38000.0 * (rho_air_cl / 1.225) * (v_cl / 35.0) ** 0.6, 8000.0)
    rad_mass_kg = max(18.0 * rad_area_m2, 1.8)          # radiator + shroud + pump + hoses
    cooling_sys_kg = rad_mass_kg + m_cool_kg + 1.2      # pump + lines

    # Integrate 4-node ODE: 60 s takeoff + climb (min 600 s hot-day climb soak) + 300 s cruise
    t_cl_s = max(float(m_res.get("climb_time_min", 10.0)) * 60.0, 600.0)
    t_end = 60.0 + t_cl_s + 300.0
    dt = 2.0
    Tw = Tm = Ti = Tc = t_amb_c + 10.0
    peaks = dict(w=Tw, m=Tm, i=Ti, c=Tc)
    t = 0.0
    while t <= t_end:
        if t < 60.0:
            qw, qm, qi = q_w_to, q_m_to, q_i_to
            ua = ua_rad_cl * 0.85     # slower airspeed during takeoff roll
        elif t < 60.0 + t_cl_s:
            qw, qm, qi = q_w_cl, q_m_cl, q_i_cl
            ua = ua_rad_cl
        else:
            qw, qm, qi = q_w_cr, q_m_cr, q_i_cr
            ua = ua_rad_cl * 1.25     # higher cruise airspeed
        dTw = (qw + g_m_w * (Tm - Tw) - g_w_cool * (Tw - Tc)) / c_wind
        dTm = (qm - g_m_w * (Tm - Tw) - g_m_cool * (Tm - Tc)) / c_mag
        dTi = (qi - g_i_cool * (Ti - Tc)) / c_junc
        dTc = (g_w_cool * (Tw - Tc) + g_m_cool * (Tm - Tc) + g_i_cool * (Ti - Tc) - ua * (Tc - t_amb_c)) / c_cool
        Tw += dTw * dt
        Tm += dTm * dt
        Ti += dTi * dt
        Tc += dTc * dt
        peaks["w"] = max(peaks["w"], Tw)
        peaks["m"] = max(peaks["m"], Tm)
        peaks["i"] = max(peaks["i"], Ti)
        peaks["c"] = max(peaks["c"], Tc)
        t += dt

    lim_w, lim_m, lim_i, lim_c = 155.0, 120.0, 150.0, 95.0
    thermal_pass = (peaks["w"] <= lim_w and peaks["m"] <= lim_m and peaks["i"] <= lim_i and peaks["c"] <= lim_c)

    # Steady-state sustainable cont_power_frac at climb T_amb (governed by magnet 120 C & coolant 95 C)
    q_max_cool = ua_rad_cl * max(lim_c - t_amb_c, 15.0)
    loss_per_w = (1.0 / (eta_m * eta_inv)) - 1.0
    max_cont_frac = min(1.0, (q_max_cool / max(loss_per_w, 1e-4)) / max(p_inst_w, 1.0))

    flags = []
    if peaks["w"] > lim_w:
        flags.append(f"stator winding peak {peaks['w']:.1f} C > {lim_w} C Class-F/H limit")
    if peaks["m"] > lim_m:
        flags.append(f"rotor magnet peak {peaks['m']:.1f} C > {lim_m} C demagnetisation limit")
    if peaks["i"] > lim_i:
        flags.append(f"SiC inverter junction peak {peaks['i']:.1f} C > {lim_i} C limit")
    if peaks["c"] > lim_c:
        flags.append(f"coolant peak {peaks['c']:.1f} C > {lim_c} C boiling/pressurisation margin")
    if cont_frac > max_cont_frac + 0.02:
        flags.append(f"cont_power_frac ({cont_frac:.3f}) exceeds hot-day steady thermal limit ({max_cont_frac:.3f})")

    return dict(
        solver="MotorInverterThermalTransient (CoolProp MEG50 + 4-node ODE)",
        condition=dict(isa_delta_c=isa_delta_c, climb_ambient_c=round(t_amb_c, 1),
                       coolant_cp_j_kgk=round(cp_cool, 1), coolant_rho_kg_m3=round(rho_cool, 1),
                       air_cp_j_kgk=round(cp_air, 1)),
        peak_temperatures_c=dict(winding=round(peaks["w"], 1), magnet=round(peaks["m"], 1),
                                 inverter_junction=round(peaks["i"], 1), coolant=round(peaks["c"], 1)),
        limits_c=dict(winding=lim_w, magnet=lim_m, inverter_junction=lim_i, coolant=lim_c),
        thermal_pass=thermal_pass,
        heat_rejection_kw=dict(takeoff=round(q_reject_to_w / 1e3, 2), climb=round(q_reject_cl_w / 1e3, 2),
                               cruise=round(q_reject_cr_w / 1e3, 2)),
        radiator_face_area_m2=round(rad_area_m2, 3),
        cooling_system_mass_kg=round(cooling_sys_kg, 2),
        cont_power_frac_configured=round(cont_frac, 3),
        max_sustainable_cont_power_frac=round(max_cont_frac, 3),
        flags=flags,
    )


# ------------------------------------------------------------------------------------------------------------------
# 3. propeller_acoustics (Gutin rotational + BPM broadband ICAO Annex 16 Ch. 10 300 m flyover noise)
# ------------------------------------------------------------------------------------------------------------------
def cmd_propeller_acoustics(payload: dict) -> dict:
    from scipy.special import jv

    prop = w1.cmd_propeller_map(payload)
    summary = payload["summary"]
    mtom = float(summary["mtom_kg"])
    D = float(prop["prop_diameter_m"])
    B = int(prop["blades"])
    rpm = float(prop["rpm_takeoff_climb"])
    omega = rpm * 2.0 * math.pi / 60.0
    T_N = float(prop["climb_cs"]["thrust_N"])
    v_cl = float(prop["climb_cs"]["v_kmh"]) / 3.6
    eta_cl = max(float(prop["climb_cs"]["eta_prop"]), 0.4)
    P_w = T_N * v_cl / eta_cl
    Q_Nm = P_w / max(omega, 1.0)

    rho0, _, a0, _ = w1._isa_hot(0.0)
    R = 0.5 * D
    r_eff = 0.78 * R
    m_tip_rot = (omega * R) / a0
    m_eff = (omega * r_eff) / a0
    m_hel = float(prop["climb_cs"]["m_tip"])
    dist_m = 300.0            # ICAO Annex 16 Chapter 10 reference flyover height
    theta = math.radians(105.0)  # peak acoustic directivity slightly aft of propeller plane

    # Gutin rotational loading noise summed over harmonics m = 1..5
    p_ref = 20e-6
    p_sq_rot = 0.0
    for m in range(1, 6):
        f_hz = m * B * (rpm / 60.0)
        k_w = (2.0 * math.pi * f_hz) / a0
        arg = m * B * m_eff * math.sin(theta)
        bess = float(jv(m * B, arg))
        term = abs(T_N * math.cos(theta) - (Q_Nm / (r_eff * max(m_eff, 0.1))))
        p_rms_m = (k_w / (2.0 * math.sqrt(2.0) * math.pi * dist_m)) * term * abs(bess)
        # Simple IEC A-weighting adjustment at harmonic frequency f_hz
        a_wt_db = _a_weight_db(f_hz)
        p_sq_rot += (p_rms_m ** 2) * (10.0 ** (a_wt_db / 10.0))
    spl_rot_dba = 10.0 * math.log10(max(p_sq_rot / (p_ref ** 2), 1.0))

    # BPM-style turbulent-boundary-layer trailing-edge broadband noise scaling
    # Reference calibrated to light-GA propellers: ~64 dBA at V_tip=200 m/s, S_blade=0.18 m^2, 300 m
    v_tip = math.hypot(v_cl, omega * R)
    s_blades = B * (0.068 * D) * (0.80 * R)
    spl_bb_dba = 64.0 + 50.0 * math.log10(max(v_tip / 200.0, 0.2)) \
        + 10.0 * math.log10(max(s_blades / 0.18, 0.1)) \
        - 20.0 * math.log10(dist_m / 300.0)

    spl_total_dba = 10.0 * math.log10(10.0 ** (spl_rot_dba / 10.0) + 10.0 ** (spl_bb_dba / 10.0))

    # ICAO Annex 16 Ch. 10 (light propeller aircraft <= 8,618 kg): 76 dBA <= 600 kg, up to 88 dBA at 1,500 kg
    if mtom <= 600.0:
        icao_lim = 76.0
    elif mtom <= 1500.0:
        icao_lim = 76.0 + (88.0 - 76.0) * math.log10(mtom / 600.0) / math.log10(1500.0 / 600.0)
    else:
        icao_lim = 88.0
    margin = icao_lim - spl_total_dba

    flags = []
    if margin < 0.0:
        flags.append(f"exceeds ICAO Annex 16 Ch. 10 noise limit ({spl_total_dba:.1f} > {icao_lim:.1f} dBA); cut RPM or add blades")
    elif margin < 4.0:
        flags.append(f"thin acoustic margin ({margin:.1f} dBA) vs ICAO Ch. 10; sensitive to tip Mach ({m_hel:.3f})")

    return dict(
        solver="PropellerAcousticEstimator (Gutin rotational + BPM broadband, 300 m flyover)",
        flyover_distance_m=dist_m,
        rpm_climb=rpm,
        blades=B,
        helical_tip_mach=m_hel,
        spl_rotational_dba=round(spl_rot_dba, 1),
        spl_broadband_dba=round(spl_bb_dba, 1),
        spl_total_dba=round(spl_total_dba, 1),
        icao_ch10_limit_dba=round(icao_lim, 1),
        margin_dba=round(margin, 1),
        icao_pass=margin >= 0.0,
        flags=flags,
    )


def _a_weight_db(f: float) -> float:
    f = max(f, 20.0)
    f2 = f * f
    ra = (12194.0 ** 2 * f2 ** 2) / (
        (f2 + 20.6 ** 2) * math.sqrt((f2 + 107.7 ** 2) * (f2 + 737.9 ** 2)) * (f2 + 12194.0 ** 2)
    )
    return 20.0 * math.log10(max(ra, 1e-6)) + 2.0


# ------------------------------------------------------------------------------------------------------------------
# 4. high_lift_sizing (NeuralFoil-anchored 2D->3D flap CL_max/CD0/Cm0 + Kuchemann-Weber cooling drag)
# ------------------------------------------------------------------------------------------------------------------
def cmd_high_lift_sizing(payload: dict) -> dict:
    af_res = w1.cmd_airfoil_polar(payload)
    th_res = cmd_powertrain_thermal(payload)

    g = payload["geometry"]
    a = payload["assumptions"]
    msn = payload["mission"]
    summary = payload["summary"]

    flap_type = str(payload.get("flap_type", "single_slotted")).lower()
    cf_c = float(payload.get("flap_chord_frac", 0.25))
    bf_b = float(payload.get("flapped_span_frac", 0.58))  # leaves room for fuselage + outboard ailerons

    cl_max_2d_clean = float(af_res["stall"]["cl_max_2d_clean"])
    cl_max_3d_clean = 0.90 * cl_max_2d_clean

    # Flapped wing area fraction S_wf / S for tapered wing (inboard 0.12 -> 0.12 + bf_b)
    lam = float(g["taper"])
    eta0 = 0.12
    eta1 = min(0.75, eta0 + bf_b)
    # Integral of c(eta)/c_root from eta0 to eta1 divided by integral 0..1 (= (1+lam)/2)
    def _area_frac(e0, e1):
        i_seg = (e1 - e0) - 0.5 * (1.0 - lam) * (e1 * e1 - e0 * e0)
        return i_seg / (0.5 * (1.0 + lam))
    swf_s = _area_frac(eta0, eta1)

    # Raymer/Roskam 2D dCl_max per flap type at typical takeoff (15 deg) and landing (35 deg) deflections
    FLAP_DB = {
        "plain":          dict(dcl_to=0.35, dcl_land=0.75, dcd0_to=0.010, dcd0_land=0.045, dcm_per_dcl=-0.22),
        "single_slotted": dict(dcl_to=0.55, dcl_land=1.15, dcd0_to=0.012, dcd0_land=0.055, dcm_per_dcl=-0.25),
        "fowler":         dict(dcl_to=0.75, dcl_land=1.50, dcd0_to=0.014, dcd0_land=0.065, dcm_per_dcl=-0.30),
    }
    chord_scale = (cf_c / 0.25) ** 0.45

    def _eval_flap(kind):
        db = FLAP_DB[kind]
        dcl_to_3d = 0.92 * db["dcl_to"] * chord_scale * swf_s
        dcl_ld_3d = 0.92 * db["dcl_land"] * chord_scale * swf_s
        return dict(
            cl_max_clean=round(cl_max_3d_clean, 3),
            cl_max_to=round(cl_max_3d_clean + dcl_to_3d, 3),
            cl_max_land=round(cl_max_3d_clean + dcl_ld_3d, 3),
            dcd0_flap_to=round(db["dcd0_to"] * swf_s, 4),
            dcd0_flap_land=round(db["dcd0_land"] * swf_s, 4),
            dcm0_flap_land=round(db["dcm_per_dcl"] * dcl_ld_3d, 4),
        )

    selected = _eval_flap(flap_type if flap_type in FLAP_DB else "single_slotted")
    options = {k: _eval_flap(k) for k in FLAP_DB}

    # Kuchemann-Weber cooling momentum drag at cruise driven by actual powertrain + pack waste heat
    v_cr = float(msn["v_cruise_kmh"]) / 3.6
    rho_cr, T_cr, _, _ = w1._isa_hot(float(msn["h_cruise_m"]))
    q_cr_dyn = 0.5 * rho_cr * v_cr * v_cr
    S = float(g["S"])
    q_heat_cr_w = float(th_res["heat_rejection_kw"]["cruise"]) * 1e3 * 1.35  # +35% for pack cruise I^2R heat
    # Mass flow needed for deltaT_air = 20 K through radiator; duct pressure-loss factor k_duct ~ 1.8 -> momentum drag
    m_dot_air = q_heat_cr_w / (1005.0 * 20.0)
    # Drag = m_dot * (V_cr - V_exit); with exit/free-stream velocity ratio ~0.78 -> dV = 0.22 * V_cr
    drag_cool_n = m_dot_air * (0.22 * v_cr)
    dcd0_cool = drag_cool_n / max(q_cr_dyn * S, 1.0)
    cd0_eac = float(summary["cd0"])

    eac_cl_to = float(a.get("cl_max_to", 1.8))
    eac_cl_ld = float(a.get("cl_max_land", 2.0))
    flags = []
    if selected["cl_max_land"] < eac_cl_ld - 0.08:
        flags.append(f"{flap_type} flap gives unblown CL_max_land={selected['cl_max_land']:.2f} < eacsize {eac_cl_ld:.2f}; need Fowler flap or larger flapped span")
    if selected["cl_max_to"] < eac_cl_to - 0.08:
        flags.append(f"{flap_type} flap gives CL_max_to={selected['cl_max_to']:.2f} < eacsize {eac_cl_to:.2f}")
    if dcd0_cool / max(cd0_eac, 1e-4) > 0.03:
        flags.append(f"unmodeled cooling drag adds +{dcd0_cool*1e4:.1f} counts ({dcd0_cool/cd0_eac*100:.1f}% of C_D0)")

    return dict(
        solver="HighLiftFlapModel (NeuralFoil + ESDU/Raymer 3D) + CoolingDragEstimator",
        flap_type=flap_type,
        flapped_area_frac=round(swf_s, 3),
        selected=selected,
        flap_options=options,
        cooling_drag=dict(cruise_heat_kw=round(q_heat_cr_w / 1e3, 2), delta_cd0_cooling=round(dcd0_cool, 5),
                          cooling_drag_counts=round(dcd0_cool * 1e4, 2),
                          pct_of_eacsize_cd0=round(dcd0_cool / max(cd0_eac, 1e-5) * 100.0, 2)),
        vs_eacsize=dict(cl_max_clean=float(a.get("cl_max_clean", 1.6)), cl_max_to=eac_cl_to, cl_max_land=eac_cl_ld,
                        delta_cl_max_land=round(selected["cl_max_land"] - eac_cl_ld, 3)),
        flags=flags,
    )


# ------------------------------------------------------------------------------------------------------------------
# 5. wing_box_sizing (1D Composite/Metal Spar + D-Box Bending/Torsion/Buckling + Aeroelastic Flutter Gate)
# ------------------------------------------------------------------------------------------------------------------
def cmd_wing_box_sizing(payload: dict) -> dict:
    g = payload["geometry"]
    a = payload["assumptions"]
    summary = payload["summary"]
    material = str(payload.get("material", "composite_carbon")).lower()

    M = float(summary["mtom_kg"])
    W = M * G
    S = float(g["S"])
    b = float(g["b"])
    AR = float(g["AR"])
    lam = float(g["taper"])
    t_c = float(g["t_c"])
    c_root = float(g["c_root"])
    mac = float(g["mac"])
    semi = 0.5 * b

    # Governing ultimate load factor: max(ledger n_ult, 6.0 g ASTM F2245 / 5.7 g FAR 23)
    n_ult = max(float(a.get("n_ult", 5.7)), 6.0)
    n_lim = n_ult / 1.5
    v_cr_kt = float(payload["mission"]["v_cruise_kmh"]) / 1.852
    ws_psf = (M / S) * 0.204816
    vc_min_kt = 33.0 * math.sqrt(ws_psf)               # FAR 23.335(a) V_C,min
    vc_kt = max(v_cr_kt, vc_min_kt)
    vd_kt = 1.40 * vc_kt
    vd_ms = vd_kt * KT
    rho0, _, _, _ = w1._isa_hot(0.0)
    q_d = 0.5 * rho0 * vd_ms * vd_ms

    # Material properties (knocked-down B-basis allowables for aviation structures)
    if "metal" in material or "alum" in material:
        rho_m, E_cap, G_skin, sig_allow, tau_allow, t_min_skin = 2780.0, 71e9, 27e9, 280e6, 150e6, 0.0008
    else:  # carbon-epoxy ±45 deg torsion D-box skin + UD spar caps
        rho_m, E_cap, G_skin, sig_allow, tau_allow, t_min_skin = 1580.0, 125e9, 18e9, 450e6, 110e6, 0.0011

    # 20-station half-wing Schrenk lift integration (zero wing-fuel relief for battery-electric!)
    n_st = 20
    ys = np.linspace(0.0, semi, n_st + 1)
    dy = semi / n_st
    eta = ys / semi
    chords = c_root * (1.0 - (1.0 - lam) * eta)
    # Schrenk distribution: 50% planform chord + 50% elliptic
    c_ell = (4.0 * S / (math.pi * b)) * np.sqrt(np.maximum(1.0 - eta * eta, 0.0))
    l_shape = 0.5 * (chords + c_ell)
    l_shape = l_shape * ((0.5 * n_ult * W) / np.trapezoid(l_shape, ys))  # N/m per half-wing

    # Integrate inward from tip to root for shear V(y), bending M(y), and pitching torsion T(y) at V_D
    V_sh = np.zeros_like(ys)
    M_bm = np.zeros_like(ys)
    T_tor = np.zeros_like(ys)
    cm0_d = 0.065  # section pitching moment at dive
    for i in range(n_st - 1, -1, -1):
        V_sh[i] = V_sh[i + 1] + 0.5 * (l_shape[i] + l_shape[i + 1]) * dy
        M_bm[i] = M_bm[i + 1] + 0.5 * (V_sh[i] + V_sh[i + 1]) * dy
        dT = 0.5 * q_d * (chords[i] ** 2 + chords[i + 1] ** 2) * cm0_d * 1.5 * dy
        T_tor[i] = T_tor[i + 1] + dT

    # Size spar caps (top+bottom), shear web, and D-box torsion skin (42% chord leading-edge D-box)
    h_box = 0.84 * t_c * chords
    w_box = 0.42 * chords
    a_cell = h_box * w_box
    p_cell = 2.0 * (h_box + w_box)

    a_cap_single = np.maximum(M_bm / (np.maximum(h_box, 0.03) * sig_allow), 0.00012)  # m^2 per cap
    t_web = np.maximum(V_sh / (np.maximum(h_box, 0.03) * tau_allow), t_min_skin)
    t_skin = np.maximum(T_tor / (2.0 * np.maximum(a_cell, 1e-4) * tau_allow), t_min_skin)
    # Torsional stiffness boost if high AR > 11
    if AR > 11.0:
        t_skin = np.maximum(t_skin, t_min_skin * (AR / 11.0) ** 0.7)

    # Half-wing primary mass (2 caps + web + D-box perimeter skin)
    a_struct = 2.0 * a_cap_single + t_web * h_box + t_skin * p_cell
    m_primary = 2.0 * float(np.trapezoid(a_struct * rho_m, ys))
    # Secondary structure (ribs, trailing edge, flaps/ailerons, fairings, paint/fittings): ~3.4 kg/m^2 composite
    sec_areal = 3.4 if "composite" in material else 4.6
    m_secondary = sec_areal * S + 0.14 * m_primary
    m_wing_phys = m_primary + m_secondary

    # Bending stiffness EI(y), torsional stiffness GJ(y) (Bredt-Batho), and limit-load tip deflection
    EI = 0.5 * E_cap * a_cap_single * (h_box ** 2)
    GJ = 4.0 * G_skin * (a_cell ** 2) / np.maximum(p_cell / np.maximum(t_skin, 1e-4), 1e-3)
    # Limit-load curvature kappa = (M_bm / 1.5) / EI -> double integrate from root to tip
    kappa = (M_bm / 1.5) / np.maximum(EI, 1e3)
    slope = np.zeros_like(ys)
    defl = np.zeros_like(ys)
    for i in range(n_st):
        slope[i + 1] = slope[i] + 0.5 * (kappa[i] + kappa[i + 1]) * dy
        defl[i + 1] = defl[i] + 0.5 * (slope[i] + slope[i + 1]) * dy
    tip_defl_m = float(defl[-1])

    # Effective 45%-span reference beam stiffness (Rayleigh-Ritz taper-weighted equivalent uniform wing)
    idx_ref = int(0.45 * n_st)
    gj_ref = float(GJ[idx_ref])
    ei_ref = float(EI[idx_ref])
    c_ref = float(chords[idx_ref])
    # Torsional divergence: q_div = (pi/2)^2 * GJ / (semi^2 * c^2 * e_ac * CL_alpha), e_ac ~ 0.12 (EA at 37% c, AC at 25% c)
    q_div = ((math.pi / 2.0) ** 2) * gj_ref / max((semi ** 2) * (c_ref ** 2) * 0.12 * 5.0, 1e-3)
    v_div_kt = math.sqrt(2.0 * q_div / rho0) / KT

    # First bending & torsion frequencies (Hz) -> classical Bisplinghoff/Molyneux bending-torsion flutter speed
    m_per_m = max(m_wing_phys / b, 1.5)
    f_bend = (3.516 / (2.0 * math.pi * semi * semi)) * math.sqrt(ei_ref / m_per_m)
    i_theta = m_per_m * ((0.26 * c_ref) ** 2)
    f_tors = (1.0 / (4.0 * semi)) * math.sqrt(gj_ref / max(i_theta, 1e-3))
    # Classical 2D binary flutter (semi-chord b0, mass ratio mu, r_theta=0.50, x_theta=0.16, 0.65 sweep/3D knockdown)
    b0 = 0.5 * c_ref
    mu_mass = m_per_m / (math.pi * rho0 * (b0 ** 2))
    freq_sep = math.sqrt(max(1.0 - (f_bend / max(f_tors, 0.1)) ** 2, 0.15))
    v_flut_ms = min(0.65 * (2.0 * math.pi * f_tors) * b0 * math.sqrt(max(mu_mass * 0.25 / 0.32, 0.8)) * freq_sep,
                    0.92 * v_div_kt * KT)
    v_flut_kt = v_flut_ms / KT
    flutter_pass = v_flut_kt >= 1.20 * vd_kt

    eac_wing_kg = float((payload.get("mass_kg") or {}).get("wing", 0.0))
    flags = []
    if not flutter_pass:
        flags.append(f"flutter speed ({v_flut_kt:.0f} kt) below 1.20 x V_D ({1.20*vd_kt:.0f} kt); stiffen D-box skin or lower AR")
    if tip_defl_m / semi > 0.08:
        flags.append(f"high limit-load wingtip deflection ({tip_defl_m/semi*100:.1f}% semi-span > 8%); check aileron binding")
    if eac_wing_kg > 0 and (m_wing_phys - eac_wing_kg) / eac_wing_kg > 0.15:
        flags.append(f"physics wing-box mass ({m_wing_phys:.1f} kg) exceeds eacsize ({eac_wing_kg:.1f} kg) by {(m_wing_phys/eac_wing_kg - 1)*100:+.1f}%")

    return dict(
        solver=f"CompositeWingBoxSizer (20-station Schrenk V-n beam, {material})",
        load_basis=dict(n_ult_g=n_ult, vc_design_kt=round(vc_kt, 1), vd_kt=round(vd_kt, 1), q_d_pa=round(q_d, 0)),
        mass_kg=dict(primary_box=round(m_primary, 1), secondary=round(m_secondary, 1),
                     total_physics=round(m_wing_phys, 1), eacsize_wing=round(eac_wing_kg, 1),
                     delta_pct=round((m_wing_phys / eac_wing_kg - 1.0) * 100.0, 1) if eac_wing_kg > 0 else None),
        aeroelastic=dict(f_bending_hz=round(f_bend, 2), f_torsion_hz=round(f_tors, 2),
                         tip_deflection_limit_m=round(tip_defl_m, 3),
                         tip_deflection_pct_semispan=round(tip_defl_m / semi * 100.0, 1),
                         v_divergence_kt=round(v_div_kt, 1), v_flutter_kt=round(v_flut_kt, 1),
                         required_1p2_vd_kt=round(1.20 * vd_kt, 1), flutter_pass=flutter_pass),
        root_loads=dict(shear_kn=round(float(V_sh[0]) / 1e3, 2), bending_knm=round(float(M_bm[0]) / 1e3, 2),
                        torsion_knm=round(float(T_tor[0]) / 1e3, 2)),
        flags=flags,
    )


# ------------------------------------------------------------------------------------------------------------------
# 6. ess_packaging (3D Tapered Fuselage Volume Fit + 18 g Retention & DO-311A Containment Sizer)
# ------------------------------------------------------------------------------------------------------------------
def cmd_ess_packaging(payload: dict) -> dict:
    g = payload["geometry"]
    a = payload["assumptions"]
    summary = payload["summary"]
    perf = payload["performance"]

    pack_kg = float(summary["battery_kg"]) / (1.0 + float(a.get("battery_install_frac", 0.0)))
    pack_vol_l = float(perf.get("battery_volume_l", 0.0))
    installed_vol_l = pack_vol_l * 1.28  # +28% clearance for cold plates, busbars, firewall, mounting rails

    fus_w = float(g["fus_width"])
    fus_h = float(g["fus_height"])
    rows = int(g.get("rows", 1))
    # Usable 3D bay volumes in a light-GA fuselage (m^3 -> L):
    # 1. Nose bay (ahead of firewall, tapered cone ~0.24 usable fill, minus motor/inverter/radiator 110 L + nose gear bay)
    nose_len = float(a.get("nose_len_m", 1.3))
    gear_retract = bool(payload.get("design", {}).get("gear_retractable", False))
    v_nose_l = max(0.0, (0.24 * nose_len * fus_w * fus_h * 1000.0) - (155.0 if gear_retract else 110.0))
    # 2. Under-seat / wing carry-through belly bay (0.24 m depth x 0.72 width x 0.85 m per row)
    v_belly_l = 0.24 * (0.72 * fus_w) * (0.85 * rows) * 1000.0
    # 3. Aft baggage/equipment bay behind rear bulkhead (limited by tailcone taper & CG, ~0.35 m x 0.30 cross-section)
    v_aft_l = 0.35 * (0.30 * fus_w * fus_h) * 1000.0
    avail_total_l = v_nose_l + v_belly_l + v_aft_l
    vol_margin_pct = (avail_total_l - installed_vol_l) / max(installed_vol_l, 1.0) * 100.0
    vol_pass = avail_total_l >= installed_vol_l

    # First-principles 18 g forward / 9 g down / 4.5 g side retention + DO-311A containment mass
    f_18g_kn = pack_kg * G * 18.0 / 1e3
    crash_rails_kg = 0.28 * f_18g_kn + 2.5                 # 7075-T6 / Ti rails + shear pins + bulkhead ties
    # Enclosure + intumescent thermal-runaway barrier scaled with pack surface area (~(V_m3)^(2/3))
    pack_area_m2 = 6.0 * ((max(pack_vol_l, 10.0) / 1000.0) ** (2.0 / 3.0))
    enclosure_fire_kg = 4.2 * pack_area_m2 + 0.035 * pack_kg  # sealed Al/composite box + ceramic thermal blanket + vent
    bms_hv_coldplate_kg = 4.5 + 0.025 * pack_kg            # contactors, pyrofuse, BMS, cold plates
    total_install_kg = crash_rails_kg + enclosure_fire_kg + bms_hv_coldplate_kg
    implied_frac = total_install_kg / max(pack_kg, 1.0)
    cur_frac = float(a.get("battery_install_frac", 0.0))
    unpriced_kg = max(0.0, total_install_kg - pack_kg * cur_frac)

    flags = []
    if not vol_pass:
        flags.append(f"ESS volume overflow: installed pack needs {installed_vol_l:.0f} L vs {avail_total_l:.0f} L fuselage bays ({vol_margin_pct:+.1f}%); requires wing-root pods or larger fuselage")
    if unpriced_kg > 5.0:
        flags.append(f"unpriced ESS installation/18g containment mass: {unpriced_kg:.1f} kg missing (implied battery_install_frac={implied_frac:.3f} vs configured {cur_frac:.3f})")

    return dict(
        solver="CrashworthyESSPacker (3D fuselage loft + 18 g retention + DO-311A containment)",
        volume_l=dict(pack_cells_modules=round(pack_vol_l, 1), required_installed=round(installed_vol_l, 1),
                      nose_bay=round(v_nose_l, 1), belly_bay=round(v_belly_l, 1), aft_bay=round(v_aft_l, 1),
                      available_total=round(avail_total_l, 1), margin_pct=round(vol_margin_pct, 1),
                      volume_fit_pass=vol_pass),
        retention_18g_load_kn=round(f_18g_kn, 1),
        install_mass_kg=dict(crash_rails_18g=round(crash_rails_kg, 1), enclosure_do311a=round(enclosure_fire_kg, 1),
                             bms_hv_coldplates=round(bms_hv_coldplate_kg, 1), total=round(total_install_kg, 1),
                             currently_booked=round(pack_kg * cur_frac, 1), unpriced_gap=round(unpriced_kg, 1)),
        implied_battery_install_frac=round(implied_frac, 3),
        flags=flags,
    )


# ------------------------------------------------------------------------------------------------------------------
# 7. fleet_ops_doc (Multi-mission + discrete-event daily turnaround/charging/swap & battery-life DOC)
# ------------------------------------------------------------------------------------------------------------------
def cmd_fleet_ops_doc(payload: dict) -> dict:
    a = payload["assumptions"]
    msn = payload["mission"]
    summary = payload["summary"]
    perf = payload["performance"]
    m_res = payload.get("mission_results") or {}
    req = payload["requirements"]

    pack_kwh = max(float(summary["battery_kwh"]), 1.0)
    e_eol_kwh = float(m_res.get("e_usable_eol_kwh", pack_kwh * 0.72))
    e_ovh_kwh = float(m_res.get("e_overhead_kwh", 4.0))
    e_res_kwh = float(m_res.get("e_reserve_kwh", 12.0))
    p_cr_kw = float(perf.get("p_batt_cruise_kw", 25.0))
    v_cr_kmh = float(msn.get("v_cruise_kmh", 216.0))
    d_cl_ds = float(m_res.get("climb_dist_km", 15.0)) + float(m_res.get("descent_dist_km", 25.0))
    t_cl_ds_h = float(m_res.get("climb_time_min", 6.0)) / 60.0 + (float(m_res.get("descent_dist_km", 25.0)) / max(v_cr_kmh, 100.0))

    # Multi-mission mix: (1) 45-min pattern training, (2) 200 km regional utility, (3) target mission
    target_km = float(payload.get("target_range_km", 400.0))
    missions = []
    # Pattern training (45 min at ~85% cruise power + 4 touch-and-go climbs ~ +1.8 kWh)
    e_train = e_ovh_kwh + 0.75 * (0.85 * p_cr_kw) + 1.8
    missions.append(dict(name="training_45min", flight_h=0.75, distance_km=round(0.75 * 0.75 * v_cr_kmh, 1),
                         energy_kwh=round(e_train, 2), eol_feasible=(e_train + e_res_kwh <= e_eol_kwh + 0.1)))
    for label, km in (("regional_200km", 200.0), (f"design_{int(target_km)}km", target_km)):
        t_cr = max(km - d_cl_ds, 0.0) / max(v_cr_kmh, 80.0)
        e_leg = e_ovh_kwh + p_cr_kw * t_cr
        missions.append(dict(name=label, flight_h=round(t_cl_ds_h + t_cr, 2), distance_km=km,
                             energy_kwh=round(e_leg, 2), eol_feasible=(e_leg + e_res_kwh <= e_eol_kwh + 0.1)))

    # Discrete-event 12-hour flying day turnaround simulation for 3 charging strategies
    # Weighted representative sortie: 50% training + 30% regional + 20% design mission
    avg_flt_h = 0.50 * missions[0]["flight_h"] + 0.30 * missions[1]["flight_h"] + 0.20 * missions[2]["flight_h"]
    avg_e_kwh = 0.50 * missions[0]["energy_kwh"] + 0.30 * missions[1]["energy_kwh"] + 0.20 * missions[2]["energy_kwh"]
    avg_km = 0.50 * missions[0]["distance_km"] + 0.30 * missions[1]["distance_km"] + 0.20 * missions[2]["distance_km"]
    cooldown_min = float(payload.get("cooldown_min", 10.0))
    turnaround_modes = {}
    for mode_name, chg_kw, swap_min, extra_capex in (
        ("charge_1C", pack_kwh * 1.0, None, 25000.0),
        ("charge_2C_fast", pack_kwh * 2.0, None, 55000.0),
        ("quick_swap_2packs", None, 8.0, 6000.0 + pack_kwh * 450.0),
    ):
        if swap_min is not None:
            turn_min = swap_min + 5.0  # passenger/preflight
        else:
            turn_min = (avg_e_kwh / max(chg_kw * 0.92, 10.0)) * 60.0 + cooldown_min + 5.0
        cycle_h = avg_flt_h + turn_min / 60.0
        sorties_day = int(12.0 // max(cycle_h, 0.25))
        max_hrs_yr = round(sorties_day * avg_flt_h * 260.0, 0)  # 260 flyable days/yr
        u_eval = min(800.0, max(300.0, max_hrs_yr))
        # Compute DOC with battery amortization + infrastructure delta
        mtom = float(summary["mtom_kg"])
        scale_m = mtom / 600.0
        p_kw = float(summary["installed_power_kw"])
        air_usd = (229500.0 * (scale_m ** 0.75) + 40000.0 * (p_kw / 75.0)) * 1.08 * 1.20
        pack_usd = pack_kwh * 450.0
        fixed_yr = air_usd * 0.7 / 12.0 + (air_usd * 0.65 + pack_usd * 0.5) * 0.08 + 0.025 * (air_usd + pack_usd) \
            + 7600.0 * (1.0 + 0.6 * (scale_m - 1.0)) + extra_capex / 8.0 + extra_capex * 0.04
        n_sort_yr = u_eval / max(avg_flt_h, 0.25)
        e_yr = n_sort_yr * avg_e_kwh
        efc_yr = e_yr / max(pack_kwh * float(a.get("dod", 0.90)) * (2.0 if "swap" in mode_name else 1.0), 1.0)
        cyc_life = 900.0 if "2C" in mode_name else 1200.0
        pack_life = min(cyc_life / max(efc_yr, 1.0), 8.0)
        batt_yr = (pack_usd * (2.0 if "swap" in mode_name else 1.0)) / pack_life
        elec_yr = (e_yr / (0.96 * 0.92)) * 0.16
        mx_yr = (4.5 * scale_m + 3.5 * (scale_m ** 0.4) + 10.0 * (1.0 + 0.6 * (scale_m - 1.0))) * u_eval
        tot_yr = fixed_yr + batt_yr + elec_yr + mx_yr
        seats = int(payload.get("seats", 2))
        km_yr = n_sort_yr * avg_km
        turnaround_modes[mode_name] = dict(
            turnaround_min=round(turn_min, 1),
            max_sorties_per_12h_day=sorties_day,
            max_annual_hours=max_hrs_yr,
            evaluated_hours_yr=round(u_eval, 0),
            doc_usd_per_h=round(tot_yr / u_eval, 2),
            doc_usd_per_seat_km=round(tot_yr / max(km_yr * seats * 0.75, 1.0), 3),
            pack_life_yr=round(pack_life, 2),
            battery_share_pct=round(100.0 * batt_yr / tot_yr, 1),
        )

    flags = []
    if not all(m["eol_feasible"] for m in missions):
        failed_m = [m["name"] for m in missions if not m["eol_feasible"]]
        flags.append(f"missions failing Year-3 EoL dispatch: {failed_m}")
    if turnaround_modes["charge_1C"]["max_sorties_per_12h_day"] < 6:
        flags.append(f"1C charging limits fleet to {turnaround_modes['charge_1C']['max_sorties_per_12h_day']} sorties/day (< 6 flight-school target)")

    return dict(
        solver="ElectricFleetOpsAndDOC (multi-mission + 12 h discrete turnaround simulator)",
        missions=missions,
        year3_eol_all_dispatchable=all(m["eol_feasible"] for m in missions),
        turnaround_strategies=turnaround_modes,
        flags=flags,
    )


# ------------------------------------------------------------------------------------------------------------------
# 8. compliance_matrix (Executable clause-by-clause certification rulebook)
# ------------------------------------------------------------------------------------------------------------------
def cmd_compliance_matrix(payload: dict) -> dict:
    summary = payload["summary"]
    perf = payload["performance"]
    req = payload["requirements"]
    category = str(payload.get("category", "MOSAIC-LSA"))

    # Run core Wave 1 & Wave 2 checks cleanly so compliance_matrix is self-contained & grounded in physics
    wb = w1.cmd_wb_trim_envelope(payload)
    wing_box = cmd_wing_box_sizing(payload)
    ess = cmd_ess_packaging(payload)
    batt = cmd_battery_electrothermal(payload)
    therm = cmd_powertrain_thermal(payload)
    acoust = cmd_propeller_acoustics(payload)

    CAT_LIMITS = {
        "EU-UL600":   dict(mtom_kg=600.0, vs0_kt=45.0, vs1_kt=None),
        "CS-VLA":     dict(mtom_kg=750.0, vs0_kt=45.0, vs1_kt=None),
        "MOSAIC-LSA": dict(mtom_kg=None, vs0_kt=61.0, vs1_kt=59.0),    # FAA MOSAIC: stall-speed governed (no fixed MTOM cap)
        "CS-23-L1":   dict(mtom_kg=None, vs0_kt=61.0, vs1_kt=None),
    }
    clim = CAT_LIMITS.get(category, dict(mtom_kg=None, vs0_kt=61.0, vs1_kt=None))
    clauses = []

    def add(clause, basis, status, value, limit, margin_pct=None, note=""):
        clauses.append(dict(clause=clause, basis=basis, status=status, value=value, limit=limit,
                            margin_pct=round(margin_pct, 1) if margin_pct is not None else None, note=note))

    # 1. Category MTOM cap (5% policy margin)
    mtom = float(summary["mtom_kg"])
    if clim["mtom_kg"]:
        m_pct = (clim["mtom_kg"] - mtom) / clim["mtom_kg"] * 100.0
        st = "FAIL" if m_pct < 0 else "THIN_MARGIN" if m_pct < 5.0 else "PASS"
        add("Category MTOM ceiling", category, st, round(mtom, 1), clim["mtom_kg"], m_pct)

    # 2. Unblown power-idle stall speeds (5% margin)
    vs0 = float(perf["vs0_kcas"])
    vs1 = float(perf["vs1_kcas"])
    if clim["vs0_kt"]:
        m_pct = (clim["vs0_kt"] - vs0) / clim["vs0_kt"] * 100.0
        add("Power-idle landing stall V_S0", category, "FAIL" if m_pct < 0 else "THIN_MARGIN" if m_pct < 5.0 else "PASS",
            round(vs0, 1), clim["vs0_kt"], m_pct)
    if clim["vs1_kt"]:
        m_pct = (clim["vs1_kt"] - vs1) / clim["vs1_kt"] * 100.0
        add("Power-idle clean stall V_S1", "ASTM F2245 / MOSAIC",
            "FAIL" if m_pct < 0 else "THIN_MARGIN" if m_pct < 5.0 else "PASS", round(vs1, 1), clim["vs1_kt"], m_pct)

    # 3. Structural design cruise speed V_C >= V_C,min (FAR 23.335(a))
    ws_psf = (mtom / float(summary["wing_area_m2"])) * 0.204816
    vc_min_kt = 33.0 * math.sqrt(ws_psf)
    vc_kt = float(payload["mission"]["v_cruise_kmh"]) / 1.852
    vc_m = (vc_kt - vc_min_kt) / vc_min_kt * 100.0
    add("Design cruise speed V_C >= V_C,min", "FAR 23.335(a) / C4",
        "PASS" if vc_kt >= vc_min_kt else "THIN_MARGIN", round(vc_kt, 1), round(vc_min_kt, 1), vc_m,
        note="Mission economy cruise < structural V_C,min; size airframe loads/flutter to V_C = V_C,min" if vc_kt < vc_min_kt else "")

    # 4. Takeoff & landing field lengths (10% margin)
    for label, val, lim in (("Takeoff 15 m (SL ISA)", float(perf["takeoff_15m_m"]), float(req["s_to50_max_m"])),
                            ("Landing 15 m (SL dry)", float(perf["landing_15m_m"]), float(req["s_ld50_max_m"]))):
        m_pct = (lim - val) / lim * 100.0
        add(label, "Requirements / 10% margin", "FAIL" if m_pct < 0 else "THIN_MARGIN" if m_pct < 10.0 else "PASS",
            round(val, 1), round(lim, 1), m_pct)

    # 5. CG envelope & roll handling
    cg_ok = wb.get("cg_envelope_pass")
    add("Longitudinal CG & flare-trim envelope", "FAR 23.2135 / VLM+hs1",
        "PASS" if cg_ok is True else "UNVERIFIED" if cg_ok is None else "FAIL",
        "all cases in limits" if cg_ok else "bay/loading out of limit",
        f"[{wb['fwd_cg_limit_flare_frac_mac']:.2f}, {wb['aft_cg_limit_sm_frac_mac']:.2f}] MAC")
    pb = float(wb["roll_helix_pb_2v_max"])
    add("Lateral roll authority pb/(2V)", "FAR 23.2145 / Class I",
        "PASS" if pb >= 0.07 else "FAIL", round(pb, 3), 0.07, (pb - 0.07) / 0.07 * 100.0)

    # 6. Aeroelastic flutter margin V_F >= 1.2 V_D
    vf = float(wing_box["aeroelastic"]["v_flutter_kt"])
    vf_req = float(wing_box["aeroelastic"]["required_1p2_vd_kt"])
    add("Aeroelastic flutter V_F >= 1.2 V_D", "FAR 23.2245 / WingBox",
        "PASS" if vf >= vf_req else "FAIL", round(vf, 1), round(vf_req, 1), (vf - vf_req) / vf_req * 100.0)

    # 7. ESS 18 g retention, installation mass accounting, & bay volume (EASA SC E-19 / DO-311A)
    unp = float(ess["install_mass_kg"]["unpriced_gap"])
    add("ESS 18 g retention & DO-311A mass booked", "EASA SC E-19 / DO-311A",
        "PASS" if unp <= 5.0 else "FAIL", round(float(ess["install_mass_kg"]["currently_booked"]), 1),
        round(float(ess["install_mass_kg"]["total"]), 1), note=f"{unp:.1f} kg unpriced")
    add("ESS fuselage bay volumetric fit", "EASA SC E-19 / Packaging",
        "PASS" if ess["volume_l"]["volume_fit_pass"] else "FAIL",
        ess["volume_l"]["required_installed"], ess["volume_l"]["available_total"], ess["volume_l"]["margin_pct"])

    # 8. Low-SOC go-around voltage cutoff (PyBaMM) & hot-day climb thermal (CoolProp)
    add("EoL low-SOC balked-landing go-around", "EASA SC E-19 / PyBaMM",
        "PASS" if batt["go_around_cutoff_pass"] else "FAIL",
        batt["voltage_v"]["min_go_around"], 2.80,
        (batt["voltage_v"]["min_go_around"] - 2.80) / 2.80 * 100.0)
    add("Hot-day climb powertrain thermal", "EASA SC E-19 / CoolProp",
        "PASS" if therm["thermal_pass"] else "FAIL",
        max(therm["peak_temperatures_c"].values()), 155.0,
        note=f"magnet {therm['peak_temperatures_c']['magnet']}C/120C, winding {therm['peak_temperatures_c']['winding']}C/155C")

    # 9. Community noise (ICAO Annex 16 Ch. 10)
    add("Flyover community noise (300 m)", "ICAO Annex 16 Ch. 10",
        "PASS" if acoust["icao_pass"] else "FAIL",
        acoust["spl_total_dba"], acoust["icao_ch10_limit_dba"],
        acoust["margin_dba"] / acoust["icao_ch10_limit_dba"] * 100.0)

    n_pass = sum(c["status"] == "PASS" for c in clauses)
    n_thin = sum(c["status"] == "THIN_MARGIN" for c in clauses)
    n_fail = sum(c["status"] == "FAIL" for c in clauses)
    return dict(
        solver="CertComplianceMatrixEngine (Wave 1 + Wave 2 executable rulebook)",
        category=category,
        summary=dict(total_clauses=len(clauses), pass_count=n_pass, thin_margin_count=n_thin,
                     fail_count=n_fail, cert_ready=(n_fail == 0 and n_thin == 0)),
        clauses=clauses,
    )


COMMANDS = {
    "battery_electrothermal": cmd_battery_electrothermal,
    "powertrain_thermal": cmd_powertrain_thermal,
    "propeller_acoustics": cmd_propeller_acoustics,
    "high_lift_sizing": cmd_high_lift_sizing,
    "wing_box_sizing": cmd_wing_box_sizing,
    "ess_packaging": cmd_ess_packaging,
    "fleet_ops_doc": cmd_fleet_ops_doc,
    "compliance_matrix": cmd_compliance_matrix,
}


def main():
    if len(sys.argv) < 2 or sys.argv[1] not in COMMANDS:
        sys.stderr.write(f"usage: wave2_solvers.py <{'|'.join(COMMANDS)}>\n")
        sys.exit(2)
    payload = json.loads(sys.stdin.read() or "{}")
    out = COMMANDS[sys.argv[1]](payload)
    sys.stdout.write(json.dumps(out))


if __name__ == "__main__":
    main()
