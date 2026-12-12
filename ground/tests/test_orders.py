"""Missions beyond LEO: transfer window, final-node debris gate, rollback, the order adapter, UNVERIFIED texts."""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import cycle as C  # noqa: E402
import order_adapter as OA  # noqa: E402
from client import Client  # noqa: E402
from cycle_sim import DEST, Crash, CycleSim  # noqa: E402

GEO = "geo_ring"
WINDOWS = {130: 5.48, 160: 6.27, 190: 5.11, 230: 5.9}
BASE = {"approved": True, "max_waves": 1, "wave_max": 1, "cash_floor": 500000, "spend_cap": 5000000,
        "receipt_timeout_ticks": 12, "arrival_timeout_ticks": 12, "settle_ticks": 3,
        "destination": GEO, "staging_node": DEST, "kits_per_rocket": 2, "max_collision_risk_pct": 6.0,
        "staging_wait_ticks": 2, "max_staging_wait_ticks": 40,
        "transfer_windows": [{"depart_tick": t, "tof_hours": h} for t, h in WINDOWS.items()]}
EXAMPLES = Path(__file__).resolve().parents[1] / "examples"


def geo_sim(**kw):
    sim = CycleSim(**kw)
    sim.windows = dict(WINDOWS)
    sim.risks = {GEO: 3.0}
    return sim


def make(sim, sd, resume=False, on_poll=None, **over):
    cfg = C.load_config(None, {**BASE, **over})
    client = Client("http://x", "sr-SECRET", transport=sim.transport, sleep=lambda s: None)
    return C.CycleDaemon(cfg, client, sim.db, sd, sleep=sim.sleep, clock=lambda: sim.tick * 2.5, poll_s=0,
                         on_poll=on_poll, resume=resume)


def transfers(sim):
    return [p for p in sim.posts if "tof_hours" in p["actions"][-1]]


def events(sd):
    return [json.loads(x)["event"] for x in (Path(sd) / "cycle.log.jsonl").read_text().splitlines()]


class Base(unittest.TestCase):
    def setUp(self):
        self.sd = Path(tempfile.mkdtemp())

    def sats(self, sim):
        return [a for a in sim.world["assets"].values() if a.get("sat")]


class GeoMission(Base):
    def test_flies_to_geo_on_the_window_and_disposes_the_stage_there(self):
        sim = geo_sim()
        self.assertEqual(make(sim, self.sd).run(), "finished")
        kinds = [p["actions"][0]["kind"] for p in sim.posts]
        self.assertEqual(kinds, ["build_assembly", "bind_flight_software", "spot_trade", "refuel_assembly",
                                 "launch_transit", "launch_transit", "deploy_kit", "bind_site_autonomy"])
        earth, orbital = sim.posts[4]["actions"][0], sim.posts[5]["actions"][0]
        self.assertEqual(earth["destination_node"], DEST)
        self.assertEqual(len(earth["kits"]), 2)
        self.assertEqual((orbital["destination_node"], orbital["kits"]), (GEO, earth["kits"]))
        self.assertNotIn("launch_azimuth_deg", orbital)
        executed = [t for t, k, a in sim.log if k == "launch_transit"]
        self.assertIn(executed[1], WINDOWS)  # executed on its window's tick with that tick's tof_hours
        self.assertEqual(orbital["tof_hours"], WINDOWS[executed[1]])
        self.assertLessEqual(executed[1] - executed[0], 1 + 1 + 2 + 1)  # LEO stay bounded by staging_wait_ticks
        sats = self.sats(sim)
        self.assertEqual(sorted(s["node"] for s in sats), [GEO, GEO])
        self.assertEqual([a for a in sim.world["assets"].values() if not a.get("sat")], [])  # stage scrapped
        self.assertTrue(any(k == "scrap_assembly" for _, k, _ in sim.log))
        st = json.loads((self.sd / "cycle.json").read_text())
        self.assertAlmostEqual(st["spent_closed"], 3.4e6 - sim.world["cash"], delta=1)
        self.assertEqual(len(st["history"][-1]["sats"]), 2)

    def test_crash_with_persisted_transfer_never_sends_late_and_takes_the_next_window(self):
        sim = geo_sim()
        sim.crash_hook = lambda req: "tof_hours" in req["actions"][-1]
        with self.assertRaises(Crash):
            make(sim, self.sd).run()
        missed = json.loads((self.sd / "cycle.json").read_text())["wave"]["step"]["depart_tick"]
        while sim.tick <= missed + 1:  # the daemon is down while the window passes
            sim.advance()
        self.assertEqual(make(sim, self.sd).run(), "finished")
        self.assertIn("TRANSFER_WINDOW_MISSED", events(self.sd))
        tr = transfers(sim)
        self.assertEqual(len(tr), 1)  # the crashed post never reached the server, the late one was never sent
        done = [t for t, k, _ in sim.log if k == "launch_transit"][1]
        self.assertGreater(done, missed)
        self.assertEqual(tr[0]["actions"][0]["tof_hours"], WINDOWS[done])
        self.assertEqual(sorted(s["node"] for s in self.sats(sim)), [GEO, GEO])


