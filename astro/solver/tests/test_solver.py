"""Known-case tests. Run: python3 -m unittest discover -s astro/solver/tests -v   (no pytest needed)."""
import copy
import json
import math
import os
import subprocess
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SOLVER = os.path.normpath(os.path.join(HERE, ".."))
sys.path.insert(0, SOLVER)

from ephemeris import Ephemeris, MU, AU_KM, TICK_HOURS, default_catalog_path  # noqa: E402
from kepler import to_server_frame  # noqa: E402
from lambert import lambert  # noqa: E402
from transfer import Transfer  # noqa: E402
from vec import add, sub, mul, norm, cross  # noqa: E402

MU_E = MU["earth"]
ECATALOG = default_catalog_path()


def propagate(mu, r, v, T, n=20000):
    dt = T / n

    def acc(x):
        return mul(x, -mu / norm(x) ** 3)
    for _ in range(n):
        k1v, k1r = acc(r), v
        k2v, k2r = acc(add(r, mul(k1r, dt / 2))), add(v, mul(k1v, dt / 2))
        k3v, k3r = acc(add(r, mul(k2r, dt / 2))), add(v, mul(k2v, dt / 2))
        k4v, k4r = acc(add(r, mul(k3r, dt))), add(v, mul(k3v, dt))
        r = add(r, mul(add(add(k1r, mul(k2r, 2)), add(mul(k3r, 2), k4r)), dt / 6))
        v = add(v, mul(add(add(k1v, mul(k2v, 2)), add(mul(k3v, 2), k4v)), dt / 6))
    return r, v


class LambertTests(unittest.TestCase):
    def test_curtis_example_5_2(self):
        v1, v2 = lambert(MU_E, (5000, 10000, 2100), (-14600, 2500, 7000), 3600.0)
        for got, want in ((v1, (-5.9925, 1.9254, 3.2456)), (v2, (-3.3125, -4.1966, -0.38529))):
            for g, w in zip(got, want):
                self.assertAlmostEqual(g, w, places=3)

    def test_arc_reaches_target_both_senses(self):
        r1, r2 = (5000, 10000, 2100), (-14600, 2500, 7000)
        for pro in (True, False):
            for tof in (3600.0, 20000.0, 60000.0):
                v1, v2 = lambert(MU_E, r1, r2, tof, prograde=pro)
                self.assertEqual(cross(r1, v1)[2] > 0, pro)
                r, v = propagate(MU_E, r1, v1, tof, 8000)
                self.assertLess(norm(sub(r, r2)), 1e-3)
                self.assertLess(norm(sub(v, v2)), 1e-6)

    def test_hohmann_antipodal(self):
        r1, r2 = 6778.0, 42164.0
        a = 0.5 * (r1 + r2)
        tof = math.pi * math.sqrt(a ** 3 / MU_E)
        v1, v2 = lambert(MU_E, (r1, 0, 0), (-r2, 1e-3, 0), tof)
        dv1 = norm(v1) - math.sqrt(MU_E / r1)
        dv2 = math.sqrt(MU_E / r2) - norm(v2)
        want1 = math.sqrt(MU_E * (2 / r1 - 1 / a)) - math.sqrt(MU_E / r1)   # 2.3975 km/s
        want2 = math.sqrt(MU_E / r2) - math.sqrt(MU_E * (2 / r2 - 1 / a))   # 1.4575 km/s
        self.assertAlmostEqual(dv1, want1, places=3)
        self.assertAlmostEqual(dv2, want2, places=3)
        self.assertAlmostEqual(tof / 3600.0, 5.2866, delta=0.01)


def synthetic_catalog():
    """Real catalog plus two coplanar circular Earth-orbit nodes for a textbook Hohmann case."""
    with open(ECATALOG) as f:
        cat = json.load(f)
    base = next(n for n in cat["nodes"] if n["id"] == "leo_return")
    for nid, a in (("t_leo", 6778.0), ("t_geo", 42164.0)):
        n = copy.deepcopy(base)
        n["id"] = nid
        n["orbital_elements"].update(a=a, e=0.0, inc_deg=0.0, lon_asc_node_deg=0.0,
                                     arg_periapsis_deg=0.0, mean_anomaly_0_deg=0.0,
                                     period_hours=2 * math.pi * math.sqrt(a ** 3 / MU_E) / 3600.0)
        cat["nodes"].append(n)
    return cat


