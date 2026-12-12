"""Local 0.5 s polar RK4 ascent twin, ported from /docs/physics sections 1, 2 and 4.

Everything here follows the published white-box spec (v18.4). Vehicle and pad
numbers for bp_starter_lifter_mk1 / earth_spaceport_america are the values read
from the live server on 2026-12-12. Where the spec is silent (how axial load is
measured, Stage 1 separation timing, booster start fuel, telem values the spec
names but does not define) the choice is marked ASSUMPTION so the first $2,000
HITL run can confirm it.
"""
from __future__ import annotations

import math
import random
from dataclasses import dataclass, field

G0 = 9.80665
MU_EARTH = 3.986004418e14
R_EARTH = 6_371_000.0
EARTH_ROT_EQ = 465.1          # m/s, surface tangential speed at the equator
ATM_TOP = 110_000.0
RHO0 = 1.225
P0 = 101_325.0
H_SCALE = 8400.0
TEMP0 = 288.0
GAMMA_R = 401.8
K_SG = 1.7415e-4
JET_PEAK, JET_WIDTH, JET_AMP = 11_500.0, 4200.0, 26.0
DT = 0.5
PARKING_ALT_EARTH = 220_000.0

# bp_starter_lifter_mk1, live blueprint values (2026-12-12)
STARTER_TOTAL_DRY_T = 47.443297658862875
STARTER_S1_DRY_T = 31.62721739130435
STARTER_S2_DRY_T = 9.988695652173911
STARTER_FAIRING_T = 1.6153846153846154
STARTER_BUS_T = STARTER_TOTAL_DRY_T - STARTER_S1_DRY_T - STARTER_S2_DRY_T - STARTER_FAIRING_T

PROP_TABLE = {
    # base vac Isp, tank_mass_frac
    "kerolox": (342.0, 0.042),
    "methalox": (378.0, 0.048),
    "hydrolox": (455.0, 0.075),
}


@dataclass
class Stage:
    name: str
    propellant: str
    prop_t: float
    engines: int
    f_vac_per_engine_kn: float
    eps: float
    reusable: bool = False
    dry_t: float | None = None   # None = spec dry-mass floor

    def dry_mass_t(self) -> float:
        if self.dry_t is not None:
            return self.dry_t
        _, tank_frac = PROP_TABLE[self.propellant]
        f_total = self.engines * self.f_vac_per_engine_kn
        m_eng = max(f_total / 1150.0, 0.08 * self.engines)
        m_reuse = min(4.5, 0.6 + 0.012 * self.prop_t) if self.reusable else 0.0
        return max(0.6, self.prop_t * tank_frac + m_eng + 0.004 * (self.eps - 8) + m_reuse + 0.45)

    def isp_vac(self) -> float:
        base, _ = PROP_TABLE[self.propellant]
        eps_norm = min(1.0, max(0.0, math.log(self.eps / 8.0) / math.log(15.0)))
        return base * (0.91 + 0.13 * eps_norm)


@dataclass
class Vehicle:
    stages: list[Stage]
    fairing_d_m: float = 4.8
    fairing_l_m: float = 12.5
    fairing_mass_t: float = STARTER_FAIRING_T       # live blueprint value
    max_q_pa: float = 54_000.0                      # this blueprint's limit (spec default is 52 kPa)
    payload_t: float = 0.0
    # Bus/frame mass: blueprint dry_mass_t minus (stage dries + fairing), ~4.21 t.
    # ASSUMPTION: it rides to orbit with Stage 2 (never dropped at separation).
    # Kept as a separate sweepable parameter.
    extra_mass_t: float = STARTER_BUS_T


def starter_lifter(**kw) -> Vehicle:
    """bp_starter_lifter_mk1 exactly as the live blueprint reports it (2026-12-12).

    The stage dry masses equal the spec dry-mass floor (checked in tests/test_twin.py).
    """
    return Vehicle(
        stages=[
            Stage("Booster-S1", "methalox", 410.0, 9, 890.0, 16.0, reusable=True, dry_t=STARTER_S1_DRY_T),
            Stage("Upper-S2", "hydrolox", 110.0, 2, 580.0, 78.0, dry_t=STARTER_S2_DRY_T),
        ],
        **kw,
    )