class Gates(Base):
    def test_final_node_debris_after_launch_holds_the_transfer_and_stops(self):
        sim = geo_sim()
        sim.risks = {GEO: lambda t: 3.0 if sim.count("launch_transit") == 0 else 40.0}
        self.assertEqual(make(sim, self.sd).run(), "stopped")
        self.assertEqual(sim.count("launch_transit"), 1)  # the Earth launch only
        self.assertEqual(transfers(sim), [])
        self.assertIn("HOLD_DEBRIS", events(self.sd))
        st = json.loads((self.sd / "cycle.json").read_text())
        self.assertIn("no transfer window", st["reason"])
        self.assertEqual(st["debris"]["node"], GEO)
        self.assertEqual([a for a in sim.world["assets"].values() if a.get("sat")], [])  # nothing deployed at LEO

    def test_rollback_that_discards_the_transfer_redoes_it_and_deploys_after_the_new_arrival(self):
        sim = geo_sim()
        fired = []

        def poll():
            done = [t for t, k, _ in sim.log if k == "launch_transit"]
            if not fired and len(done) == 2 and sim.tick > done[1]:
                fired.append(done[1])
                sim.rollback(done[1])
        self.assertEqual(make(sim, self.sd, on_poll=poll).run(), "finished")
        self.assertTrue(fired)
        self.assertEqual(len(transfers(sim)), 2)
        self.assertEqual(len({p["idempotency_key"] for p in transfers(sim)}), 2)
        redo = [t for t, k, _ in sim.log if k == "launch_transit"][-1]
        self.assertGreater(redo, fired[0])
        geo_arr = sim.db.execute("SELECT MIN(tick) FROM packets WHERE stream_epoch=? AND kind='event' "
                                 "AND data LIKE '%arrived at geo_ring%'", (sim.epoch,)).fetchone()[0]
        deploys = [t for t, k, _ in sim.log if k == "deploy_kit"]
        self.assertEqual(len(deploys), 2)
        self.assertTrue(all(t > geo_arr for t in deploys))
        self.assertEqual(sorted(s["node"] for s in self.sats(sim)), [GEO, GEO])


class Adapter(Base):
    def test_order_needs_qualification_and_an_approval_bound_to_the_file(self):
        order = EXAMPLES / "order-example.json"
        with self.assertRaises(OA.OrderRefused) as e:
            OA.build(order, qualified_path=Path(C.ROOT / "agents" / "swarm" / "qualified.json"))
        self.assertTrue(any("not qualified" in x for x in e.exception.errors))
        q = EXAMPLES / "qualified-example.json"
        cfg, rep = OA.build(order, approval_path=self.sd / "none.json", qualified_path=q)
        self.assertFalse(cfg["approved"])
        self.assertEqual((cfg["destination"], cfg["staging_node"], cfg["kits_per_rocket"]), (GEO, DEST, 2))
        self.assertEqual(cfg["max_collision_risk_pct"], 6.0)
        appr = self.sd / "a.json"
        appr.write_text(json.dumps({**rep["approval_template"], "spend_cap": 9e9, "cash_floor": 2e6}))
        cfg, rep = OA.build(order, approval_path=appr, qualified_path=q)
        self.assertTrue(cfg["approved"])
        self.assertEqual((cfg["spend_cap"], cfg["cash_floor"]), (1150001.0, 2e6))  # approval only tightens; +1 is the rounding tolerance
        appr.write_text(json.dumps({**rep["approval_template"], "order_sha256": "0" * 64}))
        cfg, rep = OA.build(order, approval_path=appr, qualified_path=q)
        self.assertFalse(cfg["approved"])
        appr.write_text(json.dumps({**rep["approval_template"], "max_collision_risk_pct": 50}))
        cfg, rep = OA.build(order, approval_path=appr, qualified_path=q)
        self.assertFalse(cfg["approved"])
        self.assertEqual(cfg["max_collision_risk_pct"], 6.0)

    def test_dry_run_prints_the_transfer_batch_and_marks_unseen_texts_unverified(self):
        sim = CycleSim()
        C.CycleDaemon(C.load_config(None, {**BASE, "destination": DEST, "staging_node": None, "kits_per_rocket": 1}),
                      Client("http://x", "sr-S", transport=sim.transport, sleep=lambda s: None), sim.db, self.sd,
                      sleep=sim.sleep, clock=lambda: sim.tick * 2.5, poll_s=0).run()  # a LEO history only
        out = C.dry_run(C.load_config(None, BASE), sim.db, self.sd / "none")
        tb = out["transfer_batch"]
        self.assertEqual(tb["actions"][0]["kind"], "launch_transit")
        self.assertEqual(len(tb["actions"][0]["kits"]), 2)
        self.assertEqual(tb["actions"][0]["tof_hours"], WINDOWS[tb["window"]["depart_tick"]])
        self.assertEqual(tb["expect"][0]["receipt_text"], "UNVERIFIED")
        self.assertEqual(set(out["unverified"]), {"transfer", "arrive_final", "deploy", "scrap"})
        self.assertEqual(out["receipt_texts"]["launch"]["status"], "verified")
        self.assertEqual(sim.posts[-1]["actions"][0]["kind"], "bind_site_autonomy")  # dry run sent nothing


if __name__ == "__main__":
    unittest.main()
