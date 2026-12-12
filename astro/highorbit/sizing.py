"""Launch vehicle sizing for the highorbit job: how much payload a design can put on geo_ring or meo_ring.

Model (all numbers traceable):
  * stage dry mass: physics.md section 3 floor formula (reproduces the Starter Lifter's 31.627 t and 9.989 t exactly)
  * Isp: physics.md nozzle formula (vac)
  * ascent: sum of ideal vac-Isp stage delta-v needed to reach the 190 km parking orbit, D_ASC = 9,620 m/s
    (calib.py: the model with 5.827 t of non-stage hardware reproduces the three real flights' reported
    delta-v 9456 / 9404 / 9447 m/s to within 8 m/s)
  * kick: the final active stage burns its remaining propellant for the transfer (eject + capture), plus a margin
  * cost: frame 46,000 + 3,678.7 USD per tonne of stage dry mass (fitted to the Starter Lifter's 199,089, ONE data point: assumption), x0.93 pad factor
"""
import math

G0 = 9.80665
X_HW = 4.212           # frame hardware that rides to orbit: blueprint dry 47.4433 minus both stage dry masses minus fairing 1.6154 (stand run: orbit mass 36.83 t = 14.20 dry + 13.5 payload + 9.13 fuel)
D_ASC = 9620.0         # ideal vac delta-v this model needs to reach the parking orbit; fitted so the 3 real flights close (calib.py)
PAD_MULT = 0.93
COST_PER_T_DRY = (199088.90033444815 - 46000.0) / (31.62721739130435 + 9.988695652173911)

TANK = {"methalox": 0.048, "hydrolox": 0.075, "kerolox": 0.042}
ISPB = {"methalox": 378.0, "hydrolox": 455.0, "kerolox": 342.0}


def isp_vac(ptype, eps):
    en = min(1.0, max(0.0, math.log(eps / 8.0) / math.log(15.0)))
    return ISPB[ptype] * (0.91 + 0.13 * en)


def stage_dry(prop, ptype, eps, F_kn, n, reusable=False):
    mre = min(4.5, 0.6 + 0.012 * prop) if reusable else 0.0
    return max(0.6, prop * TANK[ptype] + max(F_kn / 1150.0, 0.08 * n) + 0.004 * (eps - 8) + mre + 0.45)


class Stage:
    def __init__(self, prop, ptype, eps, F_kn, reusable=False):
        n = max(1, math.ceil(F_kn / 900.0))
        self.prop, self.ptype, self.eps, self.F = prop, ptype, eps, F_kn
        self.isp = isp_vac(ptype, eps)
        self.dry = stage_dry(prop, ptype, eps, F_kn, n, reusable)
        self.n = n


def fairing_mass(d, l):
    return 1.6153846153846154 * (d * l) / (4.8 * 12.5)


def evaluate(stages, payload, d_asc=D_ASC, fair=(4.8, 12.5), sep_left=1.0):
    """Return dict(leftover, kick_dv_available, liftoff_mass, ok) for a stack of stages and a payload (t)."""
    fm = fairing_mass(*fair)
    n = len(stages)
    masses = [s.dry + s.prop for s in stages]
    total = X_HW + payload + sum(masses) + fm
    remaining = d_asc
    m_stack = total
    k = 0
    # burn stage by stage
    for k, s in enumerate(stages):
        burn_full = s.prop - (sep_left if k < n - 1 else 0.0)
        m0 = m_stack if k else m_stack
        if k == 1:
            m0 = m_stack  # fairing dropped before this call
        mf = m0 - burn_full
        dv_full = s.isp * G0 * math.log(m0 / mf)
        if dv_full >= remaining or k == n - 1:
            # partial use of this stage
            use = min(remaining, dv_full)
            prop_used = m0 * (1.0 - math.exp(-use / (s.isp * G0)))
            left = s.prop - prop_used
            m_orbit = m0 - prop_used
            ok_asc = dv_full >= remaining - 1e-6
            return dict(stage_idx=k, leftover=left, m_orbit=m_orbit, isp=s.isp, ok_asc=ok_asc,
                        liftoff=total, dry_final=X_HW + s.dry + payload, F1=stages[0].F)
        # full use: drop its dry mass (+ the unburned sep_left) and (after stage 1) the fairing
        remaining -= dv_full
        m_stack = m0 - burn_full - s.dry - sep_left
        if k == 0:
            m_stack -= fm
    return None


def kick_payload(stages, kick_dv, d_asc=D_ASC, fair=(4.8, 12.5), lo=0.0, hi=40.0):
    """Largest payload (t) such that ascent closes and the final active stage still has kick_dv."""
    def margin(p):
        r = evaluate(stages, p, d_asc, fair)
        if r is None or not r["ok_asc"]:
            return -1e9
        m0 = r["m_orbit"]
        mf = m0 - r["leftover"]
        return r["isp"] * G0 * math.log(m0 / mf) - kick_dv
    if margin(lo) < 0:
        return 0.0
    if margin(hi) >= 0:
        return hi
    for _ in range(60):
        mid = 0.5 * (lo + hi)
        if margin(mid) >= 0:
            lo = mid
        else:
            hi = mid
    return lo


def vehicle_cost(stages, fair=(4.8, 12.5)):
    return (46000.0 + COST_PER_T_DRY * sum(s.dry for s in stages)) * PAD_MULT


def prop_cost(stages, prices=None):
    # spot mid x1.07 ask, regional 0.94 at Spaceport America, exp AMM impact k=0.00026 per tonne (chemical)
    px = prices or {"lox": 140.4, "lch4": 330.0, "lh2": 616.0}
    lox_frac = {"methalox": 0.78, "hydrolox": 0.857, "kerolox": 0.72}
    fuel = {"methalox": "lch4", "hydrolox": "lh2", "kerolox": "rp1"}
    tot = {"lox": 0.0, "lch4": 0.0, "lh2": 0.0, "rp1": 0.0}
    for s in stages:
        tot["lox"] += s.prop * lox_frac[s.ptype]
        tot[fuel[s.ptype]] += s.prop * (1 - lox_frac[s.ptype])
    k = 0.00026
    c = 0.0
    for com, q in tot.items():
        if q <= 0:
            continue
        p0 = (px.get(com, 296.0)) * 1.07 * 0.94 / 0.94  # prices already regional-adjusted in the catalog spot table
        c += p0 * q * ((math.exp(k * q) - 1.0) / (k * q))
    return c, tot


def stock():
    return [Stage(410.0, "methalox", 16.0, 8010.0, reusable=True), Stage(110.0, "hydrolox", 78.0, 1160.0)]


if __name__ == "__main__":
    st = stock()
    print("stock dry masses", [round(s.dry, 3) for s in st], "isp", [round(s.isp, 2) for s in st])
    for p in (11.9, 12.9, 13.5):
        r = evaluate(st, p, sep_left=35.0)
        print("payload", p, "leftover", round(r["leftover"], 2), "vehicle cost", round(vehicle_cost(st)))
