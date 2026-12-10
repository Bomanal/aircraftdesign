"""Tool API (architecture doc, section 7.1): typed, permissioned, logged functions over the kernel.

Every tool is a function of a stored design state, the ledger and a seed. Each call is written to the tool-call
log, and each return value carries its ``call_id``. Agents get a ``ToolAPI`` bound to their role; a tool outside
the role's allow-list raises ``ToolError``.

Tools: evaluate, what_if, sweep, exchange_rates, constraint_diagram, polar, mission, stability, weights,
optimise, derive_state, propose_ledger_change. Change requests and findings are in reviews.py, research tickets
in tickets.py.
"""
from __future__ import annotations
import copy, json, os, threading, time

from . import kernel
from . import optimise as _opt
from .fieldmap import HOME, WEIGHTS_SELECTION, locate, to_eacsize
from .ledger import KERNEL_STATUSES, Ledger, LedgerError, ROLES
from .log import ToolLog
from .physics_bridge import PhysicsBridge
from .state import StateError, StateStore, derive

_ALL = set(ROLES) | {"human"}
PERMISSIONS = {
    "evaluate": _ALL, "what_if": _ALL, "sweep": _ALL, "exchange_rates": _ALL,
    "constraint_diagram": {"flight_mechanics", "integrator", "checker", "human"},
    "polar": {"aerodynamics", "integrator", "checker", "human"},
    "mission": {"requirements_operations", "propulsion_energy", "integrator", "checker", "human"},
    "operating_cost": {"requirements_operations", "integrator", "checker", "human"},
    "weights": {"structures_weights", "certification", "flight_mechanics", "integrator", "checker", "human"},
    "cg": {"flight_mechanics", "structures_weights", "certification", "integrator", "checker", "human"},
    "cert_envelope": {"certification", "structures_weights", "flight_mechanics", "integrator", "checker", "human"},
    "analogs": {"structures_weights", "integrator", "checker", "researcher", "human"},
    "stability": {"flight_mechanics", "certification", "integrator", "checker", "human"},
    "airfoil_polar": {"aerodynamics", "integrator", "checker", "human"},
    "wing_aero_3d": {"aerodynamics", "structures_weights", "integrator", "checker", "human"},
    "stability_avl": {"flight_mechanics", "certification", "integrator", "checker", "human"},
    "propeller_map": {"propulsion_energy", "flight_mechanics", "integrator", "checker", "human"},
    "wb_trim_envelope": {"flight_mechanics", "structures_weights", "certification", "integrator", "checker", "human"},
    "hot_and_high": {"flight_mechanics", "requirements_operations", "certification", "propulsion_energy", "integrator", "checker", "human"},
    "battery_electrothermal": {"propulsion_energy", "certification", "integrator", "checker", "human"},
    "powertrain_thermal": {"propulsion_energy", "aerodynamics", "certification", "integrator", "checker", "human"},
    "propeller_acoustics": {"propulsion_energy", "certification", "requirements_operations", "integrator", "checker", "human"},
    "high_lift_sizing": {"aerodynamics", "flight_mechanics", "integrator", "checker", "human"},
    "wing_box_sizing": {"structures_weights", "aerodynamics", "certification", "integrator", "checker", "human"},
    "ess_packaging": {"structures_weights", "propulsion_energy", "certification", "integrator", "checker", "human"},
    "fleet_ops_doc": {"requirements_operations", "propulsion_energy", "integrator", "checker", "human"},
    "compliance_matrix": {"certification", "integrator", "checker", "human"},
    "mfk_surrogate": {"integrator", "checker", "human"},
    "coupled_p90_optimise": {"integrator", "structures_weights", "requirements_operations", "checker", "human"},
    "dep_slipstream": {"aerodynamics", "propulsion_energy", "flight_mechanics", "integrator", "checker", "human"},
    "aeroelastic_coupled": {"structures_weights", "aerodynamics", "integrator", "checker", "human"},
    "flight_sim_6dof": {"flight_mechanics", "certification", "integrator", "checker", "human"},
    "discrepancy_audit": {"checker", "integrator", "human"},
    "corner_stress_audit": {"checker", "certification", "integrator", "human"},
    "correlated_priors": {"researcher", "propulsion_energy", "integrator", "checker", "human"},
    "fleet_analog_query": {"researcher", "structures_weights", "integrator", "checker", "human"},
    "derive_state": {"integrator", "human"},
    "set_budgets": {"integrator", "human"},
    "optimise": {"integrator", "human"},
    "propose_ledger_change": _ALL,
}
RATE_OUTPUTS = ("mtom_kg", "oew_excl_battery_kg", "battery_kg", "battery_kwh", "range_cruise_km",
                "range_cruise_eol_km", "endurance_vmp_h", "vs0_kcas", "takeoff_15m_m", "roc_sl_cont_ms", "ld_max")


