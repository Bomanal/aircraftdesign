"""Phase 0 acceptance: presets and stored eacsize runs round-trip through the design state and reproduce exactly.

For each case: eacsize inputs -> design state (+ ledger) -> stored -> eacsize inputs must be identical, and the
``evaluate`` tool must return exactly what eacsize returns when run directly. For stored runs the result is also
compared with what is saved in runs.json; the ``calibration`` block of runs saved before its format changed is reported separately and
is not a numeric difference.
"""
from __future__ import annotations
import copy, json, os

from . import kernel
from .fieldmap import coerce_inputs, from_eacsize
from .state import canonical
from .tools import ToolAPI

INPUT_SECTIONS = ("inputs", "mission", "requirements", "assumptions")


def _strip(res):
    return {k: v for k, v in res.items() if k != "runtime_s"}


def _diff(a, b, path="", out=None, limit=5):
    out = [] if out is None else out
    if len(out) >= limit:
        return out
    if isinstance(a, dict) and isinstance(b, dict):
        for k in sorted(set(a) | set(b)):
            _diff(a.get(k), b.get(k), f"{path}.{k}" if path else k, out, limit)
    elif isinstance(a, list) and isinstance(b, list) and len(a) == len(b):
        for i, (x, y) in enumerate(zip(a, b)):
            _diff(x, y, f"{path}[{i}]", out, limit)
    elif canonical(a) != canonical(b):
        out.append(f"{path}: {a!r} != {b!r}")
    return out


def check_case(api, name, inputs, stored_results=None):
    """One case. Returns dict(name, state_id, inputs_ok, results_ok, stored_ok, detail)."""
    full, unknown = coerce_inputs(inputs)
    state, _ = from_eacsize(inputs, api.ledger, source=name, note=name)
    sid = api.states.put(state)
    back, _ = api._inputs(sid)
    direct = _strip(kernel.run_from_dict(copy.deepcopy(full))["results"])
    via_tool = api.evaluate(sid)["output"]
    detail = _diff(full, back) + _diff(direct, via_tool)
    out = dict(name=name, state_id=sid, inputs_ok=canonical(full) == canonical(back),
               results_ok=canonical(direct) == canonical(via_tool), stored_ok=None, unknown_keys=unknown,
               detail=detail)
    if stored_results is not None:
        d = _diff(_strip(stored_results), via_tool, limit=10 ** 6)
        real = [x for x in d if not x.startswith("calibration.")]   # calibration block: record format changed
        out.update(stored_ok=not real, stored_format_only=bool(d) and not real, stored_detail=real)
    return out


def run(data_dir, runs_json=None):
    api = ToolAPI(data_dir, role="human", use_cache=False)
    api.ledger.seed()
    cases = [check_case(api, f"preset:{n}", kernel.preset(n)) for n in kernel.PRESETS]
    runs_json = runs_json or os.path.join(kernel.WPP_DIR, "runs", "runs.json")
    if os.path.exists(runs_json):
        with open(runs_json) as f:
            for r in json.load(f):
                cases.append(check_case(api, f"run:{r['id']}", {s: r.get(s, {}) for s in INPUT_SECTIONS},
                                        r["results"]))
    return cases


def report(cases):
    lines, ok = [], True
    for c in cases:
        good = c["inputs_ok"] and c["results_ok"]
        ok = ok and good
        stored = "" if c["stored_ok"] is None else "  stored: DIFFERS" if not c["stored_ok"] else \
            "  stored: same numbers, older calibration record" if c["stored_format_only"] else "  stored: same"
        lines.append(f"{'PASS' if good else 'FAIL'}  {c['name']:<34} {c['state_id']}{stored}")
        for d in c["detail"] + (c.get("stored_detail") or [])[:3]:
            lines.append(f"        {d}")
        if c["unknown_keys"]:
            lines.append(f"        dropped keys eacsize no longer has: {c['unknown_keys']}")
    n_stored = [c for c in cases if c["stored_ok"] is not None]
    lines.append(f"{sum(c['inputs_ok'] and c['results_ok'] for c in cases)}/{len(cases)} cases round-trip and "
                 f"reproduce eacsize exactly; {sum(c['stored_ok'] for c in n_stored)}/{len(n_stored)} stored runs "
                 f"match their saved results "
                 f"({sum(c['stored_format_only'] for c in n_stored)} of them saved with an older calibration block)")
    return "\n".join(lines), ok
