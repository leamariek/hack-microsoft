"""Heliocentric Kepler propagator and Lambert solver for the mining study.

Frame: ecliptic (x, y, z) as in the catalog elements. The server's state_vector uses
(X, Y, Z) = (x, z, -y); mine = (X, -Z, Y). Units: km, s. Time: tick * 8.64 h.
"""
import json, math
from pathlib import Path
import numpy as np

AU = 149597870.7
MU = 1.32712440018e11
TICK_H = 8.64
ROOT = Path(__file__).resolve().parents[2]
CAT = json.loads((ROOT / "spacerace-docs" / "catalog.json").read_text())
NODES = {n["id"]: n for n in CAT["nodes"]}

# Earth: J2000 mean elements (validated against the server's earth state_vector at tick 892).
EARTH = dict(a=1.00000261, e=0.01671022, inc_deg=0.00005, lon_asc_node_deg=-11.26064,
             arg_periapsis_deg=102.94719 + 11.26064, mean_anomaly_0_deg=100.46435 - 102.94719,
             period_hours=365.25636 * 24)


def kepler_E(M, e):
    E = M if e < 0.8 else math.pi
    for _ in range(60):
        d = (E - e * math.sin(E) - M) / (1 - e * math.cos(E))
        E -= d
        if abs(d) < 1e-13:
            break
    return E


def state(o, tick):
    """Heliocentric position (km) and velocity (km/s) at tick."""
    a = o["a"] * AU
    e = o["e"]
    T = o["period_hours"]
    t_h = tick * TICK_H
    M = math.radians(o["mean_anomaly_0_deg"]) + 2 * math.pi * t_h / T
    M = math.fmod(M, 2 * math.pi)
    E = kepler_E(M, e)
    n = 2 * math.pi / (T * 3600)
    x = a * (math.cos(E) - e)
    y = a * math.sqrt(1 - e * e) * math.sin(E)
    r = a * (1 - e * math.cos(E))
    vx = -a * a * n * math.sin(E) / r
    vy = a * a * n * math.sqrt(1 - e * e) * math.cos(E) / r
    i, O, w = (math.radians(o[k]) for k in ("inc_deg", "lon_asc_node_deg", "arg_periapsis_deg"))

    def rot(px, py):
        x1 = px * math.cos(w) - py * math.sin(w)
        y1 = px * math.sin(w) + py * math.cos(w)
        y2 = y1 * math.cos(i)
        z2 = y1 * math.sin(i)
        return np.array([x1 * math.cos(O) - y2 * math.sin(O), x1 * math.sin(O) + y2 * math.cos(O), z2])
    return rot(x, y), rot(vx, vy)


def elements(node):
    if node == "earth":
        return EARTH
    return NODES[node]["orbital_elements"]


def _stumpff(z):
    if z > 1e-8:
        s = math.sqrt(z)
        return (1 - math.cos(s)) / z, (s - math.sin(s)) / s ** 3
    if z < -1e-8:
        s = math.sqrt(-z)
        return (math.cosh(s) - 1) / (-z), (math.sinh(s) - s) / s ** 3
    return 0.5, 1 / 6


def lambert(r1, r2, tof, mu=MU, prograde=True):
    """Universal-variable Lambert (Bate-Mueller-White). Returns v1, v2 or None."""
    n1, n2 = np.linalg.norm(r1), np.linalg.norm(r2)
    cross = np.cross(r1, r2)
    cosd = np.dot(r1, r2) / (n1 * n2)
    dnu = math.acos(max(-1, min(1, cosd)))
    if (cross[2] < 0) == prograde:
        dnu = 2 * math.pi - dnu
    A = math.sin(dnu) * math.sqrt(n1 * n2 / (1 - cosd))
    if abs(A) < 1e-9:
        return None

    def F(z):
        C, S = _stumpff(z)
        y = n1 + n2 + A * (z * S - 1) / math.sqrt(C)
        if y < 0:
            return None
        x = math.sqrt(y / C)
        return y, x, x ** 3 * S + A * math.sqrt(y) - math.sqrt(mu) * tof
    lo, hi = -4 * math.pi ** 2, 4 * math.pi ** 2
    # bracket: find z with F(z) > 0 at low end (too slow transfers need larger z)
    zl = lo
    while True:
        r = F(zl)
        if r is not None:
            break
        zl += 1.0
        if zl > hi:
            return None
    flo = r[2]
    fhi = F(hi - 1e-6)
    if fhi is None:
        return None
    if flo * fhi[2] > 0:
        return None
    zh = hi - 1e-6
    for _ in range(200):
        zm = 0.5 * (zl + zh)
        r = F(zm)
        if r is None:
            zl = zm
            continue
        if r[2] * flo > 0:
            zl = zm
        else:
            zh = zm
        if abs(zh - zl) < 1e-10:
            break
    z = 0.5 * (zl + zh)
    C, S = _stumpff(z)
    y = n1 + n2 + A * (z * S - 1) / math.sqrt(C)
    f = 1 - y / n1
    g = A * math.sqrt(y / mu)
    gd = 1 - y / n2
    v1 = (r2 - f * r1) / g
    v2 = (gd * r2 - r1) / g
    return v1, v2


def oberth(vinf, mu, rp):
    vc = math.sqrt(mu / rp)
    return math.sqrt(vinf ** 2 + 2 * vc ** 2) - vc


MU_E = 398600.4418
R_LEO = 6778.0


def transfer_dv(src, dst, t_dep, tof_ticks):
    """Return (dv_dep_from_LEO, vinf_dep, vinf_arr, dv_cap_to_low_orbit_proxy) or None for heliocentric legs."""
    pe, ve = state(elements(src), t_dep)
    pd, vd = state(elements(dst), t_dep + tof_ticks)
    out = lambert(pe, pd, tof_ticks * TICK_H * 3600)
    if out is None:
        return None
    v1, v2 = out
    return float(np.linalg.norm(v1 - ve)), float(np.linalg.norm(vd - v2))


if __name__ == "__main__":
    live = json.loads(Path("/tmp/claude-1000/s/829094254342/scratchpad/live.json").read_text())
    tick = live["tick"]
    for nm in ("nea_apophis", "nea_bennu", "belt_psyche", "nea_kamooalewa", "nea_1986da"):
        p, _ = state(elements(nm), tick)
        X, Y, Z = live_pos = next(n for n in live["nodes"] if n["id"] == nm)["state_vector"]["pos_km"]
        ref = np.array([X, -Z, Y])
        print(nm, "err km", np.linalg.norm(p - ref), "of", np.linalg.norm(ref))
    p, _ = state(EARTH, tick)
    X, Y, Z = next(n for n in live["nodes"] if n["id"] == "leo_return")["state_vector"]["pos_km"]
    print("earth err km", np.linalg.norm(p - np.array([X, -Z, Y])))
