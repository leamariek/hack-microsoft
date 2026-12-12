"""Catalog-driven ephemeris: every node's heliocentric state at any tick.

Frame: ecliptic J2000 (x, y, z), km and km/s, heliocentric. Time: t_hours = tick * 8.64.

Which elements drive what (all checked against catalog `state_vector` at tick 365, see
tests/test_ephemeris.py):
  parent sun      heliocentric Kepler, `a` in AU (planets, asteroids, comets, solar array).
  parent earth    Kepler offset (km) about the Earth center. Surface nodes (spaceports, lunar sites): body center, rotation not modelled.
  parent moon     Kepler offset about the Moon center (llo_depot). 
  parent mars / jupiter   Kepler offset about that planet center.
  earth_moon_l1/l2   0.849 x / 1.1557 x the Moon's Earth-relative state (exact in the snapshot).
  earth_moon_l4/l5   Moon state rotated +60 / -60 deg about the Moon's orbit normal
                     (L4 exact in the snapshot; L5 is the mirror, not in the snapshot).
  sun_earth_l1/l2    Earth state scaled by the constant 0.989989 / 1.010011 (L1 exact in the snapshot).
The catalog has no element set for the Earth center, the Moon or Jupiter (their nodes are surface
or satellite nodes). They are fitted constants below, see REPORT.md for the derivation:
  Earth: J2000 standard shape (a 1.00000261, e 0.01671123), mean motion from a (8766.19988 h),
         omega and M0 fitted to the catalog snapshot (position residual 6 km, velocity 1e-6 km/s).
  Moon:  a 384400 km, e 0.0549, i 5.145, Omega 125.08, omega 318.15, M0 135.27, T 655.728 h
         (exactly the L-point element values in the catalog; reproduces the snapshot Moon).
  Jupiter: standard shape, M0 fitted to the snapshot (position residual 5e3 km).
"""
import json
import math
import os

from kepler import kepler_state
from vec import add, sub, mul, norm, cross, unit, rotate

AU_KM = 149597870.7
TICK_HOURS = 8.64
MU = {  # km^3/s^2. First five are physics.md; venus/mercury are standard values (not in the spec).
    "sun": 1.32712440018e11, "earth": 398600.4418, "moon": 4904.8695, "mars": 42828.37,
    "jupiter": 126686534.0, "venus": 324858.592, "mercury": 22031.78,
}
RADIUS = {"earth": 6371.0, "moon": 1737.4, "mars": 3389.5, "jupiter": 69911.0, "venus": 6051.8,
          "mercury": 2439.7}

_EARTH_PERIOD_H = 2 * math.pi * math.sqrt((1.00000261 * AU_KM) ** 3 / MU["sun"]) / 3600.0
EARTH = dict(a=1.00000261, e=0.01671123, inc_deg=0.00005, node_deg=348.73936,
             argp_deg=114.2080, m0_deg=357.51994, period_hours=_EARTH_PERIOD_H)
MOON = dict(a=384400.0, e=0.0549, inc_deg=5.145, node_deg=125.08, argp_deg=318.15,
            m0_deg=135.27, period_hours=655.728)
_JUP_T = 2 * math.pi * math.sqrt((5.202887 * AU_KM) ** 3 / MU["sun"]) / 3600.0
JUPITER = dict(a=5.202887, e=0.04839, inc_deg=1.30439695, node_deg=100.464,
               argp_deg=14.338 - 100.464 + 360.0, m0_deg=20.0213, period_hours=_JUP_T)
L_SCALE = {"earth_moon_l1": 0.849, "earth_moon_l2": 1.1557}
L_ROT_DEG = {"earth_moon_l4": 60.0, "earth_moon_l5": -60.0}
SE_L_SCALE = {"sun_earth_l1": 0.989989039, "sun_earth_l2": 1.010010961}  # L2 is the mirror (not in snapshot)

# frame hierarchy: child frame -> parent frame
FRAME_PARENT = {"moon": "earth", "earth": "sun", "mars": "sun", "jupiter": "sun",
                "venus": "sun", "mercury": "sun"}
PLANET_NODES = {"mercury", "venus", "venus_orbit", "mars"}


