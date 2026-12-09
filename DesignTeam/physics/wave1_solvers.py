"""Wave 1 first-principles physics and surrogate solvers for designteam.

Runs inside the isolated ``DesignTeam/.venv_physics`` environment via stdin/stdout JSON,
keeping ``WPPestimation/eacsize`` strictly standard-library only.

Commands:
  versions          report installed solver package versions
  airfoil_polar     2D viscous polar (NeuralFoil) clean vs bug-contaminated at cruise & stall Re
  wing_aero_3d      3D VLM + NeuralFoil spanwise stall, real Oswald e(lambda, AR), tip-stall check
  stability_avl     3D aircraft VLM 6-DOF static/dynamic stability & control derivatives + neutral point
  propeller_map     First-principles BEMT propeller model powered by NeuralFoil section polars
  wb_trim_envelope  Forward flare-trim + aft static-margin CG envelope & roll authority check
  hot_and_high      Density-altitude & wet-runway field/climb performance using BEMT thrust
"""
from __future__ import annotations
import json, math, sys
import numpy as np

G = 9.80665
KT = 0.514444


def _isa_hot(h_m: float, isa_delta_c: float = 0.0):
    """ISA + delta_T atmosphere. Returns (rho, T_K, a_ms, mu)."""
    if h_m <= 11000.0:
        T_std = 288.15 - 0.0065 * h_m
        p = 101325.0 * (T_std / 288.15) ** 5.25588
    else:
        T_std = 216.65
        p = 22632.06 * math.exp(-G * (h_m - 11000.0) / (287.053 * T_std))
    T = T_std + isa_delta_c
    rho = p / (287.053 * T)
    a = math.sqrt(1.4 * 287.053 * T)
    mu = 1.458e-6 * (T ** 1.5) / (T + 110.4)
    return rho, T, a, mu


def _naca_for_tc(t_c: float, camber_digit: int = 2, camber_pos: int = 4) -> str:
    """NACA 4-digit code matching the design thickness ratio t/c (e.g. t_c=0.15 -> 'naca2415')."""
    tt = max(6, min(24, int(round(t_c * 100.0))))
    return f"naca{camber_digit}{camber_pos}{tt:02d}"


def _airfoil_from_spec(t_c: float, airfoil: str | None = None):
    import aerosandbox as asb
    name = (airfoil or _naca_for_tc(t_c)).strip().lower()
    af = asb.Airfoil(name)
    # If a named airfoil was given with a different max thickness, scale only if explicitly requested
    return name, af


def cmd_versions(_payload: dict) -> dict:
    import importlib.metadata as md
    out = {}
    for pkg in ("neuralfoil", "aerosandbox", "numpy", "scipy", "pybamm", "CoolProp",
                "smt", "SALib", "openturns", "jsbsim"):
        try:
            out[pkg] = md.version(pkg)
        except md.PackageNotFoundError:
            out[pkg] = None
    return out


# ------------------------------------------------------------------------------------------------------------------
# 1. airfoil_polar (NeuralFoil 2D viscous surrogate)
# ------------------------------------------------------------------------------------------------------------------
def cmd_airfoil_polar(payload: dict) -> dict:
    import neuralfoil as nf

    g = payload["geometry"]
    p = payload["performance"]
    a = payload["assumptions"]
    msn = payload["mission"]
    t_c = float(g["t_c"])
    mac = float(g["mac"])
    name, af = _airfoil_from_spec(t_c, payload.get("airfoil"))

    v_cr = float(msn["v_cruise_kmh"]) / 3.6
    h_cr = float(msn["h_cruise_m"])
    rho_cr, _, a_cr, mu_cr = _isa_hot(h_cr)
    re_cr = max(2e5, rho_cr * v_cr * mac / mu_cr)
    mach_cr = v_cr / a_cr

    v_s1 = float(p.get("vs1_kmh", 95.0)) / 3.6
    rho0, _, a0, mu0 = _isa_hot(0.0)
    re_st = max(2e5, rho0 * v_s1 * mac / mu0)

    mtom = float(payload["summary"]["mtom_kg"])
    S = float(g["S"])
    cl_cruise = (mtom * G) / (0.5 * rho_cr * v_cr * v_cr * S)

    alphas = np.linspace(-4.0, 20.0, 49)
    # Clean (natural transition, n_crit=9) vs bug-contaminated (tripped at 5% chord)
    cr_clean = nf.get_aero_from_airfoil(airfoil=af, alpha=alphas, Re=re_cr,
                                        n_crit=9.0, xtr_upper=1.0, xtr_lower=1.0, model_size="large")
    cr_dirty = nf.get_aero_from_airfoil(airfoil=af, alpha=alphas, Re=re_cr,
                                        n_crit=9.0, xtr_upper=0.05, xtr_lower=0.05, model_size="large")
    st_clean = nf.get_aero_from_airfoil(airfoil=af, alpha=alphas, Re=re_st,
                                        n_crit=9.0, xtr_upper=1.0, xtr_lower=1.0, model_size="large")
    st_dirty = nf.get_aero_from_airfoil(airfoil=af, alpha=alphas, Re=re_st,
                                        n_crit=9.0, xtr_upper=0.05, xtr_lower=0.05, model_size="large")

    def _interp_at_cl(res, cl_target):
        cl = np.asarray(res["CL"], dtype=float)
        cd = np.asarray(res["CD"], dtype=float)
        cm = np.asarray(res["CM"], dtype=float)
        peak = int(np.argmax(cl))
        cl_lin, cd_lin, cm_lin = cl[:peak + 1], cd[:peak + 1], cm[:peak + 1]
        a_lin = alphas[:peak + 1]
        if cl_target <= cl_lin[0] or cl_target >= cl_lin[-1]:
            idx = int(np.argmin(np.abs(cl_lin - cl_target)))
            return float(cd_lin[idx]), float(a_lin[idx]), float(cm_lin[idx])
        return (float(np.interp(cl_target, cl_lin, cd_lin)),
                float(np.interp(cl_target, cl_lin, a_lin)),
                float(np.interp(cl_target, cl_lin, cm_lin)))

    cd_cr_c, a_cr_c, cm_cr_c = _interp_at_cl(cr_clean, cl_cruise)
    cd_cr_d, a_cr_d, _ = _interp_at_cl(cr_dirty, cl_cruise)

    cl_max_c = float(np.max(st_clean["CL"]))
    cl_max_d = float(np.max(st_dirty["CL"]))
    alpha_st_c = float(alphas[int(np.argmax(st_clean["CL"]))])
    alpha_st_d = float(alphas[int(np.argmax(st_dirty["CL"]))])
    ld_c = np.asarray(cr_clean["CL"]) / np.maximum(np.asarray(cr_clean["CD"]), 1e-5)
    ld_d = np.asarray(cr_dirty["CL"]) / np.maximum(np.asarray(cr_dirty["CD"]), 1e-5)

    # Approximate 3D clean wing CL_max ~ 0.90 * 2D cl_max (Raymer/DATCOM finite-wing sweep=0 rule)
    est_3d_clmax_clean = 0.90 * cl_max_c
    est_3d_clmax_dirty = 0.90 * cl_max_d
    eac_cl_clean = float(a.get("cl_max_clean", 1.6))

    flags = []
    if cd_cr_d > cd_cr_c * 1.25:
        flags.append(f"bug contamination increases cruise section Cd by {(cd_cr_d / cd_cr_c - 1) * 100:.1f}%")
    if est_3d_clmax_clean < eac_cl_clean - 0.12:
        flags.append(f"NeuralFoil est. 3D clean CL_max ({est_3d_clmax_clean:.2f}) is below eacsize assumption ({eac_cl_clean:.2f})")
    if t_c > 0.165:
        flags.append(f"thick section t/c={t_c:.3f}: check separation drag and dirty-wing CL_max ({cl_max_d:.2f})")
    min_conf = float(min(np.min(cr_clean["analysis_confidence"]), np.min(st_clean["analysis_confidence"])))
    if min_conf < 0.80:
        flags.append(f"low NeuralFoil confidence ({min_conf:.2f}) at extreme alpha/Re; verify with XFOIL")

    return dict(
        solver="NeuralFoil (large)",
        airfoil=name,
        t_c=round(t_c, 4),
        re_cruise=round(re_cr, 0),
        re_stall=round(re_st, 0),
        cl_cruise=round(cl_cruise, 4),
        cruise_clean=dict(cd=round(cd_cr_c, 5), alpha_deg=round(a_cr_c, 2), cm=round(cm_cr_c, 4),
                          cd_min=round(float(np.min(cr_clean["CD"])), 5),
                          ld_2d_max=round(float(np.max(ld_c)), 1),
                          top_xtr=round(float(np.interp(a_cr_c, alphas, cr_clean["Top_Xtr"])), 3)),
        cruise_bug_dirty=dict(cd=round(cd_cr_d, 5), alpha_deg=round(a_cr_d, 2),
                              cd_min=round(float(np.min(cr_dirty["CD"])), 5),
                              ld_2d_max=round(float(np.max(ld_d)), 1),
                              cd_penalty_pct=round((cd_cr_d / max(cd_cr_c, 1e-6) - 1.0) * 100.0, 1)),
        stall=dict(cl_max_2d_clean=round(cl_max_c, 3), alpha_stall_clean_deg=round(alpha_st_c, 1),
                   cl_max_2d_dirty=round(cl_max_d, 3), alpha_stall_dirty_deg=round(alpha_st_d, 1),
                   est_3d_cl_max_clean=round(est_3d_clmax_clean, 3),
                   est_3d_cl_max_dirty=round(est_3d_clmax_dirty, 3)),
        vs_eacsize=dict(eacsize_cl_max_clean=eac_cl_clean,
                        cl_max_delta=round(est_3d_clmax_clean - eac_cl_clean, 3),
                        eacsize_lam_frac_wing=float(a.get("lam_frac_wing", 0.35))),
        min_analysis_confidence=round(min_conf, 3),
        flags=flags,
    )


