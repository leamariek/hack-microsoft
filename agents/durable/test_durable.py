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


    def test_epoch_change_holds(self):
        self.e.start_cycle("c1", build_lifter=False); self.e.mark_sent("c1")
        put(self.db, 2, 1, 90, "telemetry_pulse", pulse())
        st = self.e.advance("c1"); self.assertEqual(st["status"], "HELD")
        self.assertEqual(len(self.fails), 0)  # a hold is not a hard failure
        self.assertEqual(self.e.resume("c1")["status"], "running")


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


if __name__ == "__main__":
    unittest.main()
