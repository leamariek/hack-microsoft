import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import cycle as C  # noqa: E402
import daemon as daemon_mod  # noqa: E402
from client import Client  # noqa: E402
from cycle_sim import DEST, PAD, Crash, CycleSim  # noqa: E402
from sim import Sim, mission  # noqa: E402

BASE = {"approved": True, "max_waves": 1, "wave_max": 1, "cash_floor": 500000, "spend_cap": 5000000,
        "receipt_timeout_ticks": 12, "arrival_timeout_ticks": 12, "settle_ticks": 3}
PHASE_KINDS = ["build_assembly", "bind_flight_software", "spot_trade", "refuel_assembly", "launch_transit",
               "deploy_kit", "bind_site_autonomy"]


def make(sim, state_dir, resume=False, on_poll=None, **over):
    cfg = C.load_config(None, {**BASE, **over})
    client = Client("http://x", "sr-SECRET", transport=sim.transport, sleep=lambda s: None)
    return C.CycleDaemon(cfg, client, sim.db, state_dir, sleep=sim.sleep, clock=lambda: sim.tick * 2.5, poll_s=0,
                         on_poll=on_poll, resume=resume)


def state(sd):
    return json.loads((Path(sd) / "cycle.json").read_text())


class CycleBase(unittest.TestCase):
    def setUp(self):
        self.sd = Path(tempfile.mkdtemp())

    def sats(self, sim):
        return [a for a in sim.world["assets"].values() if a.get("sat")]


class HappyPath(CycleBase):
    def test_full_cycle_in_order_with_disposal(self):
        sim = CycleSim()
        d = make(sim, self.sd)
        self.assertEqual(d.run(), "finished")
        self.assertEqual(sim.posted_kinds(), PHASE_KINDS)
        sats = self.sats(sim)
        self.assertEqual(len(sats), 1)
        self.assertEqual(sats[0]["node"], DEST)
        self.assertEqual([a for a in sim.world["assets"].values() if not a.get("sat")], [])  # spent stage scrapped
        self.assertEqual(sim.count("scrap_assembly"), 1)
        arrived = next(t for t, k, _ in sim.log if k == "arrived")
        deployed = next(t for t, k, _ in sim.log if k == "deploy_kit")
        self.assertGreater(deployed, arrived)
        st = state(self.sd)
        self.assertEqual((st["waves_done"], st["launches"]), (1, 1))
        self.assertAlmostEqual(st["spent_closed"], 3.4e6 - sim.world["cash"], delta=1)
        self.assertNotIn("sr-SECRET", (self.sd / "cycle.log.jsonl").read_text())

    def test_receipts_drive_every_step(self):
        """Step N+1 is posted only after all receipts of step N exist."""
        sim = CycleSim()
        seen = []
        orig = sim.transport

        def spy(*a):
            r = orig(*a)
            if a[0] == "POST":
                seen.append(len(sim.db.execute("SELECT 1 FROM packets WHERE kind='action_receipt'").fetchall()))
            return r
        sim.transport = spy
        make(sim, self.sd).run()
        self.assertEqual(seen, [0, 2, 3, 6, 7, 8, 9])

    def test_repeats_waves_with_distinct_keys_and_dynamic_k(self):
        sim = CycleSim(cash=3.4e6, income=2000)
        d = make(sim, self.sd, max_waves=3, wave_max=2)
        self.assertEqual(d.run(), "finished")
        st = state(self.sd)
        self.assertEqual(st["waves_done"], 3)
        self.assertEqual(len(self.sats(sim)), st["launches"])
        self.assertGreaterEqual(st["launches"], 3)
        keys = [p["idempotency_key"] for p in sim.posts]
        self.assertEqual(len(keys), len(set(keys)))
        self.assertTrue(all(len(p["actions"]) <= 64 for p in sim.posts))
        self.assertTrue(all(p["actions"][0]["kind"] != "launch_transit" or len(p["actions"]) <= 4 for p in sim.posts))