# ------------------------------------------------------------------------------------------------------------------
# 2. wing_aero_3d (AeroSandbox VLM + NeuralFoil spanwise stall)
# ------------------------------------------------------------------------------------------------------------------
def _build_wing_asb(g: dict, airfoil_obj, washout_deg: float = -2.0):
    import aerosandbox as asb
    b = float(g["b"])
    c_root = float(g["c_root"])
    lam = float(g["taper"])
    c_tip = c_root * lam
    # Quarter-chord straight wing: x_le shifts aft as chord tapers
    x_tip = 0.25 * (c_root - c_tip)
    return asb.Wing(
        name="Main Wing",
        symmetric=True,
        xsecs=[
            asb.WingXSec(xyz_le=[0.0, 0.0, 0.0], chord=c_root, twist=0.0, airfoil=airfoil_obj),
            asb.WingXSec(xyz_le=[x_tip, b / 2.0, 0.0], chord=c_tip, twist=washout_deg, airfoil=airfoil_obj),
        ],
    )


def cmd_wing_aero_3d(payload: dict) -> dict:
    import aerosandbox as asb
    import neuralfoil as nf

    g = payload["geometry"]
    p = payload["performance"]
    msn = payload["mission"]
    summary = payload["summary"]
    washout_deg = float(payload.get("washout_deg", -2.0))

    b = float(g["b"])
    S = float(g["S"])
    AR = float(g["AR"])
    lam = float(g["taper"])
    t_c = float(g["t_c"])
    c_root = float(g["c_root"])
    name, af = _airfoil_from_spec(t_c, payload.get("airfoil"))

    wing = _build_wing_asb(g, af, washout_deg=washout_deg)
    ap = asb.Airplane(name="WingOnly", wings=[wing], s_ref=S, c_ref=float(g["mac"]), b_ref=b)

    v_cr = float(msn["v_cruise_kmh"]) / 3.6
    rho_cr, _, _, mu_cr = _isa_hot(float(msn["h_cruise_m"]))
    cl_cruise = (float(summary["mtom_kg"]) * G) / (0.5 * rho_cr * v_cr * v_cr * S)

    # Evaluate VLM at alpha = 0 and alpha = 6 deg (uniform spanwise spacing for exact strip cl(y))
    def _solve(alpha_deg, vel, alt_m):
        op = asb.OperatingPoint(velocity=vel, alpha=alpha_deg, beta=0.0,
                                atmosphere=asb.Atmosphere(altitude=alt_m))
        vlm = asb.VortexLatticeMethod(airplane=ap, op_point=op, spanwise_resolution=20, chordwise_resolution=4,
                                      spanwise_spacing_function=np.linspace)
        res = vlm.run()
        return vlm, res

    vlm0, r0 = _solve(0.0, v_cr, float(msn["h_cruise_m"]))
    vlm6, r6 = _solve(6.0, v_cr, float(msn["h_cruise_m"]))
    cl0, cl6 = float(r0["CL"]), float(r6["CL"])
    cl_alpha_deg = (cl6 - cl0) / 6.0
    cl_alpha_rad = cl_alpha_deg * 180.0 / math.pi

    # Cruise point: inviscid span efficiency from VLM + viscous lift-dependent drag from NeuralFoil
    alpha_cr = (cl_cruise - cl0) / max(cl_alpha_deg, 1e-4)
    _, r_cr = _solve(alpha_cr, v_cr, float(msn["h_cruise_m"]))
    cdi_cr = float(r_cr["CD"])
    e_inv = min(0.995, (float(r_cr["CL"]) ** 2) / (math.pi * AR * max(cdi_cr, 1e-7))) if cdi_cr > 1e-7 else 0.95
    # Viscous polar curvature k_visc from NeuralFoil at cruise Re
    re_cr = max(2e5, rho_cr * v_cr * float(g["mac"]) / mu_cr)
    nf_cr = nf.get_aero_from_airfoil(airfoil=af, alpha=np.linspace(-2.0, 8.0, 21), Re=re_cr, model_size="medium")
    cl_nf, cd_nf = np.asarray(nf_cr["CL"], dtype=float), np.asarray(nf_cr["CD"], dtype=float)
    cd_min_nf = float(np.min(cd_nf))
    cl_min_nf = float(cl_nf[int(np.argmin(cd_nf))])
    mask_v = np.abs(cl_nf - cl_min_nf) > 0.25
    k_visc = float(np.median((cd_nf[mask_v] - cd_min_nf) / ((cl_nf[mask_v] - cl_min_nf) ** 2))) if np.any(mask_v) else 0.004
    k_visc = max(0.0, min(k_visc, 0.025))
    oswald_vlm = 1.0 / (1.0 / e_inv + math.pi * AR * k_visc)

    # High-alpha spanwise lift distribution for critical-section 3D stall & tip-stall onset
    v_s1 = float(p.get("vs1_kmh", 95.0)) / 3.6
    rho0, _, a0, mu0 = _isa_hot(0.0)
    vlm_hi, r_hi = _solve(10.0, v_s1, 0.0)
    centers = np.asarray(vlm_hi.vortex_centers)
    forces = np.asarray(vlm_hi.forces_geometry)
    q_hi = 0.5 * rho0 * v_s1 * v_s1
    # Group right-wing panels (y > 0) into 20 exact uniform spanwise strips matching spanwise_resolution=20
    right = centers[:, 1] > 0
    ys = centers[right, 1]
    fz = forces[right, 2]
    edges = np.linspace(0.0, b / 2.0, 21)
    etas, local_cls, local_clmaxs, ratios, re_strips = [], [], [], [], []
    alphas_nf = np.linspace(6.0, 20.0, 29)
    for i in range(20):
        mask = (ys >= edges[i]) & (ys < edges[i + 1] + (1e-6 if i == 19 else 0.0))
        if not np.any(mask):
            continue
        ym = 0.5 * (edges[i] + edges[i + 1])
        eta = ym / (b / 2.0)
        dy = edges[i + 1] - edges[i]
        c_loc = c_root * (1.0 - (1.0 - lam) * eta)
        # Project geometry-axis lift normal to wind at alpha=10 deg
        f_lift = float(np.sum(fz[mask])) * math.cos(math.radians(10.0)) - float(np.sum(forces[right, 0][mask])) * math.sin(math.radians(10.0))
        cl_loc = f_lift / max(q_hi * c_loc * dy, 1e-6)
        re_loc = max(1.5e5, rho0 * v_s1 * c_loc / mu0)
        nf_res = nf.get_aero_from_airfoil(airfoil=af, alpha=alphas_nf, Re=re_loc,
                                          n_crit=9.0, model_size="medium")
        clm = float(np.max(nf_res["CL"]))
        etas.append(eta)
        local_cls.append(cl_loc)
        local_clmaxs.append(clm)
        ratios.append(cl_loc / max(clm, 0.1))
        re_strips.append(re_loc)

    peak_idx = int(np.argmax(ratios))
    stall_eta = float(etas[peak_idx])
    # Scale wing CL at alpha=10 deg to the point where max(cl_loc / cl_max_loc) == 1.0
    cl_hi_wing = float(r_hi["CL"])
    cl_max_3d_clean = cl_hi_wing / max(ratios[peak_idx], 1e-4)
    tip_stall_risk = stall_eta > 0.65
    re_tip = float(re_strips[-1]) if re_strips else 0.0

    eac_e = float(summary["oswald_e"])
    eac_cl_clean = float(payload["assumptions"].get("cl_max_clean", 1.6))
    flags = []
    if tip_stall_risk:
        flags.append(f"tip-stall risk: initial stall at eta={stall_eta:.2f} (> 0.65) with taper={lam:.2f}, washout={washout_deg} deg")
    if re_tip < 1.0e6:
        flags.append(f"low tip Reynolds number at stall (Re_tip={re_tip:.2e} < 1.0e6); tip section CL_max degrades")
    if abs(oswald_vlm - eac_e) / max(eac_e, 0.1) > 0.08:
        flags.append(f"VLM Oswald e ({oswald_vlm:.3f}) differs from eacsize ({eac_e:.3f}) by {(oswald_vlm/eac_e - 1)*100:+.1f}%")

    return dict(
        solver="AeroSandbox VLM + NeuralFoil critical-section",
        airfoil=name,
        washout_deg=washout_deg,
        cl_alpha_per_rad=round(cl_alpha_rad, 3),
        alpha_cruise_deg=round(alpha_cr, 2),
        oswald_e_vlm=round(oswald_vlm, 4),
        cl_max_3d_clean=round(cl_max_3d_clean, 3),
        stall_origin_eta=round(stall_eta, 3),
        tip_stall_risk=tip_stall_risk,
        re_tip_at_stall=round(re_tip, 0),
        spanwise_summary=[
            dict(eta=round(etas[i], 2), cl_over_clmax=round(ratios[i], 3), re=round(re_strips[i], 0))
            for i in (0, 5, 10, 13, len(etas) - 1) if i < len(etas)
        ],
        vs_eacsize=dict(eacsize_oswald_e=round(eac_e, 4), oswald_delta_pct=round((oswald_vlm / eac_e - 1.0) * 100.0, 1),
                        eacsize_cl_max_clean=eac_cl_clean, cl_max_delta=round(cl_max_3d_clean - eac_cl_clean, 3)),
        flags=flags,
    )


