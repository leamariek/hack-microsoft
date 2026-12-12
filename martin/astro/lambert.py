"""Single-revolution Lambert solver, universal variables (Bate-Mueller-White / Curtis),
with a bracketed Newton/bisection iteration on z for robustness.

lambert(r1, r2, tof_s, mu, prograde=True, normal=(0,1,0)) -> (v1, v2) or None.
`normal` is the reference "up" axis that defines prograde; the server frame is Y-up.
"""
import math

from .kepler import cross, dot, norm


def _stumpff_C(z):
    if z > 1e-8:
        s = math.sqrt(z)
        return (1 - math.cos(s)) / z
    if z < -1e-8:
        s = math.sqrt(-z)
        return (math.cosh(s) - 1) / (-z)
    return 0.5 - z / 24 + z * z / 720


def _stumpff_S(z):
    if z > 1e-8:
        s = math.sqrt(z)
        return (s - math.sin(s)) / (s ** 3)
    if z < -1e-8:
        s = math.sqrt(-z)
        return (math.sinh(s) - s) / (s ** 3)
    return 1 / 6 - z / 120 + z * z / 5040


def lambert(r1, r2, tof_s, mu, prograde=True, normal=(0.0, 1.0, 0.0)):
    R1, R2 = norm(r1), norm(r2)
    if tof_s <= 0 or R1 == 0 or R2 == 0:
        return None
    c12 = cross(r1, r2)
    cosd = max(-1.0, min(1.0, dot(r1, r2) / (R1 * R2)))
    dtheta = math.acos(cosd)
    up = dot(c12, normal)
    if prograde:
        if up < 0:
            dtheta = 2 * math.pi - dtheta
    else:
        if up >= 0:
            dtheta = 2 * math.pi - dtheta
    sd = math.sin(dtheta)
    if abs(sd) < 1e-10:
        return None  # 0 or 180 deg transfer: plane undefined
    A = sd * math.sqrt(R1 * R2 / (1 - math.cos(dtheta)))
    sqmu = math.sqrt(mu)

    def y(z):
        C = _stumpff_C(z)
        return R1 + R2 + A * (z * _stumpff_S(z) - 1) / math.sqrt(C)

    def tof(z):
        yz = y(z)
        if yz < 0:
            return None
        C, S = _stumpff_C(z), _stumpff_S(z)
        return ((yz / C) ** 1.5 * S + A * math.sqrt(yz)) / sqmu

    # tof(z) increases monotonically on the single-rev branch where y(z) >= 0.
    zhi = (2 * math.pi - 1e-4) ** 2
    zlo = -400.0
    if y(zlo) < 0:
        a, b = zlo, zhi
        if y(b) < 0:
            return None
        for _ in range(200):
            m = 0.5 * (a + b)
            if y(m) < 0:
                a = m
            else:
                b = m
        zlo = b
    tlo = tof(zlo)
    if tlo is None or tlo > tof_s:
        return None  # faster than achievable (would need z < -400: v_inf enormous)
    a, b = zlo, zhi
    z = 0.5 * (a + b)
    for _ in range(200):
        tz = tof(z)
        if tz is None:
            a = z
        elif tz < tof_s:
            a = z
        else:
            b = z
        if tz is not None and abs(tz - tof_s) < 1e-9 * tof_s:
            break
        z = 0.5 * (a + b)
    yz = y(z)
    f = 1 - yz / R1
    g = A * math.sqrt(yz / mu)
    gdot = 1 - yz / R2
    if g == 0:
        return None
    v1 = tuple((r2[i] - f * r1[i]) / g for i in range(3))
    v2 = tuple((gdot * r2[i] - r1[i]) / g for i in range(3))
    return v1, v2


def self_test():
    """Curtis Example 5.2: r1=(5000,10000,2100), r2=(-14600,2500,7000) km, dt=3600 s, mu=398600.
    Expected v1=(-5.9925, 1.9254, 3.2456), v2=(-3.3125, -4.1966, -0.38529) km/s (prograde,
    reference normal +Z)."""
    v1, v2 = lambert((5000.0, 10000.0, 2100.0), (-14600.0, 2500.0, 7000.0), 3600.0, 398600.0,
                     prograde=True, normal=(0.0, 0.0, 1.0))
    e1 = (-5.9925, 1.9254, 3.2456)
    e2 = (-3.3125, -4.1966, -0.38529)
    err = max(max(abs(v1[i] - e1[i]) for i in range(3)), max(abs(v2[i] - e2[i]) for i in range(3)))
    return err, v1, v2