class Budget(CycleBase):
    def test_spend_cap_ends_the_run(self):
        sim = CycleSim()
        d = make(sim, self.sd, max_waves=5, wave_max=1, spend_cap=600000)  # one launch about 463k, a second would pass 600k
        self.assertEqual(d.run(), "finished")
        st = state(self.sd)
        self.assertEqual(st["waves_done"], 1)
        self.assertEqual(st["reason"], "spend cap reached")
        self.assertLessEqual(st["spent_closed"], 600000)

    def test_cash_floor_blocks_every_send(self):
        sim = CycleSim(cash=900000)  # 900k - floor 500k buys nothing at about 486k per launch
        d = make(sim, self.sd, cash_wait_ticks=5)
        self.assertEqual(d.run(), "finished")
        self.assertEqual(sim.posts, [])
        self.assertIn("cash floor", state(self.sd)["reason"])

    def test_cash_floor_waits_then_proceeds_when_income_arrives(self):
        sim = CycleSim(cash=900000, income=5000)
        make(sim, self.sd, cash_wait_ticks=400).run()
        self.assertEqual(state(self.sd)["waves_done"], 1)
        self.assertGreaterEqual(sim.world["cash"], 500000 - 1)

    def test_wave_never_dips_below_floor(self):
        sim = CycleSim(cash=1.2e6)
        floors = []
        orig = sim.advance

        def adv():
            orig()
            floors.append(sim.world["cash"])
        sim.advance = adv
        make(sim, self.sd, max_waves=3, wave_max=2, cash_wait_ticks=3).run()
        self.assertGreaterEqual(min(floors), 500000)


class Weather(CycleBase):
    def test_scrub_holds_launch_but_not_earlier_steps(self):
        sim = CycleSim(weather=lambda t: "scrub" if t < 140 else "clear")
        make(sim, self.sd).run()
        launch_post_tick = next(t for t, k, _ in sim.log if k == "launch_transit")
        self.assertGreaterEqual(launch_post_tick, 140)
        self.assertEqual(sim.count("launch_transit"), 1)  # nothing was even attempted during the scrub
        self.assertEqual(len(self.sats(sim)), 1)

    def test_high_shear_holds(self):
        sim = CycleSim(shear=40.0)
        d = make(sim, self.sd, max_shear_ms=32.0)
        n = []
        d.on_poll = lambda: (n.append(1), (Path(self.sd) / "STOP").write_text("") if len(n) > 60 else None)
        self.assertEqual(d.run(), "stopped")
        self.assertEqual(sim.count("launch_transit"), 0)

    def test_scrub_receipt_resends_under_a_new_key(self):
        sim = CycleSim()
        sim.scrub_exec = 2
        make(sim, self.sd).run()
        launches = [p for p in sim.posts if p["actions"][0]["kind"] == "launch_transit"]
        self.assertEqual(len(launches), 3)
        self.assertEqual(len({p["idempotency_key"] for p in launches}), 3)
        self.assertEqual(len(self.sats(sim)), 1)
        self.assertTrue(all("weather_override" not in a for p in launches for a in p["actions"]))


