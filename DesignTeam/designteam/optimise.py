"""Bounded numeric optimiser for the continuous design variables (architecture doc, principle P3).

Standard library only: Nelder-Mead in the unit box with a penalty for infeasible points, restarted from seeded
random points, then a coordinate polish. Deterministic for a given seed.

Objective (the state's ``objective`` section):

    {"metric": "summary.mtom_kg", "sense": "min" | "max",
     "kernel_checks": true,                                  # the kernel's own fail-severity checks must pass
     "constraints": [{"metric": "summary.span_m", "max": 15.0}, {"metric": "...", "min": ...}]}
"""
from __future__ import annotations
import math, random

BIG = 1e6

# Default conceptual-design compliance margin policy (% inside binding regulatory/field limits).
DEFAULT_MARGINS = dict(
    vs0_pct=5.0,       # >= 5% below stall speed limit
    mtom_pct=5.0,      # >= 5% below category MTOM cap
    takeoff_pct=10.0,  # >= 10% inside take-off field length limit
    landing_pct=10.0,  # >= 10% inside landing field length limit
)

_MARGIN_MATCHERS = (
    ("Stall speed V_S0", "vs0_pct"),
    ("MTOM within ", "mtom_pct"),
    ("Take-off distance over 15 m", "takeoff_pct"),
    ("Landing distance over 15 m", "landing_pct"),
)


def with_default_margins(obj, margins=None, enforce_endurance=False):
    """Return a copy of ``obj`` with the compliance margin policy attached."""
    out = dict(obj)
    out["margins"] = dict(DEFAULT_MARGINS if margins is None else margins)
    if enforce_endurance:
        out["enforce_endurance"] = True
    return out


class ObjectiveError(ValueError):
    pass


def pick(results, path):
    v = results
    for k in path.split("."):
        if not isinstance(v, dict) or k not in v:
            raise ObjectiveError(f"results have no value {path!r}")
        v = v[k]
    return v


def check_objective(obj):
    if not isinstance(obj, dict) or not obj.get("metric") or obj.get("sense") not in ("min", "max"):
        raise ObjectiveError('an objective needs "metric" and "sense" ("min" or "max")')
    for c in obj.get("constraints", []):
        if not c.get("metric") or not ({"min", "max"} & set(c)):
            raise ObjectiveError(f"constraint {c} needs a metric and a min or max")
    return obj


def assess(results, obj):
    """(metric value, feasible, violation, list of violated constraints) for one kernel result."""
    violated, viol = [], 0.0
    if obj.get("kernel_checks", True):
        if not results["closure"].get("converged", True):
            violated.append("mass closure did not converge")
            viol += 10.0
        for c in results["checks"]:
            if c["severity"] == "fail":
                violated.append(c["name"])
                v, lim = c.get("value"), c.get("limit")
                rel = abs(v - lim) / max(abs(lim), 1e-9) if isinstance(v, (int, float)) and isinstance(lim, (int, float)) else 1.0
                viol += 1.0 + min(rel, 10.0)
        margins = obj.get("margins") or {}
        if margins:
            for c in results["checks"]:
                v, lim = c.get("value"), c.get("limit")
                if not isinstance(v, (int, float)) or not isinstance(lim, (int, float)) or lim <= 0:
                    continue
                for prefix, mkey in _MARGIN_MATCHERS:
                    pct = margins.get(mkey, 0.0)
                    if pct and pct > 0 and c["name"].startswith(prefix):
                        eff_lim = lim * (1.0 - pct / 100.0)
                        if v > eff_lim + 1e-9:
                            violated.append(f"{c['name']} ({pct:g}% margin: {v:.2f} > {eff_lim:.2f})")
                            viol += 0.5 + min((v - eff_lim) / max(abs(eff_lim), 1e-9), 10.0)
        if obj.get("enforce_endurance"):
            target_h = obj.get("target_endurance_h")
            actual_h = results.get("mission", {}).get("endurance_vmp_h")
            if target_h and target_h > 0 and (actual_h is None or actual_h < target_h * 0.999):
                violated.append(f"Endurance at V_mp ({actual_h or 0:.2f} h < {target_h:.2f} h)")
                viol += 1.0 + (10.0 if actual_h is None else min((target_h - actual_h) / target_h, 10.0))
    for c in obj.get("constraints", []):
        v = pick(results, c["metric"])
        for kind, sign in (("max", 1.0), ("min", -1.0)):
            if kind in c and (v is None or sign * (v - c[kind]) > 0):
                violated.append(f"{c['metric']} {kind} {c[kind]}")
                viol += 1.0 + (10.0 if v is None else min(abs(v - c[kind]) / max(abs(c[kind]), 1e-9), 10.0))
    value = pick(results, obj["metric"])
    return value, not violated, viol, violated


