"""Starter Lifter reach estimate for the beamed-energy satellite (ideal rocket equation calibrated on the ascent stand run).
Calibration: payload 13.5 t, az 47.7, stand left 9.13 t in S2, delta-v expended 9471 m/s (flight/ascent/stand_runs/stand_nominal.json)."""
import math
G0 = 9.80665
S1_DRY, S1_PROP, S1_ISP = 31.627, 410.0, 356.56
S2_DRY, S2_PROP, S2_ISP = 9.9887, 110.0, 463.79
S1_RESERVE = 34.3   # S1 fuel left at stage sep in the stand run (landing reserve)
MU = 398600.4418
def vc(a): return math.sqrt(MU / a)
def hoh(r1, r2):
    a = (r1 + r2) / 2
    return (math.sqrt(MU * (2 / r1 - 1 / a)) - vc(r1)) + (vc(r2) - math.sqrt(MU * (2 / r2 - 1 / a)))
def s2_left(pl, dv_total=9471.0):
    m0 = S1_DRY + S1_PROP + S2_DRY + S2_PROP + pl
    dv1 = S1_ISP * G0 * math.log(m0 / (m0 - (S1_PROP - S1_RESERVE)))
    dv2 = dv_total - dv1
    m2 = S2_DRY + S2_PROP + pl + S1_RESERVE * 0  # S1 stage dropped
    mf = m2 / math.exp(dv2 / (S2_ISP * G0))
    used = m2 - mf
    return S2_PROP - used, dv1, dv2
def spare_dv(pl, left):
    m = S2_DRY + pl
    return S2_ISP * G0 * math.log((m + left) / m)
lat = math.radians(32.99)
def inc(az): return math.degrees(math.acos(math.cos(lat) * math.sin(math.radians(az))))
def vrot(az): return 465.1 * math.cos(lat) * math.sin(math.radians(az))
if __name__ == '__main__':
    print('inc at az 40/47.7/90/180:', [round(inc(a), 2) for a in (40, 47.7, 90, 180)])
    # calibration: raw model at 13.5 t
    l, d1, d2 = s2_left(13.5)
    print('raw model leftover at 13.5 t:', round(l, 2), 't (stand: 9.13), dv1', round(d1), 'dv2', round(d2))
    shift = 9471.0 + 0.0
    # tune dv_total so model matches the stand leftover 9.13 t
    lo, hi = 8000.0, 11000.0
    for _ in range(60):
        mid = (lo + hi) / 2
        if s2_left(13.5, mid)[0] > 9.13: lo = mid
        else: hi = mid
    DV = (lo + hi) / 2
    print('calibrated dv_total (incl losses):', round(DV, 1))
    a_leo, a_sso = 6778.0, 6998.0
    need = {
        'leo_return 51.64 (az 47.7)': hoh(6378 + 200, a_leo) * 1000,
        'sso_polar (az 180 -> 90 deg, plane 7.6 deg, rot loss)': (hoh(6378 + 200, a_sso) * 1000
              + 2 * vc(a_sso) * 1000 * math.sin(math.radians(97.6 - 90.0) / 2) + vrot(47.7) - vrot(180)),
    }
    print('extra dv needs (m/s):', {k: round(v) for k, v in need.items()})
    print('payload  S2_left  spare_dv  ok_leo  ok_sso(+10% margin)')
    for pl, name in [(13.5, ''), (11.6, '2T+1R'), (10.6, '2T+0R'), (7.8, '1T+1R'), (6.8, '1T+0R')]:
        left, _, _ = s2_left(pl, DV)
        sp = spare_dv(pl, left)
        print(f'{pl:5.1f} {name:6s} {left:6.1f} t {sp:7.0f}  {sp > need["leo_return 51.64 (az 47.7)"] * 1.1}  {sp > list(need.values())[1] * 1.1}')
