"""Research tickets (architecture doc, section 10): hypothesis -> evidence dossier -> human review.

A ticket concerns one ledger entry. The researcher answers it with a dossier; a dossier that recommends a change
creates a ``proposed`` ledger version, and the human review of that version closes the ticket.
"""
from __future__ import annotations
import datetime, json, os, tempfile, threading

_LOCK = threading.Lock()
STATUSES = ("open", "dossier_submitted", "closed")


class TicketError(ValueError):
    pass


class Tickets:
    def __init__(self, data_dir):
        os.makedirs(data_dir, exist_ok=True)
        self.path = os.path.join(data_dir, "tickets.json")

    def all(self):
        if not os.path.exists(self.path):
            return []
        with open(self.path) as f:
            return json.load(f)

    def _save(self, tickets):
        fd, tmp = tempfile.mkstemp(suffix=".tmp", dir=os.path.dirname(self.path))
        with os.fdopen(fd, "w") as f:
            json.dump(tickets, f, indent=1)
        os.replace(tmp, self.path)

    def get(self, ticket_id):
        for t in self.all():
            if t["id"] == ticket_id:
                return t
        raise TicketError(f"no research ticket {ticket_id}")

    def open(self, entry_id, hypothesis, opened_by, trigger, state_id=None, leverage=None, decision=""):
        """``decision`` says what result would change the design."""
        if not hypothesis or not hypothesis.strip():
            raise TicketError("a ticket needs a hypothesis")
        with _LOCK:
            tickets = self.all()
            dup = [t for t in tickets if t["entry_id"] == entry_id and t["status"] != "closed"]
            if dup:
                raise TicketError(f"{dup[0]['id']} is already open for {entry_id}")
            t = dict(id=f"T{len(tickets) + 1:04d}", entry_id=entry_id, hypothesis=hypothesis.strip(),
                     decision=decision, opened_by=opened_by, trigger=trigger, state_id=state_id, leverage=leverage,
                     status="open", opened=datetime.date.today().isoformat(), dossier=None, ledger_version=None,
                     agent_run=None, outcome=None, closed=None)
            tickets.append(t)
            self._save(tickets)
        return t

    def _update(self, ticket_id, **changes):
        with _LOCK:
            tickets = self.all()
            for t in tickets:
                if t["id"] == ticket_id:
                    t.update(changes)
                    self._save(tickets)
                    return t
        raise TicketError(f"no research ticket {ticket_id}")

    def submit_dossier(self, ticket_id, dossier, ledger_version, agent_run):
        if self.get(ticket_id)["status"] != "open":
            raise TicketError(f"{ticket_id} is not open")
        no_change = ledger_version is None                    # nothing to review: the dossier closes the ticket
        return self._update(ticket_id, dossier=dossier, ledger_version=ledger_version, agent_run=agent_run,
                            status="closed" if no_change else "dossier_submitted",
                            outcome=dossier["recommendation"] if no_change else None,
                            closed=datetime.date.today().isoformat() if no_change else None)

    def close_for_version(self, entry_id, version, outcome):
        """Called when a human reviews a ledger version: closes the ticket that proposed it."""
        for t in self.all():
            if t["entry_id"] == entry_id and t["ledger_version"] == version and t["status"] == "dossier_submitted":
                return self._update(t["id"], status="closed", outcome=outcome,
                                    closed=datetime.date.today().isoformat())
        return None


def leverage(api, state_id, metric=None):
    """Rank ledger entries by how much their uncertainty could move the objective: |elasticity of the objective|
    times the half-width of the kernel's valid range relative to the value. A first-order stand-in for the
    variance share of rule C6 until the weights Monte Carlo is in the loop."""
    state = api.states.get(state_id)
    metric = (metric or state["objective"].get("metric") or "summary.mtom_kg").split(".")[-1]
    rates = api.exchange_rates(state_id)["output"]["rates"]
    entries, rows = api.ledger.entries(), []
    for path, r in rates.items():
        if not path.startswith("assumptions."):
            continue
        eid = path[len("assumptions."):]
        e, el = entries[eid], r["elasticity"].get(metric)
        if el is None or e["lo"] is None or e["hi"] is None or not r["value"]:
            continue
        ver = e["versions"][state["assumptions"][eid]]
        rows.append(dict(entry_id=eid, label=e["label"], owner=e["owner"], value=r["value"], elasticity=el,
                         range=[e["lo"], e["hi"]], status=ver["status"], reviewer=ver["reviewer"],
                         leverage=abs(el) * (e["hi"] - e["lo"]) / 2 / abs(r["value"])))
    return dict(metric=metric, rows=sorted(rows, key=lambda x: -x["leverage"]))


def open_from_leverage(api, state_id, top_n=3, opened_by="orchestrator"):
    """Open tickets for the highest-leverage entries that no named human has reviewed."""
    tickets, lev, opened = Tickets(api.data_dir), leverage(api, state_id), []
    for r in lev["rows"]:
        if len(opened) >= top_n:
            break
        human = r["status"] == "reviewed" and not str(r["reviewer"]).startswith(("legacy:", "reference:"))
        if human:
            continue
        try:
            opened.append(tickets.open(
                r["entry_id"], opened_by=opened_by, trigger="leverage", state_id=state_id, leverage=r["leverage"],
                hypothesis=f"The value {r['value']:g} for '{r['label']}' is the best-supported value for this "
                           f"class of aircraft, and its plausible range is narrower than the kernel range "
                           f"{r['range'][0]:g} to {r['range'][1]:g}.",
                decision=f"{lev['metric']} changes by {r['elasticity']:+.2f}% per 1% change in this value."))
        except TicketError:
            continue
    return opened


def review(data_dir, entry_id, version, reviewer, accept, note=""):
    """The human gate: decide a proposed ledger version and close the ticket that produced it."""
    from .ledger import Ledger
    v = Ledger(data_dir).review(entry_id, version, reviewer, accept, note)
    ticket = Tickets(data_dir).close_for_version(entry_id, version, "accepted" if accept else "rejected")
    return dict(entry_id=entry_id, version=version, status=v["status"], reviewer=v["reviewer"],
                ticket=ticket["id"] if ticket else None)


def pending(data_dir):
    """Everything waiting for the reviewer: proposed ledger versions with their evidence and ticket."""
    from .ledger import Ledger
    ledger, tickets, rows = Ledger(data_dir), Tickets(data_dir).all(), []
    for eid, e in ledger.entries().items():
        for v in e["versions"]:
            if v["status"] != "proposed":
                continue
            t = next((t for t in tickets if t["entry_id"] == eid and t["ledger_version"] == v["version"]), None)
            in_use = [x for x in e["versions"] if x["status"] == "default"][-1]
            rows.append(dict(entry_id=eid, label=e["label"], unit=e["unit"], owner=e["owner"],
                             kernel_range=[e["lo"], e["hi"]], current_default=in_use["value"], version=v["version"],
                             proposed_value=v["value"], distribution=v["distribution"], proposer=v["proposer"],
                             date=v["date"], note=v["note"], evidence=v["evidence"],
                             ticket=None if t is None else dict(
                                 id=t["id"], hypothesis=t["hypothesis"], decision=t["decision"], leverage=t["leverage"],
                                 summary=t["dossier"]["summary"], conflicts=t["dossier"].get("conflicts", ""),
                                 confidence=t["dossier"]["confidence"], agent_run=t["agent_run"])))
    return rows
