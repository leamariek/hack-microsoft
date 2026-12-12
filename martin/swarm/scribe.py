"""Scribe: append-only JSONL decision log per the schema in swarm/contract.py. One line per call, flushed, thread-safe."""
from __future__ import annotations

import json
import os
import threading
import time

EVENTS = {"proposal", "veto", "held", "send", "receipt", "halt", "note", "stop", "start", "state"}


def _clean(o):
    try:
        json.dumps(o)
        return o
    except (TypeError, ValueError):
        return json.loads(json.dumps(o, default=str))


class Scribe:
    def __init__(self, path: str, run_id: str):
        self.path = path
        self.run_id = run_id
        self._lock = threading.Lock()
        d = os.path.dirname(os.path.abspath(path))
        os.makedirs(d, exist_ok=True)
        self._f = open(path, "a", encoding="utf-8")

    def log(self, tick, agent, event, reason, evidence=None, cost_usd=0.0, result="", keys=None, state=None):
        row = {"ts": time.time(), "tick": int(tick or 0), "run": self.run_id, "agent": str(agent),
               "event": str(event), "reason": str(reason or ""), "evidence": _clean(evidence or {}),
               "cost_usd": float(cost_usd or 0.0), "result": str(result or ""),
               "keys": [str(k) for k in (keys or [])]}
        if state is not None:
            row["state"] = _clean(state)
        line = json.dumps(row, ensure_ascii=False)
        with self._lock:
            self._f.write(line + "\n")
            self._f.flush()
        return row

    def state_row(self, tick, snapshot_dict):
        s = snapshot_dict or {}

        def f(k, d=0.0):
            try:
                return float(s.get(k, d) or 0.0)
            except (TypeError, ValueError):
                return d
        budget, spent = f("budget"), f("spent")
        state = {"cash": f("cash"),
                 "budget_left": f("budget_left", budget - spent) if "budget_left" in s else budget - spent,
                 "spent": spent, "alive": int(s.get("alive", s.get("alive_sats", 0)) or 0),
                 "revenue_per_tick": f("revenue_per_tick")}
        return self.log(tick, "scribe", "state", "state snapshot", evidence={"nev": s.get("nev")},
                        state=state)

    def close(self):
        with self._lock:
            if not self._f.closed:
                self._f.close()


if __name__ == "__main__":
    import tempfile
    p = os.path.join(tempfile.mkdtemp(), "logs", "t.jsonl")
    s = Scribe(p, "run1")
    s.log(1, "market", "proposal", "sell metals", evidence={"x": 1}, keys=["k1"])
    with open(p) as fh:
        assert len(fh.readlines()) == 1
    print("PASS line flushed immediately")
    ths = [threading.Thread(target=lambda i=i: [s.log(i, "a", "note", "n") for _ in range(50)]) for i in range(8)]
    [t.start() for t in ths]
    [t.join() for t in ths]
    s.state_row(5, {"tick": 5, "cash": 90000, "budget": 100000, "spent": 10000, "alive_sats": 2,
                    "revenue_per_tick": 12.5, "nev": 95000})
    s.close()
    rows = [json.loads(l) for l in open(p)]
    assert len(rows) == 402
    print("PASS thread-safe, 402 valid JSON lines")
    keys = {"ts", "tick", "run", "agent", "event", "reason", "evidence", "cost_usd", "result", "keys"}
    assert all(keys <= set(r) for r in rows)
    st = rows[-1]["state"]
    assert st == {"cash": 90000.0, "budget_left": 90000.0, "spent": 10000.0, "alive": 2, "revenue_per_tick": 12.5}
    print("PASS schema fields and state_row")
    s2 = Scribe(p, "run1")
    s2.log(6, "scribe", "stop", "done")
    s2.close()
    assert len(open(p).readlines()) == 403
    print("PASS append-only across reopen")
