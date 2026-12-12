"""J2000 Keplerian propagation reproducing the server's node state vectors.

Conventions inferred from catalog.json state_vector at sim_hours 4631.04 (all 96 nodes):
  * M(t) = M0 + 2*pi*t_hours/period_hours (period from the elements, not from mu).
  * Positions are heliocentric, frame = standard ecliptic (X, Y, Z) emitted as (X, Z, -Y).
  * Velocities are Keplerian (vis-viva, mu of the central body), and the server reports them
    RELATIVE TO THE NODE'S CENTRAL BODY (heliocentric for sun-parented, geocentric for
    Earth-parented, etc.).
  * Bodies whose own elements are not in the catalog (inferred, matched to < 1 m except Jupiter):
      Earth  : a=1.00000261 AU, e=0.01671123, i=0.00005, Omega=-11.26064, omega=114.20783,
               M0=-2.48284, T=8766 h  (JPL J2000 set, T = 365.25 d)
      Moon   : geocentric a=384400 km, e=0.0549, i=5.145, Omega=125.08, omega=318.15,
               M0=135.27, T=655.728 h (same angles as the EML node elements)
      Jupiter: a=5.202887 AU, e=0.04839266, i=1.304, Omega=100.464, omega=273.8777,
               M fitted to the snapshot (~1.4e3 km residual), T=4332.59 d.
  * EML1 = 0.849 * r_moon, EML2 = 1.1557 * r_moon (geocentric; velocity scaled the same),
    EML4/EML5 = moon vector rotated +60/-60 deg about the Moon's orbit normal.
  * SEL1 = r_earth - 0.010011 * r_earth (towards the Sun); reported velocity = 0.989989 * v_earth
    (heliocentric). SEL2 mirrored (ASSUMPTION: not present in catalog).
  * Earth spaceports: lat/lon on a sphere of radius `a`; longitude angle = lon + 360*t/23.93447
    measured as atan2(z, x) in the server frame; latitude along +y. Velocity = omega*a*cos(lat)
    tangential (0.4651*cos(lat) km/s at sea level).
  * Moon surface: lat/lon on radius 1737.4; lon 0 = sub-Earth meridian projected onto the
    server x-z plane; reported velocity = the Moon's geocentric velocity.
"""
import math

from .catalog import (AU_KM, EARTH_ROT_PERIOD_H, HOURS_PER_TICK, MU_EARTH, MU_JUPITER, MU_MARS,
                      MU_MOON, MU_SUN, load)

# ---------------------------------------------------------------- vector helpers


def add(a, b):
    return (a[0] + b[0], a[1] + b[1], a[2] + b[2])


def sub(a, b):
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


def mul(a, k):
    return (a[0] * k, a[1] * k, a[2] * k)


def dot(a, b):
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def cross(a, b):
    return (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0])


def norm(a):
    return math.sqrt(dot(a, a))


def unit(a):
    n = norm(a)
    return (a[0] / n, a[1] / n, a[2] / n)


def rotate(v, axis, ang):
    """Rodrigues rotation of v about unit axis by ang radians."""
    c, s = math.cos(ang), math.sin(ang)
    kxv = cross(axis, v)
    kdv = dot(axis, v)
    return tuple(v[i] * c + kxv[i] * s + axis[i] * kdv * (1 - c) for i in range(3))


def tick_to_hours(tick):
    return tick * HOURS_PER_TICK


# ---------------------------------------------------------------- Kepler core


def solve_kepler(M, e):
    M = math.fmod(M, 2 * math.pi)
    E = M if e < 0.8 else math.pi
    for _ in range(60):
        f = E - e * math.sin(E) - M
        dE = f / (1 - e * math.cos(E))
        E -= dE
        if abs(dE) < 1e-15:
            break
    return E