_HS1_GUARD = threading.Lock()
_HS1_LOCKS = {}


class ToolError(RuntimeError):
    pass


class ToolAPI:
    def __init__(self, data_dir, role="human", agent=None, use_cache=True):
        if role not in _ALL:
            raise ToolError(f"unknown role {role!r}")
        self.data_dir = os.path.abspath(data_dir)
        self.role, self.agent = role, agent or role
        self.states, self.ledger, self.log = StateStore(self.data_dir), Ledger(self.data_dir), ToolLog(self.data_dir)
        self.physics = PhysicsBridge()
        self.use_cache = use_cache and not kernel.is_dirty()   # uncommitted kernel code: never reuse outputs

    # --- plumbing -------------------------------------------------------------------------------------
    def _call(self, tool, sid, args, fn, seed=None, what_if=False, cache=True):
        if self.role not in PERMISSIONS[tool]:
            raise ToolError(f"role {self.role} may not call {tool}")
        commit = kernel.commit()
        if self.use_cache and cache:
            hit = self.log.find(self.log.key(tool, sid, args, seed, commit))
            if hit:
                out = self.log.output(hit)
                rec = self.log.record(tool, sid, args, seed, commit, self.role, self.agent, out, what_if=what_if,
                                      reused=hit["call_id"])
                return self._wrap(out, rec)
        t0 = time.time()
        try:
            out = fn()
        except (LedgerError, StateError, ValueError, KeyError, RuntimeError, ArithmeticError) as exc:   # ObjectiveError is a ValueError
            self.log.record(tool, sid, args, seed, commit, self.role, self.agent, error=f"{type(exc).__name__}: {exc}",
                            runtime_s=time.time() - t0, what_if=what_if)
            raise ToolError(f"{tool}: {exc}") from exc
        rec = self.log.record(tool, sid, args, seed, commit, self.role, self.agent, out, runtime_s=time.time() - t0,
                              what_if=what_if)
        return self._wrap(out, rec)

    @staticmethod
    def _wrap(out, rec):
        return dict(call_id=rec["call_id"], state_id=rec["state_id"], tool=rec["tool"], what_if=rec["what_if"],
                    kernel_commit=rec["kernel_commit"], output_hash=rec["output_hash"], output=out)

    def _inputs(self, sid, allow_proposed=False, overrides=None):
        d, proposed = to_eacsize(self.states.get(sid), self.ledger, allow_proposed)
        for path, value in (overrides or {}).items():
            sec, name, _ = locate(path)
            d[sec][name] = value
        return d, proposed

    @staticmethod
    def _results(d):
        res = kernel.run_from_dict(copy.deepcopy(d))["results"]
        res.pop("runtime_s", None)
        return res

    # --- analysis tools -------------------------------------------------------------------------------
    def evaluate(self, state_id):
        """Size and analyse the state with eacsize. Refuses a state that references proposed ledger versions."""
        return self._call("evaluate", state_id, {}, lambda: self._results(self._inputs(state_id)[0]))

    def what_if(self, state_id, overrides=None):
        """Evaluate with proposed ledger versions and/or temporary value overrides ({"section.name": value}).
        The output is labelled what_if and can never become a baseline."""
        overrides = overrides or {}

        def run():
            d, proposed = self._inputs(state_id, allow_proposed=True, overrides=overrides)
            return dict(proposed_entries=proposed, overrides=overrides, results=self._results(d))
        return self._call("what_if", state_id, dict(overrides=overrides), run, what_if=True)

    def sweep(self, state_id, path, values, outputs=RATE_OUTPUTS):
        """Summary outputs against one state value, e.g. path "variables.mtom_kg" or
        "assumptions.assumptions.pack_wh_kg". A sweep over a ledger entry is a what-if."""
        what_if = locate(path)[2] == "assumptions"

        def run():
            rows = []
            for v in values:
                try:
                    d, _ = self._inputs(state_id, allow_proposed=what_if, overrides={path: v})
                    res = self._results(d)
                    rows.append(dict(value=v, status=res["status"], **{k: res["summary"].get(k) for k in outputs}))
                except (ValueError, ArithmeticError) as exc:
                    rows.append(dict(value=v, status="error", error=f"{type(exc).__name__}: {exc}"))
            return dict(path=path, rows=rows)
        return self._call("sweep", state_id, dict(path=path, values=list(values), outputs=list(outputs)), run,
                          what_if=what_if)

    def exchange_rates(self, state_id, rel_step=0.01, outputs=RATE_OUTPUTS):
        """Central-difference sensitivities of summary outputs to every non-zero numeric variable and ledger
        value, as elasticities (percent change in output per percent change in input). Phase 0 computes them on
        the eacsize evaluation; rates on the coupled weights closure follow with the optimiser."""
        def run():
            state = self.states.get(state_id)
            d0, _ = self._inputs(state_id)
            base = self._results(d0)["summary"]
            paths = [f"variables.{k}" for k in state["variables"]] + \
                    [f"assumptions.{k}" for k in state["assumptions"] if tuple(k.split(".", 1)) in HOME]
            rates, skipped = {}, []
            for path in paths:
                sec, name, _ = locate(path)
                x = d0[sec][name]
                if isinstance(x, bool) or not isinstance(x, (int, float)) or x == 0:
                    skipped.append(path)
                    continue
                hi = self._results(self._inputs(state_id, overrides={path: x * (1 + rel_step)})[0])["summary"]
                lo = self._results(self._inputs(state_id, overrides={path: x * (1 - rel_step)})[0])["summary"]
                row = {}
                for k in outputs:
                    b, h, l = base.get(k), hi.get(k), lo.get(k)
                    row[k] = None if None in (b, h, l) or b == 0 else (h - l) / (2 * rel_step * b)
                if any(v for v in row.values()):
                    rates[path] = dict(value=x, elasticity=row)
            return dict(rel_step=rel_step, base={k: base.get(k) for k in outputs}, rates=rates, skipped=skipped)
        return self._call("exchange_rates", state_id, dict(rel_step=rel_step, outputs=list(outputs)), run)

    def _slice(self, tool, state_id, pick):
        return self._call(tool, state_id, {}, lambda: pick(self._results(self._inputs(state_id)[0])))

    @staticmethod
    def _sample_curve(xs, ys, n=6):
        if not xs or not ys or len(xs) != len(ys):
            return []
        idxs = sorted({round(i * (len(xs) - 1) / max(n - 1, 1)) for i in range(min(n, len(xs)))})
        return [dict(x=xs[i], y=ys[i]) for i in idxs]

    def constraint_diagram(self, state_id):
        def pick(r):
            cd = r["charts"]["constraint"]
            curves = {k: self._sample_curve(cd.get("ws_kgm2", []), v, 5)
                      for k, v in (cd.get("curves_wkg") or {}).items() if isinstance(v, list)}
            return dict(
                chart=cd, ws_limits_kgm2=r["design"]["ws_limits_kgm2"],
                pw_required_wkg=r["design"]["pw_required_wkg"], wing_loading_driver=r["design"]["wing_loading_driver"],
                power_driver=r["design"]["power_driver"],
                constraint_summary=dict(design_point=cd.get("design"), sample_curves_wkg_vs_ws=curves))
        return self._slice("constraint_diagram", state_id, pick)

    def polar(self, state_id):
        def pick(r):
            rs = r["charts"]["range_speed"]
            vs, r_bol, r_eol, pb = rs.get("v_kmh", []), rs.get("range_bol_km", []), rs.get("range_eol_km", []), rs.get("p_batt_kw", [])
            idxs = sorted({round(i * (len(vs) - 1) / 5) for i in range(min(6, len(vs)))}) if vs else []
            rs_sum = [dict(v_kmh=vs[i], range_bol_km=r_bol[i], range_eol_km=r_eol[i], p_batt_kw=pb[i]) for i in idxs]
            return dict(
                cd0=r["summary"]["cd0"], oswald_e=r["summary"]["oswald_e"], ld_max=r["summary"]["ld_max"],
                cd0_source=r["design"]["cd0_source"], cd0_parts=r["design"]["cd0_parts"],
                range_speed=rs, range_speed_summary=rs_sum)
        return self._slice("polar", state_id, pick)

    def mission(self, state_id):
        def pick(r):
            pr = r["charts"]["payload_range"]
            fp = pr.get("fixed_pack", [])
            sw = pr.get("pack_swap_at_mtom", [])
            pr_sum = dict(
                design_payload_kg=pr.get("design_payload_kg"),
                fixed_pack_endpoints=[fp[0], fp[len(fp) // 2], fp[-1]] if len(fp) >= 3 else fp,
                pack_swap_endpoints=[sw[0], sw[len(sw) // 2], sw[-1]] if len(sw) >= 3 else sw,
            )
            return dict(mission=r["mission"], payload_range=pr, payload_range_summary=pr_sum, closure=r["closure"])
        return self._slice("mission", state_id, pick)

    def operating_cost(self, state_id, annual_hours=600.0, sortie_h=1.0, modular_packs=1):
        """Direct operating cost (USD/h, INR/h, USD/km, USD/seat-km, pack life, turnaround)."""
        from eacsize.cost import estimate_cost
        args = dict(annual_hours=annual_hours, sortie_h=sortie_h, modular_packs=modular_packs)

        def run():
            d, _ = self._inputs(state_id)
            res = self._results(d)
            return estimate_cost(res, d["inputs"], d["assumptions"], annual_hours=annual_hours,
                                 sortie_h=sortie_h, modular_packs=modular_packs)
        return self._call("operating_cost", state_id, args, run)

    def stability(self, state_id):
        """First-order longitudinal static stability from the sized geometry: tail volume coefficients, the
        stick-fixed neutral point, and the aft CG limit that keeps the minimum static margin. The CG itself is
        not modelled here, so this gives the limit the loading must respect, not a margin."""
        import math

        def run():
            state = self.states.get(state_id)
            res = self._results(self._inputs(state_id)[0])
            g = res["design"]["geometry"]
            ids = ("tail_aspect_ratio", "tail_efficiency", "fuselage_np_shift", "static_margin_min")
            refs = {i: state["assumptions"].get(f"stability.{i}", self.ledger.current_default(f"stability.{i}")) for i in ids}
            vals, _ = self.ledger.resolve({f"stability.{i}": v for i, v in refs.items()})
            ar_t, eta, dfus, sm = (vals[f"stability.{i}"] for i in ids)

            def slope(ar):                                    # Helmbold lift-curve slope, per radian
                return 2 * math.pi * ar / (2 + math.sqrt(4 + ar * ar))
            a_w, a_t = slope(g["AR"]), slope(ar_t)
            downwash = 2 * a_w / (math.pi * g["AR"])
            v_h = g["S_ht"] * g["tail_arm"] / (g["S"] * g["mac"])
            v_v = g["S_vt"] * g["tail_arm"] / (g["S"] * g["b"])
            np_ = 0.25 + eta * v_h * (a_t / a_w) * (1 - downwash) - dfus
            return dict(tail_volume_horizontal=v_h, tail_volume_vertical=v_v, wing_lift_slope_per_rad=a_w,
                        tail_lift_slope_per_rad=a_t, downwash_gradient=downwash, neutral_point_frac_mac=np_,
                        static_margin_min=sm, aft_cg_limit_frac_mac=np_ - sm,
                        assumptions={f"stability.{i}": dict(version=refs[i], value=vals[f"stability.{i}"]) for i in ids},
                        method="wing aerodynamic centre at 0.25 MAC; Helmbold slopes; downwash 2a/(pi AR); "
                               "fuselage shift and tail efficiency from the ledger (placeholders until researched)")
        return self._call("stability", state_id, {}, run)

    # --- Wave 1 first-principles physics & surrogate tools (DesignTeam/.venv_physics) -----------------
    def _physics_payload(self, state_id, extra=None):
        state = self.states.get(state_id)
        d, _ = self._inputs(state_id)
        res = self._results(d)
        ids = ("tail_aspect_ratio", "tail_efficiency", "fuselage_np_shift", "static_margin_min")
        refs = {i: state["assumptions"].get(f"stability.{i}", self.ledger.current_default(f"stability.{i}")) for i in ids}
        vals, _ = self.ledger.resolve({f"stability.{i}": v for i, v in refs.items()})
        payload = dict(
            geometry=res["design"]["geometry"],
            summary=res["summary"],
            performance=res["performance"],
            design=res["design"],
            mass_kg=res["mass_kg"],
            mission_results=res["mission"],
            mission=d["mission"],
            requirements=d["requirements"],
            assumptions=d["assumptions"],
            category=d["inputs"].get("category", "MOSAIC-LSA"),
            seats=d["inputs"].get("seats", 2),
            target_range_km=d["inputs"].get("target_range_km", 250.0),
            tail_ar_h=vals["stability.tail_aspect_ratio"],
            fuselage_np_shift=vals["stability.fuselage_np_shift"],
            static_margin_min=vals["stability.static_margin_min"],
            eac_input=d,
        )
        if extra:
            payload.update(extra)
        return payload

    def _physics_call(self, tool, state_id, args, extra=None):
        versions = self.physics.versions() if self.physics.available() else {}
        log_args = dict(args, solver_versions=versions)

        def run():
            payload = self._physics_payload(state_id, extra=extra() if callable(extra) else extra)
            return self.physics.run(tool, payload)
        return self._call(tool, state_id, log_args, run)

    def airfoil_polar(self, state_id, airfoil=None):
        """NeuralFoil 2D viscous polar (clean vs bug-contaminated) at cruise & stall Re for the wing t/c."""
        extra = dict(airfoil=airfoil) if airfoil else None
        return self._physics_call("airfoil_polar", state_id, dict(airfoil=airfoil), extra=extra)

    def wing_aero_3d(self, state_id, airfoil=None, washout_deg=-2.0):
        """AeroSandbox 3D VLM + NeuralFoil spanwise critical-section stall, Oswald e(lambda, AR), tip-stall risk."""
        extra = dict(airfoil=airfoil, washout_deg=washout_deg)
        return self._physics_call("wing_aero_3d", state_id, extra, extra=extra)

    def stability_avl(self, state_id, cg_frac_mac=0.30, airfoil=None):
        """3D aircraft VLM 6-DOF static & dynamic stability derivatives, neutral point, control powers, roll helix."""
        extra = dict(cg_frac_mac=cg_frac_mac, airfoil=airfoil)
        return self._physics_call("stability_avl", state_id, extra, extra=extra)

    def propeller_map(self, state_id, blades=3):
        """First-principles BEMT propeller analysis (NeuralFoil Clark-Y blade): static thrust, climb/cruise eta_p, M_tip."""
        extra = dict(blades=blades)
        return self._physics_call("propeller_map", state_id, extra, extra=extra)

    def wb_trim_envelope(self, state_id, cg_frac_mac=0.30, use_hs1_cg=True):
        """Forward flare-trim & aft static-margin CG envelope combining 3D VLM control power with hs1_weights CG."""
        def extra():
            cg_cases = {}
            if use_hs1_cg:
                try:
                    out = self._run_hs1(state_id, coupling="partial", close=False, mc=False, n=500, seed=0)
                    cg_cases = (out["report"].get("cg") or {}).get("cases") or {}
                except Exception:
                    cg_cases = {}
            return dict(cg_frac_mac=cg_frac_mac, cg_cases=cg_cases)
        return self._physics_call("wb_trim_envelope", state_id, dict(cg_frac_mac=cg_frac_mac, use_hs1_cg=use_hs1_cg),
                                  extra=extra)

    def hot_and_high(self, state_id, elevation_m=1500.0, isa_delta_c=20.0, mu_brake_wet=0.18, blades=3):
        """Hot-and-high density-altitude & wet-runway takeoff, climb, and landing performance using BEMT thrust."""
        extra = dict(elevation_m=elevation_m, isa_delta_c=isa_delta_c, mu_brake_wet=mu_brake_wet, blades=blades)
        return self._physics_call("hot_and_high", state_id, extra, extra=extra)

    # --- Wave 2 electric-aircraft core physics tools (DesignTeam/.venv_physics) -----------------------
    def battery_electrothermal(self, state_id, at_eol=True, ambient_c=30.0):
        """PyBaMM SPMe lumped-thermal sortie + low-SOC balked-landing go-around voltage sag & cell heating."""
        extra = dict(at_eol=at_eol, ambient_c=ambient_c)
        return self._physics_call("battery_electrothermal", state_id, extra, extra=extra)

    def powertrain_thermal(self, state_id, isa_delta_c=20.0, elevation_m=0.0):
        """CoolProp + 4-node transient stator/magnet/SiC-inverter/coolant hot-day climb thermal verification."""
        extra = dict(isa_delta_c=isa_delta_c, elevation_m=elevation_m)
        return self._physics_call("powertrain_thermal", state_id, extra, extra=extra)

    def propeller_acoustics(self, state_id, blades=3):
        """Gutin rotational + BPM broadband 300 m flyover noise (dBA) vs ICAO Annex 16 Chapter 10 limit."""
        extra = dict(blades=blades)
        return self._physics_call("propeller_acoustics", state_id, extra, extra=extra)

    def high_lift_sizing(self, state_id, flap_type="single_slotted", flap_chord_frac=0.25, flapped_span_frac=0.58):
        """NeuralFoil-anchored 2D->3D flap CL_max/CD0/Cm0 + Kuchemann-Weber cruise cooling drag."""
        extra = dict(flap_type=flap_type, flap_chord_frac=flap_chord_frac, flapped_span_frac=flapped_span_frac)
        return self._physics_call("high_lift_sizing", state_id, extra, extra=extra)

    def wing_box_sizing(self, state_id, material="composite_carbon"):
        """First-principles 20-station composite/metal wing-box V-n/gust sizing, tip deflection & flutter V_F."""
        extra = dict(material=material)
        return self._physics_call("wing_box_sizing", state_id, extra, extra=extra)

    def ess_packaging(self, state_id):
        """3D fuselage bay volumetric fit + 18 g forward crash retention & DO-311A containment mass sizer."""
        return self._physics_call("ess_packaging", state_id, {})

    def fleet_ops_doc(self, state_id, cooldown_min=10.0):
        """Multi-mission EoL dispatchability + 12 h discrete turnaround (1C/2C/quick-swap) & battery-life DOC."""
        extra = dict(cooldown_min=cooldown_min)
        return self._physics_call("fleet_ops_doc", state_id, extra, extra=extra)

    def compliance_matrix(self, state_id, use_hs1_cg=True):
        """Executable clause-by-clause cert rulebook (UL600/VLA/MOSAIC/FAR23/SC E-19) across Wave 1+2 physics."""
        def extra():
            cg_cases = {}
            if use_hs1_cg:
                try:
                    out = self._run_hs1(state_id, coupling="partial", close=False, mc=False, n=500, seed=0)
                    cg_cases = (out["report"].get("cg") or {}).get("cases") or {}
                except Exception:
                    cg_cases = {}
            return dict(cg_cases=cg_cases)
        return self._physics_call("compliance_matrix", state_id, dict(use_hs1_cg=use_hs1_cg), extra=extra)

    # --- Wave 3 multi-fidelity surrogate, UQ, DEP, coupled aeroelastic, 6-DOF JSBSim, QA & Research ---
    def mfk_surrogate(self, state_id):
        """SMT Multi-Fidelity Kriging fusing eacsize LF + Wave 1/2 physics HF + SLSQP optimum."""
        return self._physics_call("mfk_surrogate", state_id, {})

    def coupled_p90_optimise(self, state_id):
        """SALib global Sobol sensitivity + P10/P50/P90 reliability + SLSQP P90-safe optimisation."""
        return self._physics_call("coupled_p90_optimise", state_id, {})

    def dep_slipstream(self, state_id, n_props=6, blown_span_frac=0.65):
        """Actuator-disk + VLM blown-wing DEP lift augmentation, OEI V_MC, and cruise drag/mass trade."""
        extra = dict(n_props=n_props, blown_span_frac=blown_span_frac)
        return self._physics_call("dep_slipstream", state_id, extra, extra=extra)

    def aeroelastic_coupled(self, state_id, material="composite_carbon"):
        """Coupled static aeroelastic VLM <-> 20-station composite beam twist, aileron reversal V_R & flutter."""
        extra = dict(material=material)
        return self._physics_call("aeroelastic_coupled", state_id, extra, extra=extra)

    def flight_sim_6dof(self, state_id):
        """JSBSim 6-DOF time-domain takeoff (15 m) & landing (15 m) verification with VLM aero + BEMT thrust."""
        return self._physics_call("flight_sim_6dof", state_id, {})

    def discrepancy_audit(self, state_id):
        """MultiFidelityDiscrepancyAuditor: structured delta ledger of eacsize vs Wave 1+2 first-principles."""
        return self._physics_call("discrepancy_audit", state_id, {})

    def corner_stress_audit(self, state_id):
        """CornerStressAndLedgerAudit: simultaneous adverse-corner snowball test + cross-ledger contradictions."""
        return self._physics_call("corner_stress_audit", state_id, {})

    def correlated_priors(self, state_id, cell_wh_kg=None, c_rate_max=None, cycle_life_80pct=None, c2p_frac=None):
        """OpenTURNS Gaussian-copula correlated battery/powertrain priors & joint plausibility check."""
        extra = {k: v for k, v in dict(cell_wh_kg=cell_wh_kg, c_rate_max=c_rate_max,
                                       cycle_life_80pct=cycle_life_80pct, c2p_frac=c2p_frac).items() if v is not None}
        return self._physics_call("correlated_priors", state_id, extra, extra=extra or None)

    def fleet_analog_query(self, state_id, query_seats=None, query_mtom_kg=None, powertrain=None, top_k=6):
        """Structured nearest-neighbor search over fleet_clusters.csv & electric_aircraft.json."""
        extra = {k: v for k, v in dict(query_seats=query_seats, query_mtom_kg=query_mtom_kg,
                                       powertrain=powertrain, top_k=top_k).items() if v is not None}
        return self._physics_call("fleet_analog_query", state_id, extra, extra=extra)

    def _run_hs1(self, state_id, coupling="partial", close=True, mc=False, n=2000, seed=0):
        with _HS1_GUARD:
            lock = _HS1_LOCKS.setdefault((self.data_dir, state_id, coupling), threading.Lock())
        with lock:
            hs1_dir = os.path.join(self.data_dir, "hs1")
            state = self.states.get(state_id)
            d, _ = self._inputs(state_id)
            results = kernel.run_from_dict(copy.deepcopy(d))["results"]
            os.makedirs(hs1_dir, exist_ok=True)
            runs_json = os.path.join(hs1_dir, f"{state_id}.runs.json")
            with open(runs_json, "w") as f:
                json.dump([dict(id=state_id, label=state["meta"]["note"] or state_id, timestamp="", **d,
                                results=results)], f)
            bridge = kernel.HS1Bridge(runs_json, hs1_dir)
            selection = state["architecture"].get(WEIGHTS_SELECTION)
            if selection is not None:
                bridge.save_structure(state_id, selection)
            else:
                bridge.delete_structure(state_id)
            cached = bridge.get(state_id, coupling)
            if cached is not None and cached.get("options", {}).get("mc") == mc and cached.get("options", {}).get("close") == close:
                return cached
            return bridge.run(state_id, close=close, mc=mc, n=n, seed=seed, coupling=coupling)

    def weights(self, state_id, coupling="partial", close=True, mc=False, n=2000, seed=0):
        """Component weights (P10/P50/P90), CG, rule checks and MTOW closure from the WeightEstimation pipeline,
        using the state's structural selection (architecture.weights_selection; none = the default overlay)."""
        hs1_dir = os.path.join(self.data_dir, "hs1")
        calibration = kernel.HS1Bridge(os.path.join(hs1_dir, "none.json"), hs1_dir).calibration()
        args = dict(coupling=coupling, close=close, mc=mc, n=n, calibration=calibration["name"])
        return self._call("weights", state_id, args,
                          lambda: self._run_hs1(state_id, coupling=coupling, close=close, mc=mc, n=n, seed=seed),
                          seed=seed)

    def cg(self, state_id, seed=0):
        """Multi-case CG envelope (%MAC, x/z stations, empty, 2-pax, light pilot, bay-removed) from hs1_weights."""
        def run():
            out = self._run_hs1(state_id, coupling="partial", close=False, mc=False, n=500, seed=seed)
            rep = out["report"]
            return dict(cg=rep.get("cg"), mtow_p50_kg=(rep.get("mtow") or {}).get("p50"),
                        empty_weight_p50_kg=(rep.get("empty_weight") or {}).get("p50"),
                        structure_source=out.get("structure_config", {}).get("source"))
        return self._call("cg", state_id, {}, run, seed=seed)

    def cert_envelope(self, state_id, seed=0):
        """Dual-basis ASTM F2245 / FAR 23 load envelope, power-idle stall areas, rules C1-C9 and unverified criteria."""
        def run():
            out = self._run_hs1(state_id, coupling="partial", close=False, mc=False, n=500, seed=seed)
            rep = out["report"]
            return dict(envelope=rep.get("envelope"), stall_area_min_m2=rep.get("stall_area_min_m2"),
                        rule_flags=rep.get("rule_flags"), unverified_criteria=rep.get("unverified_criteria"),
                        cert_group_sensitivity=rep.get("cert_group_sensitivity"))
        return self._call("cert_envelope", state_id, {}, run, seed=seed)

    def analogs(self, state_id, seed=0):
        """Fleet analogs, component comparison vs eacsize, and Sobol variance sensitivities from hs1_weights."""
        def run():
            out = self._run_hs1(state_id, coupling="partial", close=True, mc=False, n=500, seed=seed)
            rep = out["report"]
            return dict(comparison=out.get("comparison"), empty_weight=rep.get("empty_weight"),
                        mtow=rep.get("mtow"), closure_point=out.get("closure_point"),
                        sobol=rep.get("sobol"), analogs=rep.get("analogs"),
                        calibration=rep.get("calibration"), rule_flags=rep.get("rule_flags"))
        return self._call("analogs", state_id, {}, run, seed=seed)

    # --- state and ledger tools -----------------------------------------------------------------------
    def optimise(self, state_id, variables, objective=None, max_evals=300, n_starts=3, seed=0, store=True):
        """Numerically optimise the named continuous variables for the state's objective (or the one given),
        inside their bounds and subject to the kernel's checks and the objective's constraints. When a better
        feasible point is found and ``store`` is set, it is stored as a child state. From an infeasible start, a
        point that is feasible or less infeasible counts as better; ``best.feasible`` says which. Phase 1
        optimises on the eacsize evaluation."""
        args = dict(variables=list(variables), objective=objective, max_evals=max_evals, n_starts=n_starts, store=store)

        def run():
            state = self.states.get(state_id)
            obj = objective or state["objective"]
            missing = [k for k in variables if k not in state["variables"]]
            if missing:
                raise StateError(f"not design variables: {missing}")
            d0, _ = self._inputs(state_id)

            def ev(vals):
                d = copy.deepcopy(d0)
                for k, v in vals.items():
                    sec, name, _ = locate(f"variables.{k}")
                    d[sec][name] = v
                return self._results(d)
            out = _opt.optimise(ev, {k: (state["variables"][k]["lo"], state["variables"][k]["hi"]) for k in variables},
                                {k: state["variables"][k]["value"] for k in variables}, obj, n_starts, max_evals, seed)
            out["child_state_id"] = None
            if store and out["improved"]:
                child = derive(state, state_id, self.agent, f"optimised {', '.join(variables)}",
                               variables=out["best"]["values"], objective=obj)
                out["child_state_id"] = self.states.put(child)
            return out
        return self._call("optimise", state_id, args, run, seed=seed)

    def derive_state(self, state_id, note="", requirements=None, architecture=None, variables=None,
                     assumptions=None, next_loop=False, bounds=None, budgets=None):
        """Store a child of a state with some values changed; returns the new state id. ``assumptions`` maps a
        ledger entry id to a version number."""
        args = dict(note=note, requirements=requirements or {}, architecture=architecture or {},
                    variables=variables or {}, assumptions=assumptions or {}, next_loop=next_loop,
                    bounds={k: list(v) for k, v in (bounds or {}).items()}, budgets=budgets)

        def run():
            for eid, ver in (assumptions or {}).items():
                self.ledger.version(eid, ver)
            child = derive(self.states.get(state_id), state_id, self.agent, note, requirements, architecture,
                           variables, assumptions, next_loop, bounds=bounds, budgets=budgets)
            for name, v in child["variables"].items():
                lo, hi = v["lo"], v["hi"]
                if (lo is not None and v["value"] < lo) or (hi is not None and v["value"] > hi):
                    raise StateError(f"variable {name} = {v['value']} is outside its bounds [{lo}, {hi}]")
            return dict(state_id=self.states.put(child))
        return self._call("derive_state", state_id, args, run)

    def set_budgets(self, state_id, budgets, note="cascade budgets"):
        """Set per-owner budget targets on a child state and return its id."""
        def run():
            child = derive(self.states.get(state_id), state_id, self.agent, note, budgets=budgets)
            return dict(state_id=self.states.put(child), budgets=budgets)
        return self._call("set_budgets", state_id, dict(budgets=budgets, note=note), run)

    def propose_ledger_change(self, entry_id, value, evidence, note="", distribution=None):
        """Propose a new value for a ledger entry. It becomes usable by the kernel only after a human review
        (``Ledger.review``); until then only what_if can evaluate it."""
        args = dict(entry_id=entry_id, value=value, evidence=evidence, note=note, distribution=distribution)

        def run():
            if not evidence:
                raise LedgerError("a proposal needs evidence: a list of {source, quote, tier}")
            ver = self.ledger.propose(entry_id, value, self.agent, evidence, distribution, note)
            return dict(entry_id=entry_id, version=ver, status="proposed")
        return self._call("propose_ledger_change", None, args, run, cache=False)

    # --- reading --------------------------------------------------------------------------------------
    def is_baseline_eligible(self, state_id):
        """True when every ledger version the state references is default or reviewed."""
        state = self.states.get(state_id)
        return all(self.ledger.version(e, v)["status"] in KERNEL_STATUSES for e, v in state["assumptions"].items())