class Failures(CycleBase):
    def test_failed_receipt_stops_loudly_and_needs_resume(self):
        sim = CycleSim()
        sim.fail = {"bind_flight_software": "assembly busy"}
        self.assertEqual(make(sim, self.sd).run(), "stopped")
        n = len(sim.posts)
        self.assertEqual(sim.posted_kinds(), ["build_assembly", "bind_flight_software"])
        st = state(self.sd)
        self.assertEqual(st["status"], "stopped")
        self.assertIn("assembly busy", st["reason"])
        # a plain restart refuses: the lead has not looked at the reason yet
        self.assertEqual(make(sim, self.sd).run(), "refused")
        self.assertEqual(len(sim.posts), n)
        # fixed, explicit resume: continues the same wave, rockets are not rebuilt
        sim.fail = {}
        self.assertEqual(make(sim, self.sd, resume=True).run(), "finished")
        self.assertEqual(sim.count("build_assembly"), 2)
        self.assertEqual(len(self.sats(sim)), 1)

    def test_failed_ascent_never_deploys(self):
        sim = CycleSim()
        sim.fail = {"launch_transit": "ascent failed: vehicle lost"}
        self.assertEqual(make(sim, self.sd).run(), "stopped")
        self.assertNotIn("deploy_kit", sim.posted_kinds())

    def test_ok_receipt_that_does_not_match_stops(self):
        sim = CycleSim()
        orig = sim.execute

        def ex(a):
            if a["kind"] == "refuel_assembly":
                return sim.receipt(True, "refueled something else entirely")
            return orig(a)
        sim.execute = ex
        self.assertEqual(make(sim, self.sd).run(), "stopped")
        self.assertIn("unexpected ok receipt", state(self.sd)["reason"])
        self.assertNotIn("launch_transit", sim.posted_kinds())

    def test_foreign_manual_receipt_is_not_mistaken_for_ours(self):
        sim = CycleSim()
        fired = []

        def poll():
            if sim.posts and not fired and sim.posts[-1]["actions"][0]["kind"] == "bind_flight_software":
                fired.append(1)
                sim.receipt(True, "bought 1.00t lox at somewhere for $1 ($1/t)")  # lead's manual action lands first
        d = make(sim, self.sd, on_poll=poll)
        self.assertEqual(d.run(), "stopped")
        self.assertNotIn("launch_transit", sim.posted_kinds())

    def test_refuel_short_stops_before_launch(self):
        sim = CycleSim()
        orig = sim.execute

        def ex(a):
            if a["kind"] == "refuel_assembly":
                sim.world["assets"][a["assembly_id"]]["fuel"] = 300.0
                return sim.receipt(True, f"refueled {a['assembly_id']} at {PAD}: onboard now 300.00t total / 520.0t cap")
            return orig(a)
        sim.execute = ex
        self.assertEqual(make(sim, self.sd).run(), "stopped")
        self.assertIn("refuel short", state(self.sd)["reason"])
        self.assertEqual(sim.count("launch_transit"), 0)

    def test_queued_off_earth_command_stops(self):
        sim = CycleSim()
        sim.queued_kinds = {"deploy_kit"}
        self.assertEqual(make(sim, self.sd).run(), "stopped")
        self.assertIn("queued", state(self.sd)["reason"])

    def test_no_receipt_times_out_without_resending(self):
        sim = CycleSim()
        sim.pending_block = True
        orig = sim.transport

        def t(*a):  # server accepts but never executes
            if a[0] == "POST":
                sim.posts.append(json.loads(a[3]))
                return 200, {"ok": True, "queued": 1, "deduplicated": False}
            return orig(*a)
        sim.transport = t
        d = make(sim, self.sd)
        self.assertEqual(d.run(), "stopped")
        self.assertEqual(len(sim.posts), 1)
        self.assertIn("NOT re-sending", state(self.sd)["reason"])

    def test_scrap_failure_finishes_the_wave_then_stops(self):
        sim = CycleSim()
        sim.fail = {"scrap_assembly": "assembly busy"}
        self.assertEqual(make(sim, self.sd, max_waves=3).run(), "stopped")
        st = state(self.sd)
        self.assertEqual(st["waves_done"], 1)  # the satellite is live and bound
        self.assertIn("stage disposal failed", st["reason"])
        self.assertEqual(len(self.sats(sim)), 1)
        self.assertEqual(sim.count("build_assembly"), 2)  # no second wave started with a debris stage in orbit

    def test_rejected_send_stops(self):
        sim = CycleSim()
        sim.transport = lambda *a: (400, {"error": "bad field"}) if a[0] == "POST" else (200, {})
        self.assertEqual(make(sim, self.sd).run(), "stopped")
        self.assertIn("rejected", state(self.sd)["reason"])