def kepler_state(a, e, inc_deg, raan_deg, argp_deg, m0_deg, period_h, mu, t_hours):
    """Position (km) and velocity (km/s) relative to the central body, server frame.
    Returns (r, v, true_anomaly_deg)."""
    M = math.radians(m0_deg) + 2 * math.pi * (t_hours / period_h) if period_h else math.radians(m0_deg)
    E = solve_kepler(M, e)
    cE, sE = math.cos(E), math.sin(E)
    sq = math.sqrt(1 - e * e)
    xp, yp = a * (cE - e), a * sq * sE
    nu = 2 * math.atan2(math.sqrt(1 + e) * math.sin(E / 2), math.sqrt(1 - e) * math.cos(E / 2))
    p = a * (1 - e * e)
    if mu > 0 and p > 0:
        h = math.sqrt(mu / p)
        vxp, vyp = -h * math.sin(nu), h * (e + math.cos(nu))
    else:
        vxp = vyp = 0.0
    i, O, w = math.radians(inc_deg), math.radians(raan_deg), math.radians(argp_deg)
    cO, sO, ci, si, cw, sw = math.cos(O), math.sin(O), math.cos(i), math.sin(i), math.cos(w), math.sin(w)
    r11, r12 = cO * cw - sO * sw * ci, -cO * sw - sO * cw * ci
    r21, r22 = sO * cw + cO * sw * ci, -sO * sw + cO * cw * ci
    r31, r32 = sw * si, cw * si
    X, Y, Z = r11 * xp + r12 * yp, r21 * xp + r22 * yp, r31 * xp + r32 * yp
    VX, VY, VZ = r11 * vxp + r12 * vyp, r21 * vxp + r22 * vyp, r31 * vxp + r32 * vyp
    # standard ecliptic -> server frame (Y-up)
    return (X, Z, -Y), (VX, VZ, -VY), math.degrees(nu) % 360.0


# ---------------------------------------------------------------- bodies

EARTH_EL = dict(a=1.00000261 * AU_KM, e=0.01671123, inc=0.00005, raan=-11.26064, argp=114.20783,
                m0=100.46435 - 102.94719, period=8766.0, mu=MU_SUN)
MOON_EL = dict(a=384400.0, e=0.0549, inc=5.145, raan=125.08, argp=318.15, m0=135.27,
               period=655.728, mu=MU_EARTH)
_JUP_T = 4332.59 * 24.0
_JUP_M_AT_SNAPSHOT = 36.04636575903519  # deg at sim_hours 4631.04 (fitted)
# ASSUMPTION: Jupiter heliocentric elements are not in the catalog; standard set + fitted phase.
JUPITER_EL = dict(a=5.202887 * AU_KM, e=0.04839266, inc=1.304, raan=100.464, argp=273.8777,
                  m0=_JUP_M_AT_SNAPSHOT - 360.0 * 4631.04 / _JUP_T, period=_JUP_T, mu=MU_SUN)

EML_SCALE = {"earth_moon_l1": 0.849, "earth_moon_l2": 1.1557}
EML_ROT = {"earth_moon_l4": 60.0, "earth_moon_l5": -60.0}
SEL_SCALE = {"sun_earth_l1": -0.010011, "sun_earth_l2": 0.010011}

FRAME_MU = {"sun": MU_SUN, "earth": MU_EARTH, "moon": MU_MOON, "mars": MU_MARS,
            "jupiter": MU_JUPITER}


def _el_state(el, t):
    return kepler_state(el["a"], el["e"], el["inc"], el["raan"], el["argp"], el["m0"],
                        el["period"], el["mu"], t)


def _node_el_state(oe, a_km, mu, t):
    return kepler_state(a_km, oe["e"], oe["inc_deg"], oe["lon_asc_node_deg"],
                        oe["arg_periapsis_deg"], oe["mean_anomaly_0_deg"], oe["period_hours"],
                        mu, t)


def moon_geo(t):
    r, v, _ = _el_state(MOON_EL, t)
    return r, v


def body_helio(body, t, cat=None):
    """Heliocentric (r, v) of a frame body: sun, earth, moon, mars, jupiter."""
    if body == "sun":
        return (0.0, 0.0, 0.0), (0.0, 0.0, 0.0)
    if body == "earth":
        r, v, _ = _el_state(EARTH_EL, t)
        return r, v
    if body == "moon":
        re, ve = body_helio("earth", t)
        rm, vm = moon_geo(t)
        return add(re, rm), add(ve, vm)
    if body == "jupiter":
        r, v, _ = _el_state(JUPITER_EL, t)
        return r, v
    if body == "mars":
        cat = cat or load()
        oe = cat.elements("mars")
        r, v, _ = _node_el_state(oe, oe["a"] * AU_KM, MU_SUN, t)
        return r, v
    raise KeyError(body)


def node_frame(cat, node_id):
    """Transfer frame body for a node (the body it is gravitationally bound to)."""
    oe = cat.elements(node_id)
    p = oe["parent"]
    if p in EML_SCALE or p in EML_ROT:
        return "earth"
    if p in SEL_SCALE:
        # ASSUMPTION: SEL1/SEL2 nodes (1.5e6 km) are planned in the geocentric frame.
        return "earth"
    return p


