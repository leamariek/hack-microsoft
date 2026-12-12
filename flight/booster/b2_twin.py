"""Minimal local RK4 twin for the standalone booster_landing phase (physics.md 4.1, 4.2, 4.3).
Assumptions to be calibrated against the stand: start mass = stage 1 dry + propellant only."""
import math, sys, random, importlib.util

MU = 3.986004418e14; RB = 6371000.0; G0 = 9.80665
LAT = 32.99; ELEV = 1401.0
VROT = 465.1 * math.cos(math.radians(LAT)) * math.sin(math.radians(47.7))  # combined run: tangential assist along azimuth (stand rot_vel 288.5)
DRY = 31.62721739130435; PROP = 410.0; N = 9; FVAC = 890.0; EPS = 16.0
ISPV = 378.0 * (0.91 + 0.13 * (math.log(EPS / 8.0) / math.log(15.0)))
KSG = 1.7415e-4

def atm(h_asl, atm_disp=1.0):
    if h_asl >= 110000.0: return 0.0, 0.0, 300.0
    he = 1.04 * 8400.0 if h_asl < 12000 else 0.90 * 8400.0
    tau = max(0.0, min(1.0, (110000.0 - h_asl) / 6000.0))
    rho = 1.225 * math.exp(-h_asl / he) * tau * atm_disp
    p = 101325.0 * math.exp(-h_asl / he) * tau * atm_disp
    T = max(190.0, 288.0 - 0.0055 * min(h_asl, 12000.0))
    return rho, p, max(180.0, math.sqrt(401.8 * T))

def load_prog(path):
    src = open(path).read()
    ns = {"clamp": lambda x, a, b: max(a, min(b, x)), "fabs": abs, "sqrt": math.sqrt, "sin": math.sin,
          "cos": math.cos, "tan": math.tan, "asin": math.asin, "acos": math.acos, "atan": math.atan,
          "atan2": math.atan2, "hypot": math.hypot, "exp": math.exp, "log": math.log, "log10": math.log10,
          "pow": pow, "floor": math.floor, "ceil": math.ceil, "radians": math.radians, "degrees": math.degrees,
          "isnan": math.isnan, "isinf": math.isinf}
    exec(compile(src, path, "exec"), ns)
    return ns["step"]

