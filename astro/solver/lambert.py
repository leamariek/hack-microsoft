"""Lambert solver, zero revolution, Izzo (2015) with Householder iteration.

lambert(mu, r1, r2, tof_s, up, prograde) -> (v1, v2) for the conic from r1 to r2 in tof_s.
`prograde` is relative to the `up` axis (counterclockwise about `up` when True).
"""
import math

from vec import add, sub, mul, dot, cross, norm


def _hyp2f1b(x):
    if x >= 1.0:
        return math.inf
    res, term, i = 1.0, 1.0, 0
    while True:
        term *= (3.0 + i) * (1.0 + i) / (2.5 + i) * x / (i + 1.0)
        old = res
        res += term
        if res == old:
            return res
        i += 1
        if i > 500:
            return res


def _y(x, ll):
    return math.sqrt(1.0 - ll * ll * (1.0 - x * x))


def _tof(x, ll):
    """Nondimensional time of flight T(x), M = 0."""
    y = _y(x, ll)
    if math.sqrt(0.6) < x < math.sqrt(1.4):
        eta = y - ll * x
        s1 = (1.0 - ll - x * eta) * 0.5
        q = 4.0 / 3.0 * _hyp2f1b(s1)
        return (eta ** 3 * q + 4.0 * ll * eta) * 0.5
    if -1.0 <= x < 1.0:
        psi = math.acos(max(-1.0, min(1.0, x * y + ll * (1.0 - x * x))))
    elif x > 1.0:
        psi = math.acosh(max(1.0, x * y - ll * (x * x - 1.0)))
    else:
        psi = 0.0
    return ((psi / math.sqrt(abs(1.0 - x * x))) - x + ll * y) / (1.0 - x * x)


def _solve_x(T, ll):
    T0 = math.acos(ll) + ll * math.sqrt(1.0 - ll * ll)
    T1 = 2.0 / 3.0 * (1.0 - ll ** 3)
    if T >= T0:
        x = (T0 / T) ** (2.0 / 3.0) - 1.0
    elif T < T1:
        x = 2.5 * T1 * (T1 - T) / (T * (1.0 - ll ** 5)) + 1.0
    else:
        x = (T0 / T) ** (math.log(T1 / T0) / math.log(2.0)) - 1.0
    for _ in range(40):
        Tx = _tof(x, ll)
        y = _y(x, ll)
        f = Tx - T
        d1 = (3.0 * Tx * x - 2.0 + 2.0 * ll ** 3 * x / y) / (1.0 - x * x)
        d2 = (3.0 * Tx + 5.0 * x * d1 + 2.0 * (1.0 - ll * ll) * ll ** 3 / y ** 3) / (1.0 - x * x)
        d3 = (7.0 * x * d2 + 8.0 * d1 - 6.0 * (1.0 - ll * ll) * ll ** 5 * x / y ** 5) / (1.0 - x * x)
        xn = x - f * (d1 * d1 - f * d2 / 2.0) / (d1 * (d1 * d1 - f * d2) + d3 * f * f / 6.0)
        if xn <= -1.0:
            xn = -1.0 + 1e-9
        done = abs(xn - x) < 1e-11 * (1.0 + abs(x))
        x = xn
        if done:
            break
    return x


def lambert(mu, r1, r2, tof_s, up=(0.0, 0.0, 1.0), prograde=True):
    if tof_s <= 0.0:
        raise ValueError("tof must be positive")
    r1n, r2n = norm(r1), norm(r2)
    chord = norm(sub(r2, r1))
    s = 0.5 * (r1n + r2n + chord)
    ll = math.sqrt(max(1.0 - chord / s, 0.0))
    ir1, ir2 = mul(r1, 1.0 / r1n), mul(r2, 1.0 / r2n)
    h = cross(ir1, ir2)
    hn = norm(h)
    if hn < 1e-10:  # collinear: plane undefined, use the reference plane
        h, hn = up, 1.0
    ih = mul(h, 1.0 / hn)
    long_way = (dot(ih, up) < 0.0) if prograde else (dot(ih, up) > 0.0)
    it1, it2 = cross(ih, ir1), cross(ih, ir2)
    if long_way:
        ll = -ll
        it1, it2 = mul(it1, -1.0), mul(it2, -1.0)
    T = math.sqrt(2.0 * mu / s ** 3) * tof_s
    x = _solve_x(T, ll)
    y = _y(x, ll)
    gamma = math.sqrt(mu * s / 2.0)
    rho = (r1n - r2n) / chord
    sigma = math.sqrt(max(1.0 - rho * rho, 0.0))
    vr1 = gamma * ((ll * y - x) - rho * (ll * y + x)) / r1n
    vr2 = -gamma * ((ll * y - x) + rho * (ll * y + x)) / r2n
    vt = gamma * sigma * (y + ll * x)
    v1 = add(mul(ir1, vr1), mul(it1, vt / r1n))
    v2 = add(mul(ir2, vr2), mul(it2, vt / r2n))
    return v1, v2