def node_state(cat, node_id, t_hours):
    """Returns dict(frame, r_rel, v_rel, r_helio, v_helio, v_server, nu).
    r_rel/v_rel: relative to `frame` body (the transfer frame).
    v_server: velocity in the convention the server reports in state_vector.vel_kms."""
    oe = cat.elements(node_id)
    node = cat.nodes[node_id]
    p = oe["parent"]
    t = t_hours
    nu = None
    if p == "sun":
        r, v, nu = _node_el_state(oe, oe["a"] * AU_KM, MU_SUN, t)
        frame, rr, vr, vs = "sun", r, v, v
    elif p == "earth" and oe.get("lat_deg") is not None:
        lat, lon = math.radians(oe["lat_deg"]), oe["lon_deg"]
        per = oe["period_hours"] or EARTH_ROT_PERIOD_H
        th = math.radians(lon + 360.0 * t / per)
        R = oe["a"]
        rr = (R * math.cos(lat) * math.cos(th), R * math.sin(lat), R * math.cos(lat) * math.sin(th))
        sp = 2 * math.pi * R * math.cos(lat) / (per * 3600.0)  # = 0.4651*cos(lat) at R=6378.1
        vr = (-sp * math.sin(th), 0.0, sp * math.cos(th))
        frame, vs = "earth", vr
    elif p in ("earth", "mars", "jupiter"):
        rr, vr, nu = _node_el_state(oe, oe["a"], FRAME_MU[p], t)
        frame, vs = p, vr
    elif p == "moon":
        rm, vm = moon_geo(t)
        if node["kind"] == "surface" or not oe.get("period_hours"):
            lat = math.radians(oe.get("lat_deg") or 0.0)
            th0 = math.atan2(-rm[2], -rm[0])  # sub-Earth direction in x-z plane
            th = th0 + math.radians(oe.get("lon_deg") or 0.0)
            R = oe["a"]
            rr = (R * math.cos(lat) * math.cos(th), R * math.sin(lat), R * math.cos(lat) * math.sin(th))
            vr = (0.0, 0.0, 0.0)  # ASSUMPTION: lunar rotation (4.6 m/s) ignored for transfers
            vs = vm
            _, _, nu = _el_state(MOON_EL, t)
        else:
            rr, vr, nu = _node_el_state(oe, oe["a"], MU_MOON, t)
            vs = vr
        frame = "moon"
    elif p in EML_SCALE or p in EML_ROT:
        rm, vm = moon_geo(t)
        _, _, nu = _el_state(MOON_EL, t)
        if p in EML_SCALE:
            k = EML_SCALE[p]
            rr, vr = mul(rm, k), mul(vm, k)
        else:
            ax = unit(cross(rm, vm))
            ang = math.radians(EML_ROT[p])
            rr, vr = rotate(rm, ax, ang), rotate(vm, ax, ang)
            nu = (nu + EML_ROT[p]) % 360
        frame, vs = "earth", vr
    elif p in SEL_SCALE:
        re, ve = body_helio("earth", t)
        k = SEL_SCALE[p]
        rr, vr = mul(re, k), mul(ve, k)
        vs = add(ve, vr)
        frame = "earth"
    else:
        raise KeyError(f"unknown parent {p} for {node_id}")
    if frame == "moon" and p == "moon":
        rb, vb = body_helio("moon", t)
    else:
        rb, vb = body_helio(frame, t, cat)
    return dict(frame=frame, r_rel=rr, v_rel=vr, r_helio=add(rb, rr), v_helio=add(vb, vr),
                v_server=vs, nu=nu)


def node_pos_helio(cat, node_id, t_hours):
    return node_state(cat, node_id, t_hours)["r_helio"]


def validate(cat=None, t_hours=None):
    """Compare against catalog state_vector. Returns list of (id, pos_err_km, vel_err_kms, nu_err)."""
    cat = cat or load()
    t = cat.sim_hours if t_hours is None else t_hours
    out = []
    for nid, n in cat.nodes.items():
        sv = n.get("state_vector")
        if not sv:
            continue
        s = node_state(cat, nid, t)
        pe = norm(sub(s["r_helio"], tuple(sv["pos_km"])))
        ve = norm(sub(s["v_server"], tuple(sv["vel_kms"])))
        nue = None
        if s["nu"] is not None and sv.get("true_anomaly_deg") is not None:
            nue = abs((s["nu"] - sv["true_anomaly_deg"] + 180) % 360 - 180)
        out.append((nid, pe, ve, nue))
    return out