@dataclass
class Spaceport:
    id: str = "earth_cape_canaveral"
    lat_deg: float = 28.57
    elevation_m: float = 0.0
    min_azimuth_deg: float = 35.0
    max_azimuth_deg: float = 120.0
    live_wind_shear_ms: float = 0.0


def spaceport_america() -> Spaceport:
    """Our home pad, from the live catalog (shear is the recent live value, it changes)."""
    return Spaceport("earth_spaceport_america", 32.99, 1401.0, 40.0, 180.0, 6.0)


@dataclass
class Dispersion:
    atm: float = 1.0
    thrust: float = 1.0
    wind: float = 0.0

    @staticmethod
    def from_seed(seed: int | None) -> "Dispersion":
        if seed is None:
            return Dispersion()
        rng = random.Random(seed)
        return Dispersion(rng.uniform(0.985, 1.015), rng.uniform(0.990, 1.010), rng.uniform(-1.0, 1.0))


def atmosphere(alt_m: float, elevation_m: float, atm_disp: float):
    h = max(0.0, alt_m) + max(0.0, elevation_m)
    if h >= ATM_TOP:
        return h, 0.0, 0.0, 300.0
    h_eff = (1.04 if h < 12_000.0 else 0.90) * H_SCALE
    tau = min(1.0, max(0.0, (ATM_TOP - h) / 6000.0))
    decay = math.exp(-h / h_eff) * tau * atm_disp
    temp = max(190.0, TEMP0 - 0.0055 * min(h, 12_000.0))
    a_sound = max(180.0, math.sqrt(GAMMA_R * temp))
    return h, RHO0 * decay, P0 * decay, a_sound


def wind_speed(h_asl: float, live_shear_ms: float, wind_disp: float) -> float:
    if h_asl >= ATM_TOP:
        return 0.0
    z = (h_asl - JET_PEAK) / JET_WIDTH
    if live_shear_ms != 0.0:
        sign = -1.0 if wind_disp < -0.15 else 1.0
        fade = min(1.0, max(0.0, (ATM_TOP - h_asl) / 35_000.0))
        return sign * live_shear_ms * (0.32 + 0.68 * math.exp(-0.5 * z * z)) * fade * (1.0 + 0.10 * wind_disp)
    return wind_disp * JET_AMP * math.exp(-0.5 * z * z)


def drag_coeff(mach: float, fairing_attached: bool, d_m: float, l_m: float) -> float:
    # spec 4.2: unfaired stack uses A_ref 16 m^2 and fineness f = 2.8
    f = min(12.0, max(1.5, l_m / d_m)) if fairing_attached else 2.8
    cd_base = min(0.34, max(0.14, 0.34 / math.sqrt(f)))
    cd_trans = 0.28 * math.exp(-(((mach - 1.05) / 0.32) ** 2))
    cd_sup = 0.13 / math.sqrt(max(0.3, mach * mach - 0.85)) if mach > 1.25 else 0.0
    return (cd_base + cd_trans + cd_sup) * (1.0 if fairing_attached else 2.75)


def apsides(r: float, vr: float, vt: float, mu: float = MU_EARTH, r_body: float = R_EARTH):
    """Vis-viva per spec 4.1. Returns (apo_m, peri_m, e); apo is inf when unbound."""
    energy = 0.5 * (vr * vr + vt * vt) - mu / r
    h = r * vt
    e = math.sqrt(max(0.0, 1.0 + 2.0 * energy * h * h / (mu * mu)))
    if energy >= 0.0:
        return math.inf, r - r_body, e
    a = -mu / (2.0 * energy)
    return a * (1.0 + e) - r_body, a * (1.0 - e) - r_body, e


def inclination_deg(lat_deg: float, az_deg: float) -> float:
    c = math.cos(math.radians(lat_deg)) * math.sin(math.radians(az_deg))
    return math.degrees(math.acos(max(-1.0, min(1.0, c))))