class Restart(CycleBase):
    def run_with_crashes(self, sim, crash_setup):
        crashes = 0
        for _ in range(6):
            crash_setup(sim) if crashes == 0 else None
            try:
                res = make(sim, self.sd).run()
                return res, crashes
            except Crash:
                crashes += 1
        self.fail("too many crashes")

    def test_crash_before_send_reaches_server_resends_same_key_once(self):
        sim = CycleSim()
        res, crashes = self.run_with_crashes(sim, lambda s: setattr(s, "crash_before_deliver", "refuel_assembly"))
        self.assertEqual((res, crashes), ("finished", 1))
        self.assertEqual(sim.count("refuel_assembly"), 1)
        keys = [p["idempotency_key"] for p in sim.posts]
        self.assertEqual(len(keys), len(set(keys)))
        self.assertEqual(len(self.sats(sim)), 1)

    def test_crash_after_send_before_state_update_is_deduplicated(self):
        sim = CycleSim()
        res, crashes = self.run_with_crashes(sim, lambda s: setattr(s, "crash_after_deliver", "launch_transit"))
        self.assertEqual((res, crashes), ("finished", 1))
        self.assertEqual(sim.count("launch_transit"), 1)  # one launch even though the post was sent twice
        self.assertEqual(sum(1 for p in sim.posts if p["actions"][0]["kind"] == "launch_transit"), 2)
        self.assertEqual(len({p["idempotency_key"] for p in sim.posts if p["actions"][0]["kind"] == "launch_transit"}), 1)
        self.assertEqual(len(self.sats(sim)), 1)

    def test_crash_mid_wait_resumes_without_a_new_send(self):
        sim = CycleSim()
        n = {"polls": 0, "armed": True}

        def poll():
            n["polls"] += 1
            if n["armed"] and sim.posts and sim.posts[-1]["actions"][0]["kind"] == "spot_trade":
                n["armed"] = False
                raise Crash("kill -9 while waiting for receipts")
        with self.assertRaises(Crash):
            make(sim, self.sd, on_poll=poll).run()
        posts_before = len(sim.posts)
        self.assertEqual(make(sim, self.sd).run(), "finished")
        # state said "sent": no second send of the buy batch
        self.assertEqual(sum(1 for p in sim.posts if p["actions"][0]["kind"] == "spot_trade"), 1)
        self.assertEqual(len(sim.posts) - posts_before, 3)  # refuel, launch, deploy, activate minus nothing re-sent
        self.assertEqual(len(self.sats(sim)), 1)

    def test_restart_in_the_next_wave_keeps_counters(self):
        sim = CycleSim(income=3000)
        make(sim, self.sd, max_waves=1).run()
        self.assertEqual(make(sim, self.sd, max_waves=2).run(), "finished")
        st = state(self.sd)
        self.assertEqual((st["waves_done"], st["next_wave"]), (2, 3))
        keys = [p["idempotency_key"] for p in sim.posts]
        self.assertEqual(len(keys), len(set(keys)))


