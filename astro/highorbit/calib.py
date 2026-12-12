"""Calibrate the ascent delta-v model against the three real Starter Lifter flights (receipts in ground/match.db)."""
import math
g0 = 9.80665
ISP1, ISP2 = 356.55777733915437, 463.79071745549703
S1D, S2D, S1P, S2P, FAIR = 31.62721739130435, 9.988695652173911, 410.0, 110.0, 1.6153846153846154
# (payload t, S2 propellant left at arrival t, reported dv m/s)
FLIGHTS = [(11.9, 10.5, 9456.0), (11.9, 11.0, 9404.0), (12.9, 9.7, 9447.0)]
def dv_model(X, pay, left, sep_left=35.0):
    # X: extra hardware that stays with stage 2 (frame etc), fairing dropped during stage 2
    m0 = S1D + S1P + X + S2D + S2P + FAIR + pay
    m1 = m0 - (S1P - sep_left)
    d1 = ISP1 * g0 * math.log(m0 / m1)
    m2 = X + S2D + S2P + pay + 0.0        # after S1 sep (its dry and the 35 t left are dropped), fairing gone
    mf = m2 - (S2P - left)
    d2 = ISP2 * g0 * math.log(m2 / mf)
    return d1 + d2
if __name__ == "__main__":
    for X in (4.212,):
        print("X=%.3f" % X, [round(dv_model(X, p, l)) for p, l, _ in FLIGHTS], "reported", [d for *_, d in FLIGHTS])
