"""Tool-call log: every kernel call with its inputs, seed, kernel commit and output hash (principle P6).

``calls.jsonl`` has one line per call; outputs are stored once per content hash in ``outputs/``. The log is the
only place results live, so any number can be traced to the call that produced it.
"""
from __future__ import annotations
import datetime, json, os, tempfile, threading

from .state import canonical, digest

_LOCK = threading.Lock()
VOLATILE = ("runtime_s",)                                 # excluded from the output hash


class ToolLog:
    def __init__(self, data_dir):
        self.dir = os.path.join(data_dir, "log")
        self.out_dir = os.path.join(self.dir, "outputs")
        os.makedirs(self.out_dir, exist_ok=True)
        self.path = os.path.join(self.dir, "calls.jsonl")

    def calls(self):
        if not os.path.exists(self.path):
            return []
        with open(self.path) as f:
            return [json.loads(line) for line in f if line.strip()]

    @staticmethod
    def key(tool, state_id, args, seed, commit):
        return digest(dict(tool=tool, state=state_id, args=args, seed=seed, commit=commit), 24)

    def find(self, key):
        """Latest successful call with this key, for reuse."""
        for c in reversed(self.calls()):
            if c["key"] == key and c["ok"]:
                return c
        return None

    def output(self, call_or_hash):
        h = call_or_hash["output_hash"] if isinstance(call_or_hash, dict) else call_or_hash
        with open(os.path.join(self.out_dir, h + ".json")) as f:
            return json.load(f)

    def get(self, call_id):
        for c in self.calls():
            if c["call_id"] == call_id:
                return c
        raise KeyError(f"no tool call {call_id}")

    def record(self, tool, state_id, args, seed, commit, role, agent, output=None, error=None, runtime_s=0.0,
               what_if=False, reused=None):
        stable = {k: v for k, v in output.items() if k not in VOLATILE} if isinstance(output, dict) else output
        h = None
        if error is None:
            h = digest(stable, 32)
            path = os.path.join(self.out_dir, h + ".json")
            if not os.path.exists(path):
                fd, tmp = tempfile.mkstemp(suffix=".tmp", dir=self.out_dir)
                with os.fdopen(fd, "w") as f:
                    json.dump(stable, f)
                os.replace(tmp, path)
        with _LOCK:
            n = len(self.calls()) + 1
            rec = dict(call_id=f"C{n:06d}", key=self.key(tool, state_id, args, seed, commit), tool=tool,
                       state_id=state_id, args=args, seed=seed, kernel_commit=commit, role=role, agent=agent,
                       timestamp=datetime.datetime.now().isoformat(timespec="seconds"), runtime_s=round(runtime_s, 4),
                       ok=error is None, error=error, output_hash=h, what_if=what_if, reused_from=reused)
            with open(self.path, "a") as f:
                f.write(canonical(rec) + "\n")
        return rec
