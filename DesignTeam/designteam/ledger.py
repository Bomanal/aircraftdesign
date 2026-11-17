"""Assumption ledger: the single gate between judgement and the numeric path (architecture doc, section 5).

Each entry has immutable versions. A design state references ``entry id -> version``; the kernel is given the
value of a version only when its status is ``default`` or ``reviewed``. A ``proposed`` version can be evaluated
in a what-if run only, and a ``rejected`` one never.
"""
from __future__ import annotations
import datetime, json, os, tempfile, threading
from dataclasses import fields

from .state import canonical

SCHEMA = 1
KERNEL_STATUSES = ("default", "reviewed")
STATUSES = ("default", "proposed", "reviewed", "rejected")
ROLES = ("integrator", "requirements_operations", "aerodynamics", "structures_weights", "propulsion_energy",
         "flight_mechanics", "certification", "checker", "researcher")
GROUP_OWNER = {"Battery": "propulsion_energy", "Propulsion": "propulsion_energy", "Aerodynamics": "aerodynamics",
               "Weights": "structures_weights", "Geometry": "structures_weights", "Ground": "flight_mechanics",
               "Mission": "propulsion_energy"}
FIELD_OWNER = {"assumptions.c_ht": "flight_mechanics", "assumptions.c_vt": "flight_mechanics",
               "assumptions.tail_arm_frac": "flight_mechanics", "mission.reserve_min": "requirements_operations"}
PLACEHOLDER = "placeholder: typical light-aircraft value, not yet sourced; needs research"
EXTRA_ENTRIES = {       # assumptions used by designteam tools, not by eacsize: id -> (definition, default, source)
    "stability.tail_aspect_ratio": (dict(label="Horizontal-tail aspect ratio", unit="-", group="Stability",
                                         owner="flight_mechanics", lo=3.0, hi=6.0), 4.5, PLACEHOLDER),
    "stability.tail_efficiency": (dict(label="Tail dynamic-pressure ratio", unit="-", group="Stability",
                                       owner="flight_mechanics", lo=0.8, hi=1.0), 0.9, PLACEHOLDER),
    "stability.fuselage_np_shift": (dict(label="Forward shift of neutral point due to fuselage, fraction of MAC",
                                         unit="-", group="Stability", owner="flight_mechanics", lo=0.0, hi=0.15),
                                    0.05, PLACEHOLDER),
    "stability.static_margin_min": (dict(label="Minimum static margin, fraction of MAC", unit="-", group="Stability",
                                         owner="flight_mechanics", lo=0.03, hi=0.20), 0.10, PLACEHOLDER),
}
_LOCK = threading.Lock()


class LedgerError(ValueError):
    pass


def _today():
    return datetime.date.today().isoformat()


def _kind(default, options):
    if options:
        return "choice"
    if isinstance(default, bool):
        return "bool"
    if isinstance(default, (int, float)):
        return "number"
    return "text"


def kernel_entries(ledger_fields):
    """Entry definitions for the kernel's assumption fields: ``{entry id: (definition, default value)}``."""
    from .kernel import eac_model
    out = {}
    for sec, name in ledger_fields:
        f = next(x for x in fields(eac_model.SECTIONS[sec]) if x.name == name)
        m, eid = f.metadata, f"{sec}.{name}"
        out[eid] = (dict(id=eid, label=m["label"], unit=m["unit"], group=m["group"],
                         owner=FIELD_OWNER.get(eid) or GROUP_OWNER[m["group"]], kind=_kind(f.default, m["options"]),
                         options=m["options"], lo=m["lo"], hi=m["hi"], sensitivity=m["sens"]),
                    (f.default, m["source"]))
    return out