class KnownTransfers(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.eph = Ephemeris(ECATALOG)

    def test_hohmann_leo_to_geo(self):
        T = Transfer(Ephemeris(synthetic_catalog()), "t_leo", "t_geo")
        self.assertEqual(T.frame, "earth")
        best = T.windows(0, 60, n=3)[0]
        # analytic Hohmann: 2.3975 + 1.4575 = 3.855 km/s in 5.29 h; free departure phase finds it
        self.assertLess(abs(best["dv_total"] - 3.855), 0.06)
        self.assertLess(abs(best["tof_hours"] - 5.29), 0.35)
        self.assertLess(abs(best["dv_eject"] - 2.3975), 0.06)

    def test_catalog_leo_to_geo_includes_plane_change(self):
        T = Transfer(self.eph, "leo_return", "geo_ring")
        best = T.windows(910, 80, n=3)[0]
        self.assertGreater(best["dv_total"], 3.855)   # 51.6 deg to equatorial costs extra
        self.assertLess(best["dv_total"], 5.6)
        self.assertLess(best["tof_hours"], 12.0)

    def test_lunar_transfer(self):
        T = Transfer(self.eph, "leo_return", "llo_depot")
        self.assertEqual((T.frame, T.dep.kind, T.arr.body), ("earth", "point", "moon"))
        best = T.windows(910, 80, n=3)[0]
        self.assertTrue(3.0 <= best["dv_eject"] <= 3.3, best)      # TLI from 400 km: ~3.1 km/s
        self.assertTrue(0.7 <= best["dv_capture"] <= 1.1, best)    # LOI into 100 km LLO: ~0.9
        self.assertTrue(60.0 <= best["tof_hours"] <= 260.0, best)  # 2.5 to 11 days

    def test_earth_to_mars_window(self):
        T = Transfer(self.eph, "leo_return", "low_mars_orbit")
        res = T.windows(3000, 900, n=3)
        best = res[0]
        # real world: Mars Express and MER launched 2 to 10 June 2003 = 1249..1257 d after J2000
        # = tick 3470..3492 here, with ~6 month flights. The sim ephemeris must land on it.
        self.assertTrue(3440 <= best["tick"] <= 3520, best)
        self.assertTrue(3.4 <= best["dv_eject"] <= 3.8, best)
        self.assertTrue(1.9 <= best["dv_capture"] <= 2.6, best)
        self.assertTrue(5.4 <= best["dv_total"] <= 6.4, best)
        self.assertTrue(4300 <= best["tof_hours"] <= 5400, best)
        # next opportunity one synodic period (780 d = 2166 ticks) later (MRO, Aug 2005)
        nxt = T.windows(5000, 1200, n=1)[0]
        self.assertTrue(abs(nxt["tick"] - (best["tick"] + 2166)) < 120, nxt)

    def test_result_is_self_consistent(self):
        T = Transfer(self.eph, "leo_return", "low_mars_orbit")
        best = T.windows(3000, 900, n=1)[0]
        again = T.evaluate(best["tick"], best["tof_hours"])
        self.assertAlmostEqual(again["dv_total"], best["dv_total"], places=9)
        self.assertGreaterEqual(best["tof_hours"], 1.0)
        self.assertLessEqual(best["tof_hours"], 200000.0)
        # no neighbouring integer tick beats it at the same tof by a wide margin (true local optimum)
        for dt in (-5, 5):
            self.assertGreater(T.cost(best["tick"] + dt, best["tof_hours"]), best["dv_total"] - 1e-9)


class EphemerisTests(unittest.TestCase):
    def test_matches_catalog_snapshot(self):
        eph = Ephemeris(ECATALOG)
        tick = eph.snapshot_tick
        tol = {"sun": 1e-3, "mars": 1e-3, "earth": 20.0, "moon": 20.0, "earth_moon_l1": 20.0,
               "earth_moon_l2": 20.0, "earth_moon_l4": 20.0, "sun_earth_l1": 50.0, "jupiter": 1e4}
        seen = 0
        for n in eph.catalog["nodes"]:
            if n["id"] not in eph.nodes or n["kind"] == "surface":
                continue
            p, _ = eph.helio(n["id"], tick)
            err = norm(sub(to_server_frame(p), n["state_vector"]["pos_km"]))
            self.assertLess(err, tol[n["orbital_elements"]["parent"]], (n["id"], err))
            seen += 1
        self.assertGreater(seen, 30)

    def test_velocity_matches_server_parent_relative(self):
        """vel_kms is heliocentric for sun-parent nodes and parent-relative otherwise."""
        eph = Ephemeris(ECATALOG)
        tick, n_seen = eph.snapshot_tick, 0
        for n in eph.catalog["nodes"]:
            nid, parent = n["id"], n["orbital_elements"]["parent"]
            if nid not in eph.nodes or n["kind"] == "surface" or parent not in (
                    "sun", "earth", "moon", "mars", "jupiter"):
                continue
            _, v = eph.helio(nid, tick)
            if parent != "sun":
                v = sub(v, eph.body_helio(parent, tick)[1])
            want = n["state_vector"]["vel_kms"]
            self.assertLess(norm(sub(to_server_frame(v), want)) / norm(want), 1e-6, nid)
            n_seen += 1
        self.assertGreater(n_seen, 25)

    def test_kepler_energy(self):
        eph = Ephemeris(ECATALOG)
        for tick in (0, 1000, 7000):
            p, v = eph.helio("mars", tick)
            energy = 0.5 * norm(v) ** 2 - MU["sun"] / norm(p)
            a = 1.523679 * AU_KM
            self.assertAlmostEqual(energy / (-MU["sun"] / (2 * a)), 1.0, places=4)


class CliTests(unittest.TestCase):
    def test_cli_json(self):
        out = subprocess.run([sys.executable, os.path.join(SOLVER, "cli.py"), "windows", "--to",
                              "llo_depot", "--start", "910", "--window", "60", "--top", "2", "--json"],
                             capture_output=True, text=True, timeout=120)
        self.assertEqual(out.returncode, 0, out.stderr)
        d = json.loads(out.stdout)
        w = d["windows"][0]
        self.assertEqual(w["launch_transit"]["destination_node"], "llo_depot")
        self.assertGreater(w["launch_transit"]["tof_hours"], 1.0)


if __name__ == "__main__":
    unittest.main()