class Rollback(CycleBase):
    def trigger(self, sim, when, to, **kw):
        fired = []

        def poll():
            if not fired and when():
                fired.append(1)
                sim.rollback(to(), **kw)
        return poll, fired

    def test_rollback_that_loses_the_launch_relaunches_and_deploys_only_after_new_arrival(self):
        sim = CycleSim()
        launch_tick = lambda: next(t for t, k, _ in sim.log if k == "launch_transit")  # noqa: E731
        poll, fired = self.trigger(sim, lambda: sim.count("launch_transit") == 1, launch_tick)
        d = make(sim, self.sd, on_poll=poll)
        self.assertEqual(d.run(), "finished")
        self.assertTrue(fired)
        self.assertEqual(sim.count("launch_transit"), 2)  # lost one + the redo
        self.assertEqual(len(self.sats(sim)), 1)
        self.assertEqual(self.sats(sim)[0]["node"], DEST)  # never deployed at the pad
        deploys = [p for p in sim.posts if p["actions"][0]["kind"] == "deploy_kit"]
        self.assertEqual(len(deploys), 1)
        # the deploy was posted after the arrival event of the NEW epoch
        epoch2_arrival = sim.db.execute("SELECT MIN(tick) FROM packets WHERE stream_epoch=? AND kind='event'",
                                        (sim.epoch,)).fetchone()[0]
        deploy_exec = [t for t, k, _ in sim.log if k == "deploy_kit"][-1]
        self.assertGreater(deploy_exec, epoch2_arrival)
        launches = [p["idempotency_key"] for p in sim.posts if p["actions"][0]["kind"] == "launch_transit"]
        self.assertEqual(len(set(launches)), 2)  # redo carries a new key
        st = state(self.sd)
        self.assertAlmostEqual(st["spent_closed"], 3.4e6 - sim.world["cash"], delta=1)  # lost spend is not double counted

    def test_ghost_receipts_of_the_discarded_timeline_halt_without_sending(self):
        """The real incident: a queued deploy_kit executes at the pad in the replay."""
        sim = CycleSim()
        arrival = lambda: next(t for t, k, _ in sim.log if k == "arrived")  # noqa: E731
        when = lambda: sim.posts and sim.posts[-1]["actions"][0]["kind"] == "deploy_kit" and not sim.count("deploy_kit")  # noqa: E731
        poll, fired = self.trigger(sim, when, arrival, ghosts=True)
        d = make(sim, self.sd, on_poll=poll)
        self.assertEqual(d.run(), "stopped")
        self.assertTrue(fired)
        self.assertIn("discarded timeline", state(self.sd)["reason"])
        n = len(sim.posts)
        self.assertEqual(sim.posted_kinds()[-1], "deploy_kit")
        self.assertEqual(sim.count("bind_site_autonomy"), 0)
        self.assertEqual(make(sim, self.sd).run(), "refused")
        self.assertEqual(len(sim.posts), n)

    def test_rollback_after_arrival_keeps_it_and_uses_state_evidence(self):
        sim = CycleSim()
        arr = lambda: next(t for t, k, _ in sim.log if k == "arrived")  # noqa: E731
        poll, fired = self.trigger(sim, lambda: sim.count("arrived") == 1 and "deploy_kit" not in sim.posted_kinds(),
                                   lambda: arr() + 1)
        d = make(sim, self.sd, on_poll=poll)
        self.assertEqual(d.run(), "finished")
        self.assertTrue(fired)
        self.assertEqual(sim.count("launch_transit"), 1)  # launch and arrival survived: no second launch
        self.assertEqual(self.sats(sim)[0]["node"], DEST)
        self.assertEqual(len(self.sats(sim)), 1)

    def test_rollback_before_build_rebuilds_with_new_labels_and_spends_once(self):
        sim = CycleSim()
        poll, fired = self.trigger(sim, lambda: sim.count("bind_flight_software") == 1,
                                   lambda: next(t for t, k, _ in sim.log if k == "build_assembly"))
        d = make(sim, self.sd, on_poll=poll)
        self.assertEqual(d.run(), "finished")
        self.assertEqual(sim.count("build_assembly"), 4)  # 2 lost + 2 redone
        labels = [p["actions"][0]["label"] for p in sim.posts if p["actions"][0]["kind"] == "build_assembly"]
        self.assertEqual(len(set(labels)), 2)
        self.assertEqual(len(self.sats(sim)), 1)
        self.assertAlmostEqual(state(self.sd)["spent_closed"], 3.4e6 - sim.world["cash"], delta=1)

    def test_rollback_while_holding_for_weather(self):
        sim = CycleSim(weather=lambda t: "scrub" if t < 170 else "clear")
        poll, fired = self.trigger(sim, lambda: sim.tick == 140, lambda: 135)
        d = make(sim, self.sd, on_poll=poll)
        self.assertEqual(d.run(), "finished")
        self.assertTrue(fired)
        self.assertEqual(len(self.sats(sim)), 1)

    def test_nothing_is_sent_while_the_replay_settles(self):
        sim = CycleSim()
        base = {}
        poll, fired = self.trigger(sim, lambda: sim.count("launch_transit") == 1,
                                   lambda: next(t for t, k, _ in sim.log if k == "launch_transit"))
        posts_at = []
        orig = sim.rollback

        def rb(*a, **kw):
            orig(*a, **kw)
            base["n"] = len(sim.posts)
        sim.rollback = rb
        make(sim, self.sd, on_poll=poll).run()
        # first post after the rollback is the redo of the launch, never a deploy
        after = sim.posted_kinds()[base["n"]:]
        self.assertEqual(after[0], "launch_transit")


