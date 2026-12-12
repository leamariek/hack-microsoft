import json, os, sqlite3, sys, tempfile, unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
from analyze import make_analyzer
from durable_client import DurableClient
from workflows import LAUNCH_CYCLE, Engine, Journal, Stream


def mkdb():
    db = sqlite3.connect(":memory:")
    db.execute("CREATE TABLE packets(stream_epoch INTEGER, seq INTEGER, tick INTEGER, kind TEXT, data TEXT, PRIMARY KEY(stream_epoch,seq))")
    return db


def put(db, ep, seq, tick, kind, data):
    db.execute("INSERT INTO packets VALUES(?,?,?,?,?)", (ep, seq, tick, kind, json.dumps(data)))


def rc(summary, ok=True):
    return {"ok": ok, "summary": summary, "created_id": None}


def pulse(cash=1e6, clearance="clear", asm=()):
    return {"cash": cash, "home_weather": {"clearance": clearance}, "assemblies": list(asm)}


class T(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory(); self.addCleanup(self.td.cleanup)
        self.db = mkdb(); put(self.db, 1, 1, 100, "telemetry_pulse", pulse())
        self.j = Journal(Path(self.td.name) / "j.db")
        self.s = Stream(self.db)
        self.fails = []
        self.e = Engine(self.j, self.s, None, lambda st, r, ev: self.fails.append(r))

    def test_no_dispatch_no_advance(self):
        self.e.start_cycle("c1", build_lifter=False)
        put(self.db, 1, 2, 101, "action_receipt", rc("packed payload kit 'x' (kit-1, blueprint b, 1t)"))
        st = self.e.advance("c1")
        self.assertEqual(LAUNCH_CYCLE[st["step_index"]].name, "pack_kit")  # receipt before mark_sent does not count

    def test_advances_only_on_receipts_after_send(self):
        self.e.start_cycle("c1", build_lifter=False)
        self.e.mark_sent("c1")
        self.assertEqual(LAUNCH_CYCLE[self.e.advance("c1")["step_index"]].name, "pack_kit")  # nothing yet
        put(self.db, 1, 2, 101, "action_receipt", rc("packed payload kit 'x' (kit-1, blueprint b, 1t)"))
        st = self.e.advance("c1")
        self.assertEqual(LAUNCH_CYCLE[st["step_index"]].name, "bind_ascent")
        self.assertEqual(st["phase"], "pending")

    def test_failed_receipt_stops_and_analyses_once(self):
        self.e.start_cycle("c1", build_lifter=False); self.e.mark_sent("c1")
        put(self.db, 1, 2, 101, "action_receipt", rc("insufficient cash", ok=False))
        st = self.e.advance("c1"); self.assertEqual(st["status"], "FAILED")
        self.e.advance("c1"); self.assertEqual(len(self.fails), 1)  # stopped instances are not re-analysed

    def test_late_foreign_failure_ignored_then_deadline(self):
        self.e.start_cycle("c1", build_lifter=False); self.e.mark_sent("c1")
        put(self.db, 1, 2, 500, "action_receipt", rc("someone else failed", ok=False))
        put(self.db, 1, 3, 500, "telemetry_pulse", pulse())
        st = self.e.advance("c1")
        self.assertEqual(st["status"], "FAILED"); self.assertIn("overdue", st["reason"])

    def test_epoch_change_holds(self):
        self.e.start_cycle("c1", build_lifter=False); self.e.mark_sent("c1")
        put(self.db, 2, 1, 90, "telemetry_pulse", pulse())
        st = self.e.advance("c1"); self.assertEqual(st["status"], "HELD")
        self.assertEqual(len(self.fails), 0)  # a hold is not a hard failure
        self.assertEqual(self.e.resume("c1")["status"], "running")

    def test_weather_gate_blocks_launch(self):
        self.e.start_cycle("c1", build_lifter=False)
        st = self.j.get("c1"); st["step_index"] = [s.name for s in LAUNCH_CYCLE].index("launch"); self.j.save(st)
        put(self.db, 1, 2, 101, "telemetry_pulse", pulse(clearance="scrub"))
        self.assertIn("scrub", self.e.intent("c1")["blocked_by"])
        with self.assertRaises(RuntimeError):
            self.e.mark_sent("c1")

    def test_pad_lease_serialises_cycles(self):
        for c in ("a", "b"):
            self.e.start_cycle(c, build_lifter=False)
            st = self.j.get(c); st["step_index"] = [s.name for s in LAUNCH_CYCLE].index("buy_fuel"); self.j.save(st)
        self.e.mark_sent("a")
        self.assertIn("leased by a", self.e.intent("b")["blocked_by"])
        with self.assertRaises(RuntimeError):
            self.e.mark_sent("b")

    def test_start_is_idempotent_and_journal_keys_unique(self):
        self.e.start_cycle("c1"); self.e.start_cycle("c1")
        self.assertEqual(len([h for h in self.j.history("c1") if h["type"] == "started"]), 1)

    def test_watch_states(self):
        a = lambda **k: {"assembly_id": "asm-1", "label": "s", "health": 0.98, "bus_temp_k": 300, "has_fault": False, "power_ratio": 1.0, **k}
        e = Engine(self.j, self.s, None, lambda st, r, ev: self.fails.append(r)); w = e.start_watch("asm-1")
        put(self.db, 1, 2, 102, "telemetry_pulse", pulse(asm=[a()])); self.assertEqual(e.advance(w["id"])["phase"], "HEALTHY")
        put(self.db, 1, 3, 103, "telemetry_pulse", pulse(asm=[a(health=0.9)])); self.assertEqual(e.advance(w["id"])["phase"], "DEGRADED")
        put(self.db, 1, 4, 104, "telemetry_pulse", pulse(asm=[a(bus_temp_k=380)])); self.assertEqual(e.advance(w["id"])["phase"], "ALERT")
        self.assertEqual(len(self.fails), 1)
        for i in range(3): put(self.db, 1, 5 + i, 105 + i, "telemetry_pulse", pulse())
        self.assertEqual(e.advance(w["id"])["phase"], "LOST"); self.assertEqual(len(self.fails), 2)

    def test_outbox_and_degrade(self):
        for i in range(3): self.j.log("c1", i, "x", {}, f"k{i}")
        off = DurableClient(url="", token="")
        self.assertFalse(off.enabled); self.assertEqual(self.j.flush(off)[0], 0)
        self.assertNotIn("tok", repr(DurableClient(url="http://x", token="tok-secret")))

        class Fake:
            enabled = True
            def __init__(s): s.got = []
            def send_event(s, i, ev): s.got.append(ev["key"]); return len(s.got) < 3  # the third call fails
        f = Fake(); sent, pending = self.j.flush(f)
        self.assertEqual((sent, pending), (2, 1))
        self.assertEqual(self.j.flush(Fake())[1], 0)  # outbox drains later, no row lost

    def test_analyzer_without_key_writes_bundle_once(self):
        os.environ.pop("ANTHROPIC_API_KEY", None)
        calls = []
        out = Path(self.td.name) / "f"
        an = make_analyzer(self.s, self.j, out, ask=lambda b: calls.append(1))
        self.e.analyzer = an
        self.e.start_cycle("c1", build_lifter=False); self.e.mark_sent("c1")
        put(self.db, 1, 2, 101, "action_receipt", rc("boom", ok=False))
        self.e.advance("c1")
        files = list(out.glob("*.json")); self.assertEqual(len(files), 1)
        self.assertIsNone(json.loads(files[0].read_text())["verdict"])
        st = self.j.get("c1"); self.assertEqual(an(st, st["reason"], {}), files[0]); self.assertEqual(len(list(out.glob("*.json"))), 1)


if __name__ == "__main__":
    unittest.main()