def minimise(fn, x0, n_starts=3, max_evals=300, seed=0, xtol=1e-4):
    """Minimise fn over the unit box [0,1]^n. fn(x) -> merit. Returns (best x, best merit, evaluations)."""
    n, rng, cache = len(x0), random.Random(seed), {}

    def f(x):
        x = tuple(min(1.0, max(0.0, round(v, 6))) for v in x)
        if x not in cache:
            cache[x] = fn(x) if len(cache) < max_evals else BIG * 10
        return cache[x], x

    def nelder_mead(start, step):
        simplex = [f(start)]
        for i in range(n):
            p = list(start)
            p[i] = p[i] + step if p[i] + step <= 1.0 else p[i] - step
            simplex.append(f(p))
        while len(cache) < max_evals:
            simplex.sort(key=lambda s: s[0])
            if max(abs(a - b) for s in simplex[1:] for a, b in zip(s[1], simplex[0][1])) < xtol:
                break
            cen = [sum(s[1][i] for s in simplex[:-1]) / n for i in range(n)]
            worst = simplex[-1]
            refl = f([c + (c - w) for c, w in zip(cen, worst[1])])
            if refl[0] < simplex[0][0]:
                exp = f([c + 2 * (c - w) for c, w in zip(cen, worst[1])])
                simplex[-1] = exp if exp[0] < refl[0] else refl
            elif refl[0] < simplex[-2][0]:
                simplex[-1] = refl
            else:
                con = f([c + 0.5 * (w - c) for c, w in zip(cen, worst[1])])
                if con[0] < worst[0]:
                    simplex[-1] = con
                else:
                    b = simplex[0][1]
                    simplex = [simplex[0]] + [f([bi + 0.5 * (si - bi) for bi, si in zip(b, s[1])]) for s in simplex[1:]]
        return min(simplex, key=lambda s: s[0])

    best = nelder_mead(list(x0), 0.15)
    for _ in range(n_starts - 1):
        cand = nelder_mead([rng.random() for _ in range(n)], 0.15)
        best = min(best, cand, key=lambda s: s[0])
    step = 0.02                                               # coordinate polish, also finds optima on a bound
    while step > xtol and len(cache) < max_evals:
        improved = False
        for i in range(n):
            for d in (step, -step):
                p = list(best[1])
                p[i] += d
                c = f(p)
                if c[0] < best[0] - 1e-12:
                    best, improved = c, True
        if not improved:
            step /= 2
    return list(best[1]), best[0], len(cache)


def optimise(evaluate, bounds, start, obj, n_starts=3, max_evals=300, seed=0):
    """Optimise ``obj`` over named variables. ``evaluate({name: value}) -> kernel results``;
    ``bounds`` = {name: (lo, hi)}; ``start`` = {name: value}."""
    check_objective(obj)
    names = list(bounds)
    for k in names:
        lo, hi = bounds[k]
        if lo is None or hi is None or not hi > lo:
            raise ObjectiveError(f"variable {k} needs finite bounds lo < hi to be optimised")
    sign = 1.0 if obj["sense"] == "min" else -1.0

    def values(x):
        return {k: bounds[k][0] + xi * (bounds[k][1] - bounds[k][0]) for k, xi in zip(names, x)}

    def point(vals):
        value, feasible, viol, violated = assess(evaluate(vals), obj)
        return dict(values=vals, metric=value, feasible=feasible, violation=viol, violated=violated)

    p0 = point(dict(start))
    scale = abs(p0["metric"]) if isinstance(p0["metric"], (int, float)) and p0["metric"] else 1.0

    def merit(x):
        p = point(values(x))
        if not isinstance(p["metric"], (int, float)) or not math.isfinite(p["metric"]):
            return BIG
        return sign * p["metric"] / scale + 100.0 * p["violation"]

    x0 = [min(1.0, max(0.0, (start[k] - bounds[k][0]) / (bounds[k][1] - bounds[k][0]))) for k in names]
    x, _, evals = minimise(merit, x0, n_starts, max_evals, seed)
    best = point(values(x))
    if p0["feasible"]:
        better = best["feasible"] and sign * best["metric"] < sign * p0["metric"]
    else:                                                     # infeasible start: feasible, or at least closer to it
        better = best["feasible"] or best["violation"] < p0["violation"]
    if not better:
        best = p0
    at_bounds = [k for k in names if min(abs(best["values"][k] - bounds[k][0]), abs(best["values"][k] - bounds[k][1]))
                 <= 1e-3 * (bounds[k][1] - bounds[k][0])]
    return dict(objective=obj, variables=names, bounds={k: list(bounds[k]) for k in names}, start=p0, best=best,
                improved=better, evaluations=evals, budget_exhausted=evals >= max_evals, at_bounds=at_bounds,
                n_starts=n_starts)
