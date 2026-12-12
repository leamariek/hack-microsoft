"""Steward pool and durable layer: python3 -m unittest agents/swarm/test_pool_durable.py (no network, no model)."""
import json
import sqlite3
import sys
import tempfile
import threading
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import durable  # noqa: E402
import guard  # noqa: E402
import pool  # noqa: E402
import store  # noqa: E402


def match_db():
    db = sqlite3.connect(":memory:", check_same_thread=False)
    db.execute("CREATE TABLE packets(stream_epoch INTEGER, seq INTEGER, tick INTEGER, kind TEXT, data TEXT, PRIMARY KEY(stream_epoch, seq))")
    return db


def put(db, epoch, seq, tick, kind, data):
    db.execute("INSERT INTO packets VALUES (?,?,?,?,?)", (epoch, seq, tick, kind, json.dumps(data)))


class NoClient:
    enabled = False


class FakeDurable:
    def __init__(self, ok=True):
        self.enabled, self.ok, self.sent = True, ok, []

    def send_event(self, instance, ev):
        if self.ok:
            self.sent.append(ev["key"])
        return self.ok


def asm(i, **kw):
    a = {"assembly_id": f"asm-{i}", "label": f"sat_{i}", "node_id": "meo_ring", "health": 1.0, "bus_temp_k": 295.0,
         "power_ratio": 1.0, "has_fault": False}
    a.update(kw)
    return a


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        pool.HERE = self.dir
        self.mdb = match_db()
        put(self.mdb, 1, 1, 100, "telemetry_pulse", {"tick": 100})
        self.db = store.connect(self.dir / "swarm.db")
        self.calls = 0
        self.lock = threading.Lock()

    def tearDown(self):
        self.tmp.cleanup()

    def durable(self, client=None):
        return durable.Durable(self.mdb, self.dir / "journal.db", client or NoClient())

    def ask(self, system, payload, schema, **kw):
        with self.lock:
            self.calls += 1
        hot = (payload["telemetry"] or {}).get("bus_temp_k", 0) > 345
        acts = [{"kind": "set_policy", "duty_cycle": 0.5, "program": "", "reason": "hot"}] if hot else \
               [{"kind": "none", "duty_cycle": -1, "program": "", "reason": ""}]
        return {"data": {"status": "watch" if hot else "nominal", "assessment": "ok", "actions": acts, "escalate": False,
                         "escalate_reason": ""}, "model": kw.get("model"), "latency_ms": 1, "usage": (10, 5)}


class PoolTest(Base):
    def test_three_hundred_stewards_decide_once_each(self):
        d = self.durable()
        p = pool.Pool(self.db, d, ask=self.ask)
        pulse = {"tick": 100, "assemblies": [asm(i) for i in range(300)]}
        jobs = p.due(pulse)
        self.assertEqual(len(jobs), 300)
        done = p.run(jobs, {a["assembly_id"] for a in pulse["assemblies"]})
        self.assertEqual((len(done), self.calls), (300, 300))
        self.assertEqual(len(p.due(dict(pulse, tick=101))), 0)  # nothing changed: every steward sleeps

    def test_restart_never_decides_twice(self):
        pulse = {"tick": 100, "assemblies": [asm(1), asm(2)]}
        p = pool.Pool(self.db, self.durable(), ask=self.ask)
        jobs = p.due(pulse)
        d2 = self.durable()  # crash after the jobs were planned and decided, before the caller saw the result
        p.run(jobs, {"asm-1", "asm-2"})
        p2 = pool.Pool(store.connect(self.dir / "other.db"), d2, ask=self.ask)  # fresh state, same journal
        again = p2.run(jobs, {"asm-1", "asm-2"})
        self.assertEqual(again, [])
        self.assertEqual(d2.activity_result("steward:asm-1:commissioning")["status"], "nominal")

    def test_lifecycle_and_wake_on_change(self):
        d = self.durable()
        p = pool.Pool(self.db, d, ask=self.ask)
        ids = {"asm-1"}
        p.run(p.due({"tick": 100, "assemblies": [asm(1)]}), ids)
        p.due({"tick": 101, "assemblies": [asm(1)]})
        self.assertEqual(d.asset_state("asm-1"), "operating")
        jobs = p.due({"tick": 102, "assemblies": [asm(1, bus_temp_k=360.0)]})
        self.assertEqual((d.asset_state("asm-1"), len(jobs)), ("degraded", 1))
        done = p.run(jobs, ids)
        self.assertEqual(done[0]["guard"], "accepted")
        self.assertEqual(len(list((self.dir / "orders").glob("asset-asm-1-102-set_policy.json"))), 1)
        p.due({"tick": 103, "assemblies": [asm(1, health=0.4)]})
        self.assertEqual(d.asset_state("asm-1"), "critical")
        self.assertEqual(p.due({"tick": 104, "assemblies": []}), [])  # gone from telemetry: lost, no steward job
        self.assertEqual(d.asset_state("asm-1"), "lost")

    def test_blackout_is_not_a_state_change(self):
        self.assertEqual(durable.classify({"status": "blackout"}, "operating"), "operating")
        self.assertEqual(durable.classify({"alive": True, "health_bucket": "nominal", "power_ok": True}, "operating"), "operating")
        self.assertEqual(durable.classify({"alive": True, "health_bucket": "nominal", "fault_flag": True}, "operating"), "degraded")

    def test_rule_fallback_without_model(self):
        p = pool.Pool(self.db, self.durable(), ask=lambda *a, **k: None)
        done = p.run(p.due({"tick": 100, "assemblies": [asm(1, health=0.7)]}), {"asm-1"})
        self.assertEqual(done[0]["guard"], "accepted")  # rule proposes a repair, inside steward authority
        self.assertTrue(store.last(self.db, "steward")[0]["source"].startswith("rule"))