class Controls(CycleBase):
    def test_soft_stop_before_launch_halts_resumably(self):
        sim = CycleSim()
        poll = lambda: (self.sd / "STOP").write_text("") if sim.count("refuel_assembly") else None  # noqa: E731
        d = make(sim, self.sd, on_poll=poll)
        self.assertEqual(d.run(), "stopped")
        self.assertEqual(sim.count("launch_transit"), 0)
        st = state(self.sd)
        self.assertEqual(st["reason_kind"], "stop_file")
        (self.sd / "STOP").unlink()
        self.assertEqual(make(sim, self.sd).run(), "finished")  # file removed: restart needs no --resume
        self.assertEqual(sim.count("build_assembly"), 2)  # resumed the same wave, nothing rebuilt
        self.assertEqual(len(self.sats(sim)), 1)

    def test_soft_stop_after_launch_still_deploys_and_disposes(self):
        sim = CycleSim()
        poll = lambda: (self.sd / "STOP").write_text("") if sim.count("launch_transit") else None  # noqa: E731
        d = make(sim, self.sd, max_waves=3, on_poll=poll)
        self.assertEqual(d.run(), "stopped")
        self.assertEqual(len(self.sats(sim)), 1)
        self.assertEqual(sim.count("scrap_assembly"), 1)
        self.assertEqual(state(self.sd)["waves_done"], 1)
        self.assertEqual(sim.count("build_assembly"), 2)  # no second wave

    def test_hard_stop_stops_everything(self):
        sim = CycleSim()
        poll = lambda: (self.sd / "STOP").write_text("hard") if sim.count("launch_transit") else None  # noqa: E731
        d = make(sim, self.sd, on_poll=poll)
        self.assertEqual(d.run(), "stopped")
        self.assertNotIn("deploy_kit", sim.posted_kinds())

    def test_stop_file_before_start_sends_nothing(self):
        sim = CycleSim()
        (self.sd).mkdir(exist_ok=True)
        (self.sd / "STOP").write_text("")
        self.assertEqual(make(sim, self.sd).run(), "stopped")
        self.assertEqual(sim.posts, [])

    def test_stale_feed_sends_nothing(self):
        sim = CycleSim()
        sim.freeze = True
        n = []
        clock_t = {"t": 0.0}

        def poll():
            clock_t["t"] += 5
            n.append(1)
            if len(n) > 30:
                (self.sd / "STOP").write_text("")
        cfg = C.load_config(None, BASE)
        client = Client("http://x", "sr-S", transport=sim.transport, sleep=lambda s: None)
        d = C.CycleDaemon(cfg, client, sim.db, self.sd, sleep=lambda s: None, clock=lambda: clock_t["t"], poll_s=0, on_poll=poll)
        self.assertEqual(d.run(), "stopped")
        self.assertEqual(sim.posts, [])
        self.assertIn("HOLD_STALE", (self.sd / "cycle.log.jsonl").read_text())

    def test_debris_gate_holds_everything_while_risk_is_high(self):
        sim = CycleSim()
        sim.risk = 100.0
        n = []
        poll = lambda: (n.append(1), (self.sd / "STOP").write_text("") if len(n) > 80 else None)  # noqa: E731
        d = make(sim, self.sd, on_poll=poll)
        self.assertEqual(d.run(), "stopped")
        self.assertEqual(sim.posts, [])
        self.assertIn("HOLD_DEBRIS", (self.sd / "cycle.log.jsonl").read_text())
        self.assertLess(sim.catalog_pulls, 10)  # one pull per risk_poll_ticks, never a flood
        self.assertEqual(state(self.sd)["debris"]["risk_pct"], 100.0)

    def test_debris_gate_holds_when_the_catalog_has_no_reading(self):
        sim = CycleSim()
        sim.risk = None
        n = []
        poll = lambda: (n.append(1), (self.sd / "STOP").write_text("") if len(n) > 60 else None)  # noqa: E731
        self.assertEqual(make(sim, self.sd, on_poll=poll).run(), "stopped")
        self.assertEqual(sim.posts, [])

    def test_debris_gate_releases_when_risk_falls(self):
        sim = CycleSim()
        sim.risk = lambda t: 100.0 if t < 140 else 3.0
        self.assertEqual(make(sim, self.sd).run(), "finished")
        self.assertEqual(len(self.sats(sim)), 1)
        self.assertGreaterEqual(min(t for t, k, _ in sim.log if k == "build_assembly"), 140)

    def test_debris_rising_mid_wave_holds_the_launch(self):
        sim = CycleSim()
        sim.risk = lambda t: 100.0 if sim.count("refuel_assembly") and t < 160 else 3.0
        self.assertEqual(make(sim, self.sd, risk_poll_ticks=1).run(), "finished")
        self.assertGreaterEqual(next(t for t, k, _ in sim.log if k == "launch_transit"), 160)

    def test_keeper_repair_receipts_are_skipped_not_matched(self):
        sim = CycleSim()
        orig = sim.advance

        def adv():
            orig()
            sim.receipt(True, "robotic repair restored asm-1 to 100% (+11%, 6.3 kWh, 0.52t parts)")
            sim.receipt(False, "off-Earth robotic repair at 'leo_return' requires 0.93t structural_parts (have 1t)")
        sim.advance = adv
        self.assertEqual(make(sim, self.sd).run(), "finished")
        self.assertEqual(len(self.sats(sim)), 1)
        self.assertEqual(sim.count("build_assembly"), 2)

    def test_live_requires_approval_fields(self):
        self.assertTrue(C.validate_live(C.load_config(None)))
        self.assertEqual(C.validate_live(C.load_config(None, BASE)), [])
        self.assertTrue(C.validate_live(C.load_config(None, {**BASE, "wave_max": 5})))
        with self.assertRaises(ValueError):
            C.load_config(None, {"surprise": 1})