# ------------------------------------------------------------------------------------------------------------------
# 3. stability_avl (Full 3D VLM 6-DOF stability & control derivatives + neutral point)
# ------------------------------------------------------------------------------------------------------------------
def _build_aircraft_asb(payload: dict, cg_frac_mac: float = 0.30, de_deg: float = 0.0,
                        da_deg: float = 0.0, dr_deg: float = 0.0):
    import aerosandbox as asb

    g = payload["geometry"]
    b = float(g["b"])
    S = float(g["S"])
    mac = float(g["mac"])
    c_root = float(g["c_root"])
    lam = float(g["taper"])
    c_tip = c_root * lam
    x_tip = 0.25 * (c_root - c_tip)
    tail_arm = float(g["tail_arm"])
    s_ht = float(g["S_ht"])
    s_vt = float(g["S_vt"])
    ar_ht = float(payload.get("tail_ar_h", 4.5))
    ar_vt = float(payload.get("tail_ar_v", 1.5))

    _, wing_af = _airfoil_from_spec(float(g["t_c"]), payload.get("airfoil"))
    tail_af = asb.Airfoil("naca0010")
    ht_af = tail_af.add_control_surface(deflection=de_deg, hinge_point_x=0.65) if abs(de_deg) > 1e-6 else tail_af
    vt_af = tail_af.add_control_surface(deflection=dr_deg, hinge_point_x=0.65) if abs(dr_deg) > 1e-6 else tail_af

    # Main wing with outboard aileron (eta 0.60 -> 0.95) modeled via airfoil flap deflection on VLM panels
    y_a0, y_a1 = 0.60 * b / 2.0, 0.95 * b / 2.0
    def _chord(y):
        return c_root * (1.0 - (1.0 - lam) * (y / (b / 2.0)))
    def _xle(y):
        return 0.25 * (c_root - _chord(y))

    def _half_wing_segments(side: float, ail_defl: float):
        af_ail = wing_af.add_control_surface(deflection=ail_defl, hinge_point_x=0.75) if abs(ail_defl) > 1e-6 else wing_af
        # Three contiguous span segments (root->y_a0, y_a0->y_a1 aileron, y_a1->tip) with no thin slivers
        def _seg(name_s, y0, y1, tw0, tw1, af_seg):
            xs = [
                asb.WingXSec(xyz_le=[_xle(y0), side * y0, 0.02 * y0], chord=_chord(y0), twist=tw0, airfoil=af_seg),
                asb.WingXSec(xyz_le=[_xle(y1), side * y1, 0.02 * y1], chord=_chord(y1), twist=tw1, airfoil=af_seg),
            ]
            if side < 0:
                xs = list(reversed(xs))
            return asb.Wing(name=name_s, symmetric=False, xsecs=xs)
        tag = "R" if side > 0 else "L"
        return [
            _seg(f"Wing_In_{tag}", 0.0, y_a0, 0.0, -1.2, wing_af),
            _seg(f"Wing_Ail_{tag}", y_a0, y_a1, -1.2, -1.9, af_ail),
            _seg(f"Wing_Tip_{tag}", y_a1, b / 2.0, -1.9, -2.0, wing_af),
        ]

    if abs(da_deg) > 1e-6:
        wings = _half_wing_segments(1.0, da_deg) + _half_wing_segments(-1.0, -da_deg)
    else:
        wings = [asb.Wing(
            name="Main Wing", symmetric=True,
            xsecs=[
                asb.WingXSec(xyz_le=[0.0, 0.0, 0.0], chord=c_root, twist=0.0, airfoil=wing_af),
                asb.WingXSec(xyz_le=[_xle(y_a0), y_a0, 0.02 * y_a0], chord=_chord(y_a0), twist=-1.2, airfoil=wing_af),
                asb.WingXSec(xyz_le=[_xle(y_a1), y_a1, 0.02 * y_a1], chord=_chord(y_a1), twist=-1.9, airfoil=wing_af),
                asb.WingXSec(xyz_le=[x_tip, b / 2.0, 0.02 * b / 2.0], chord=c_tip, twist=-2.0, airfoil=wing_af),
            ],
        )]

    # Horizontal tail placed at x_ac_ht = x_ac_w + tail_arm
    x_lemac = (1.0 + 2.0 * lam) / (3.0 * (1.0 + lam)) * x_tip
    x_ac_w = x_lemac + 0.25 * mac
    b_ht = math.sqrt(ar_ht * s_ht)
    c_ht_r = 2.0 * s_ht / (b_ht * 1.6)
    c_ht_t = 0.6 * c_ht_r
    x_ht_le = x_ac_w + tail_arm - 0.25 * (0.5 * (c_ht_r + c_ht_t))
    htail = asb.Wing(
        name="Horizontal Tail", symmetric=True,
        xsecs=[
            asb.WingXSec(xyz_le=[x_ht_le, 0.0, 0.15], chord=c_ht_r, airfoil=ht_af),
            asb.WingXSec(xyz_le=[x_ht_le + 0.25 * (c_ht_r - c_ht_t), b_ht / 2.0, 0.15], chord=c_ht_t, airfoil=ht_af),
        ],
    )

    # Vertical tail
    b_vt = math.sqrt(ar_vt * s_vt)
    c_vt_r = 2.0 * s_vt / (b_vt * 1.6)
    c_vt_t = 0.6 * c_vt_r
    x_vt_le = x_ac_w + tail_arm - 0.25 * (0.5 * (c_vt_r + c_vt_t))
    vtail = asb.Wing(
        name="Vertical Tail", symmetric=False,
        xsecs=[
            asb.WingXSec(xyz_le=[x_vt_le, 0.0, 0.0], chord=c_vt_r, airfoil=vt_af),
            asb.WingXSec(xyz_le=[x_vt_le + 0.5 * (c_vt_r - c_vt_t), 0.0, b_vt], chord=c_vt_t, airfoil=vt_af),
        ],
    )

    x_cg = x_lemac + cg_frac_mac * mac
    ap = asb.Airplane(name="Aircraft", xyz_ref=[x_cg, 0.0, 0.0], wings=[*wings, htail, vtail],
                      s_ref=S, c_ref=mac, b_ref=b)
    return ap, x_lemac, mac, x_cg


