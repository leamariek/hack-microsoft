"""Kepler propagation exactly as in physics.md section 3.

M(t) = M0 + 2 pi t_hours / T_hours, E - e sin E = M, perifocal (a(cosE - e), a sqrt(1-e^2) sinE),
rotated by (inc, lon_asc_node, arg_periapsis) as Rz(Omega) Rx(i) Rz(omega).
The mean motion comes from the catalog `period_hours`, not from mu (verified against the
catalog state vectors: Mars matches to 1e-8 km). Frame: ecliptic J2000, right handed.
The server reports positions as (x, z, -y) of this frame (its y axis is ecliptic south);
see `to_server_frame`.
"""
import math

TWO_PI = 2.0 * math.pi


def solve_kepler(M, e):
    """Eccentric anomaly from mean anomaly (Newton, safe start for high e)."""
    M = math.fmod(M, TWO_PI)
    if M > math.pi:
        M -= TWO_PI
    elif M < -math.pi:
        M += TWO_PI
    E = M + e * math.sin(M) if e < 0.8 else math.pi * (1 if M >= 0 else -1)
    for _ in range(60):
        f = E - e * math.sin(E) - M
        d = f / (1.0 - e * math.cos(E))
        E -= d
        if abs(d) < 1e-14:
            break
    return E


def _rot(i, O, w):
    ci, si = math.cos(i), math.sin(i)
    cO, sO = math.cos(O), math.sin(O)
    cw, sw = math.cos(w), math.sin(w)
    return ((cO * cw - sO * ci * sw, -cO * sw - sO * ci * cw, sO * si),
            (sO * cw + cO * ci * sw, -sO * sw + cO * ci * cw, -cO * si),
            (si * sw, si * cw, ci))


def _apply(R, x, y):
    return (R[0][0] * x + R[0][1] * y, R[1][0] * x + R[1][1] * y, R[2][0] * x + R[2][1] * y)


def kepler_state(a, e, inc_deg, node_deg, argp_deg, m0_deg, period_hours, t_hours, vel_mu=None):
    """Position (length unit of `a`) and velocity (a-units per second) at t_hours.

    period_hours <= 0 means a fixed point (surface nodes): M stays at M0 and velocity is zero.
    Position uses the catalog period. If `vel_mu` (in units of a^3/s^2) is given, the velocity
    magnitude uses the mean motion sqrt(mu/a^3) instead: the server's vel_kms equals the
    vis-viva speed of that mu (checked on 15 heliocentric nodes), which differs from the
    period-based speed by up to 1e-3.
    """
    R = _rot(math.radians(inc_deg), math.radians(node_deg), math.radians(argp_deg))
    if period_hours and period_hours > 0:
        n = TWO_PI / (period_hours * 3600.0)
        M = math.radians(m0_deg) + TWO_PI * t_hours / period_hours
    else:
        n = 0.0
        M = math.radians(m0_deg)
    if vel_mu is not None and n > 0.0:
        n = math.sqrt(vel_mu / a ** 3)
    E = solve_kepler(M, e)
    cE, sE = math.cos(E), math.sin(E)
    b = math.sqrt(1.0 - e * e)
    pos = _apply(R, a * (cE - e), a * b * sE)
    d = 1.0 - e * cE
    vel = _apply(R, -a * n * sE / d, a * n * b * cE / d)
    return pos, vel


def to_server_frame(v):
    """Solver (ecliptic) vector -> the server's pos_km axes."""
    return (v[0], v[2], -v[1])


def from_server_frame(v):
    return (v[0], -v[2], v[1])
