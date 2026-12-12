import json
import os
import sys
import tempfile
import threading
import unittest
import urllib.request
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import daemon as daemon_mod  # noqa: E402
import mission as M  # noqa: E402
import runner as R  # noqa: E402
import status as S  # noqa: E402
from client import ApiError, BlockedCall, Client, idempotency_key  # noqa: E402
from sim import Sim, mission  # noqa: E402


def mk(sim, m, state=None, **kw):
    state = state or Path(tempfile.mkdtemp()) / "t1.run1.json"
    c = Client("http://x", "sr-SECRET", transport=sim.transport, sleep=lambda s: None)
    return R.Runner(m, c, sim.db, state, sleep=sim.sleep, **kw), state


class RunnerTests(unittest.TestCase):
    def test_happy_path_advances_only_on_receipts(self):
        sim = Sim(receipt_delay=3)
        sent_at_post = []
        orig = sim.transport

        def spy(*a):
            r = orig(*a)
            if a[0] == "POST":
                sent_at_post.append(len(sim.db.execute("SELECT 1 FROM packets WHERE kind='action_receipt'").fetchall()))
            return r
        sim.transport = spy
        r, _ = mk(sim, mission(3))
        st = r.execute()
        self.assertEqual(st["status"], "done")
        self.assertEqual(sent_at_post, [0, 1, 2])  # step N only after N receipts existed
        self.assertEqual(len(sim.posts), 3)

    def test_failed_receipt_stops_loudly_and_sends_nothing_more(self):
        sim = Sim(receipt_plan=lambda b, i, a: (b != 1, "boom" if b == 1 else "fine"))
        r, state = mk(sim, mission(3))
        with self.assertRaises(R.MissionStopped) as cm:
            r.execute()
        self.assertIn("boom", str(cm.exception))
        self.assertEqual(len(sim.posts), 2)
        self.assertEqual(json.loads(state.read_text())["status"], "stopped")

    def test_hold_on_weather_scrub_sends_nothing_until_clear(self):
        m = {"name": "t1", "steps": [{"id": "launch", "timeout_ticks": 10, "actions": [
            {"kind": "launch_transit", "assembly_id": "a", "destination_node": "leo_return", "launch_azimuth_deg": 47.7}]}]}
        sim = Sim(weather=lambda t: "scrub" if t < 110 else "clear")
        r, _ = mk(sim, m, approved=True)
        posts_during_hold = []
        r.on_poll = lambda: posts_during_hold.append((sim.tick, len(sim.posts)))
        r.execute()
        self.assertTrue(all(n == 0 for t, n in posts_during_hold if t < 110))
        self.assertGreaterEqual(sim.tick, 110)
        self.assertEqual(len(sim.posts), 1)

    def test_receipt_scrub_resends_under_new_attempt_key(self):
        m = {"name": "t1", "steps": [{"id": "launch", "timeout_ticks": 10, "actions": [
            {"kind": "launch_transit", "assembly_id": "a", "destination_node": "leo_return", "launch_azimuth_deg": 47.7}]}]}
        sim = Sim(receipt_plan=lambda b, i, a: (False, "Launch scrubbed: weather") if b == 0 else (True, "Launched"))
        r, _ = mk(sim, m, approved=True)
        r.execute()
        keys = [p["idempotency_key"] for p in sim.posts]
        self.assertEqual(len(set(keys)), 2)
        self.assertIn("a0", keys[0].split("-")[0] + keys[0])
        self.assertTrue(keys[1].startswith(idempotency_key("t1", 1, "launch", "a1")[:20]))

    def test_restart_mid_step_does_not_double_execute(self):
        sim = Sim(receipt_delay=2)
        r, state = mk(sim, mission(2))
        r.on_poll = lambda: (_ for _ in ()).throw(KeyboardInterrupt()) if sim.posts else None
        with self.assertRaises(KeyboardInterrupt):
            r.execute()  # crash after the first send
        self.assertEqual(json.loads(state.read_text())["phase"], "sent")
        r2, _ = mk(sim, mission(2), state=state)
        st = r2.execute()
        self.assertEqual(st["status"], "done")
        self.assertEqual(len(sim.keys), 2)  # server executed each batch exactly once
        self.assertTrue(any(True for p in sim.posts))

    def test_crash_before_send_resends_same_key(self):
        sim = Sim()
        r, state = mk(sim, mission(1))
        st = json.loads(state.read_text())
        st.update(phase="sending", key=idempotency_key("t1", 1, "s0", "a0"), cursor=list(R.matchdb.head(sim.db)), sent_tick=100)
        state.write_text(json.dumps(st))
        r2, _ = mk(sim, mission(1), state=state)
        r2.execute()
        self.assertEqual(sim.posts[0]["idempotency_key"], idempotency_key("t1", 1, "s0", "a0"))

    def test_timeout_stops_without_resend(self):
        sim = Sim(receipt_delay=999)
        r, _ = mk(sim, mission(1))
        with self.assertRaises(R.MissionStopped) as cm:
            r.execute()
        self.assertIn("NOT re-sending", str(cm.exception))
        self.assertEqual(len(sim.posts), 1)

    def test_spend_needs_approval(self):
        m = {"name": "t1", "steps": [{"id": "b", "actions": [{"kind": "build_assembly", "blueprint_id": "x", "node_id": "n"}]}]}
        sim = Sim()
        r, _ = mk(sim, m)
        with self.assertRaises(R.MissionStopped):
            r.execute()
        self.assertEqual(sim.posts, [])

    def test_ambiguous_transport_error_stops_with_safe_key_note(self):
        sim = Sim()
        sim.fail_transport = 99
        r, _ = mk(sim, mission(1))
        with self.assertRaises(R.MissionStopped) as cm:
            r.execute()
        self.assertIn("safe to repeat", str(cm.exception))

    def test_epoch_reset_mid_step_stops_loudly(self):
        sim = Sim(receipt_delay=5)
        orig = sim.transport

        def t(*a):
            res = orig(*a)
            if a[0] == "POST":
                sim.epoch += 1
                sim.seq = 0  # server rolled back: new epoch, seq restarts below the old cursor
            return res
        sim.transport = t  # must be set before the runner binds the transport
        r, _ = mk(sim, mission(1))
        with self.assertRaises(R.MissionStopped) as cm:
            r.execute()
        self.assertIn("epoch changed", str(cm.exception))

    def test_summary_expectation_mismatch_stops(self):
        m = mission(1)
        m["steps"][0]["expect_summary"] = ["^Launched"]
        sim = Sim()
        r, _ = mk(sim, m)
        with self.assertRaises(R.MissionStopped):
            r.execute()

    def test_stop_file_halts(self):
        sim = Sim(receipt_delay=50)
        d = Path(tempfile.mkdtemp())
        (d / "STOP").write_text("")
        r, _ = mk(sim, mission(1), stop_file=d / "STOP")
        with self.assertRaises(R.MissionStopped):
            r.execute()
        self.assertEqual(sim.posts, [])


