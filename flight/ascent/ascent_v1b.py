# constants (tuned in the local twin)
TP = [8, 20, 35, 50, 70, 90, 110, 130, 150, 170]
PV = [90.0, 88.79, 85.99, 74.44, 49.03, 41.32, 32.58, 27.95, 27.52, 22.13]
SEPFUEL = 35.0
HT = 195000.0
PERI_CUT = 185000.0
APO_MAX = 800000.0
QT = 0.7
AB = 2.0
VRMAX = 589.0

# ascent_v1: Starter Lifter, Spaceport America, to a near-circular parking orbit at 51.64 deg.
# Stage 1: vertical rise, pitch kick, then zero-AoA gravity turn, Q-limited throttle.
# Stage 2: closed-loop altitude-hold steering to circular, explicit SECO.
def step(telem, mem):
    t = telem.get("t", 0.0)
    alt = telem.get("alt_m", 0.0)
    r = telem.get("r_m", 0.0)
    vr = telem.get("v_radial_ms", 0.0)
    vt = telem.get("v_tangential_ms", 0.0)
    mu = telem.get("body_mu_m3_s2", 3.986004418e14)
    rb = telem.get("body_radius_m", 6371000.0)
    q = telem.get("dyn_pressure_pa", 0.0)
    stage = telem.get("stage_idx", 0)
    cmd = {}
    if mem.get("init") == None:
        mem["init"] = 1
        mem["sep"] = 0
        mem["fj"] = 0
    # fairing off once the air is gone (above atmosphere top)
    if telem.get("fairing_attached", True) and alt > 112000.0 and q < 1.0:
        cmd["fairing_jettison"] = True
    if stage == 0:
        thr = 1.0
        # Q limit: throttle down near the fairing limit
        qlim = telem.get("max_q_limit_pa", 54000.0)
        if q > QT * qlim:
            thr = clamp(1.0 - (q - QT * qlim) / (0.12 * qlim) * 0.68, 0.32, 1.0)
        vair = telem.get("v_air_ms", 0.0)
        vat = sqrt(max(0.0, vair * vair - vr * vr))
        pitch = 90.0
        if t >= TP[0]:
            pitch = PV[len(PV) - 1]
            for i in range(1, len(TP)):
                if t < TP[i]:
                    pitch = PV[i - 1] + (PV[i] - PV[i - 1]) * (t - TP[i - 1]) / (TP[i] - TP[i - 1])
                    break
        cmd["throttle"] = thr
        cmd["pitch_deg"] = clamp(pitch, -90.0, 90.0)
        if telem.get("stage_fuel_t", 0.0) <= SEPFUEL:
            cmd["stage_sep"] = True
        return cmd
    # stage 2
    ht = HT
    g_eff = mu / (r * r) - vt * vt / r
    dh = ht - alt
    vr_des = sqrt(2.0 * AB * max(0.0, dh)) if dh > 0.0 else -sqrt(2.0 * AB * (-dh))
    vr_des = clamp(vr_des, -80.0, VRMAX)
    thrust_kn = telem.get("max_thrust_kn", 0.0) * 1.0
    a_th = thrust_kn * 1000.0 / (telem.get("mass_t", 0.0) * 1000.0)
    ar = g_eff + 0.35 * (vr_des - vr)
    s = clamp(ar / a_th, -0.15, 1.0)
    pitch = degrees(asin(s))
    # orbit elements
    e_spec = 0.5 * (vr * vr + vt * vt) - mu / r
    h = r * vt
    ecc = sqrt(max(0.0, 1.0 + 2.0 * e_spec * h * h / (mu * mu)))
    cmd["throttle"] = 1.0
    if q > 1500.0:
        vair2 = telem.get("v_air_ms", 0.0)
        vat2 = sqrt(max(0.0, vair2 * vair2 - vr * vr))
        pitch = degrees(atan2(vr, vat2))
    cmd["pitch_deg"] = clamp(pitch, -90.0, 90.0)
    if e_spec < 0.0:
        a = -mu / (2.0 * e_spec)
        peri = a * (1.0 - ecc) - rb
        apo = a * (1.0 + ecc) - rb
        if peri >= PERI_CUT and ecc < 0.12 and apo < APO_MAX:
            cmd["throttle"] = 0.0
    return cmd
