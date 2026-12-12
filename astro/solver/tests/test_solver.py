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


class EphemerisTests(unittest.TestCase):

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


if __name__ == "__main__":
    unittest.main()
