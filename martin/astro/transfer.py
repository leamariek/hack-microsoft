"""Patched-conic transfer cost between two catalog nodes at (depart_tick, tof_hours).

ASSUMPTION: the server's frame choice is unspecified; we solve Lambert in the lowest common
frame body (below). ASSUMPTION: bodies without a mu (NEAs, Vesta, Pallas, Trojans, comets) are
rendezvous targets: burn = |v_inf| with no Oberth. ASSUMPTION: Jupiter moons are reached by
capture into the moon's orbit radius around Jupiter (moon gravity ignored). ASSUMPTION: Moon
targets use r_p = node distance from the Moon centre (surface nodes: R + 100 km parking).
ASSUMPTION: single-revolution prograde Lambert only (no multi-rev phasing for LEO->LEO).

Frame logic (bodies: sun > {earth, mars, jupiter}; earth > moon):
  * Each node lives in a frame body (kepler.node_frame). The transfer Lambert is solved in the
    LOWEST COMMON frame A of the two nodes (Earth for LEO->GEO/EML/Moon, Sun for Earth->Mars/NEA).
  * An end whose frame IS A uses the node's own position/velocity: burn = |v_lambert - v_node|,
    except when the node is itself a massive body listed in BODY_TABLE (mars, venus, ceres...),
    in which case the burn is an Oberth burn from/to that body's parking orbit.
  * An end whose frame is BELOW A is represented by the child-of-A body B (e.g. Earth for a LEO
    node when A = Sun). The Lambert endpoint is B's centre; the burn is the Oberth burn
    dv = sqrt(v_inf^2 + 2 mu_B / r_p) - sqrt(mu_B / r_p) with r_p = node distance from B.
"""
import math

from .catalog import (AU_KM, BODY_TABLE, G0, MU_SUN, body_mu, load, parking_radius)
from .kepler import (FRAME_MU, HOURS_PER_TICK, body_helio, node_frame, node_state, norm, sub)
from .lambert import lambert

PARENT_BODY = {"moon": "earth", "earth": "sun", "mars": "sun", "jupiter": "sun", "sun": None}
VENUS_ORBIT_ALIAS = {"venus_orbit": "venus"}


def frame_chain(frame):
    out = [frame]
    while PARENT_BODY.get(out[-1]):
        out.append(PARENT_BODY[out[-1]])
    return out


def oberth(v_inf, mu, r_p):
    v_circ = math.sqrt(mu / r_p)
    return math.sqrt(v_inf * v_inf + 2 * mu / r_p) - v_circ


def tsiolkovsky_prop(dv_kms, isp_s, m0_t):
    """Propellant (t) to deliver dv from initial mass m0."""
    return m0_t * (1 - math.exp(-dv_kms * 1000.0 / (isp_s * G0)))


def _massive_node(cat, nid):
    """If node is a sun-parented massive body (planet/dwarf), return body key for Oberth."""
    key = VENUS_ORBIT_ALIAS.get(nid, nid)
    if key in BODY_TABLE and cat.elements(nid)["parent"] == "sun":
        return key
    return None


def _surface_dv(cat, nid, body):
    """ASSUMPTION: landing/ascent between the parking orbit and the surface of an airless body
    costs ~v_circ(parking) (ideal, no gravity losses); atmospheric bodies (Earth, Mars, Venus)
    are reached by entry at 0 dv. Orbital nodes cost 0."""
    n = cat.nodes[nid]
    if n["kind"] != "surface" or nid == "venus_orbit":
        return 0.0
    if body in BODY_TABLE and BODY_TABLE[body][3]:
        return 0.0
    mu = body_mu(body)
    if mu <= 0:
        return 0.0
    return math.sqrt(mu / parking_radius(body))


class Leg:
    __slots__ = ("r", "v", "mu", "rp", "kind", "body", "surf")


