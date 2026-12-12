import math

# Starter Lifter Mk-I Stage 1 recovery (booster_landing), Space Race Python-subset VM.
# Downrange (ASDS) landing: coast, Q-limiting entry burn, then a suicide burn that
# tracks the vertical deceleration needed to arrive at TD_SPEED. Thrust always points
# explicitly retrograde to the ground-relative velocity (pitch convention: +90 up,
# 0 prograde, +/-180 retrograde). The server never steers for us.
Q_ENTRY = 0.55       # start the entry burn above this share of max_q_limit_pa
Q_ENTRY_HEAVY = 0.03  # same, for thrust-to-weight <= 2 (near-full booster)
ENTRY_G = 4.0        # thrust acceleration used during the entry burn, g
ENTRY_MIN_V = 450.0  # no entry burn below this air speed
ENTRY_ALT = 70000.0  # descending below this altitude and faster than ENTRY_V_END: burn
ENTRY_V_END = 1000.0  # (high, steep returns after a real ascent need this, not just Q)
LAND_G = 4.5         # thrust acceleration cap for the landing burn, g
LAND_TRIGGER = 0.72  # ignite when the needed thrust reaches this share of the cap
TD_SPEED = 2.0      # final constant descent rate, m/s (limit 3.5)
H_FINAL = 5.0        # height where the burn should reach TD_SPEED, then hold it to the ground
K_RATE = 1.2         # 1/s, descent-rate hold gain below H_FINAL
SLOW_V = 60.0        # below this ground speed, steer near-vertical and null drift smoothly
TAU_H = 3.0          # s, time constant for nulling horizontal drift when slow
MAX_TILT = 15.0      # deg, tilt limit from vertical when slow
LAND_MAX_ALT = 14000.0  # landing burn may only ignite below this altitude
LAND_DV = 500.0      # delta-v the entry burn must leave in the tank for landing, m/s
G0 = 9.80665


def step(telem, mem):
    alt = telem["alt_m"]
    vr = telem["v_radial_ms"]
    vgt = telem["v_rel_tangential_ms"]
    m = telem["mass_t"]
    g = telem["local_g_ms2"]
    single = telem["single_engine_thrust_kn"]
    n_all = telem["engine_count"]
    q = telem["dyn_pressure_pa"]
    qlim = telem["max_q_limit_pa"]
    spd = math.sqrt(vr * vr + vgt * vgt)

    retro = math.degrees(math.atan2(-vr, -vgt)) if spd > 0.5 else 90.0
    out = {"throttle": 0.0, "pitch_deg": retro}
    if telem["stage_fuel_t"] <= 0.0 or single <= 0.0:
        return out

    f_req = 0.0
    if vr >= 0.0 and mem.get("land", 0) == 1:
        f_req = 0.2 * single   # rising during the landing burn: idle at minimum throttle
    if vr < 0.0:
        vdown = -vr
        sinp = vdown / spd if spd > 0.5 else 1.0
        h = alt - H_FINAL
        if h > 1.0:
            a_v = (vdown * vdown - TD_SPEED * TD_SPEED) / (2.0 * h) + g
        else:
            a_v = g + K_RATE * (vdown - TD_SPEED)
        f_land = m * a_v / max(sinp, 0.25)
        f_cap = min(n_all * single, m * G0 * LAND_G)
        reserve = m * (1.0 - math.exp(-LAND_DV / (telem["isp_eff_s"] * G0)))
        if mem.get("land", 0) == 1 or (alt < LAND_MAX_ALT and f_land > LAND_TRIGGER * f_cap):
            mem["land"] = 1
            f_req = min(f_land, f_cap)
        twr = n_all * single / (m * g)
        # heavy (low thrust-to-weight) boosters must start the entry burn much earlier
        q_entry = qlim * (Q_ENTRY_HEAVY + (Q_ENTRY - Q_ENTRY_HEAVY) * clamp((twr - 2.0) / 2.0, 0.0, 1.0))
        entry_ok = spd > ENTRY_MIN_V and telem["stage_fuel_t"] > reserve
        fast_high = alt < ENTRY_ALT and spd > ENTRY_V_END
        if mem.get("land", 0) == 0 and (q > q_entry or fast_high) and entry_ok:
            f_req = m * G0 * ENTRY_G

    if f_req <= 0.0:
        return out
    if spd < SLOW_V and mem.get("land", 0) == 1:
        # Retrograde is ill-defined near zero speed (it flips side to side); command a
        # small tilt that bleeds horizontal speed with time constant TAU_H instead.
        a_thr = max(1.0, f_req / m)
        tilt = clamp(math.degrees(vgt / (TAU_H * a_thr)), -MAX_TILT, MAX_TILT)
        out["pitch_deg"] = 90.0 + tilt
    n = int(f_req / (single * 0.95)) + 1
    n = clamp(n, 1, n_all)
    thr = f_req / (n * single)
    if thr < 0.32:
        if f_req < 0.16 * single and mem.get("land", 0) == 0:
            return out
        thr = 0.32
    out["throttle"] = clamp(thr, 0.32, 1.0)
    out["active_engines"] = n
    return out
