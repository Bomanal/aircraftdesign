"""Change requests and findings (architecture doc, sections 9.3 and 9.4).

A change request (CR) proposes deltas to a baseline. Its effect is not claimed by the proposer: it is computed
here by the kernel when the CR is raised, and recomputed by the change board before any decision.

A finding is an objection or observation against a baseline or a CR. A ``blocker`` finding from the checker or
the certification agent stops a CR, or stops a baseline passing a gate, until a human answers it.
"""
from __future__ import annotations
import datetime, json, os, tempfile, threading

from .fieldmap import check_ownership
from .optimise import assess
from .state import canonical
from .tools import ToolAPI

_LOCK = threading.Lock()
KINDS = ("improvement", "credibility")
SEVERITIES = ("info", "concern", "blocker")
BLOCKING_ROLES = ("checker", "certification")


class ReviewError(ValueError):
    pass


class Reviews:
    def __init__(self, data_dir):
        os.makedirs(data_dir, exist_ok=True)
        self.data_dir, self.path = data_dir, os.path.join(data_dir, "reviews.json")

    def _load(self):
        if not os.path.exists(self.path):
            return dict(change_requests=[], findings=[])
        with open(self.path) as f:
            return json.load(f)

    def _save(self, d):
        fd, tmp = tempfile.mkstemp(suffix=".tmp", dir=self.data_dir)
        with os.fdopen(fd, "w") as f:
            json.dump(d, f, indent=1)
        os.replace(tmp, self.path)

    def change_requests(self, base_state_id=None, status=None):
        return [c for c in self._load()["change_requests"]
                if (base_state_id is None or c["base_state_id"] == base_state_id) and (status is None or c["status"] == status)]

    def findings(self, state_id=None, status=None):
        return [f for f in self._load()["findings"]
                if (state_id is None or f["state_id"] == state_id) and (status is None or f["status"] == status)]

    def get_cr(self, cr_id):
        for c in self._load()["change_requests"]:
            if c["id"] == cr_id:
                return c
        raise ReviewError(f"no change request {cr_id}")

    def update_cr(self, cr_id, **changes):
        with _LOCK:
            d = self._load()
            for c in d["change_requests"]:
                if c["id"] == cr_id:
                    c.update(changes)
                    self._save(d)
                    return c
        raise ReviewError(f"no change request {cr_id}")

    def raise_finding(self, state_id, raised_by, severity, text, subject="baseline"):
        if severity not in SEVERITIES:
            raise ReviewError(f"severity must be one of {SEVERITIES}")
        if severity == "blocker" and raised_by not in BLOCKING_ROLES:
            raise ReviewError(f"only {BLOCKING_ROLES} can raise a blocker; use 'concern'")
        if not text or not text.strip():
            raise ReviewError("a finding needs text")
        with _LOCK:
            d = self._load()
            f = dict(id=f"F{len(d['findings']) + 1:04d}", state_id=state_id, subject=subject, raised_by=raised_by,
                     severity=severity, text=text.strip(), status="open", answer=None,
                     date=datetime.date.today().isoformat())
            d["findings"].append(f)
            self._save(d)
        return f

    def answer_finding(self, finding_id, answered_by, answer):
        with _LOCK:
            d = self._load()
            for f in d["findings"]:
                if f["id"] == finding_id:
                    f.update(status="answered", answer=answer, answered_by=answered_by)
                    self._save(d)
                    return f
        raise ReviewError(f"no finding {finding_id}")

    # --- change requests ---------------------------------------------------------------------------------------
    def raise_cr(self, base_state_id, proposer, kind, changes, rationale, profile_version="",
                 enforce_ownership=False):
        """Store a CR with its kernel-computed effect. ``changes`` may hold variables {name: value},
        bounds {name: [lo, hi]}, architecture {name: choice} and assumptions {ledger id: version}."""
        if kind not in KINDS:
            raise ReviewError(f"kind must be one of {KINDS}")
        if not rationale or not rationale.strip():
            raise ReviewError("a change request needs a rationale")
        changes = {k: v for k, v in (changes or {}).items() if v}
        if not changes or set(changes) - {"variables", "bounds", "architecture", "assumptions"}:
            raise ReviewError("changes must hold at least one of: variables, bounds, architecture, assumptions")
        for k, b in (changes.get("bounds") or {}).items():
            if not isinstance(b, (list, tuple)) or len(b) != 2 or any(isinstance(x, bool) or not isinstance(x, (int, float)) for x in b) or not b[0] < b[1]:
                raise ReviewError(f"bounds.{k}: give [lo, hi] with numeric lo < hi")
        for eid, ver in (changes.get("assumptions") or {}).items():
            if isinstance(ver, bool) or not isinstance(ver, int):
                raise ReviewError(f"assumptions.{eid}: give a reviewed ledger version number, not a value. To change "
                                  f"the value itself, open a research ticket.")
        if enforce_ownership:
            ledger = ToolAPI(self.data_dir, role="human").ledger
            bad = check_ownership(proposer, changes, ledger)
            if bad:
                raise ReviewError("; ".join(bad))
        effect = compute_effect(self.data_dir, base_state_id, changes)
        with _LOCK:
            d = self._load()
            cr = dict(id=f"CR{len(d['change_requests']) + 1:04d}", base_state_id=base_state_id, proposer=proposer,
                      profile_version=profile_version, kind=kind, changes=changes, rationale=rationale.strip(),
                      effect=effect, status="parked" if effect["what_if"] else "open", verdict=None, decision=None,
                      date=datetime.date.today().isoformat())
            d["change_requests"].append(cr)
            self._save(d)
        return cr


def deduplicate_crs(crs):
    """Group identical open CRs (same kind + canonical changes) into clusters so the checker can review
    distinct proposals without wasting turns on duplicates. Returns list of (primary_cr, duplicate_ids)."""
    groups = {}
    for c in crs:
        key = (c["kind"], canonical(c["changes"]))
        groups.setdefault(key, []).append(c)
    return [(items[0], [x["id"] for x in items[1:]]) for items in groups.values()]


def compute_effect(data_dir, base_state_id, changes):
    """What the kernel says a set of changes does to a baseline. Deterministic: the board calls this again and
    must get the same answer."""
    api = ToolAPI(data_dir, role="integrator", agent="change-board")
    base = api.states.get(base_state_id)
    if not base["objective"]:
        raise ReviewError("the baseline has no objective")
    child_id = api.derive_state(
        base_state_id, note="change request", variables=changes.get("variables"), architecture=changes.get("architecture"),
        assumptions={k: int(v) for k, v in (changes.get("assumptions") or {}).items()},
        bounds=changes.get("bounds"))["output"]["state_id"]
    what_if = not api.is_baseline_eligible(child_id)
    before = api.evaluate(base_state_id)
    after = api.what_if(child_id) if what_if else api.evaluate(child_id)
    r_after = after["output"]["results"] if what_if else after["output"]
    m0, f0, v0, _ = assess(before["output"], base["objective"])
    m1, f1, v1, failed = assess(r_after, base["objective"])
    sign = 1.0 if base["objective"]["sense"] == "min" else -1.0
    gain = None if m0 in (None, 0) or m1 is None else -sign * (m1 - m0) / abs(m0) * 100
    return dict(child_state_id=child_id, what_if=what_if, metric=base["objective"]["metric"], before=m0, after=m1,
                gain_pct=gain, feasible_before=f0, feasible_after=f1, violation_before=v0, violation_after=v1,
                failed_after=failed, output_hash_before=before["output_hash"], output_hash_after=after["output_hash"])
