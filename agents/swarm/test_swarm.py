"""The checks that protect money and hardware: python3 -m unittest agents/swarm/test_swarm.py (no network, no model)."""
import json
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import durable  # noqa: E402
import guard  # noqa: E402
import pool  # noqa: E402
import store  # noqa: E402

P = {"max_collision_risk_pct": 6.0, "forbidden_nodes": ["leo_return"], "spend_cap_usd": 1200000, "cash_floor_usd": 1500000,
     "max_stand_runs": 10, "allow_credit_draw": False, "require_qualified_vehicle": True,
     "required_autonomy_scenarios": ["kessler_debris", "orbital_conjunction"], "locked_params": ["max_collision_risk_pct"],
     "agents_may_tighten_policy": True, "agents_may_loosen_policy": False}
Q = {"vehicles": {"bp_m3": {"to": ["meo_ring"]}}, "programs": {},
     "autonomy": {"step_site_v5": {"scenarios": ["kessler_debris", "orbital_conjunction"]}}}
F = {"cash": 3100000, "spent": 0, "node_risk": {"meo_ring": 3.1, "geo_ring": 7.0, "leo_return": 30.0}}


def order(**kw):
    return dict({"decision": "fly", "destination": "meo_ring", "vehicle": "bp_m3", "est_cost_usd": 480000}, **kw)


class NoClient:
    enabled = False


class SwarmTest(unittest.TestCase):
    def test_guard_enforces_the_envelope(self):
        v = lambda o, f=F, q=Q: guard.check_mission(o, f, P, q)[0]  # noqa: E731
        self.assertEqual(v(order()), "accepted")
        self.assertEqual(v(order(destination="leo_return")), "rejected")              # forbidden node
        self.assertEqual(v(order(destination="geo_ring")), "rejected")                # risk above the limit
        self.assertEqual(v(order(), dict(F, spent=900000)), "rejected")               # spend cap
        self.assertEqual(v(order(), dict(F, cash=1900000)), "rejected")               # cash floor
        self.assertEqual(v(order(draw_credit=True)), "rejected")
        self.assertEqual(v(order(vehicle="untested")), "held")                        # vehicle not qualified
        self.assertEqual(v(order(), F, dict(Q, autonomy={})), "held")                 # no autonomy-stand pass

    def test_agents_cannot_loosen_or_touch_locked_policy(self):
        self.assertEqual(guard.check_policy_change({"param": "cash_floor_usd", "value": 2000000}, P)[0], "accepted")
        self.assertEqual(guard.check_policy_change({"param": "cash_floor_usd", "value": 100000}, P)[0], "held")
        self.assertEqual(guard.check_policy_change({"param": "max_collision_risk_pct", "value": 1.0}, P)[0], "held")

    def test_steward_stays_inside_its_authority(self):
        v = lambda a: guard.check_asset_action(a, {"asm-1"}, Q)[0]  # noqa: E731
        self.assertEqual(v({"kind": "set_policy", "assembly_id": "asm-1", "duty_cycle": 0.5}), "accepted")
        self.assertEqual(v({"kind": "scrap_assembly", "assembly_id": "asm-1"}), "held")
        self.assertEqual(v({"kind": "repair_assembly", "assembly_id": "asm-9"}), "rejected")
        self.assertEqual(v({"kind": "bind_site_autonomy", "assembly_id": "asm-1", "program": "untested"}), "rejected")


class DurableTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        pool.HERE = self.dir
        self.mdb = sqlite3.connect(":memory:", check_same_thread=False)
        self.mdb.execute("CREATE TABLE packets(stream_epoch INTEGER, seq INTEGER, tick INTEGER, kind TEXT, data TEXT)")
        self.put(1, 1, 100, "telemetry_pulse", {"tick": 100})

    def tearDown(self):
        self.tmp.cleanup()

    def put(self, epoch, seq, tick, kind, data):
        self.mdb.execute("INSERT INTO packets VALUES (?,?,?,?,?)", (epoch, seq, tick, kind, json.dumps(data)))

    def test_a_restart_never_decides_twice(self):
        calls = []

        def ask(system, payload, schema, **kw):
            calls.append(payload["asset_id"])
            return {"data": {"status": "nominal", "assessment": "ok", "escalate": False, "escalate_reason": "",
                             "actions": [{"kind": "none", "duty_cycle": -1, "program": "", "reason": ""}]}}

        pulse = {"tick": 100, "assemblies": [{"assembly_id": f"asm-{i}", "health": 1.0} for i in range(50)]}
        ids = {a["assembly_id"] for a in pulse["assemblies"]}
        p = pool.Pool(store.connect(self.dir / "a.db"), durable.Durable(self.mdb, self.dir / "j.db", NoClient()), ask=ask)
        jobs = p.due(pulse)
        self.assertEqual(len(p.run(jobs, ids)), 50)
        # the process dies and comes back with empty local state but the same journal
        p2 = pool.Pool(store.connect(self.dir / "b.db"), durable.Durable(self.mdb, self.dir / "j.db", NoClient()), ask=ask)
        self.assertEqual(p2.run(jobs, ids), [])
        self.assertEqual(len(calls), 100)  # 50 real decisions plus the 50 replayed calls whose results were discarded

    def test_mission_step_completes_only_on_its_own_receipt(self):
        d = durable.Durable(self.mdb, self.dir / "j.db", NoClient())
        st = d.start_mission("o1", {"destination": "meo_ring"}, register_vehicle=False)
        d.engine.mark_sent(st["id"])
        self.put(1, 2, 101, "action_receipt", {"ok": True, "summary": "bought 10.0t lox at earth"})
        d.advance_all()
        self.assertEqual(d.missions()[0]["step"], "build_vehicle")
        self.put(1, 3, 101, "action_receipt", {"ok": True, "summary": "built 'meo_lifter_1' (asm-900) at earth"})
        d.advance_all()
        self.assertEqual(d.missions()[0]["step"], "pack_kits")
        d.engine.mark_sent(st["id"])
        self.put(2, 1, 102, "telemetry_pulse", {"tick": 102})  # new stream epoch: the server rolled back
        d.advance_all()
        self.assertEqual(d.missions()[0]["status"], "HELD")


if __name__ == "__main__":
    unittest.main()