def run(path, frac=0.1, seed=None, verbose=False, m_extra=0.0, ds=1.0, init=None, fuel_abs=None, step_fn=None):
    step = step_fn or load_prog(path)
    rng = random.Random(seed)
    if seed is None: atm_d = thr_d = 1.0
    else:
        atm_d = rng.uniform(0.985, 1.015); thr_d = rng.uniform(0.990, 1.010)
    fuel = PROP * frac * ds if False else PROP * frac
    r = RB + 62000.0; th = 95000.0 / RB; vr = 380.0; vt = VROT + 1550.0
    if fuel_abs is not None: fuel = fuel_abs
    if init: r = RB + init['alt']; th = init['dr'] / RB; vr = init['vr']; vt = init['vt']
    t = 0.0; mem = {}; peakq = 0.0; peakg = 0.0; peakh = 0.0; used = 0.0; log = []
    fuel0 = fuel
    def eng(thr, n, rr):
        h = rr - RB
        rho, p, a = atm(max(0, h) + ELEV, atm_d)
        eta = max(0.2, 1 - max(0, min(0.72, p / 101325.0 * (0.045 + 0.0072 * EPS))))
        return eta
    def deriv(s, thr, n, pitch, fuel_ok):
        r, th, vr, vt, m = s
        h = r - RB
        rho, p, a = atm(max(0, h) + ELEV, atm_d)
        eta = max(0.2, 1 - max(0, min(0.72, p / 101325.0 * (0.045 + 0.0072 * EPS))))
        F = 0.0
        if thr > 0 and fuel_ok:
            F = n * FVAC * eta * thr_d * max(0.32, min(1.0, thr)) * 1000.0 * 1.0
        vair_t = vt - VROT * (r / RB)
        va = math.hypot(vr, vair_t)
        A = max(7.0, min(28.0, 6.5 + 0.045 * PROP))
        D = 0.5 * rho * va * va * 1.15 * A
        Dr = -D * vr / va if va > 1e-6 else 0
        Dt = -D * vair_t / va if va > 1e-6 else 0
        pr = math.radians(pitch)
        Fr = F * math.sin(pr); Ft = F * math.cos(pr)
        dr = vr; dth = vt / r - VROT / RB
        dvr = (Fr + Dr) / m - MU / r ** 2 + vt * vt / r
        dvt = (Ft + Dt) / m - vr * vt / r
        mdot = -F / (ISPV * eta * G0) if F > 0 else 0.0
        return [dr, dth, dvr, dvt, mdot], D, rho, va, F
    s = [r, th, vr, vt, (DRY + fuel + m_extra) * 1000.0]
    dt = 0.5
    outcome = None
    while t < 1500:
        r, th, vr, vt, m = s
        h = r - RB
        rho, p, a = atm(max(0, h) + ELEV, atm_d)
        vair_t = vt - VROT * (r / RB); va = math.hypot(vr, vair_t)
        tel = {"phase": "booster_landing", "t": t, "alt_m": h, "r_m": r, "body_radius_m": RB, "body_mu_m3_s2": MU,
               "local_g_ms2": MU / r ** 2, "body_g_ms2": G0, "rot_vel_ms": VROT, "downrange_m": th * RB,
               "v_radial_ms": vr, "v_tangential_ms": vt, "v_rel_tangential_ms": vair_t,
               "v_surface_ms": math.hypot(vr, vair_t), "v_air_ms": va, "mass_t": m / 1000.0,
               "stage_fuel_t": fuel, "engine_count": N, "single_engine_thrust_kn": FVAC * eng(1, 1, r) * thr_d,
               "max_thrust_kn": N * FVAC * eng(1, 1, r) * thr_d, "min_throttle": 0.32, "isp_eff_s": ISPV * eng(1, 1, r),
               "atm_pressure_pa": p, "dyn_pressure_pa": 0.5 * rho * va * va, "pad_error_m": abs(th * RB), "mach": va / a}
        cmd = step(tel, mem)
        thr = cmd.get("throttle", 0.0); n = int(cmd.get("active_engines", N)); n = max(1, min(N, n))
        pitch = cmd.get("pitch_deg", 90.0)
        if thr > 0: thr = max(0.32, min(1.0, thr))
        fuel_ok = fuel > 0
        def f(st):
            return deriv(st, thr, n, pitch, fuel_ok)[0]
        k1 = f(s); s2 = [s[i] + 0.5 * dt * k1[i] for i in range(5)]
        k2 = f(s2); s3 = [s[i] + 0.5 * dt * k2[i] for i in range(5)]
        k3 = f(s3); s4 = [s[i] + dt * k3[i] for i in range(5)]
        k4 = f(s4)
        ns = [s[i] + dt / 6 * (k1[i] + 2 * k2[i] + 2 * k3[i] + k4[i]) for i in range(5)]
        d, D, rho, va, F = deriv(s, thr, n, pitch, fuel_ok)
        dfuel = (s[4] - ns[4]) / 1000.0
        fuel = max(0.0, fuel - dfuel)
        peakq = max(peakq, 0.5 * rho * va * va)
        peakg = max(peakg, math.hypot(F * math.cos(math.radians(pitch)) + 0, F * math.sin(math.radians(pitch)) + D) / m / G0)
        peakh = max(peakh, KSG * math.sqrt(rho / 2.0) * va ** 3)
        if verbose and int(t / 0.5) % 10 == 0:
            print(f"t={t:6.1f} h={h:8.0f} vr={vr:7.1f} vrel={vair_t:7.1f} m={m/1000:6.1f} fuel={fuel:6.2f} thr={thr:.2f} n={n} pit={pitch:7.1f} q={0.5*rho*va*va:7.0f} dr={th*RB/1000:6.1f}")
        s = ns; t += dt
        if s[0] - RB <= 0:
            r, th, vr, vt, m = s
            vair_t = vt - VROT * (r / RB)
            vs = math.hypot(vr, vair_t)
            dr = th * RB
            ok = vs <= 3.5 and 20000 <= dr <= 680000 and peakq <= 72000 and peakg <= 14.5
            return dict(ok=ok, v=vs, vr=vr, vh=vair_t, downrange_km=dr / 1000, fuel_left=fuel, used=fuel0 - fuel, peakq=peakq, peakg=peakg, peakheat=peakh, t=t, fuel0=fuel0)
    return dict(ok=False, v=-1, note="timeout")

if __name__ == "__main__":
    path = sys.argv[1]; frac = float(sys.argv[2]); seed = None if len(sys.argv) < 4 or sys.argv[3] == "none" else int(sys.argv[3])
    print(run(path, frac, seed, verbose=len(sys.argv) > 4))
