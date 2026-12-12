"""Catalog loader + body constants (Space Race v18.4, physics.md sections 1-3).

Units in catalog.json `orbital_elements.a`:
  - parent == "sun": AU (verified against state_vector.helio_r_au)
  - every other parent: km (verified against state_vector.earth_dist_km / pos_km)
Server frame: heliocentric ecliptic, Y-UP. A standard ecliptic vector (X, Y, Z)
appears in catalog pos_km/vel_kms as (X, Z, -Y). Prograde orbit normal = +Y.
"""
import json
import math
from pathlib import Path

DEFAULT_CATALOG = Path(__file__).resolve().parents[1] / "spacerace-docs" / "catalog.json"

HOURS_PER_TICK = 8.64
AU_KM = 149_597_870.7
G0 = 9.80665
MU_SUN = 1.32712440018e11
MU_EARTH = 398_600.4418
MU_MOON = 4_904.8695
MU_MARS = 42_828.37
MU_JUPITER = 126_686_534.0
EARTH_ROT_PERIOD_H = 23.93447

# Body table from physics.md (R km, parking_alt km, g0 m/s^2, has_atmosphere).
# mu for bodies without a listed MU_* constant is derived as g0 * R^2.
BODY_TABLE = {
    "earth": (6371.0, 220.0, 9.80665, True),
    "moon": (1737.4, 100.0, 1.625, False),
    "mars": (3389.5, 250.0, 3.721, True),
    "venus": (6051.8, 300.0, 8.870, True),
    "mercury": (2439.7, 150.0, 3.700, False),
    "belt_ceres": (469.7, 50.0, 0.284, False),
    "belt_psyche": (111.0, 25.0, 0.124, False),
    "jupiter_io": (1821.6, 100.0, 1.796, False),
    "jupiter_europa": (1560.8, 100.0, 1.315, False),
    "jupiter_ganymede": (2634.1, 120.0, 1.428, False),
    "jupiter_callisto": (2410.3, 120.0, 1.235, False),
}
MU_OVERRIDE = {"earth": MU_EARTH, "moon": MU_MOON, "mars": MU_MARS, "jupiter": MU_JUPITER,
               "sun": MU_SUN}


def body_mu(body):
    if body in MU_OVERRIDE:
        return MU_OVERRIDE[body]
    if body in BODY_TABLE:
        R, _, g0, _ = BODY_TABLE[body]
        return g0 / 1000.0 * R * R
    return 0.0


def parking_radius(body):
    R, alt, _, _ = BODY_TABLE[body]
    return R + alt


# Earth orbital shells (physics.md section 2): id -> (alt_km, a_km, inc_deg)
EARTH_SHELLS = {
    "leo_equatorial": (400, 6778, 2.5),
    "leo_return": (400, 6778, 51.64),
    "leo_freeflyer": (560, 6938, 28.5),
    "sso_polar": (620, 6998, 97.6),
    "meo_ring": (20200, 26578, 55.0),
    "geo_ring": (35786, 42164, 0.2),
}


class Catalog:
    def __init__(self, path=DEFAULT_CATALOG):
        with open(path) as f:
            self.raw = json.load(f)
        self.nodes = {n["id"]: n for n in self.raw["nodes"]}
        self.spaceports = {s["id"]: s for s in self.raw["earth_spaceports"]}
        self.tick = self.raw.get("tick")
        self.sim_hours = self.raw.get("sim_hours")

    def elements(self, node_id):
        return self.nodes[node_id]["orbital_elements"]

    def ids(self):
        return list(self.nodes)


_CACHE = {}


def load(path=DEFAULT_CATALOG):
    key = str(path)
    if key not in _CACHE:
        _CACHE[key] = Catalog(path)
    return _CACHE[key]
