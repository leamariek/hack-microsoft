"""Guards for the N-stage twin and the evidence the paid stand trusts. python3 -m unittest flight/heavy/test_twin_n.py"""
import hashlib, json, os, sys, unittest
HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.normpath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, HERE)
import run_cfg, twin_h, twin_n


class TwinN(unittest.TestCase):
    def test_two_stage_matches_calibrated_twin(self):
        # twin_h reproduces the paid Starter stand (peri 194.98 km); the generalisation must not move it
        f = run_cfg.make(os.path.join(ROOT, "flight", "ascent", "ascent_v1.py"))
        a = twin_h.simulate(f, seed=5, live_shear=6.04)
        b = twin_n.simulate(f, seed=5, live_shear=6.04)
        self.assertEqual(a["outcome"], "success")
        self.assertAlmostEqual(a["s2_fuel"], b["leftover_t"], places=9)
        self.assertAlmostEqual(a["peri"], b["peri"], places=6)

    def test_evidence_matches_program(self):
        # stand.py refuses on a hash mismatch; a silent edit of ascent_k3.py must be caught before a paid call
        ev = json.load(open(os.path.join(ROOT, "agents", "swarm", "evidence", "heavy_kick_m2-seeds.json")))
        src = open(os.path.join(HERE, "ascent_k3.py")).read()
        self.assertEqual(ev["program_sha256"], hashlib.sha256(src.encode()).hexdigest())
        self.assertEqual((ev["seeds"], ev["passed"]), (50, 50))


if __name__ == "__main__":
    unittest.main()