def cmd_stability_avl(payload: dict) -> dict:
    import aerosandbox as asb

    g = payload["geometry"]
    msn = payload["mission"]
    summary = payload["summary"]
    v_cr = float(msn["v_cruise_kmh"]) / 3.6
    h_cr = float(msn["h_cruise_m"])
    rho_cr, _, _, _ = _isa_hot(h_cr)
    S = float(g["S"])
    cl_cr = (float(summary["mtom_kg"]) * G) / (0.5 * rho_cr * v_cr * v_cr * S)
    cg_ref = float(payload.get("cg_frac_mac", 0.30))
    sm_min = float(payload.get("static_margin_min", 0.10))
    dfus = float(payload.get("fuselage_np_shift", 0.05))

    def _run_vlm(alpha=2.0, beta=0.0, p=0.0, q=0.0, r=0.0, de=0.0, da=0.0, dr=0.0):
        ap, x_lemac, mac, _ = _build_aircraft_asb(payload, cg_frac_mac=cg_ref, de_deg=de, da_deg=da, dr_deg=dr)
        op = asb.OperatingPoint(velocity=v_cr, alpha=alpha, beta=beta, p=p, q=q, r=r,
                                atmosphere=asb.Atmosphere(altitude=h_cr))
        vlm = asb.VortexLatticeMethod(airplane=ap, op_point=op, spanwise_resolution=8, chordwise_resolution=3)
        res = vlm.run()
        return res, x_lemac, mac

    # Trim cruise alpha first
    r0, x_lemac, mac = _run_vlm(alpha=0.0)
    r4, _, _ = _run_vlm(alpha=4.0)
    cl_a_rad = (float(r4["CL"]) - float(r0["CL"])) / math.radians(4.0)
    cm_a_rad = (float(r4["Cm"]) - float(r0["Cm"])) / math.radians(4.0)
    a_cr = (cl_cr - float(r0["CL"])) / max((float(r4["CL"]) - float(r0["CL"])) / 4.0, 1e-4)

    # Exact VLM neutral point (wing+tail aerodynamic) minus fuselage destabilising shift
    np_vlm_no_fus = cg_ref - cm_a_rad / max(cl_a_rad, 1e-4)
    np_total = np_vlm_no_fus - dfus
    aft_cg_limit = np_total - sm_min

    # Lateral-directional beta derivative (beta = 4 deg)
    r_base, _, _ = _run_vlm(alpha=a_cr)
    r_beta, _, _ = _run_vlm(alpha=a_cr, beta=4.0)
    db = math.radians(4.0)
    cy_b = (float(r_beta["CY"]) - float(r_base["CY"])) / db
    cl_b = (float(r_beta["Cl"]) - float(r_base["Cl"])) / db
    cn_b = (float(r_beta["Cn"]) - float(r_base["Cn"])) / db

    # Rate damping derivatives (p, q, r)
    b = float(g["b"])
    p_hat = 0.05
    q_hat = 0.05
    r_hat = 0.05
    r_p, _, _ = _run_vlm(alpha=a_cr, p=p_hat * 2.0 * v_cr / b)
    r_q, _, _ = _run_vlm(alpha=a_cr, q=q_hat * 2.0 * v_cr / mac)
    r_r, _, _ = _run_vlm(alpha=a_cr, r=r_hat * 2.0 * v_cr / b)
    cl_p = (float(r_p["Cl"]) - float(r_base["Cl"])) / p_hat
    cm_q = (float(r_q["Cm"]) - float(r_base["Cm"])) / q_hat
    cn_r = (float(r_r["Cn"]) - float(r_base["Cn"])) / r_hat

    # Control surface derivatives (5 deg deflection)
    r_de, _, _ = _run_vlm(alpha=a_cr, de=5.0)
    r_da, _, _ = _run_vlm(alpha=a_cr, da=5.0)
    r_dr, _, _ = _run_vlm(alpha=a_cr, dr=5.0)
    cm_de_deg = (float(r_de["Cm"]) - float(r_base["Cm"])) / 5.0
    cl_de_deg = (float(r_de["CL"]) - float(r_base["CL"])) / 5.0
    cl_da_deg = (float(r_da["Cl"]) - float(r_base["Cl"])) / 5.0
    cn_dr_deg = (float(r_dr["Cn"]) - float(r_base["Cn"])) / 5.0

    # Steady-state roll helix at max aileron deflection (20 deg): pb/(2V) = -Cl_da * da_max / Cl_p
    pb_2v_max = abs(cl_da_deg * 20.0 / min(cl_p, -1e-4))

    flags = []
    if cn_b < 0.05:
        flags.append(f"weak directional stability Cn_beta={cn_b:.3f} (< 0.05/rad); enlarge vertical tail")
    if pb_2v_max < 0.07:
        flags.append(f"roll helix pb/(2V)={pb_2v_max:.3f} < 0.07 rad (FAR/CS-23 Class I guideline)")
    if np_total < 0.35:
        flags.append(f"forward neutral point ({np_total:.3f} MAC) leaves tight aft CG limit ({aft_cg_limit:.3f} MAC)")

    return dict(
        solver="AeroSandbox 3D VLM (wing + htail + vtail)",
        cg_ref_frac_mac=cg_ref,
        alpha_cruise_deg=round(a_cr, 2),
        longitudinal=dict(
            CL_alpha_per_rad=round(cl_a_rad, 3),
            Cm_alpha_per_rad=round(cm_a_rad, 3),
            Cm_q_per_rad=round(cm_q, 3),
            neutral_point_vlm_no_fus_mac=round(np_vlm_no_fus, 4),
            fuselage_np_shift_mac=dfus,
            neutral_point_frac_mac=round(np_total, 4),
            static_margin_min=sm_min,
            aft_cg_limit_frac_mac=round(aft_cg_limit, 4),
            Cm_de_per_deg=round(cm_de_deg, 5),
            CL_de_per_deg=round(cl_de_deg, 5),
            Cm0_cruise=round(float(r_base["Cm"]), 4),
        ),
        lateral_directional=dict(
            CY_beta_per_rad=round(cy_b, 3),
            Cl_beta_per_rad=round(cl_b, 4),
            Cn_beta_per_rad=round(cn_b, 4),
            Cl_p_per_rad=round(cl_p, 3),
            Cn_r_per_rad=round(cn_r, 4),
            Cl_da_per_deg=round(cl_da_deg, 5),
            Cn_dr_per_deg=round(cn_dr_deg, 5),
            roll_helix_pb_2v_max=round(pb_2v_max, 4),
        ),
        flags=flags,
    )