class Ledger:
    def __init__(self, data_dir):
        os.makedirs(data_dir, exist_ok=True)
        self.path = os.path.join(data_dir, "ledger.json")

    # --- storage --------------------------------------------------------------------------------------
    def _load(self):
        if not os.path.exists(self.path):
            return dict(schema=SCHEMA, entries={})
        with open(self.path) as f:
            return json.load(f)

    def _save(self, data):
        fd, tmp = tempfile.mkstemp(suffix=".tmp", dir=os.path.dirname(self.path))
        with os.fdopen(fd, "w") as f:
            json.dump(data, f, indent=1)
        os.replace(tmp, self.path)

    # --- seeding from the kernel ----------------------------------------------------------------------
    def seed(self):
        """Create one entry per kernel assumption, version 0 = the kernel default. Safe to repeat. If a kernel
        default has changed since seeding, a new ``default`` version is appended; older versions stay, so states
        that reference them still reproduce."""
        from .fieldmap import LEDGER_FIELDS
        added = []
        with _LOCK:
            data = self._load()
            defs = kernel_entries(LEDGER_FIELDS)
            for eid, (d, default, source) in EXTRA_ENTRIES.items():
                defs[eid] = (dict(d, id=eid, kind="number", options=None, sensitivity=""), (default, source))
            for eid, (definition, (default, source)) in defs.items():
                e = data["entries"].get(eid)
                if e is None:
                    e = data["entries"][eid] = dict(definition, versions=[])
                else:
                    e.update(definition)
                defaults = [v for v in e["versions"] if v["status"] == "default"]
                if not defaults or canonical(defaults[-1]["value"]) != canonical(default):
                    e["versions"].append(dict(
                        version=len(e["versions"]), value=default, distribution=None,
                        evidence=[dict(source=source, tier="kernel")] if source else [], status="default",
                        proposer="kernel", reviewer=None, date=_today(), note="kernel default", sobol_share=None))
                    added.append(eid)
            self._save(data)
        return added

    # --- reading --------------------------------------------------------------------------------------
    def entries(self):
        return self._load()["entries"]

    def entry(self, eid):
        e = self._load()["entries"].get(eid)
        if e is None:
            raise LedgerError(f"no ledger entry {eid!r}")
        return e

    def version(self, eid, version):
        vs = self.entry(eid)["versions"]
        if not (isinstance(version, int) and 0 <= version < len(vs)):
            raise LedgerError(f"{eid} has no version {version}")
        return vs[version]

    def current_default(self, eid):
        return [v for v in self.entry(eid)["versions"] if v["status"] == "default"][-1]["version"]

    def default_refs(self):
        return {eid: [v for v in e["versions"] if v["status"] == "default"][-1]["version"]
                for eid, e in self.entries().items()}

    def resolve(self, refs, allow_proposed=False):
        """Values for ``{entry id: version}``. Returns (values, proposed ids). Refuses rejected versions always,
        and proposed versions unless ``allow_proposed`` (a what-if)."""
        entries, values, proposed = self.entries(), {}, []
        for eid, ver in refs.items():
            if eid not in entries or not 0 <= ver < len(entries[eid]["versions"]):
                raise LedgerError(f"state references unknown ledger version {eid} v{ver}")
            v = entries[eid]["versions"][ver]
            if v["status"] == "rejected":
                raise LedgerError(f"{eid} v{ver} was rejected and cannot be evaluated")
            if v["status"] == "proposed":
                if not allow_proposed:
                    raise LedgerError(f"{eid} v{ver} is proposed, not reviewed: only a what-if can use it")
                proposed.append(eid)
            values[eid] = v["value"]
        return values, proposed

    # --- writing --------------------------------------------------------------------------------------
    @staticmethod
    def _check_value(e, value):
        k = e["kind"]
        if k == "choice" and value not in e["options"]:
            raise LedgerError(f"{e['id']}: {value!r} is not one of {e['options']}")
        if k == "bool" and not isinstance(value, bool):
            raise LedgerError(f"{e['id']}: expected true or false")
        if k == "number":
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise LedgerError(f"{e['id']}: expected a number")
            lo, hi = e["lo"], e["hi"]
            if (lo is not None and value < lo) or (hi is not None and value > hi):
                raise LedgerError(f"{e['id']}: {value} is outside the kernel's valid range [{lo}, {hi}]")
        if k == "text" and not isinstance(value, str):
            raise LedgerError(f"{e['id']}: expected text")

    def _append(self, eid, value, status, proposer, reviewer, evidence, distribution, note):
        with _LOCK:
            data = self._load()
            e = data["entries"].get(eid)
            if e is None:
                raise LedgerError(f"no ledger entry {eid!r}")
            self._check_value(e, value)
            default = e["versions"][0]["value"]
            if e["kind"] == "number" and isinstance(default, float):
                value = float(value)
            n = len(e["versions"])
            e["versions"].append(dict(version=n, value=value, distribution=distribution, evidence=evidence or [],
                                      status=status, proposer=proposer, reviewer=reviewer, date=_today(), note=note,
                                      sobol_share=None))
            self._save(data)
        return n

    def propose(self, eid, value, proposer, evidence=None, distribution=None, note=""):
        """Add a ``proposed`` version. ``evidence`` is a list of {source, quote, tier}."""
        return self._append(eid, value, "proposed", proposer, None, evidence, distribution, note)

    def review(self, eid, version, reviewer, accept, note=""):
        """A human decision on a proposed version."""
        if not reviewer or not str(reviewer).strip():
            raise LedgerError("a review needs the reviewer's name")
        with _LOCK:
            data = self._load()
            try:
                v = data["entries"][eid]["versions"][version]
            except (KeyError, IndexError, TypeError):
                raise LedgerError(f"no ledger version {eid} v{version}")
            if v["status"] != "proposed":
                raise LedgerError(f"{eid} v{version} is {v['status']}; only a proposed version can be reviewed")
            v.update(status="reviewed" if accept else "rejected", reviewer=str(reviewer), date=_today())
            if note:
                v["note"] = (v["note"] + " | " if v["note"] else "") + note
            self._save(data)
        return v

    def find_or_import(self, eid, value, source, origin="legacy"):
        """Version of ``eid`` holding ``value`` that the kernel may use; if there is none, import the value as a
        reviewed version attributed to ``<origin>:<source>``. ``legacy`` = values already used in runs made before
        the ledger; ``reference`` = values describing a reference aircraft in a validation case."""
        for v in self.entry(eid)["versions"]:
            if v["status"] in KERNEL_STATUSES and canonical(v["value"]) == canonical(value):
                return v["version"]
        with _LOCK:                                       # legacy values may lie outside today's kernel range
            data = self._load()
            e = data["entries"][eid]
            n = len(e["versions"])
            e["versions"].append(dict(version=n, value=value, distribution=None, evidence=[], status="reviewed",
                                      proposer=f"{origin}:{source}", reviewer=f"{origin}:{source}", date=_today(),
                                      note="imported, not independently reviewed",
                                      sobol_share=None))
            self._save(data)
        return n