def azimuth_for_inclination(lat_deg: float, inc_deg: float) -> float | None:
    """Northbound launch azimuth that gives inc_deg directly (None if unreachable)."""
    s = math.cos(math.radians(inc_deg)) / math.cos(math.radians(lat_deg))
    if abs(s) > 1.0:
        return None
    az = math.degrees(math.asin(s))
    return az if az >= 0.0 else 360.0 + az   # retrograde targets launch north-west


def plane_change_dv(v_orb: float, inc_achieved: float, inc_target: float) -> float:
    return 2.0 * v_orb * math.sin(math.radians(abs(inc_achieved - inc_target)) / 2.0)


@dataclass
class FlightResult:
    outcome: str                  # success | rud | crash | no_orbit | script_error
    diagnostic: str
    t: float
    apo_m: float
    peri_m: float
    ecc: float
    peak_q_pa: float
    peak_g: float
    peak_mach: float
    prop_remaining_t: float
    s1_fuel_at_sep_t: float | None
    inclination_deg: float
    events: list[str] = field(default_factory=list)
    trace: list[dict] = field(default_factory=list)
    s1_sep_state: tuple | None = None      # (r, theta, v_r, v_t) at separation, for fly_booster_landing


def _vm_globals():
    """Names the server VM exposes as bare builtins (see /docs/flight-vm)."""
    g = {name: getattr(math, name) for name in (
        "fabs", "sqrt", "sin", "cos", "tan", "asin", "acos", "atan", "atan2", "hypot",
        "exp", "log", "log10", "pow", "floor", "ceil", "radians", "degrees", "isnan", "isinf")}
    g["clamp"] = lambda x, lo, hi: max(lo, min(hi, x))
    g["math"] = math
    return g


def load_step(source: str):
    ns = _vm_globals()
    exec(compile(source, "<flight_sw>", "exec"), ns)
    return ns["step"]


def _base_telem(phase, t, r, th, vr, vt, v_rot, port, target_alt_m):
    """Keys common to every phase, names exactly as flight-vm.md section 2.1."""
    v_gnd_t = vt - v_rot * (r / R_EARTH)
    return {
        "phase": phase, "body_id": "earth", "t": t, "alt_m": r - R_EARTH, "r_m": r,
        "body_radius_m": R_EARTH, "body_mu_m3_s2": MU_EARTH, "body_g_ms2": G0, "gravity_ms2": G0,
        "local_g_ms2": MU_EARTH / (r * r),
        # ASSUMPTION: rot_vel_ms is the azimuth-projected v_rot used in the equations of motion.
        "rot_vel_ms": v_rot,
        "escape_vel_ms": math.sqrt(2 * MU_EARTH / r), "target_alt_m": target_alt_m,
        "downrange_m": th * R_EARTH, "pad_error_m": abs(th * R_EARTH),
        "v_radial_ms": vr, "v_tangential_ms": vt, "v_rel_tangential_ms": v_gnd_t,
        "v_surface_ms": math.hypot(vr, v_gnd_t), "orbital_speed_ms": math.hypot(vr, vt),
        # EDL / docking keys: present in every telem per spec 2.1, neutral outside their phase.
        "max_touchdown_speed_ms": 0.0, "chutes_deployed": False, "chute_max_mass_t": 0.0,
        "terrain_slope_deg": 0.0, "boulder_hazard": 0.0, "anchor_required_above_ms": 0.0,
        "anchor_grapple_armed": False, "rel_x_m": 0.0, "rel_y_m": 0.0, "rel_vx_ms": 0.0,
        "rel_vy_ms": 0.0, "range_m": 0.0, "closing_speed_ms": 0.0, "cone_angle_deg": 0.0,
        "mean_motion_rad_s": 0.0, "max_rcs_accel_ms2": 0.0, "rcs_fuel_t": 0.0,
    }