# ------------------------------------------------------------------------------------------------------------------
# 4. propeller_map (First-principles BEMT + NeuralFoil blade polars)
# ------------------------------------------------------------------------------------------------------------------
def _bemt_point(D: float, B: int, rpm: float, V: float, rho: float, a_snd: float, mu: float,
                pitch_shift_deg: float, blade_af, n_r: int = 12):
    """Single-point Blade Element Momentum Theory with Prandtl tip/hub loss and NeuralFoil 2D polars."""
    import neuralfoil as nf

    R = 0.5 * D
    r_hub = 0.18 * R
    rs = np.linspace(r_hub + 0.03 * R, 0.97 * R, n_r)
    dr = (rs[-1] - rs[0]) / max(n_r - 1, 1)
    omega = rpm * 2.0 * math.pi / 60.0

    # Representative light-GA propeller blade geometry: chord distribution & design pitch twist (~21 deg at 0.75R)
    x = rs / R
    chords = D * (0.045 + 0.042 * np.sin(math.pi * np.clip((x - 0.15) / 0.85, 0.0, 1.0)))
    beta_deg = np.degrees(np.arctan(0.28 / np.maximum(x, 0.2))) + pitch_shift_deg

    V_eff = max(V, 0.5)
    # Vectorized fixed-point BEMT iteration
    a_ax = np.full(n_r, 0.10 if V > 5.0 else 0.60)
    a_tan = np.full(n_r, 0.01)

    for _ in range(25):
        v_ax = V_eff * (1.0 + a_ax) if V > 2.0 else np.maximum(omega * rs * 0.12 * (1.0 + a_ax), 2.0)
        v_tan = np.maximum(omega * rs * (1.0 - a_tan), 1.0)
        phi = np.arctan2(v_ax, v_tan)
        W = np.hypot(v_ax, v_tan)
        alpha_deg = np.clip(beta_deg - np.degrees(phi), -6.0, 18.0)
        Re = np.clip(rho * W * chords / mu, 8e4, 2e6)
        M = np.clip(W / a_snd, 0.02, 0.85)
        nf_out = nf.get_aero_from_airfoil(airfoil=blade_af, alpha=alpha_deg, Re=Re,
                                          n_crit=9.0, model_size="small")
        pg = 1.0 / np.sqrt(np.maximum(1.0 - M * M, 0.3))
        cl = np.asarray(nf_out["CL"], dtype=float) * pg
        cd = np.asarray(nf_out["CD"], dtype=float)
        sin_p, cos_p = np.sin(phi), np.cos(phi)
        cn = cl * cos_p - cd * sin_p
        ct = cl * sin_p + cd * cos_p
        sigma = B * chords / (2.0 * math.pi * rs)
        # Prandtl tip & hub loss
        f_tip = 0.5 * B * (R - rs) / np.maximum(rs * np.maximum(sin_p, 0.05), 1e-4)
        f_hub = 0.5 * B * (rs - r_hub) / np.maximum(r_hub * np.maximum(sin_p, 0.05), 1e-4)
        F = (2.0 / math.pi) * np.arccos(np.clip(np.exp(-np.minimum(f_tip, 20.0)), 1e-6, 1.0)) * \
            (2.0 / math.pi) * np.arccos(np.clip(np.exp(-np.minimum(f_hub, 20.0)), 1e-6, 1.0))
        F = np.clip(F, 0.05, 1.0)
        if V > 2.0:
            k_ax = sigma * cn / (4.0 * F * np.maximum(sin_p * sin_p, 1e-3))
            k_tan = sigma * ct / (4.0 * F * np.maximum(sin_p * cos_p, 1e-3))
            a_ax_new = np.clip(k_ax / np.maximum(1.0 - k_ax, 0.15), -0.1, 2.5)
            a_tan_new = np.clip(k_tan / np.maximum(1.0 + k_tan, 0.2), -0.1, 0.5)
            a_ax = 0.5 * a_ax + 0.5 * a_ax_new
            a_tan = 0.5 * a_tan + 0.5 * a_tan_new
        else:
            # Hover/static momentum inflow: dT = 4*pi*rho*r*F*v_i^2*dr
            dT_elem = 0.5 * rho * W * W * B * chords * np.maximum(cn, 0.01)
            v_i = np.sqrt(np.maximum(dT_elem / (4.0 * math.pi * rho * rs * F), 0.1))
            a_ax_new = np.clip(v_i / np.maximum(omega * rs * 0.12, 1.0) - 1.0, -0.5, 4.0)
            a_ax = 0.5 * a_ax + 0.5 * a_ax_new

    v_ax = V_eff * (1.0 + a_ax) if V > 2.0 else np.maximum(omega * rs * 0.12 * (1.0 + a_ax), 2.0)
    v_tan = np.maximum(omega * rs * (1.0 - a_tan), 1.0)
    phi = np.arctan2(v_ax, v_tan)
    W = np.hypot(v_ax, v_tan)
    alpha_deg = np.clip(beta_deg - np.degrees(phi), -6.0, 18.0)
    M = np.clip(W / a_snd, 0.02, 0.85)
    nf_out = nf.get_aero_from_airfoil(airfoil=blade_af, alpha=alpha_deg,
                                      Re=np.clip(rho * W * chords / mu, 8e4, 2e6),
                                      n_crit=9.0, model_size="small")
    pg = 1.0 / np.sqrt(np.maximum(1.0 - M * M, 0.3))
    cl, cd = np.asarray(nf_out["CL"], dtype=float) * pg, np.asarray(nf_out["CD"], dtype=float)
    cn = cl * np.cos(phi) - cd * np.sin(phi)
    ct = cl * np.sin(phi) + cd * np.cos(phi)
    dT = 0.5 * rho * W * W * B * chords * cn
    dQ = 0.5 * rho * W * W * B * chords * ct * rs
    T = float(np.trapezoid(dT, rs))
    Q = float(np.trapezoid(dQ, rs))
    P = max(Q * omega, 1.0)
    eta = (T * V / P) if V > 0.5 else 0.0
    m_tip = math.hypot(V, omega * R) / a_snd
    J = V / max((rpm / 60.0) * D, 1e-4)
    return dict(T_N=T, P_W=P, eta=eta, J=J, m_tip=m_tip)


