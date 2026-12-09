"""Design state: one immutable, content-hashed baseline (architecture doc, section 4).

A state holds inputs only. Results are never part of a state: they are the outputs of tool calls, stored in the
tool-call log and keyed by the state id (principle P1: only tools write results).
"""
from __future__ import annotations
import copy, hashlib, json, os, tempfile

SCHEMA = 1
SECTIONS = ("meta", "requirements", "objective", "architecture", "variables", "assumptions", "budgets", "issues")
META_KEYS = ("schema", "concept", "loop", "parent", "created_by", "note", "source")


class StateError(ValueError):
    pass


def canonical(obj) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), allow_nan=False)


def digest(obj, n=16) -> str:
    return hashlib.sha256(canonical(obj).encode()).hexdigest()[:n]


def new_state(requirements, architecture, variables, assumptions, concept="concept-1", loop=0, parent=None,
              created_by="human", note="", source="", objective=None, budgets=None, issues=None):
    return dict(
        meta=dict(schema=SCHEMA, concept=concept, loop=loop, parent=parent, created_by=created_by, note=note,
                  source=source),
        requirements=requirements, objective=objective or {}, architecture=architecture, variables=variables,
        assumptions=assumptions, budgets=budgets or {}, issues=issues or [])


def validate(state):
    if not isinstance(state, dict) or set(state) != set(SECTIONS):
        raise StateError(f"a design state has exactly the sections {SECTIONS}")
    meta = state["meta"]
    if set(meta) != set(META_KEYS) or meta["schema"] != SCHEMA:
        raise StateError(f"meta must hold {META_KEYS} with schema {SCHEMA}")
    for sec in ("requirements", "objective", "architecture", "variables", "assumptions", "budgets"):
        if not isinstance(state[sec], dict):
            raise StateError(f"{sec} must be an object")
    if not isinstance(state["issues"], list):
        raise StateError("issues must be a list")
    for name, v in state["variables"].items():
        if not isinstance(v, dict) or set(v) != {"value", "lo", "hi"}:
            raise StateError(f"variable {name} must be {{value, lo, hi}}")
        if isinstance(v["value"], bool) or not isinstance(v["value"], (int, float)):
            raise StateError(f"variable {name} must be numeric")
    for ref, ver in state["assumptions"].items():
        if isinstance(ver, bool) or not isinstance(ver, int):
            raise StateError(f"assumption {ref} must reference a ledger version number, not a value")
    try:
        canonical(state)
    except (TypeError, ValueError) as exc:
        raise StateError(f"state is not plain finite JSON: {exc}")
    return state


def state_id(state) -> str:
    return "S" + digest({k: state[k] for k in SECTIONS})


def derive(state, parent_id, created_by, note="", requirements=None, architecture=None, variables=None,
           assumptions=None, next_loop=False, objective=None, bounds=None, budgets=None):
    """A child state: the parent with some values changed. ``variables`` maps name -> new value."""
    s = copy.deepcopy(state)
    s["meta"].update(parent=parent_id, created_by=created_by, note=note,
                     loop=s["meta"]["loop"] + (1 if next_loop else 0))
    if objective is not None:
        s["objective"] = copy.deepcopy(objective)
    if budgets is not None:
        s["budgets"] = copy.deepcopy(budgets)
    for sec, ch in (("requirements", requirements), ("architecture", architecture), ("assumptions", assumptions)):
        for k, v in (ch or {}).items():
            if k not in s[sec]:
                raise StateError(f"{sec}.{k} is not in the state")
            s[sec][k] = v
    for k, v in (variables or {}).items():
        if k not in s["variables"]:
            raise StateError(f"variables.{k} is not in the state")
        s["variables"][k]["value"] = v
    for k, (lo, hi) in (bounds or {}).items():               # bounds may only be narrowed; the value follows
        if k not in s["variables"]:
            raise StateError(f"variables.{k} is not in the state")
        v = s["variables"][k]
        if lo is None or hi is None or not lo < hi or lo < v["lo"] - 1e-12 or hi > v["hi"] + 1e-12:
            raise StateError(f"bounds for {k} must satisfy {v['lo']} <= lo < hi <= {v['hi']}")
        v.update(lo=lo, hi=hi, value=min(hi, max(lo, v["value"])))
    return validate(s)


class StateStore:
    def __init__(self, data_dir):
        self.dir = os.path.join(data_dir, "states")
        os.makedirs(self.dir, exist_ok=True)

    def _path(self, sid):
        if not (isinstance(sid, str) and sid.startswith("S") and sid[1:].isalnum()):
            raise StateError(f"invalid state id {sid!r}")
        return os.path.join(self.dir, sid + ".json")

    def put(self, state) -> str:
        sid = state_id(validate(state))
        path = self._path(sid)
        if not os.path.exists(path):                      # immutable: same content, same file
            fd, tmp = tempfile.mkstemp(suffix=".tmp", dir=self.dir)
            with os.fdopen(fd, "w") as f:
                json.dump(state, f, indent=1, sort_keys=True)
            os.replace(tmp, path)
        return sid

    def get(self, sid):
        path = self._path(sid)
        if not os.path.exists(path):
            raise StateError(f"state {sid} not found")
        with open(path) as f:
            state = json.load(f)
        if state_id(state) != sid:
            raise StateError(f"state {sid} has been modified on disk")
        return state

    def ids(self):
        return sorted(f[:-5] for f in os.listdir(self.dir) if f.endswith(".json"))

    def lineage(self, sid):
        out = []
        while sid:
            out.append(sid)
            sid = self.get(sid)["meta"]["parent"]
        return out