def fly_ascent(step_fn, vehicle: Vehicle, port: Spaceport, azimuth_deg: float,
               target_alt_m: float = 400_000.0, seed: int | None = None,
               live_wind_shear_ms: float = 0.0, max_time_s: float = 1500.0,
               keep_trace: bool = False) -> FlightResult:
    disp = Dispersion.from_seed(seed)
    lat = math.radians(port.lat_deg)
    az = math.radians(azimuth_deg)
    v_rot = EARTH_ROT_EQ * math.cos(lat) * math.sin(az)
    inc = inclination_deg(port.lat_deg, azimuth_deg)

    r, th, vr, vt = R_EARTH, 0.0, 0.0, v_rot
    stage_idx = 0
    fuel = [s.prop_t for s in vehicle.stages]
    fairing = True
    max_q_limit = vehicle.max_q_pa
    mem: dict = {}
    events: list[str] = []
    trace: list[dict] = []
    peak_q = peak_g = peak_mach = 0.0
    s1_fuel_at_sep = None
    s1_state = None
    t = 0.0
    last_g = 1.0
    last_pitch = 90.0
    min_safe_peri = ATM_TOP + 35_000.0
    goal_alt = max(target_alt_m, ATM_TOP + 35_000.0)

    def mass_kg():
        m = vehicle.payload_t + vehicle.extra_mass_t + (vehicle.fairing_mass_t if fairing else 0.0)
        for i in range(stage_idx, len(vehicle.stages)):
            m += vehicle.stages[i].dry_mass_t() + fuel[i]
        return m * 1000.0

    def result(outcome, diag):
        apo, peri, e = apsides(r, vr, vt)
        return FlightResult(outcome, diag, t, apo, peri, e, peak_q, peak_g, peak_mach,
                            sum(fuel[stage_idx:]), s1_fuel_at_sep, inc, events, trace, s1_state)

    while t < max_time_s:
        alt = r - R_EARTH
        h_asl, rho, p_amb, a_snd = atmosphere(alt, port.elevation_m, disp.atm)
        v_wind = wind_speed(h_asl, live_wind_shear_ms, disp.wind)
        v_air_t = vt - v_rot * (r / R_EARTH) - v_wind
        v_air = math.hypot(vr, v_air_t)
        mach = v_air / a_snd
        q = 0.5 * rho * v_air * v_air
        st = vehicle.stages[stage_idx]
        loss = min(0.72, max(0.0, (p_amb / P0) * (0.045 + 0.0072 * st.eps)))
        eta_p = max(0.20, 1.0 - loss)
        isp_eff = st.isp_vac() * eta_p
        f_max_n = st.engines * st.f_vac_per_engine_kn * 1000.0 * eta_p * disp.thrust
        apo, peri, e = apsides(r, vr, vt)

        v_gnd_t = vt - v_rot * (r / R_EARTH)
        fpa_now = math.atan2(vr, v_air_t) if v_air > 15.0 else math.pi / 2
        aoa_now = min(math.pi, abs(math.radians(last_pitch) - fpa_now)) if v_air > 40.0 else 0.0
        # ASSUMPTION: heat_flux_wm2 reports the spec's unfaired ascent heating formula
        # (0 while the fairing is on); aoa_deg uses the previous step's commanded pitch.
        qdot_now = K_SG * math.sqrt(rho / 1.5) * v_air ** 3 if (rho > 0 and not fairing) else 0.0
        telem = _base_telem("ascent", t, r, th, vr, vt, v_rot, port, target_alt_m)
        telem.update({
            "v_air_ms": v_air, "wind_shear_ms": v_wind,
            "speed_ms": math.hypot(vr, vt),          # inertial during ascent (spec 2.1)
            "mach": mach, "dyn_pressure_pa": q,
            "max_q_limit_pa": max_q_limit, "aoa_deg": math.degrees(aoa_now), "atm_pressure_pa": p_amb,
            "heat_flux_wm2": qdot_now, "convective_heat_wm2": qdot_now, "radiative_heat_wm2": 0.0,
            "ablator_remaining_t": 0.0, "g_load": last_g, "mass_t": mass_kg() / 1000.0,
            "stage_idx": stage_idx, "stage_fuel_t": fuel[stage_idx],
            "engine_count": st.engines, "single_engine_thrust_kn": f_max_n / st.engines / 1000.0,
            "min_throttle": 0.32, "max_thrust_kn": f_max_n / 1000.0, "isp_eff_s": isp_eff,
            "nozzle_eps": st.eps, "fairing_attached": fairing,
        })
        try:
            cmd = step_fn(telem, mem) or {}
        except Exception as exc:  # the server reports these as script_error
            return result("script_error", f"T+{t:.1f}s {type(exc).__name__}: {exc}")

        throttle = float(cmd.get("throttle", 0.0))
        pitch_deg = max(-90.0, min(90.0, float(cmd.get("pitch_deg", 90.0))))
        last_pitch = pitch_deg
        active = int(cmd.get("active_engines", st.engines))
        active = max(1, min(st.engines, active))

        # Explicit SECO is the only way to finish (spec 4.3).
        if throttle < 0.01 and t > 0.0:
            if peri >= min_safe_peri and e < 0.22 and apo < 4.0 * goal_alt:
                events.append(f"T+{t:.1f}s SECO, orbit {peri/1000:.1f} x {apo/1000:.1f} km")
                return result("success", f"Orbit achieved at T+{t:.1f}s: {peri/1000:.1f} x {apo/1000:.1f} km")

        if cmd.get("fairing_jettison") and fairing:
            fairing = False
            if h_asl < ATM_TOP:
                max_q_limit = 14_000.0
            events.append(f"T+{t:.1f}s fairing jettison at {alt/1000:.1f} km (Q {q:.0f} Pa)")
        sep_now = False
        if cmd.get("stage_sep") and stage_idx < len(vehicle.stages) - 1:
            s1_fuel_at_sep = fuel[stage_idx]
            s1_state = (r, th, vr, vt)
            events.append(f"T+{t:.1f}s stage {stage_idx+1} separation, {fuel[stage_idx]:.1f} t left")
            stage_idx += 1
            st = vehicle.stages[stage_idx]
            sep_now = True
            # ASSUMPTION (conservative): the separation step is an unpowered 0.5 s coast;
            # the next stage lights on the following step.

        if fuel[stage_idx] <= 0.0 or throttle < 0.01 or sep_now:
            f_n = 0.0
        else:
            f_n = f_max_n * max(0.32, min(1.0, throttle)) * (active / st.engines)
        mdot = f_n / (isp_eff * G0) if f_n > 0 else 0.0

        pitch = math.radians(pitch_deg)
        fpa = math.atan2(vr, v_air_t) if v_air > 15.0 else math.pi / 2
        aoa = min(math.pi, abs(pitch - fpa)) if v_air > 40.0 else 0.0
        cd = drag_coeff(mach, fairing, vehicle.fairing_d_m, vehicle.fairing_l_m)
        a_ref = math.pi * (max(1.0, vehicle.fairing_d_m) / 2.0) ** 2 if fairing else 16.0
        cd_area = cd * a_ref
        m0 = mass_kg()

        # Envelope checks (spec 4.3)
        peak_q = max(peak_q, q)
        peak_mach = max(peak_mach, mach)
        if q > max_q_limit:
            return result("rud", f"T+{t:.1f}s Max-Q exceeded: {q:.0f} Pa > {max_q_limit:.0f} Pa")
        if q > 5000.0 and q * math.sin(aoa) > 0.30 * max_q_limit:
            return result("rud", f"T+{t:.1f}s aero load: Q*sin(aoa) {q*math.sin(aoa):.0f} Pa at aoa {math.degrees(aoa):.1f} deg")
        if not fairing and rho > 0:
            qdot = K_SG * math.sqrt(rho / 1.5) * v_air ** 3
            if qdot > 280_000.0:
                return result("rud", f"T+{t:.1f}s unfaired heating {qdot:.0f} W/m2")

        f_r = f_n * math.sin(pitch)
        f_t = f_n * math.cos(pitch)

        def deriv(rr, vvr, vvt, mm):
            vat = vvt - v_rot * (rr / R_EARTH) - v_wind
            va = math.hypot(vvr, vat)
            drag = 0.5 * rho * va * va * cd_area
            d_r = -drag * vvr / va if va > 1e-6 else 0.0
            d_t = -drag * vat / va if va > 1e-6 else 0.0
            a_r = (f_r + d_r) / mm - MU_EARTH / (rr * rr) + vvt * vvt / rr
            a_t = (f_t + d_t) / mm - (vvr * vvt) / rr
            return vvr, vvt / rr - v_rot / R_EARTH, a_r, a_t

        burn_dt = DT
        if mdot > 0 and mdot * DT > fuel[stage_idx] * 1000.0:
            burn_dt = fuel[stage_idx] * 1000.0 / mdot
        m_mid = m0 - mdot * burn_dt / 2
        m_end = m0 - mdot * burn_dt
        k1 = deriv(r, vr, vt, m0)
        k2 = deriv(r + 0.5 * DT * k1[0], vr + 0.5 * DT * k1[2], vt + 0.5 * DT * k1[3], m_mid)
        k3 = deriv(r + 0.5 * DT * k2[0], vr + 0.5 * DT * k2[2], vt + 0.5 * DT * k2[3], m_mid)
        k4 = deriv(r + DT * k3[0], vr + DT * k3[2], vt + DT * k3[3], m_end)

        # ASSUMPTION: axial load = (thrust - axial drag) / m / g0
        drag_now = 0.5 * rho * v_air * v_air * cd_area
        last_g = max(0.0, (f_n - drag_now * math.cos(aoa))) / m0 / G0
        peak_g = max(peak_g, last_g)
        if last_g > 13.0:
            return result("rud", f"T+{t:.1f}s axial load {last_g:.1f} g")

        r += DT / 6 * (k1[0] + 2 * k2[0] + 2 * k3[0] + k4[0])
        th += DT / 6 * (k1[1] + 2 * k2[1] + 2 * k3[1] + k4[1])
        vr += DT / 6 * (k1[2] + 2 * k2[2] + 2 * k3[2] + k4[2])
        vt += DT / 6 * (k1[3] + 2 * k2[3] + 2 * k3[3] + k4[3])
        fuel[stage_idx] = max(0.0, fuel[stage_idx] - mdot * burn_dt / 1000.0)
        t += DT

        if keep_trace:
            trace.append({"t": t, "alt_km": alt / 1000, "vr": vr, "vt": vt, "q": q, "mach": mach,
                          "pitch": pitch_deg, "throttle": throttle if f_n > 0 else 0.0,
                          "stage": stage_idx, "fuel_t": fuel[stage_idx], "g": last_g,
                          "apo_km": apo / 1000 if apo != math.inf else None, "peri_km": peri / 1000})

        if r < R_EARTH and t > 5.0:
            return result("crash", f"T+{t:.1f}s impact, {th*R_EARTH/1000:.0f} km downrange")
        if t > 5.0 and r < R_EARTH + 1.0 and vr <= 0 and f_n == 0:
            return result("crash", f"T+{t:.1f}s fell back on the pad")

    return result("no_orbit", f"No SECO inside {max_time_s:.0f} s")