def _match_pitch_for_power(D, B, rpm, V, rho, a_snd, mu, P_target_W, blade_af, lo=-10.0, hi=28.0):
    """Bisect collective blade pitch shift so shaft power absorbed matches P_target_W."""
    for _ in range(18):
        mid = 0.5 * (lo + hi)
        pt = _bemt_point(D, B, rpm, V, rho, a_snd, mu, mid, blade_af)
        if pt["P_W"] < P_target_W:
            lo = mid
        else:
            hi = mid
    return 0.5 * (lo + hi), _bemt_point(D, B, rpm, V, rho, a_snd, mu, 0.5 * (lo + hi), blade_af)


def cmd_propeller_map(payload: dict) -> dict:
    import aerosandbox as asb

    a = payload["assumptions"]
    msn = payload["mission"]
    summary = payload["summary"]
    p = payload["performance"]

    D = float(a.get("prop_diameter_m", 1.75))
    B = int(payload.get("blades", 3))
    P_inst_W = float(summary["installed_power_kw"]) * 1e3
    P_cont_W = P_inst_W * float(a.get("cont_power_frac", 0.85))
    P_cr_shaft_W = float(p.get("p_batt_cruise_kw", 25.0)) * 1e3 * float(payload["design"].get("eta_elec", 0.88))

    # Choose nominal RPM to keep helical tip Mach <= 0.72 at takeoff (typical GA direct-drive electric 2200-2700 RPM)
    rho0, _, a0, mu0 = _isa_hot(0.0)
    rpm_max = min(2700.0, (0.72 * a0) / (math.pi * D) * 60.0)
    rpm_cr = rpm_max * 0.85

    v_cr = float(msn["v_cruise_kmh"]) / 3.6
    h_cr = float(msn["h_cruise_m"])
    rho_cr, _, a_cr, mu_cr = _isa_hot(h_cr)
    v_cl = float(msn.get("v_climb_kmh", 0.0)) / 3.6
    if v_cl <= 1.0:
        v_cl = max(float(p.get("v_mp_kmh", 120.0)) / 3.6, 1.25 * float(p.get("vs1_kmh", 95.0)) / 3.6)

    blade_af = asb.Airfoil("clarky")

    # Constant-speed matched at cruise, climb, and static takeoff
    pitch_cr, pt_cr = _match_pitch_for_power(D, B, rpm_cr, v_cr, rho_cr, a_cr, mu_cr, P_cr_shaft_W, blade_af)
    pitch_cl, pt_cl = _match_pitch_for_power(D, B, rpm_max, v_cl, rho0, a0, mu0, P_cont_W, blade_af)
    _, pt_st = _match_pitch_for_power(D, B, rpm_max, 0.0, rho0, a0, mu0, P_inst_W, blade_af)

    # Fixed-pitch comparison (using the cruise-matched blade pitch at climb)
    pt_cl_fixed = _bemt_point(D, B, rpm_max, v_cl, rho0, a0, mu0, pitch_cr, blade_af)

    # Advance-ratio sweep at cruise pitch
    j_curve = []
    for v_s in np.linspace(max(15.0, 0.4 * v_cr), 1.25 * v_cr, 6):
        qpt = _bemt_point(D, B, rpm_cr, float(v_s), rho_cr, a_cr, mu_cr, pitch_cr, blade_af)
        j_curve.append(dict(v_kmh=round(float(v_s) * 3.6, 1), J=round(qpt["J"], 3),
                            eta=round(max(0.0, qpt["eta"]), 4), m_tip=round(qpt["m_tip"], 3)))

    eac_eta_cr = float(a.get("eta_prop_cruise", 0.80))
    eac_eta_cl = float(a.get("eta_prop_climb", 0.75))
    flags = []
    if pt_cr["m_tip"] > 0.76 or pt_cl["m_tip"] > 0.76:
        flags.append(f"high helical tip Mach (climb {pt_cl['m_tip']:.3f}, cruise {pt_cr['m_tip']:.3f} > 0.76): noise & compressibility penalty")
    if abs(pt_cr["eta"] - eac_eta_cr) > 0.04:
        flags.append(f"BEMT cruise eta_p ({pt_cr['eta']:.3f}) differs from eacsize ({eac_eta_cr:.3f}) by {(pt_cr['eta']-eac_eta_cr)*100:+.1f} pts")
    if abs(pt_cl["eta"] - eac_eta_cl) > 0.05:
        flags.append(f"BEMT climb eta_p ({pt_cl['eta']:.3f}) differs from eacsize ({eac_eta_cl:.3f}) by {(pt_cl['eta']-eac_eta_cl)*100:+.1f} pts")

    return dict(
        solver="First-principles BEMT + NeuralFoil (Clark-Y blade)",
        prop_diameter_m=D,
        blades=B,
        rpm_takeoff_climb=round(rpm_max, 0),
        rpm_cruise=round(rpm_cr, 0),
        static_thrust_N=round(pt_st["T_N"], 1),
        climb_cs=dict(v_kmh=round(v_cl * 3.6, 1), eta_prop=round(pt_cl["eta"], 4), thrust_N=round(pt_cl["T_N"], 1),
                      m_tip=round(pt_cl["m_tip"], 3), J=round(pt_cl["J"], 3)),
        climb_fixed_pitch=dict(eta_prop=round(max(0.0, pt_cl_fixed["eta"]), 4),
                               thrust_N=round(pt_cl_fixed["T_N"], 1), power_kw=round(pt_cl_fixed["P_W"] / 1e3, 1)),
        cruise=dict(v_kmh=round(v_cr * 3.6, 1), eta_prop=round(pt_cr["eta"], 4), thrust_N=round(pt_cr["T_N"], 1),
                    m_tip=round(pt_cr["m_tip"], 3), J=round(pt_cr["J"], 3)),
        eta_vs_J_at_cruise_pitch=j_curve,
        vs_eacsize=dict(eacsize_eta_cruise=eac_eta_cr, eta_cruise_delta=round(pt_cr["eta"] - eac_eta_cr, 4),
                        eacsize_eta_climb=eac_eta_cl, eta_climb_delta=round(pt_cl["eta"] - eac_eta_cl, 4)),
        flags=flags,
    )


