# booster_v1: Stage 1 recovery (booster_landing). Phases: brake (kill horizontal speed
# retrograde, near vacuum), coast, land (vertical suicide burn with horizontal trim).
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
        # horizontal braking, retrograde of surface velocity
        if abs(vh) < 12.0 or vr < -450.0:
            mem["ph"] = 1
            return out
        a_cap = 60.0
        a_cmd = min(a_cap, abs(vh) / 0.5)
        tneed = a_cmd * m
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
    # landing guidance: v is downward speed
    v = -vr
    h = max(alt - 3.0, 1.0)
    vf = 1.5
    a_ref = 22.0
    if v < 0.0:
        return out
    a_req = 0.0
    if v > vf:
        a_req = (v * v - vf * vf) / (2.0 * h)
    a_req = a_req * 1.15
    if alt > 150.0:
        if a_req < a_ref and telem["dyn_pressure_pa"] < 26000.0:
            return out
        if a_req < a_ref:
            a_req = a_ref
    mem["ph"] = 2
    tvert = m * (a_req + g)
    # horizontal trim
    ah = clamp(-vh / 6.0, -4.0, 4.0)
    if alt < 40.0:
        ah = clamp(-vh / 3.0, -3.0, 3.0)
    th = m * ah
    ttot = hypot(tvert, th)
    n = 1
    while n < ncount and n * f1 * 0.95 < ttot:
        n += 1
    thr = ttot / (n * f1)
    if thr < 0.32:
        thr = 0.32
    out["throttle"] = min(1.0, thr)
    out["active_engines"] = n
    out["pitch_deg"] = degrees(atan2(tvert, th))
    return out