class DryRun(CycleBase):
    def test_dry_run_prints_next_batch_and_writes_nothing(self):
        sim = CycleSim(cash=3.4e6)
        sd = Path(tempfile.mkdtemp()) / "empty"
        cfg = C.load_config(None, {"wave_max": 2, "spend_cap": 2e6, "cash_floor": 600000, "approved": True, "max_waves": 3})
        out = C.dry_run(cfg, sim.db, sd)
        self.assertTrue(out["dry_run"] and not out["sent"])
        self.assertEqual(out["next_batch"]["phase"], "build")
        self.assertEqual(out["next_batch"]["n_actions"], 4)  # 2 rockets + 2 kits
        self.assertEqual(out["budget"]["wave_size_k"], 2)
        self.assertEqual(sim.posts, [])
        self.assertFalse(sd.exists())
        json.dumps(out)

    def test_dry_run_reports_blockers(self):
        sim = CycleSim(cash=700000)
        out = C.dry_run(C.load_config(None, {}), sim.db, Path(tempfile.mkdtemp()))
        self.assertFalse(out["go"])
        self.assertTrue(out["blockers"])

    def test_dry_run_shows_resume_point_of_a_stopped_daemon(self):
        sim = CycleSim()
        sim.fail = {"refuel_assembly": "insufficient propellant in pad inventory"}
        make(sim, self.sd).run()
        out = C.dry_run(C.load_config(None, BASE), sim.db, self.sd)
        self.assertEqual(out["next_batch"]["phase"], "refuel")
        self.assertFalse(out["go"])
        self.assertTrue(any("--resume" in b for b in out["blockers"]))


class ReviewFixes(unittest.TestCase):
    """Fixes to runner/daemon/matchdb listed in REPORT.md."""

    def test_latest_tick_is_per_epoch(self):
        sim = CycleSim()
        for _ in range(20):
            sim.advance()
        sim.rollback(105)
        import matchdb
        self.assertEqual(matchdb.latest_tick(sim.db), 120)
        self.assertEqual(matchdb.epoch_first_tick(sim.db, sim.epoch), 105)

    def test_old_daemon_refuses_silent_restart_after_a_failed_run(self):
        sd = Path(tempfile.mkdtemp())
        (sd / "approval.json").write_text(json.dumps({"mission": "t1", "max_runs": 5}))
        sim = Sim(receipt_plan=lambda b, i, a: (b != 1, "fail"))
        c = Client("http://x", "sr-S", transport=sim.transport, sleep=lambda s: None)
        self.assertEqual(daemon_mod.run_daemon(mission(1), c, sim.db, sd, sleep=sim.sleep), "stopped")
        n = len(sim.posts)
        self.assertEqual(daemon_mod.run_daemon(mission(1), c, sim.db, sd, sleep=sim.sleep), "refused")
        self.assertEqual(len(sim.posts), n)


if __name__ == "__main__":
    unittest.main()