# ------------------------------------------------------------------------------------------------------------------
# 5. wb_trim_envelope (Forward flare-trim + aft static-margin CG envelope)
# ------------------------------------------------------------------------------------------------------------------
def cmd_wb_trim_envelope(payload: dict) -> dict:
    stab = cmd_stability_avl(payload)
    lon = stab["longitudinal"]
    lat = stab["lateral_directional"]
    a = payload["assumptions"]

    np_mac = float(lon["neutral_point_frac_mac"])
    aft_lim = float(lon["aft_cg_limit_frac_mac"])
    cm_de = float(lon["Cm_de_per_deg"])       # negative for positive (TE-down) elevator
    cm0_clean = float(lon["Cm0_cruise"])
    cl_land = float(a.get("cl_max_land", 2.0))
    cl_clean = float(a.get("cl_max_clean", 1.6))
    # Flap pitching moment increment (typical GA single-slotted/plain flap: dCm0 ~ -0.15 * delta_CL_flap)
    dcm0_flap = -0.15 * max(cl_land - cl_clean, 0.2)
    # Flare trim at V_ref = 1.23 V_S0 -> CL_flare = CL_max_land / 1.23^2; require |de_flare| <= 25 deg
    cl_flare = cl_land / (1.23 ** 2)
    de_max_up = -25.0                        # TE-up (nose-up moment)
    # Trim balance: Cm0 + dCm0_flap + CL_flare * (x_cg - x_np) + Cm_de * de = 0
    # Forward CG limit (most forward x_cg trimmable with 25 deg TE-up elevator):
    max_nose_up_cm = cm_de * de_max_up       # positive nose-up pitching moment
    fwd_lim = np_mac - (max_nose_up_cm + cm0_clean + dcm0_flap) / max(cl_flare, 0.5)
    # Clamp sanity floor
    fwd_lim = max(0.05, min(fwd_lim, aft_lim - 0.02))

    # Compare against actual CG cases (from hs1_weights if provided, else nominal 0.25-0.38 MAC band)
    cg_data = payload.get("cg_cases") or {}
    case_evals = {}
    aft_ok, fwd_ok = True, True
    for cname, cinfo in cg_data.items():
        p50_pct = (cinfo.get("pct_mac") or {}).get("p50")
        if p50_pct is None:
            continue
        x_frac = float(p50_pct) / 100.0
        sm = np_mac - x_frac
        # Required elevator deflection at flare (deg; negative = TE-up)
        cm_req = -(cm0_clean + dcm0_flap + cl_flare * (x_frac - np_mac))
        de_flare = cm_req / cm_de if abs(cm_de) > 1e-6 else 0.0
        ok_a = x_frac <= aft_lim + 1e-6
        ok_f = x_frac >= fwd_lim - 1e-6
        aft_ok = aft_ok and ok_a
        fwd_ok = fwd_ok and ok_f
        case_evals[cname] = dict(cg_frac_mac=round(x_frac, 4), static_margin=round(sm, 4),
                                 de_flare_deg=round(de_flare, 1), aft_ok=ok_a, fwd_ok=ok_f)

    flags = list(stab["flags"])
    if cg_data and not aft_ok:
        flags.append("one or more loading cases exceed the VLM aft CG static-margin limit")
    if cg_data and not fwd_ok:
        flags.append("one or more loading cases exceed the forward CG elevator flare-trim limit (-25 deg)")
    if aft_lim - fwd_lim < 0.10:
        flags.append(f"narrow allowable CG range ({(aft_lim - fwd_lim)*100:.1f}% MAC < 10% MAC)")

    return dict(
        solver="WBTrimAndEnvelopeChecker (AeroSandbox VLM + hs1_weights CG)",
        neutral_point_frac_mac=round(np_mac, 4),
        fwd_cg_limit_flare_frac_mac=round(fwd_lim, 4),
        aft_cg_limit_sm_frac_mac=round(aft_lim, 4),
        allowable_cg_range_mac=round(aft_lim - fwd_lim, 4),
        roll_helix_pb_2v_max=lat["roll_helix_pb_2v_max"],
        loading_cases=case_evals,
        cg_envelope_pass=(aft_ok and fwd_ok) if case_evals else None,
        flags=flags,
    )