class DryRunAndMission(unittest.TestCase):
    def test_dry_run_touches_no_network(self):
        plan = R.dry_run(mission(2))
        self.assertEqual([p["step"] for p in plan], ["s0", "s1"])
        self.assertEqual(plan[0]["key"], idempotency_key("t1", 1, "s0", "a0"))

    def test_cli_dry_run(self):
        p = Path(tempfile.mkdtemp()) / "m.json"
        p.write_text(json.dumps(mission(1)))
        self.assertEqual(R.main([str(p), "--dry-run"]), 0)

    def test_validation_rejects_bad_missions(self):
        bad = {"name": "x", "steps": [{"id": "a", "actions": [{"kind": "send_comms", "topic": "t", "body": "b", "oops": 1}]}]}
        self.assertTrue(M.validate(bad))
        self.assertTrue(M.validate({"name": "x", "steps": [{"id": "a", "actions": [{"kind": "nope"}]}]}))
        wo = {"name": "x", "steps": [{"id": "a", "actions": [{"kind": "launch_transit", "assembly_id": "a",
              "destination_node": "leo_return", "launch_azimuth_deg": 47, "weather_override": True}]}]}
        self.assertTrue(any("weather_override" in e for e in M.validate(wo)))
        self.assertEqual(M.validate(mission(2)), [])


