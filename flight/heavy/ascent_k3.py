# constants (tuned on the N-stage twin by flight/heavy/tune_k3.py, vehicle flight/heavy/k3.py)
TP = [8.0, 19.558, 37.721, 57.535, 77.349, 97.163, 116.977, 136.791, 154.953, 173.116]
PV = [90.0, 82.8888, 80.9039, 71.9054, 59.0175, 33.7579, 35.5821, 27.1541, 25.4553, 23.0187]
SEPFUEL = 0.5
QT = 0.7
G1MAX = 6.0
G2MAX = 4.0
NST = 3
AOAK = 0.6
HT = 186738.9
PERI_CUT = 185000.0
APO_MAX = 800000.0
AB = 3.2552
VRMAX = 879.8

# ascent_k3: three-stage hydrolox lifter, Spaceport America, to a near-circular parking orbit at 51.64 deg.
# Stage 1: vertical rise, pitch kick, then table-driven gravity turn, Q-limited throttle, separation near burnout.
# Stages 2 and 3: closed-loop altitude-hold steering to circular, g-limited throttle, Stage 2 separates near burnout,
# explicit SECO on the active stage. The propellant left in Stage 3 is the transfer budget.
def step(telem, mem):
    t = telem["t"]
    alt = telem["alt_m"]
    r = telem["r_m"]
    vr = telem["v_radial_ms"]
    vt = telem["v_tangential_ms"]
    mu = telem["body_mu_m3_s2"]
    rb = telem["body_radius_m"]
    q = telem["dyn_pressure_pa"]
    stage = telem["stage_idx"]
    cmd = {}
    if telem["fairing_attached"] and alt > 112000.0 and q < 1.0:
        cmd["fairing_jettison"] = True
    if stage == 0:
        thr = 1.0
        qlim = telem["max_q_limit_pa"]
        if q > QT * qlim:
            thr = clamp(1.0 - (q - QT * qlim) / (0.12 * qlim) * 0.68, 0.32, 1.0)
        m = telem["mass_t"]
        # g limit on stage 1
        a_max = telem["max_thrust_kn"] / m
        if a_max * thr > G1MAX * 9.80665:
            thr = clamp(G1MAX * 9.80665 / a_max, 0.32, 1.0)
        pitch = 90.0
        if t >= TP[0]:
            pitch = PV[len(PV) - 1]
            for i in range(1, len(TP)):
                if t < TP[i]:
                    pitch = PV[i - 1] + (PV[i] - PV[i - 1]) * (t - TP[i - 1]) / (TP[i] - TP[i - 1])
                    break
        # angle-of-attack guard: keep q * sin(aoa) at AOAK of the 0.30 * qlim structural limit around the air-relative path
        vair = telem["v_air_ms"]
        if vair > 40.0 and q > 2000.0:
            vat = sqrt(max(0.0, vair * vair - vr * vr))
            fpa = degrees(atan2(vr, vat))
            allow = degrees(asin(clamp(AOAK * 0.30 * qlim / q, 0.0, 1.0)))
            pitch = clamp(pitch, fpa - allow, fpa + allow)
        cmd["throttle"] = thr
        cmd["pitch_deg"] = clamp(pitch, -90.0, 90.0)
        # burn per step at the current throttle, 0.5 s step: separate before the tank runs dry
        burn = telem["max_thrust_kn"] / (telem["isp_eff_s"] * 9.80665) * thr * 0.5
        if telem["stage_fuel_t"] <= SEPFUEL + 1.6 * burn:
            cmd["stage_sep"] = True
        return cmd
    ht = HT
    g_eff = mu / (r * r) - vt * vt / r
    dh = ht - alt
    vr_des = sqrt(2.0 * AB * max(0.0, dh)) if dh > 0.0 else -sqrt(2.0 * AB * (-dh))
    vr_des = clamp(vr_des, -80.0, VRMAX)
    thrust_kn = telem["max_thrust_kn"] * 1.0
    m2 = telem["mass_t"]
    a_th = thrust_kn / m2
    ar = g_eff + 0.35 * (vr_des - vr)
    s = clamp(ar / a_th, -0.15, 1.0)
    pitch = degrees(asin(s))
    e_spec = 0.5 * (vr * vr + vt * vt) - mu / r
    h = r * vt
    ecc = sqrt(max(0.0, 1.0 + 2.0 * e_spec * h * h / (mu * mu)))
    thr2 = 1.0
    if a_th > G2MAX * 9.80665:
        thr2 = clamp(G2MAX * 9.80665 / a_th, 0.32, 1.0)
    cmd["throttle"] = thr2
    if q > 1500.0:
        vair2 = telem["v_air_ms"]
        vat2 = sqrt(max(0.0, vair2 * vair2 - vr * vr))
        pitch = degrees(atan2(vr, vat2))
    cmd["pitch_deg"] = clamp(pitch, -90.0, 90.0)
    if stage < NST - 1:
        burn2 = telem["max_thrust_kn"] / (telem["isp_eff_s"] * 9.80665) * thr2 * 0.5
        if telem["stage_fuel_t"] <= SEPFUEL + 1.6 * burn2:
            cmd["stage_sep"] = True
    if e_spec < 0.0:
        a = -mu / (2.0 * e_spec)
        peri = a * (1.0 - ecc) - rb
        apo = a * (1.0 + ecc) - rb
        if peri >= PERI_CUT and ecc < 0.12 and apo < APO_MAX:
            cmd["throttle"] = 0.0
    return cmd