# ---------------------------------------------------------------------------
# Booster recovery (spec 4.2 "Booster Recovery Drag", 4.3 "booster_landing")
# ---------------------------------------------------------------------------
BOOSTER_CD = 1.15
BOOSTER_Q_LIMIT = 72_000.0
BOOSTER_G_LIMIT = 14.5
BOOSTER_TD_SPEED = 3.5
RTLS_PAD_ERR = 1_500.0
ASDS_MIN_M, ASDS_MAX_M = 20_000.0, 680_000.0


@dataclass
class LandingResult:
    outcome: str                  # landed_asds | landed_rtls | rud | crash | timeout | script_error
    diagnostic: str
    t: float
    downrange_m: float
    td_speed_ms: float
    peak_q_pa: float
    peak_g: float
    fuel_left_t: float
    events: list[str] = field(default_factory=list)
    trace: list[dict] = field(default_factory=list)

    @property
    def landed(self) -> bool:
        return self.outcome.startswith("landed")


def fly_booster_landing(step_fn, vehicle: Vehicle, port: Spaceport, azimuth_deg: float = 90.0,
                        fuel_t: float = 30.0, state: tuple | None = None, seed: int | None = None,
                        max_time_s: float = 900.0, keep_trace: bool = False) -> LandingResult:
    """Fly Stage 1 alone. Default start = standalone stand state (spec flight-vm 4.1):
    62 km alt, 95 km downrange, v_r +380 m/s, v_t = v_rot + 1550 m/s.

    ASSUMPTION: the stand's standalone start fuel is not published; fuel_t is a sweep
    parameter (fuel_fraction would scale it on the server). ASSUMPTION: load = |thrust + drag| / m / g0.
    ASSUMPTION: touchdown is judged on the state at the end of the step where alt first <= 0.
    """
    disp = Dispersion.from_seed(seed)
    s1 = vehicle.stages[0]
    lat = math.radians(port.lat_deg)
    v_rot = EARTH_ROT_EQ * math.cos(lat) * math.sin(math.radians(azimuth_deg))
    if state is None:
        r, th, vr, vt = R_EARTH + 62_000.0, 95_000.0 / R_EARTH, 380.0, v_rot + 1550.0
    else:
        r, th, vr, vt = state
    fuel = fuel_t
    a_ref = min(28.0, max(7.0, 6.5 + 0.045 * s1.prop_t))
    mem: dict = {}
    events: list[str] = []
    trace: list[dict] = []
    peak_q = peak_g = 0.0
    last_g = 0.0
    t = 0.0

    def res(outcome, diag, td=0.0):
        return LandingResult(outcome, diag, t, th * R_EARTH, td, peak_q, peak_g, fuel, events, trace)

    while t < max_time_s:
        h_asl, rho, p_amb, a_snd = atmosphere(r - R_EARTH, port.elevation_m, disp.atm)
        v_gt = vt - v_rot * (r / R_EARTH)
        v_air = math.hypot(vr, v_gt)          # zero synoptic wind term for booster recovery
        q = 0.5 * rho * v_air * v_air
        loss = min(0.72, max(0.0, (p_amb / P0) * (0.045 + 0.0072 * s1.eps)))
        eta_p = max(0.20, 1.0 - loss)
        isp_eff = s1.isp_vac() * eta_p
        f_max_n = s1.engines * s1.f_vac_per_engine_kn * 1000.0 * eta_p * disp.thrust
        m0 = (s1.dry_mass_t() + fuel) * 1000.0
        qdot = K_SG * math.sqrt(rho / 2.0) * v_air ** 3 if rho > 0 else 0.0

        telem = _base_telem("booster_landing", t, r, th, vr, vt, v_rot, port, 0.0)
        telem.update({
            "v_air_ms": v_air, "wind_shear_ms": 0.0, "speed_ms": math.hypot(vr, v_gt),
            "mach": v_air / a_snd, "dyn_pressure_pa": q, "max_q_limit_pa": BOOSTER_Q_LIMIT,
            "aoa_deg": 0.0, "atm_pressure_pa": p_amb, "heat_flux_wm2": qdot,
            "convective_heat_wm2": qdot, "radiative_heat_wm2": 0.0, "ablator_remaining_t": 0.0,
            "g_load": last_g, "mass_t": m0 / 1000.0, "stage_idx": 0, "stage_fuel_t": fuel,
            "engine_count": s1.engines, "single_engine_thrust_kn": f_max_n / s1.engines / 1000.0,
            "min_throttle": 0.32, "max_thrust_kn": f_max_n / 1000.0, "isp_eff_s": isp_eff,
            "nozzle_eps": s1.eps, "fairing_attached": False,
            "max_touchdown_speed_ms": BOOSTER_TD_SPEED,
        })
        try:
            cmd = step_fn(telem, mem) or {}
        except Exception as exc:
            return res("script_error", f"T+{t:.1f}s {type(exc).__name__}: {exc}")
        throttle = float(cmd.get("throttle", 0.0))
        pitch = math.radians(max(-180.0, min(180.0, float(cmd.get("pitch_deg", 90.0)))))
        active = max(1, min(s1.engines, int(cmd.get("active_engines", s1.engines))))
        if fuel <= 0.0 or throttle < 0.01:
            f_n = 0.0
        else:
            f_n = f_max_n * max(0.32, min(1.0, throttle)) * (active / s1.engines)
        mdot = f_n / (isp_eff * G0) if f_n > 0 else 0.0
        f_r, f_t = f_n * math.sin(pitch), f_n * math.cos(pitch)

        peak_q = max(peak_q, q)
        if q > BOOSTER_Q_LIMIT:
            return res("rud", f"T+{t:.1f}s booster Q {q:.0f} Pa > 72 kPa")

        def deriv(rr, vvr, vvt, mm):
            vat = vvt - v_rot * (rr / R_EARTH)
            va = math.hypot(vvr, vat)
            drag = 0.5 * rho * va * va * BOOSTER_CD * a_ref
            d_r = -drag * vvr / va if va > 1e-6 else 0.0
            d_t = -drag * vat / va if va > 1e-6 else 0.0
            return (vvr, vvt / rr - v_rot / R_EARTH,
                    (f_r + d_r) / mm - MU_EARTH / (rr * rr) + vvt * vvt / rr,
                    (f_t + d_t) / mm - (vvr * vvt) / rr)

        drag_now = 0.5 * rho * v_air * v_air * BOOSTER_CD * a_ref
        dr_ = -drag_now * vr / v_air if v_air > 1e-6 else 0.0
        dt_ = -drag_now * v_gt / v_air if v_air > 1e-6 else 0.0
        last_g = math.hypot(f_r + dr_, f_t + dt_) / m0 / G0
        peak_g = max(peak_g, last_g)
        if last_g > BOOSTER_G_LIMIT:
            return res("rud", f"T+{t:.1f}s booster load {last_g:.1f} g")

        burn_dt = DT
        if mdot > 0 and mdot * DT > fuel * 1000.0:
            burn_dt = fuel * 1000.0 / mdot
        m_mid, m_end = m0 - mdot * burn_dt / 2, m0 - mdot * burn_dt
        k1 = deriv(r, vr, vt, m0)
        k2 = deriv(r + 0.5 * DT * k1[0], vr + 0.5 * DT * k1[2], vt + 0.5 * DT * k1[3], m_mid)
        k3 = deriv(r + 0.5 * DT * k2[0], vr + 0.5 * DT * k2[2], vt + 0.5 * DT * k2[3], m_mid)
        k4 = deriv(r + DT * k3[0], vr + DT * k3[2], vt + DT * k3[3], m_end)
        r += DT / 6 * (k1[0] + 2 * k2[0] + 2 * k3[0] + k4[0])
        th += DT / 6 * (k1[1] + 2 * k2[1] + 2 * k3[1] + k4[1])
        vr += DT / 6 * (k1[2] + 2 * k2[2] + 2 * k3[2] + k4[2])
        vt += DT / 6 * (k1[3] + 2 * k2[3] + 2 * k3[3] + k4[3])
        fuel = max(0.0, fuel - mdot * burn_dt / 1000.0)
        t += DT
        if keep_trace:
            trace.append({"t": t, "alt": r - R_EARTH, "vr": vr, "vgt": vt - v_rot * r / R_EARTH,
                          "q": q, "g": last_g, "thr": throttle if f_n > 0 else 0.0,
                          "eng": active, "pitch": math.degrees(pitch), "fuel": fuel})

        if r <= R_EARTH:
            v_s = math.hypot(vr, vt - v_rot * (r / R_EARTH))
            dr_m = th * R_EARTH
            if v_s > BOOSTER_TD_SPEED:
                return res("crash", f"T+{t:.1f}s touchdown at {v_s:.1f} m/s, {dr_m/1000:.1f} km", v_s)
            if abs(dr_m) <= RTLS_PAD_ERR:
                return res("landed_rtls", f"RTLS at {v_s:.2f} m/s, pad error {abs(dr_m):.0f} m", v_s)
            if ASDS_MIN_M <= dr_m <= ASDS_MAX_M:
                return res("landed_asds", f"ASDS at {v_s:.2f} m/s, {dr_m/1000:.1f} km downrange", v_s)
            return res("crash", f"T+{t:.1f}s soft touchdown outside RTLS/ASDS zones at {dr_m/1000:.1f} km", v_s)
    return res("timeout", f"still airborne at {max_time_s:.0f} s")