class ClientTests(unittest.TestCase):
    def test_metered_endpoints_blocked(self):
        c = Client("http://x", "sr-SECRET", transport=lambda *a: (200, {}))
        for p in ("/v1/company/telemetry", "/v1/company/state", "/v1/company/test-stand/flight"):
            with self.assertRaises(BlockedCall):
                c._request("GET", p)

    def test_429_retried_with_same_key_then_ok(self):
        calls = []

        def t(method, url, h, body):
            calls.append(json.loads(body)["idempotency_key"])
            return (429, {"retry_after_seconds": 1}) if len(calls) < 3 else (200, {"ok": True, "queued": 1})
        c = Client("http://x", "sr-S", transport=t, sleep=lambda s: None)
        c.send_actions([{"kind": "send_comms", "topic": "a", "body": "b"}], "k1")
        self.assertEqual(calls, ["k1"] * 3)

    def test_400_not_retried_and_key_required(self):
        n = []
        c = Client("http://x", "sr-S", transport=lambda *a: (n.append(1), (400, {"error": "bad"}))[1], sleep=lambda s: None)
        with self.assertRaises(ApiError):
            c.send_actions([{"kind": "send_comms"}], "k")
        self.assertEqual(len(n), 1)
        with self.assertRaises(ValueError):
            c.send_actions([{"kind": "x"}], "")

    def test_key_deterministic_and_token_hidden(self):
        self.assertEqual(idempotency_key("m", 1, "s", "a0"), idempotency_key("m", 1, "s", "a0"))
        self.assertNotEqual(idempotency_key("m", 1, "s", "a0"), idempotency_key("m", 2, "s", "a0"))
        self.assertNotIn("sr-SECRET", repr(Client("http://x", "sr-SECRET")))


class DaemonTests(unittest.TestCase):
    def setUp(self):
        self.sd = Path(tempfile.mkdtemp())

    def _go(self, sim, m=None):
        c = Client("http://x", "sr-S", transport=sim.transport, sleep=lambda s: None)
        return daemon_mod.run_daemon(m or mission(1), c, sim.db, self.sd, sleep=sim.sleep)

    def test_repeats_mission_max_runs_and_resumes(self):
        (self.sd / "approval.json").write_text(json.dumps({"mission": "t1", "max_runs": 3}))
        sim = Sim()
        self.assertEqual(self._go(sim), "finished")
        self.assertEqual(len(sim.posts), 3)
        self.assertEqual(len({p["idempotency_key"] for p in sim.posts}), 3)  # distinct per run
        self.assertEqual(self._go(sim), "finished")  # restart: nothing re-sent
        self.assertEqual(len(sim.posts), 3)

    def test_stops_on_failed_run(self):
        (self.sd / "approval.json").write_text(json.dumps({"mission": "t1", "max_runs": 5}))
        sim = Sim(receipt_plan=lambda b, i, a: (b != 1, "fail"))
        self.assertEqual(self._go(sim), "stopped")
        self.assertEqual(len(sim.posts), 2)
        self.assertEqual(json.loads((self.sd / "daemon.json").read_text())["status"], "stopped")

    def test_unapproved_spend_refused(self):
        m = {"name": "t1", "steps": [{"id": "b", "actions": [{"kind": "build_assembly", "blueprint_id": "x", "node_id": "n"}]}]}
        (self.sd / "approval.json").write_text(json.dumps({"mission": "other", "max_runs": 2}))
        sim = Sim()
        self.assertEqual(self._go(sim, m), "stopped")
        self.assertEqual(sim.posts, [])

    def test_stop_file(self):
        (self.sd / "approval.json").write_text(json.dumps({"mission": "t1", "max_runs": 9}))
        (self.sd / "STOP").write_text("")
        sim = Sim()
        self.assertEqual(self._go(sim), "stopped")
        self.assertEqual(sim.posts, [])


class StatusTests(unittest.TestCase):
    def test_status_read_only(self):
        sim = Sim()
        sim.advance()
        sim._put("action_receipt", {"ok": True, "summary": "hi"})
        sd = Path(tempfile.mkdtemp())
        srv = S.make_server(sim.path, port=0, state_dir=sd)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{srv.server_address[1]}"
        body = json.loads(urllib.request.urlopen(base + "/status").read())
        self.assertTrue(body["ok"])
        self.assertEqual(body["home_weather"]["clearance"], "clear")
        self.assertEqual(body["recent_receipts"][0]["summary"], "hi")
        self.assertNotIn("sr-", json.dumps(body))
        req = urllib.request.Request(base + "/status", data=b"{}", method="POST")
        with self.assertRaises(urllib.error.HTTPError) as cm:
            urllib.request.urlopen(req)
        self.assertEqual(cm.exception.code, 405)
        srv.shutdown()


if __name__ == "__main__":
    unittest.main()