class GuardTest(unittest.TestCase):
    Q = {"autonomy": {"step_site_v5": {"scenarios": ["kessler_debris"]}}}

    def test_steward_authority(self):
        ids = {"asm-1"}
        ok = lambda a: guard.check_asset_action(a, ids, self.Q)[0]  # noqa: E731
        self.assertEqual(ok({"kind": "set_policy", "assembly_id": "asm-1", "duty_cycle": 0.5}), "accepted")
        self.assertEqual(ok({"kind": "set_policy", "assembly_id": "asm-1", "duty_cycle": 2.0}), "rejected")
        self.assertEqual(ok({"kind": "repair_assembly", "assembly_id": "asm-9"}), "rejected")
        self.assertEqual(ok({"kind": "scrap_assembly", "assembly_id": "asm-1"}), "held")
        self.assertEqual(ok({"kind": "launch_transit", "assembly_id": "asm-1"}), "held")
        self.assertEqual(ok({"kind": "bind_site_autonomy", "assembly_id": "asm-1", "program": "step_site_v5"}), "accepted")
        self.assertEqual(ok({"kind": "bind_site_autonomy", "assembly_id": "asm-1", "program": "untested"}), "rejected")


class MissionTest(Base):
    def test_step_completes_only_on_its_receipt(self):
        d = self.durable()
        st = d.start_mission("o1", {"destination": "meo_ring"}, register_vehicle=False)
        self.assertEqual(d.engine.intent(st["id"])["step"], "build_vehicle")
        d.engine.mark_sent(st["id"])
        d.advance_all()
        self.assertEqual(d.missions()[0]["step"], "build_vehicle")  # no receipt yet
        put(self.mdb, 1, 2, 101, "action_receipt", {"ok": True, "summary": "bought 10.0t lox at earth"})
        d.advance_all()
        self.assertEqual(d.missions()[0]["step"], "build_vehicle")  # someone else's receipt does not count
        put(self.mdb, 1, 3, 101, "action_receipt", {"ok": True, "summary": "built 'meo_lifter_1' (asm-900) at earth"})
        d.advance_all()
        self.assertEqual((d.missions()[0]["step"], d.missions()[0]["phase"]), ("pack_kits", "pending"))
        self.assertEqual(d.start_mission("o1", {}, False)["step_index"], 2)  # idempotent start: same instance

    def test_failed_receipt_stops_and_epoch_change_holds(self):
        d = self.durable()
        a = d.start_mission("a", {"destination": "geo_ring"}, False)
        d.engine.mark_sent(a["id"])
        put(self.mdb, 1, 2, 101, "action_receipt", {"ok": False, "summary": "insufficient cash"})
        d.advance_all()
        self.assertEqual(d.missions()[0]["status"], "FAILED")
        b = d.start_mission("b", {"destination": "geo_ring"}, False)
        d.engine.mark_sent(b["id"])
        put(self.mdb, 2, 1, 102, "telemetry_pulse", {"tick": 102})  # new stream epoch: the server rolled back
        d.advance_all()
        self.assertEqual([m["status"] for m in d.missions() if m["id"] == "mission:b"], ["HELD"])


class MirrorTest(Base):
    def test_outbox_survives_an_outage(self):
        down = FakeDurable(ok=False)
        d = self.durable(down)
        d.observe_asset("asm-1", asm(1), 100, "sat_1")
        d.record_activity("asset:asm-1", "k1", 100, "steward", {"status": "nominal"})
        self.assertEqual(d.flush()["pending"], 2)  # nothing lost, nothing raised
        up = FakeDurable(ok=True)
        d2 = self.durable(up)
        self.assertEqual(d2.flush(), {"durable_enabled": True, "mirrored_now": 2, "pending": 0})
        self.assertEqual(d2.flush()["mirrored_now"], 0)  # each row is mirrored once
        self.assertEqual(len(set(up.sent)), 2)


if __name__ == "__main__":
    unittest.main()
