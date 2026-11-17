"""Tool API (architecture doc, section 7.1): typed, permissioned, logged functions over the kernel.

Every tool is a function of a stored design state, the ledger and a seed. Each call is written to the tool-call
log, and each return value carries its ``call_id``. Agents get a ``ToolAPI`` bound to their role; a tool outside
the role's allow-list raises ``ToolError``.

Tools: evaluate, what_if, sweep, exchange_rates, constraint_diagram, polar, mission, stability, weights,
optimise, derive_state, propose_ledger_change. Change requests and findings are in reviews.py, research tickets
in tickets.py.
"""
from __future__ import annotations
import copy, json, os, time

from . import kernel
from . import optimise as _opt
from .fieldmap import HOME, WEIGHTS_SELECTION, locate, to_eacsize
from .ledger import KERNEL_STATUSES, Ledger, LedgerError, ROLES
from .log import ToolLog
from .state import StateError, StateStore, derive

_ALL = set(ROLES) | {"human"}
PERMISSIONS = {
    "evaluate": _ALL, "what_if": _ALL, "sweep": _ALL, "exchange_rates": _ALL,
    "constraint_diagram": {"flight_mechanics", "integrator", "checker", "human"},
    "polar": {"aerodynamics", "integrator", "checker", "human"},
    "mission": {"requirements_operations", "propulsion_energy", "integrator", "checker", "human"},
    "weights": {"structures_weights", "certification", "flight_mechanics", "integrator", "checker", "human"},
    "stability": {"flight_mechanics", "certification", "integrator", "checker", "human"},
    "derive_state": {"integrator", "human"},
    "optimise": {"integrator", "human"},
    "propose_ledger_change": _ALL,
}
RATE_OUTPUTS = ("mtom_kg", "oew_excl_battery_kg", "battery_kg", "battery_kwh", "range_cruise_km",
                "range_cruise_eol_km", "endurance_vmp_h", "vs0_kcas", "takeoff_15m_m", "roc_sl_cont_ms", "ld_max")


class ToolError(RuntimeError):
    pass


class ToolAPI:
    def __init__(self, data_dir, role="human", agent=None, use_cache=True):
        if role not in _ALL:
            raise ToolError(f"unknown role {role!r}")
        self.data_dir = os.path.abspath(data_dir)
        self.role, self.agent = role, agent or role
        self.states, self.ledger, self.log = StateStore(self.data_dir), Ledger(self.data_dir), ToolLog(self.data_dir)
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
        except (LedgerError, StateError, ValueError, KeyError, RuntimeError) as exc:   # ObjectiveError is a ValueError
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
                d, _ = self._inputs(state_id, allow_proposed=what_if, overrides={path: v})
                res = self._results(d)
                rows.append(dict(value=v, status=res["status"], **{k: res["summary"].get(k) for k in outputs}))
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

    def constraint_diagram(self, state_id):
        return self._slice("constraint_diagram", state_id, lambda r: dict(
            chart=r["charts"]["constraint"], ws_limits_kgm2=r["design"]["ws_limits_kgm2"],
            pw_required_wkg=r["design"]["pw_required_wkg"], wing_loading_driver=r["design"]["wing_loading_driver"],
            power_driver=r["design"]["power_driver"]))

    def polar(self, state_id):
        return self._slice("polar", state_id, lambda r: dict(
            cd0=r["summary"]["cd0"], oswald_e=r["summary"]["oswald_e"], ld_max=r["summary"]["ld_max"],
            cd0_source=r["design"]["cd0_source"], cd0_parts=r["design"]["cd0_parts"],
            range_speed=r["charts"]["range_speed"]))

    def mission(self, state_id):
        return self._slice("mission", state_id, lambda r: dict(
            mission=r["mission"], payload_range=r["charts"]["payload_range"], closure=r["closure"]))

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

    def weights(self, state_id, coupling="partial", close=True, mc=False, n=2000, seed=0):
        """Component weights (P10/P50/P90), CG, rule checks and MTOW closure from the WeightEstimation pipeline,
        using the state's structural selection (architecture.weights_selection; none = the default overlay)."""
        hs1_dir = os.path.join(self.data_dir, "hs1")
        calibration = kernel.HS1Bridge(os.path.join(hs1_dir, "none.json"), hs1_dir).calibration()
        args = dict(coupling=coupling, close=close, mc=mc, n=n, calibration=calibration["name"])

        def run():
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
            return bridge.run(state_id, close=close, mc=mc, n=n, seed=seed, coupling=coupling)
        return self._call("weights", state_id, args, run, seed=seed)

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
                     assumptions=None, next_loop=False, bounds=None):
        """Store a child of a state with some values changed; returns the new state id. ``assumptions`` maps a
        ledger entry id to a version number."""
        args = dict(note=note, requirements=requirements or {}, architecture=architecture or {},
                    variables=variables or {}, assumptions=assumptions or {}, next_loop=next_loop,
                    bounds={k: list(v) for k, v in (bounds or {}).items()})

        def run():
            for eid, ver in (assumptions or {}).items():
                self.ledger.version(eid, ver)
            child = derive(self.states.get(state_id), state_id, self.agent, note, requirements, architecture,
                           variables, assumptions, next_loop, bounds=bounds)
            for name, v in child["variables"].items():
                lo, hi = v["lo"], v["hi"]
                if (lo is not None and v["value"] < lo) or (hi is not None and v["value"] > hi):
                    raise StateError(f"variable {name} = {v['value']} is outside its bounds [{lo}, {hi}]")
            return dict(state_id=self.states.put(child))
        return self._call("derive_state", state_id, args, run)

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
