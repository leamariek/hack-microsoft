"""Launch azimuth solver (physics.md section 2).

cos(inc) = cos(lat) * sin(az);  v_rot = 465.1 cos(lat) sin(az) m/s;
dv_plane = 2 v_orb sin(|inc_achieved - inc_target| / 2).
"""
import math

from .catalog import EARTH_SHELLS, MU_EARTH, load


def achieved_inc(lat_deg, az_deg):
    c = math.cos(math.radians(lat_deg)) * math.sin(math.radians(az_deg))
    return math.degrees(math.acos(max(-1.0, min(1.0, c))))


def v_rot_ms(lat_deg, az_deg):
    return 465.1 * math.cos(math.radians(lat_deg)) * math.sin(math.radians(az_deg))


def plane_penalty_ms(v_orb_ms, inc_a, inc_t):
    return 2 * v_orb_ms * math.sin(math.radians(abs(inc_a - inc_t)) / 2)


def azimuth_solutions(lat_deg, inc_deg):
    """Both exact azimuths (deg, 0..360) or [] if inc is not reachable directly."""
    s = math.cos(math.radians(inc_deg)) / math.cos(math.radians(lat_deg))
    if abs(s) > 1:
        return []
    a = math.degrees(math.asin(s))
    return sorted({round(a % 360, 9), round((180 - a) % 360, 9)})


def _in(az, lo, hi):
    return lo - 1e-9 <= az <= hi + 1e-9


def best_azimuth(spaceport, target_inc, target_a_km):
    """spaceport: dict from catalog earth_spaceports. Returns dict with the best in-corridor
    azimuth (minimum plane-change penalty, then larger rotational assist, then smaller azimuth;
    both exact solutions are listed in exact_solutions)."""
    lat, lo, hi = spaceport["lat_deg"], spaceport["min_azimuth_deg"], spaceport["max_azimuth_deg"]
    v_orb = math.sqrt(MU_EARTH / target_a_km) * 1000.0
    # corridors may start below 0 (e.g. -25..95): also test each solution shifted by -360/+360
    exact = []
    for a in azimuth_solutions(lat, target_inc):
        shifted = [x for x in (a, a - 360.0, a + 360.0) if _in(x, lo, hi)]
        exact.append(shifted[0] if shifted else a)
    cands = [a for a in exact if _in(a, lo, hi)]
    # scan the corridor at 0.01 deg for the no-exact or tie case
    n = int(round((hi - lo) / 0.01))
    scan = [lo + (hi - lo) * i / max(1, n) for i in range(n + 1)]
    pool = cands + scan
    def key(az):
        inc_a = achieved_inc(lat, az)
        return (round(plane_penalty_ms(v_orb, inc_a, target_inc), 3), -round(v_rot_ms(lat, az), 3), az)
    az = min(pool, key=key)
    inc_a = achieved_inc(lat, az)
    opts = []
    for a in exact:
        ia = achieved_inc(lat, a)
        opts.append(dict(az=a, in_corridor=_in(a, lo, hi), inc_achieved=ia,
                         dv_plane_ms=plane_penalty_ms(v_orb, ia, target_inc),
                         v_rot_ms=v_rot_ms(lat, a)))
    return dict(spaceport=spaceport["id"], lat=lat, corridor=(lo, hi), target_inc=target_inc,
                exact_solutions=opts, launch_azimuth_deg=round(az, 2), inc_achieved=inc_a,
                dv_plane_ms=plane_penalty_ms(v_orb, inc_a, target_inc),
                v_rot_ms=v_rot_ms(lat, az), v_orb_ms=v_orb)


def plan_launch(spaceport_id, target_node, cat=None):
    cat = cat or load()
    sp = cat.spaceports[spaceport_id]
    if target_node in EARTH_SHELLS:
        _, a, inc = EARTH_SHELLS[target_node]
    else:
        oe = cat.elements(target_node)
        a, inc = oe["a"], oe["inc_deg"]
    return best_azimuth(sp, inc, a)
