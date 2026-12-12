"""Guard and decision-log tests: python3 -m unittest agents/swarm/test_swarm.py (no network, no model)."""
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import guard  # noqa: E402
import store  # noqa: E402

P = {"max_collision_risk_pct": 5.0, "forbidden_nodes": ["leo_return"], "spend_cap_usd": 1200000, "cash_floor_usd": 1500000,
     "max_stand_runs": 10, "allow_credit_draw": False, "require_qualified_vehicle": True,
     "agents_may_tighten_policy": True, "agents_may_loosen_policy": False}
Q = {"vehicles": {"bp_geo3": {"to": ["geo_ring"]}}, "programs": {}, "stand_runs_used": 0}
F = {"cash": 3100000, "spent": 0, "node_risk": {"geo_ring": 4.7, "leo_return": 86.0, "meo_ring": 0.9}}


def order(**kw):
    o = {"decision": "fly", "destination": "geo_ring", "vehicle": "bp_geo3", "est_cost_usd": 455000}
    o.update(kw)
    return o


class GuardTest(unittest.TestCase):
    def test_accepts_inside_envelope(self):
        self.assertEqual(guard.check_mission(order(), F, P, Q)[0], "accepted")

    def test_rejects_leo(self):
        self.assertEqual(guard.check_mission(order(destination="leo_return"), F, P, Q)[0], "rejected")

    def test_rejects_risk_above_limit(self):
        f = dict(F, node_risk={"geo_ring": 6.0})
        self.assertEqual(guard.check_mission(order(), f, P, Q)[0], "rejected")

    def test_rejects_unknown_risk(self):
        self.assertEqual(guard.check_mission(order(), dict(F, node_risk={}), P, Q)[0], "rejected")

    def test_rejects_over_spend_cap(self):
        self.assertEqual(guard.check_mission(order(), dict(F, spent=900000), P, Q)[0], "rejected")

    def test_rejects_below_cash_floor(self):
        self.assertEqual(guard.check_mission(order(), dict(F, cash=1900000), P, Q)[0], "rejected")

    def test_rejects_credit(self):
        self.assertEqual(guard.check_mission(order(draw_credit=True), F, P, Q)[0], "rejected")

    def test_holds_unqualified_vehicle(self):
        self.assertEqual(guard.check_mission(order(destination="meo_ring"), F, P, Q)[0], "held")
        self.assertEqual(guard.check_mission(order(vehicle="new_rocket"), F, P, Q)[0], "held")

    def test_holds_without_autonomy_stand_pass(self):
        p = dict(P, required_autonomy_scenarios=["kessler_debris", "orbital_conjunction"])
        self.assertEqual(guard.check_mission(order(), F, p, Q)[0], "held")
        q = dict(Q, autonomy={"sat_v5": ["kessler_debris"]})
        self.assertEqual(guard.check_mission(order(), F, p, q)[0], "held")
        q = dict(Q, autonomy={"sat_v5": ["kessler_debris", "orbital_conjunction", "lunar_night"]})
        self.assertEqual(guard.check_mission(order(), F, p, q)[0], "accepted")

    def test_locked_param_goes_to_lea(self):
        p = dict(P, locked_params=["max_collision_risk_pct"])
        self.assertEqual(guard.check_policy_change({"param": "max_collision_risk_pct", "value": 1.0}, p)[0], "held")

    def test_holds_when_planner_holds(self):
        self.assertEqual(guard.check_mission({"decision": "hold", "reason": "x"}, F, P, Q)[0], "held")

    def test_policy_only_tightens(self):
        self.assertEqual(guard.check_policy_change({"param": "max_collision_risk_pct", "value": 3.0}, P)[0], "accepted")
        self.assertEqual(guard.check_policy_change({"param": "max_collision_risk_pct", "value": 20.0}, P)[0], "held")
        self.assertEqual(guard.check_policy_change({"param": "cash_floor_usd", "value": 2000000}, P)[0], "accepted")
        self.assertEqual(guard.check_policy_change({"param": "cash_floor_usd", "value": 100000}, P)[0], "held")
        self.assertEqual(guard.check_policy_change({"param": "forbidden_nodes", "value": 0}, P)[0], "held")


class StoreTest(unittest.TestCase):
    def test_same_key_decides_once(self):
        with tempfile.TemporaryDirectory() as d:
            db = store.connect(Path(d) / "s.db")
            self.assertTrue(store.record(db, 1, "sentinel", "t", "k1", {"a": 1}))
            self.assertFalse(store.record(db, 2, "sentinel", "t", "k1", {"a": 2}))
            self.assertEqual(store.last(db, "sentinel")[0]["output"], {"a": 1})


if __name__ == "__main__":
    unittest.main()