def _kep(el, t_hours, au, mu=None):
    k = AU_KM if au else 1.0
    p, v = kepler_state(el["a"], el["e"], el["inc_deg"], el["node_deg"], el["argp_deg"],
                        el["m0_deg"], el["period_hours"], t_hours,
                        None if mu is None else mu / k ** 3)
    return mul(p, k), mul(v, k)


def _node_el(o):
    return dict(a=o["a"], e=o["e"], inc_deg=o["inc_deg"], node_deg=o["lon_asc_node_deg"],
                argp_deg=o["arg_periapsis_deg"], m0_deg=o["mean_anomaly_0_deg"],
                period_hours=o["period_hours"])


def default_catalog_path():
    here = os.path.dirname(os.path.abspath(__file__))
    return os.path.normpath(os.path.join(here, "..", "..", "spacerace-docs", "catalog.json"))


class Ephemeris:
    def __init__(self, catalog=None):
        if catalog is None:
            catalog = default_catalog_path()
        if isinstance(catalog, str):
            with open(catalog) as f:
                catalog = json.load(f)
        self.catalog = catalog
        self.nodes = {n["id"]: n for n in catalog["nodes"] if n.get("orbital_elements")}
        self.snapshot_tick = catalog.get("tick")
        self._center_el = {"earth": EARTH, "jupiter": JUPITER}
        for body in ("mercury", "venus", "mars"):
            if body in self.nodes:
                self._center_el[body] = _node_el(self.nodes[body]["orbital_elements"])

    # ---- body centers -------------------------------------------------------------------
    def body_helio(self, body, tick):
        """Heliocentric (pos, vel) of a body center."""
        t = tick * TICK_HOURS
        if body == "sun":
            return (0.0, 0.0, 0.0), (0.0, 0.0, 0.0)
        if body == "moon":
            pe, ve = self.body_helio("earth", tick)
            pm, vm = _kep(MOON, t, False, MU["earth"])
            return add(pe, pm), add(ve, vm)
        return _kep(self._center_el[body], t, True, MU["sun"])

    def moon_rel_earth(self, tick):
        return _kep(MOON, tick * TICK_HOURS, False, MU["earth"])

    # ---- nodes --------------------------------------------------------------------------
    def parent_of(self, node_id):
        return self.nodes[node_id]["orbital_elements"]["parent"]

    def helio(self, node_id, tick):
        """Heliocentric (pos_km, vel_kms) of a catalog node at `tick` (float ok)."""
        n = self.nodes[node_id]
        o = n["orbital_elements"]
        parent = o["parent"]
        t = tick * TICK_HOURS
        if parent == "sun":
            return _kep(_node_el(o), t, True, MU["sun"])
        if parent in ("earth", "moon", "mars", "jupiter"):
            pc, vc = self.body_helio(parent, tick)
            if n.get("kind") == "surface":
                return pc, vc  # surface rotation is not modelled: body center (error = body radius)
            po, vo = _kep(_node_el(o), t, False, MU[parent])
            return add(pc, po), add(vc, vo)
        if parent in L_SCALE or parent in L_ROT_DEG:
            pe, ve = self.body_helio("earth", tick)
            pm, vm = self.moon_rel_earth(tick)
            if parent in L_SCALE:
                k = L_SCALE[parent]
                return add(pe, mul(pm, k)), add(ve, mul(vm, k))
            hh = unit(cross(pm, vm))
            th = math.radians(L_ROT_DEG[parent])
            return add(pe, rotate(pm, hh, th)), add(ve, rotate(vm, hh, th))
        if parent in SE_L_SCALE:
            pe, ve = self.body_helio("earth", tick)
            f = SE_L_SCALE[parent]
            return mul(pe, f), mul(ve, f)
        raise KeyError("unknown parent frame %r for node %s" % (parent, node_id))

    def rel(self, node_id, frame, tick):
        """State of a node relative to the center of `frame` body (e.g. 'earth')."""
        p, v = self.helio(node_id, tick)
        pf, vf = self.body_helio(frame, tick)
        return sub(p, pf), sub(v, vf)
