"""Mapping between the design state and the eacsize kernel inputs.

Every eacsize input field has exactly one home in the design state:

  requirements   what the aircraft must do (payload, mission, performance limits, certification category)
  architecture   discrete choices (sizing mode, gear, geometry mode, weights structural selection)
  variables      continuous design variables with bounds
  assumptions    everything eacsize flags as an assumption, held as ledger references (never raw values)
"""
from __future__ import annotations
from dataclasses import fields

from .kernel import eac_model
from .state import new_state

INPUT_HOME = {
    "requirements": ("seats", "seat_layout", "occupant_kg", "baggage_per_seat_kg", "payload_override_kg",
                     "category", "target", "target_range_km", "target_endurance_h", "size_at_eol"),
    "architecture": ("mode", "gear", "geometry_mode"),
    "variables": ("mtom_kg", "wing_loading_kgm2", "installed_power_kw", "wing_area_m2", "span_m",
                  "oew_override_kg"),
}
ASSUMPTION_VARIABLES = ("aspect_ratio", "taper", "t_c")      # eacsize assumptions that are design variables
WEIGHTS_SELECTION = "weights_selection"                      # architecture key: structural config for the weights

# Domain ownership for change-request enforcement (integrator and human may touch any field).
VARIABLE_OWNERS = {
    "aspect_ratio": {"aerodynamics", "structures_weights"},
    "taper": {"aerodynamics", "structures_weights"},
    "t_c": {"aerodynamics", "structures_weights"},
    "wing_loading_kgm2": {"aerodynamics", "flight_mechanics"},
    "wing_area_m2": {"aerodynamics", "flight_mechanics", "structures_weights"},
    "span_m": {"aerodynamics", "structures_weights", "flight_mechanics"},
    "installed_power_kw": {"propulsion_energy", "flight_mechanics"},
    "oew_override_kg": {"structures_weights"},
    "mtom_kg": {"structures_weights"},
}
ARCH_OWNERS = {
    "gear": {"aerodynamics", "structures_weights"},
    "mode": set(),
    "geometry_mode": {"flight_mechanics", "aerodynamics"},
    WEIGHTS_SELECTION: {"structures_weights", "propulsion_energy"},
}


def check_ownership(role, changes, ledger):
    """Return a list of ownership violations for ``role`` proposing ``changes``."""
    if role in ("integrator", "human"):
        return []
    bad = []
    for sec in ("variables", "bounds"):
        for k in (changes.get(sec) or {}):
            owners = VARIABLE_OWNERS.get(k, set())
            if role not in owners:
                who = ", ".join(sorted(owners)) or "integrator"
                bad.append(f"{sec}.{k} is owned by [{who}], not {role}; raise a finding instead")
    for k in (changes.get("architecture") or {}):
        owners = ARCH_OWNERS.get(k, set())
        if role not in owners:
            who = ", ".join(sorted(owners)) or "integrator"
            bad.append(f"architecture.{k} is owned by [{who}], not {role}; raise a finding instead")
    for eid in (changes.get("assumptions") or {}):
        try:
            owner = ledger.entry(eid)["owner"]
        except KeyError:
            continue
        if owner != role:
            bad.append(f"assumptions.{eid} is owned by [{owner}], not {role}; raise a finding or research ticket instead")
    return bad


def _build():
    home, ledger = {}, []                                    # (section, field) -> state section
    names = {}
    for sec, cls in eac_model.SECTIONS.items():
        for f in fields(cls):
            if f.name in names:
                raise RuntimeError(f"eacsize field {f.name} is in both {names[f.name]} and {sec}")
            names[f.name] = sec
            if sec == "inputs":
                where = [h for h, ks in INPUT_HOME.items() if f.name in ks]
                if not where:
                    raise RuntimeError(f"eacsize input {f.name} has no home in the design state (fieldmap.py)")
                home[sec, f.name] = where[0]
            elif sec == "assumptions" and f.name in ASSUMPTION_VARIABLES:
                home[sec, f.name] = "variables"
            elif f.metadata["assumption"]:
                home[sec, f.name] = "assumptions"
                ledger.append((sec, f.name))
            else:
                home[sec, f.name] = "requirements"
    return home, tuple(ledger)


HOME, LEDGER_FIELDS = _build()


def _meta(sec, name):
    return next(f for f in fields(eac_model.SECTIONS[sec]) if f.name == name).metadata


def coerce_inputs(d):
    """Complete, typed eacsize input dict from a partial one, plus the keys eacsize does not know."""
    out, unknown = {}, []
    for sec, cls in eac_model.SECTIONS.items():
        known = {f.name for f in fields(cls)}
        unknown += [f"{sec}.{k}" for k in d.get(sec, {}) if k not in known]
        out[sec] = eac_model.to_dict(eac_model.coerce(cls, d.get(sec, {})))
    return out, unknown


def from_eacsize(d, ledger, source="", concept="concept-1", created_by="human", note="", objective=None,
                 origin="legacy"):
    """Design state for an eacsize input dict (a preset or a stored run). Assumption values that are not yet in
    the ledger are imported as ``legacy:<source>`` versions. Returns (state, unknown keys that were dropped)."""
    full, unknown = coerce_inputs(d)
    req, arch, var, refs = {}, {WEIGHTS_SELECTION: None}, {}, {}
    for (sec, name), where in HOME.items():
        v = full[sec][name]
        if where == "requirements":
            req[name] = v
        elif where == "architecture":
            arch[name] = v
        elif where == "variables":
            m = _meta(sec, name)
            var[name] = dict(value=v, lo=m["lo"], hi=m["hi"])
        else:
            eid = f"{sec}.{name}"
            refs[eid] = ledger.find_or_import(eid, v, source or "unknown", origin)
    from .ledger import EXTRA_ENTRIES
    entries = ledger.entries()
    refs.update({eid: ledger.current_default(eid) for eid in EXTRA_ENTRIES if eid in entries})
    return new_state(req, arch, var, refs, concept=concept, created_by=created_by, note=note, source=source,
                     objective=objective), unknown


def to_eacsize(state, ledger, allow_proposed=False):
    """eacsize input dict for a state. Returns (dict, ids of proposed ledger entries used)."""
    values, proposed = ledger.resolve(state["assumptions"], allow_proposed)
    proposed = [p for p in proposed if tuple(p.split(".", 1)) in HOME]     # only eacsize entries reach eacsize
    out = {sec: {} for sec in eac_model.SECTIONS}
    for (sec, name), where in HOME.items():
        if where == "requirements":
            out[sec][name] = state["requirements"][name]
        elif where == "architecture":
            out[sec][name] = state["architecture"][name]
        elif where == "variables":
            out[sec][name] = state["variables"][name]["value"]
        else:
            out[sec][name] = values[f"{sec}.{name}"]
    return out, proposed


def locate(path):
    """``section.name`` of a state value -> (eacsize section, field, kind) where kind is the state section."""
    sec, _, name = path.partition(".")
    if sec == "assumptions":                                 # ledger id, e.g. assumptions.assumptions.pack_wh_kg or assumptions.pack_wh_kg
        esec, _, ename = name.partition(".")
        if HOME.get((esec, ename)) == "assumptions":
            return esec, ename, "assumptions"
        if HOME.get(("assumptions", name)) == "assumptions":
            return "assumptions", name, "assumptions"
    elif HOME.get((sec, name)) == "assumptions":             # direct ledger id like mission.reserve_min
        return sec, name, "assumptions"
    else:
        for (esec, ename), where in HOME.items():
            if where == sec and ename == name:
                return esec, ename, where
    raise KeyError(f"{path!r} is not a design-state value")
