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


class Budget(CycleBase):

    def test_cash_floor_blocks_every_send(self):
        sim = CycleSim(cash=900000)  # 900k - floor 500k buys nothing at about 486k per launch
        d = make(sim, self.sd, cash_wait_ticks=5)
        self.assertEqual(d.run(), "finished")
        self.assertEqual(sim.posts, [])
        self.assertIn("cash floor", state(self.sd)["reason"])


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


    def test_crash_after_send_before_state_update_is_deduplicated(self):
        sim = CycleSim()
        res, crashes = self.run_with_crashes(sim, lambda s: setattr(s, "crash_after_deliver", "launch_transit"))
        self.assertEqual((res, crashes), ("finished", 1))
        self.assertEqual(sim.count("launch_transit"), 1)  # one launch even though the post was sent twice
        self.assertEqual(sum(1 for p in sim.posts if p["actions"][0]["kind"] == "launch_transit"), 2)
        self.assertEqual(len({p["idempotency_key"] for p in sim.posts if p["actions"][0]["kind"] == "launch_transit"}), 1)
        self.assertEqual(len(self.sats(sim)), 1)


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


class Controls(CycleBase):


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


if __name__ == "__main__":
    unittest.main()
