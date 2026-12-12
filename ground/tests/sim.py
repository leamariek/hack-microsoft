"""Simulated match server + stream for tests: writes packets into a temp SQLite like the ingestor."""
import json
import os
import sqlite3
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import matchdb  # noqa: E402

DDL = """CREATE TABLE packets(stream_epoch INTEGER NOT NULL, seq INTEGER NOT NULL, tick INTEGER NOT NULL,
 kind TEXT NOT NULL, data TEXT NOT NULL, PRIMARY KEY (stream_epoch, seq)) WITHOUT ROWID;
 CREATE TABLE cursor(id INTEGER PRIMARY KEY, stream_epoch INTEGER, last_seq INTEGER);
 CREATE TABLE gaps(id INTEGER PRIMARY KEY AUTOINCREMENT, stream_epoch INTEGER, from_seq INTEGER, to_seq INTEGER, note TEXT);"""


class Sim:
    """receipt_plan: function(batch_index, action_index, action) -> (ok, summary)."""

    def __init__(self, receipt_plan=None, receipt_delay=1, weather=lambda tick: "clear"):
        self.dir = tempfile.mkdtemp()
        self.path = os.path.join(self.dir, "match.db")
        self.w = sqlite3.connect(self.path, isolation_level=None)
        self.w.executescript(DDL)
        self.epoch, self.seq, self.tick = 1, 0, 100
        self.weather = weather
        self.plan = receipt_plan or (lambda b, i, a: (True, f"OK {a['kind']}"))
        self.delay = receipt_delay
        self.posts, self.keys, self.pending, self.sleeps = [], {}, [], 0
        self.fail_transport = 0
        self.pulse()
        self.db = matchdb.connect(self.path)

    def _put(self, kind, data):
        self.seq += 1
        self.w.execute("INSERT INTO packets VALUES (?,?,?,?,?)", (self.epoch, self.seq, self.tick, kind, json.dumps(data)))

    def pulse(self):
        self._put("telemetry_pulse", {"tick": self.tick, "cash": 4e6, "credit_debt": 0, "assemblies": [],
                                      "home_weather": {"clearance": self.weather(self.tick)}})

    def advance(self):
        self.tick += 1
        self.pulse()
        due = [p for p in self.pending if p[0] <= self.tick]
        self.pending = [p for p in self.pending if p[0] > self.tick]
        for _, ok, summary in due:
            self._put("action_receipt", {"ok": ok, "summary": summary, "tick": self.tick})

    def sleep(self, _s):
        self.sleeps += 1
        self.advance()

    def transport(self, method, url, headers, body):
        if self.fail_transport:
            self.fail_transport -= 1
            raise ConnectionResetError("reset")
        if method == "GET":
            return 200, {"company_id": "co-test", "tick": self.tick}
        req = json.loads(body)
        key = req["idempotency_key"]
        self.posts.append(req)
        if key in self.keys:
            return 200, {"ok": True, "queued": 0, "deduplicated": True}
        b = len(self.keys)
        self.keys[key] = b
        for i, a in enumerate(req["actions"]):
            ok, s = self.plan(b, i, a)
            self.pending.append((self.tick + self.delay, ok, s))
        return 200, {"ok": True, "queued": len(req["actions"]), "deduplicated": False}


def mission(steps=2):
    return {"name": "t1", "steps": [
        {"id": f"s{i}", "actions": [{"kind": "send_comms", "topic": "t", "body": f"b{i}"}], "timeout_ticks": 10}
        for i in range(steps)]}