def _end(cat, nid, A, t_h):
    """Describe one end of the transfer in frame A."""
    s = node_state(cat, nid, t_h)
    f = s["frame"]
    leg = Leg()
    leg.surf = 0.0
    if f == A:
        rA = s["r_rel"] if A != "sun" else s["r_helio"]
        vA = s["v_rel"] if A != "sun" else s["v_helio"]
        mb = _massive_node(cat, nid) if A == "sun" else None
        if mb:
            leg.kind, leg.body, leg.mu, leg.rp = "oberth", mb, body_mu(mb), parking_radius(mb)
            leg.surf = _surface_dv(cat, nid, mb)
        elif cat.nodes[nid]["kind"] == "surface" and A in ("earth",) and (nid == "earth" or nid.startswith("earth_")):
            # ASSUMPTION: arriving at Earth surface = direct entry (0 dv beyond Lambert target).
            leg.kind, leg.body, leg.mu, leg.rp = "entry", "earth", 0.0, 0.0
        else:
            leg.kind, leg.body, leg.mu, leg.rp = "direct", None, 0.0, 0.0
        leg.r, leg.v = rA, vA
        return leg
    chain = frame_chain(f)
    B = chain[chain.index(A) - 1]  # child of A on the node's chain
    rB, vB = body_helio(B, t_h, cat)
    if A == "sun":
        rA_, vA_ = rB, vB
    else:
        rAh, vAh = body_helio(A, t_h, cat)
        rA_, vA_ = sub(rB, rAh), sub(vB, vAh)
    rp = norm(sub(s["r_helio"], rB))
    if cat.nodes[nid]["kind"] == "surface" and B == f and f in BODY_TABLE:
        rp = parking_radius(f)
        leg.surf = _surface_dv(cat, nid, f)
    if (nid == "earth" or nid.startswith("earth_")):
        # ASSUMPTION: Earth return = atmospheric entry from the hyperbolic approach, 0 dv capture.
        leg.kind, leg.body, leg.mu, leg.rp = "entry", B, 0.0, 0.0
    else:
        leg.kind, leg.body, leg.mu, leg.rp = "oberth", B, FRAME_MU.get(B, body_mu(B)), max(rp, 1.0)
    leg.r, leg.v = rA_, vA_
    return leg


def common_frame(cat, a, b):
    ca, cb = frame_chain(node_frame(cat, a)), frame_chain(node_frame(cat, b))
    for f in ca:
        if f in cb:
            return f
    return "sun"


def _burn(leg, v_lam, departing):
    dv_vec = sub(v_lam, leg.v)
    v_inf = norm(dv_vec)
    if leg.kind == "direct":
        return v_inf, v_inf
    if leg.kind == "entry":
        return 0.0, v_inf
    return oberth(v_inf, leg.mu, leg.rp), v_inf


def transfer_cost(origin, dest, depart_tick, tof_hours, cat=None, isp=None, mass_t=None,
                  prograde=True, depart_hours=None):
    """Returns dict with dv_depart, dv_arrive, dv_total (km/s), v_inf_dep/arr, frame, etc.,
    or None if Lambert fails. depart_hours overrides depart_tick*8.64 if given."""
    cat = cat or load()
    t0 = depart_tick * HOURS_PER_TICK if depart_hours is None else depart_hours
    t1 = t0 + tof_hours
    A = common_frame(cat, origin, dest)
    e1 = _end(cat, origin, A, t0)
    e2 = _end(cat, dest, A, t1)
    mu = FRAME_MU[A]
    sol = lambert(e1.r, e2.r, tof_hours * 3600.0, mu, prograde=prograde)
    if sol is None:
        return None
    v1, v2 = sol
    dv1, vinf1 = _burn(e1, v1, True)
    dv2, vinf2 = _burn(e2, v2, False)
    total = dv1 + dv2 + e1.surf + e2.surf
    out = dict(origin=origin, dest=dest, frame=A, depart_tick=depart_tick,
               depart_sim_hours=t0, tof_hours=tof_hours, arrive_sim_hours=t1,
               arrive_tick=t1 / HOURS_PER_TICK, dv_depart=dv1, dv_arrive=dv2,
               dv_surface=e1.surf + e2.surf, dv_total=total, v_inf_depart=vinf1,
               v_inf_arrive=vinf2, depart_kind=e1.kind, arrive_kind=e2.kind)
    if isp and mass_t:
        out["prop_t"] = tsiolkovsky_prop(total, isp, mass_t)
        out["final_mass_t"] = mass_t - out["prop_t"]
    return out


def hohmann(r1, r2, mu):
    """Coplanar circular Hohmann (dv1, dv2, tof_hours)."""
    at = 0.5 * (r1 + r2)
    dv1 = math.sqrt(mu / r1) * (math.sqrt(2 * r2 / (r1 + r2)) - 1)
    dv2 = math.sqrt(mu / r2) * (1 - math.sqrt(2 * r1 / (r1 + r2)))
    return abs(dv1), abs(dv2), math.pi * math.sqrt(at ** 3 / mu) / 3600.0


def characteristic_tof_hours(cat, origin, dest, t_h):
    """Hohmann-like time between the two Lambert endpoints in their common frame."""
    A = common_frame(cat, origin, dest)
    e1 = _end(cat, origin, A, t_h)
    e2 = _end(cat, dest, A, t_h)
    r1, r2 = max(norm(e1.r), 1.0), max(norm(e2.r), 1.0)
    return hohmann(r1, r2, FRAME_MU[A])[2], A