# ------------------------------------------------------------------------------------------------------------------
# 6. hot_and_high (Density-altitude + wet runway field/climb performance with BEMT thrust)
# ------------------------------------------------------------------------------------------------------------------
def cmd_hot_and_high(payload: dict) -> dict:
    import aerosandbox as asb

    g = payload["geometry"]
    a = payload["assumptions"]
    req = payload["requirements"]
    summary = payload["summary"]
    p = payload["performance"]

    elev_m = float(payload.get("elevation_m", 1500.0))
    isa_delta_c = float(payload.get("isa_delta_c", 20.0))
    mu_wet = float(payload.get("mu_brake_wet", 0.18))

    rho, T_K, a_snd, mu_air = _isa_hot(elev_m, isa_delta_c)
    rho0, _, a0, _ = _isa_hot(0.0, 0.0)
    sigma = rho / rho0

    M = float(summary["mtom_kg"])
    W = M * G
    S = float(g["S"])
    cd0 = float(summary["cd0"])
    AR = float(g["AR"])
    e = float(summary["oswald_e"])
    k = 1.0 / (math.pi * AR * e)
    P_inst = float(summary["installed_power_kw"]) * 1e3
    P_cont = P_inst * float(a.get("cont_power_frac", 0.85))
    D_prop = float(a.get("prop_diameter_m", 1.75))
    B = int(payload.get("blades", 3))
    rpm_max = min(2700.0, (0.72 * a0) / (math.pi * D_prop) * 60.0)
    blade_af = asb.Airfoil("clarky")

    # BEMT thrust at hot-and-high density for static, lift-off, and climb
    vs_to_tas = math.sqrt(2.0 * (W / S) / (rho * float(a.get("cl_max_to", 1.8))))
    v_lof = 1.1 * vs_to_tas
    v_cl = max(math.sqrt(2.0 * (W / S) / rho) * ((k / (3.0 * cd0)) ** 0.25),
               1.2 * math.sqrt(2.0 * (W / S) / (rho * float(a.get("cl_max_clean", 1.6)))))

    _, pt_st = _match_pitch_for_power(D_prop, B, rpm_max, 0.0, rho, a_snd, mu_air, P_inst, blade_af)
    _, pt_lof = _match_pitch_for_power(D_prop, B, rpm_max, v_lof, rho, a_snd, mu_air, P_inst, blade_af)
    _, pt_cl = _match_pitch_for_power(D_prop, B, rpm_max, v_cl, rho, a_snd, mu_air, P_cont, blade_af)

    # Integrated takeoff roll over 15 m using linear BEMT thrust interpolation between V=0 and V_lof
    cdg = cd0 + float(a.get("cd0_flap_to", 0.015)) + k * (float(a.get("cl_ground", 0.5)) ** 2)
    mu_r = float(a.get("mu_roll", 0.03))
    n_steps, s_g = 60, 0.0
    dv = v_lof / n_steps
    for i in range(n_steps):
        v = (i + 0.5) * dv
        q = 0.5 * rho * v * v
        T_v = pt_st["T_N"] + (pt_lof["T_N"] - pt_st["T_N"]) * (v / max(v_lof, 1.0))
        acc = (T_v - q * S * cdg - mu_r * (W - q * S * float(a.get("cl_ground", 0.5)))) / M
        if acc <= 1e-4:
            s_g = math.inf
            break
        s_g += v * dv / acc
    s_g += 1.0 * v_lof
    v_tr = 1.15 * vs_to_tas
    q_tr = 0.5 * rho * v_tr * v_tr
    cl_tr = W / (q_tr * S)
    sin_g = (pt_lof["T_N"] - q_tr * S * (cd0 + float(a.get("cd0_flap_to", 0.015)) + k * cl_tr * cl_tr)) / W
    if sin_g > 0 and math.isfinite(s_g):
        gam = math.asin(min(sin_g, 0.5))
        R_tr = v_tr * v_tr / (0.2 * G)
        h_tr = R_tr * (1.0 - math.cos(gam))
        s_air = math.sqrt(R_tr * R_tr - (R_tr - 15.0) ** 2) if h_tr >= 15.0 else R_tr * math.sin(gam) + (15.0 - h_tr) / math.tan(gam)
        to_15m = (s_g + s_air) * float(a.get("takeoff_factor", 1.5))
    else:
        to_15m = None

    # Hot-and-high continuous climb rate using BEMT thrust
    q_cl = 0.5 * rho * v_cl * v_cl
    cl_cl = W / (q_cl * S)
    D_cl = q_cl * S * (cd0 + k * cl_cl * cl_cl)
    roc_hh = (pt_cl["T_N"] - D_cl) * v_cl / W

    # Wet landing distance at hot-and-high TAS
    vs_ld_tas = math.sqrt(2.0 * (W / S) / (rho * float(a.get("cl_max_land", 2.0))))
    v_f, v_td = 1.23 * vs_ld_tas, 1.15 * vs_ld_tas
    gam_app = math.radians(3.0)
    R_fl = v_f * v_f / (0.2 * G)
    h_fl = R_fl * (1.0 - math.cos(gam_app))
    s_ld_wet = (15.0 - h_fl) / math.tan(gam_app) + R_fl * math.sin(gam_app) + 2.0 * v_td + v_td * v_td / (2.0 * G * mu_wet)

    s_to_req = float(req.get("s_to50_max_m", 500.0))
    s_ld_req = float(req.get("s_ld50_max_m", 500.0))
    roc_req = float(req.get("roc_min_ms", 3.0))

    flags = []
    if to_15m is None or to_15m > s_to_req:
        flags.append(f"hot-and-high takeoff ({to_15m or 'inf'} m) exceeds field limit ({s_to_req:.0f} m)")
    if s_ld_wet > s_ld_req:
        flags.append(f"hot-and-high wet landing ({s_ld_wet:.0f} m at mu={mu_wet}) exceeds field limit ({s_ld_req:.0f} m)")
    if roc_hh < roc_req * 0.65:
        flags.append(f"hot-and-high continuous ROC drops to {roc_hh:.2f} m/s (vs {roc_req:.2f} m/s SL requirement)")

    return dict(
        solver="HotAndHighFieldPerf (BEMT thrust at reduced density + wet braking)",
        condition=dict(elevation_m=elev_m, isa_delta_c=isa_delta_c, temp_c=round(T_K - 273.15, 1),
                       density_ratio_sigma=round(sigma, 3), mu_brake_wet=mu_wet),
        takeoff_15m_m=round(to_15m, 1) if to_15m is not None else None,
        takeoff_vs_sl_pct=round((to_15m / max(float(p["takeoff_15m_m"]), 1.0) - 1.0) * 100.0, 1) if to_15m else None,
        landing_15m_wet_m=round(s_ld_wet, 1),
        landing_vs_sl_dry_pct=round((s_ld_wet / max(float(p["landing_15m_m"]), 1.0) - 1.0) * 100.0, 1),
        roc_cont_ms=round(roc_hh, 3),
        roc_vs_sl_pct=round((roc_hh / max(float(p["roc_sl_cont_ms"]), 0.1) - 1.0) * 100.0, 1),
        bemt_eta_climb=round(pt_cl["eta"], 4),
        bemt_static_thrust_N=round(pt_st["T_N"], 1),
        flags=flags,
    )


COMMANDS = {
    "versions": cmd_versions,
    "airfoil_polar": cmd_airfoil_polar,
    "wing_aero_3d": cmd_wing_aero_3d,
    "stability_avl": cmd_stability_avl,
    "propeller_map": cmd_propeller_map,
    "wb_trim_envelope": cmd_wb_trim_envelope,
    "hot_and_high": cmd_hot_and_high,
}


def main():
    if len(sys.argv) < 2 or sys.argv[1] not in COMMANDS:
        sys.stderr.write(f"usage: wave1_solvers.py <{'|'.join(COMMANDS)}>\n")
        sys.exit(2)
    payload = json.loads(sys.stdin.read() or "{}")
    out = COMMANDS[sys.argv[1]](payload)
    sys.stdout.write(json.dumps(out))


if __name__ == "__main__":
    main()
