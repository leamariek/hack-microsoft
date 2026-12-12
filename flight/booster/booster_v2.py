# booster_v2 constants (tuned in the local twin, flight/booster/b2_opt.py)
VHT = 1077.0
VRCUT = -9999.0
AB = 40.0
HOFF = 3.0
VF = 1.5
ASTART = 32.9
MARGIN = 1.42
ADRAGA = 24.95
DRAGK = 1.0
LOWALT = 40.0
KQ = 0.0021
QCAP = 44000.0

# booster_v2 template: optional retro burn to VHT (horizontal speed target), coast, then a velocity-vector
# retro burn (gravity-compensated suicide burn) that kills horizontal and vertical speed together.
def step(telem, mem):
    alt = telem["alt_m"]
    vr = telem["v_radial_ms"]
    vh = telem["v_tangential_ms"] - telem["rot_vel_ms"] * telem["r_m"] / telem["body_radius_m"]
    m = telem["mass_t"] * 1000.0
    g = telem["local_g_ms2"]
    ncount = telem["engine_count"]
    f1 = telem["single_engine_thrust_kn"] * 1000.0
    fuel = telem["stage_fuel_t"]
    ph = mem.get("ph", 0)
    out = {"throttle": 0.0, "pitch_deg": 90.0}
    if fuel <= 0.02:
        return out
    if ph == 0:
        if vh < VHT or vr < VRCUT:
            mem["ph"] = 1
            return out
        tneed = AB * m
        n = 1
        while n < ncount and n * f1 < tneed:
            n += 1
        thr = tneed / (n * f1)
        if thr < 0.32:
            thr = 0.32
        out["throttle"] = min(1.0, thr)
        out["active_engines"] = n
        out["pitch_deg"] = 180.0 if vh > 0.0 else 0.0
        return out
    s = hypot(vr, vh)
    h = max(alt - HOFF, 1.0)
    if s < 1.0:
        s = 1.0
    if vr >= 0.0:
        vr = -0.01
    sinf = -vr / s
    sinf = max(sinf, 0.2)
    path = h / sinf
    sf = VF
    a_req = 0.0
    if s > sf:
        a_req = (s * s - sf * sf) / (2.0 * path)
    q = telem["dyn_pressure_pa"]
    adrag = q * 1.15 * ADRAGA / m * DRAGK
    if mem.get("burn", 0) == 0:
        if a_req - adrag >= ASTART:
            mem["burn"] = 1
    aq = KQ * (q - QCAP)
    if aq < 0.0:
        aq = 0.0
    if mem.get("burn", 0) == 0 and aq <= 0.0:
        return out
    anet = 0.0
    gc = 0.0
    if mem.get("burn", 0) == 1:
        anet = a_req * MARGIN
        gc = g
    if aq > anet:
        anet = aq
    fr = m * (anet * (-vr / s) + gc)
    ft = m * (anet * (-vh / s))
    if alt < LOWALT and mem.get("burn", 0) == 1:
        ft = m * clamp(-vh / 3.0, -3.0, 3.0)
        fr = m * (anet + g)
    ftot = hypot(fr, ft)
    n = 1
    while n < ncount and n * f1 * 0.95 < ftot:
        n += 1
    thr = ftot / (n * f1)
    if thr < 0.32:
        thr = 0.32
    out["throttle"] = min(1.0, thr)
    out["active_engines"] = n
    out["pitch_deg"] = degrees(atan2(fr, ft))
    return out
