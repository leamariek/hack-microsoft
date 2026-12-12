import math

# 3-stage ascent (design/ copy of flight_sw/ascent_v1.py): separates every non-final stage when empty.
# Tunables at the top; every value is checked by tools/sweep.py.
KICK_SPEED = 80.0       # m/s air speed before the pitch-over starts
KICK_DEG = 2.5          # initial lean away from vertical
Q_SOFT = 0.78           # throttle back above this share of max_q_limit_pa
S1_RESERVE_T = 0.0      # Stage 1 fuel kept at separation (booster landing needs > 0.1 t)
FAIRING_ALT = 112000.0  # above atm_top (110 km), so the 14 kPa unfaired limit never bites
PARK_ALT = 230000.0     # apoapsis the upper stage steers to
N_STAGES = 4            # stages on the vehicle; the last one is never separated
SECO_PERI = 170000.0    # cut off once periapsis clears this (spec minimum is 145 km)


def apsides(telem):
    r = telem.get("r_m", 6371000.0+telem.get("alt_m",0.0))
    rb = telem.get("body_radius_m", 6371000.0)
    mu = telem.get("body_mu_m3_s2", 3.986004418e14)
    vr = telem.get("v_radial_ms", 0.0)
    vt = telem.get("v_tangential_ms", 0.0)
    energy = 0.5 * (vr * vr + vt * vt) - mu / r
    h = r * vt
    disc = 1.0 + 2.0 * energy * h * h / (mu * mu)
    ecc = math.sqrt(disc) if disc > 0.0 else 0.0
    if energy >= 0.0:
        return [1.0e12, r * (1.0 - ecc) - rb, ecc]
    a = -mu / (2.0 * energy)
    return [a * (1.0 + ecc) - rb, a * (1.0 - ecc) - rb, ecc]


def step(telem, mem):
    alt = telem.get("alt_m", 0.0)
    vr = telem.get("v_radial_ms", 0.0)
    vt = telem.get("v_tangential_ms", 0.0)
    r = telem.get("r_m", 6371000.0+telem.get("alt_m",0.0))
    q = telem.get("dyn_pressure_pa", 0.0)
    qmax = telem.get("max_q_limit_pa", 54000.0)
    stage = telem.get("stage_idx", 0)
    ap = apsides(telem)
    apo = ap[0]
    peri = ap[1]

    out = {"throttle": 1.0, "pitch_deg": 90.0}

    if stage >= 1 and peri >= SECO_PERI and ap[2] < 0.2:
        mem["seco"] = 1
    if mem.get("seco", 0) == 1:
        out["throttle"] = 0.0
        out["pitch_deg"] = 0.0
        return out

    if stage < N_STAGES - 1 and telem.get("stage_fuel_t", 100.0) <= S1_RESERVE_T + 0.001:
        out["stage_sep"] = True
    if telem.get("fairing_attached", True) and alt > FAIRING_ALT:
        out["fairing_jettison"] = True

    # Ground-relative flight path angle. Steering on the air-relative angle makes the
    # turn diverge in strong shear at low speed; wind then only adds a small AoA.
    v_gnd_t = telem.get("v_rel_tangential_ms", 0.0)
    fpa = math.degrees(math.atan2(vr, v_gnd_t)) if telem.get("v_surface_ms", 0.0) > 15.0 else 90.0

    if telem.get("v_surface_ms", 0.0) < KICK_SPEED:
        pitch = 90.0
    elif mem.get("kicked", 0) == 0:
        pitch = 90.0 - KICK_DEG
        if fpa < 90.0 - KICK_DEG + 0.5:
            mem["kicked"] = 1
    elif stage == 0 or q > 4000.0:
        # Gravity turn: follow the ground-relative velocity vector.
        pitch = fpa
    else:
        # Upper stage: bring vertical speed to zero at PARK_ALT just as horizontal
        # speed reaches circular speed there (time-to-go from current acceleration).
        g = telem.get("body_mu_m3_s2", 3.986004418e14) / (r * r)
        acc = max(0.05, telem.get("max_thrust_kn", 1000.0) / max(1.0, telem.get("mass_t", 1000.0)))
        r_park = telem.get("body_radius_m", 6371000.0) + PARK_ALT
        v_circ = math.sqrt(telem.get("body_mu_m3_s2", 3.986004418e14) / r_park)
        tgo = max(5.0, (v_circ - vt) / max(1.0, acc * 0.85))
        vr_des = clamp(2.0 * (PARK_ALT - alt) / tgo, -150.0, 600.0)
        a_need = (vr_des - vr) / clamp(tgo * 0.25, 4.0, 30.0) + g - vt * vt / r
        s = clamp(a_need / acc, -0.75, 0.75)
        pitch = math.degrees(math.asin(s))
    out["pitch_deg"] = clamp(pitch, -60.0, 90.0)

    thr = 1.0
    if q > Q_SOFT * qmax:
        thr = clamp(1.0 - (q - Q_SOFT * qmax) / (0.12 * qmax), 0.32, 1.0)
    if telem.get("mass_t", 1000.0) > 0.0 and telem.get("max_thrust_kn", 1000.0) / max(1.0, telem.get("mass_t", 1000.0)) / 9.80665 > 6.0:
        thr = min(thr, clamp(6.0 * telem.get("mass_t", 1000.0) * 9.80665 / max(1.0, telem.get("max_thrust_kn", 1000.0)), 0.32, 1.0))
    out["throttle"] = thr
    return out
