"""(N-stage generalisation of twin_h.py: any number of stages, separation from every stage but the last) Local RK4 twin of the ascent flight engine (physics.md section 4), Starter Lifter, Spaceport America.

Run a program: python3 twin.py [program.py] [--seed N]. Unmodelled by the spec (assumed here, to be
calibrated against the stand): stage_sep drops Stage 1 dry mass plus remaining fuel instantly and the
Stage 2 engines take over on the same step; fairing_jettison drops the fairing mass instantly.
"""
import math, sys, json, random, importlib.util

MU = 3.986004418e14
RB = 6371000.0
G0 = 9.80665
LAT = 32.99
ELEV = 1401.0
ATM_TOP = 110000.0
RHO0, P0, HS, TEMP0 = 1.225, 101325.0, 8400.0, 288.0
KSG = 1.7415e-4
DT = 0.5

ISP_BASE = {"kerolox": 342.0, "methalox": 378.0, "hydrolox": 455.0}
STAGES = [
    dict(name="S1", prop="methalox", fuel=410.0, dry=31.62721739130435, n=9, f=890.0, eps=16.0),
    dict(name="S2", prop="hydrolox", fuel=110.0, dry=9.988695652173911, n=2, f=580.0, eps=78.0),
]
BP_DRY = 47.443297658862875  # whole vehicle dry (stages + fairing + frame)
FAIRING_T = 1.6153846153846154
FAIRING_D, FAIRING_L, MAXQ = 4.8, 12.5, 54000.0


def isp_vac(st):
    en = min(1.0, max(0.0, math.log(st["eps"] / 8.0) / math.log(15.0)))
    return ISP_BASE[st["prop"]] * (0.91 + 0.13 * en)


def atmosphere(alt, atm_disp=1.0):
    h = max(0.0, alt) + ELEV
    if h >= ATM_TOP:
        return 0.0, 0.0, 300.0
    heff = (1.04 if h < 12000.0 else 0.90) * HS
    tau = min(1.0, max(0.0, (ATM_TOP - h) / 6000.0))
    rho = RHO0 * math.exp(-h / heff) * tau * atm_disp
    p = P0 * math.exp(-h / heff) * tau * atm_disp
    T = max(190.0, TEMP0 - 0.0055 * min(h, 12000.0))
    return rho, p, max(180.0, math.sqrt(401.8 * T))


def wind(alt, live_shear, wind_disp):
    h = max(0.0, alt) + ELEV
    z = (h - 11500.0) / 4200.0
    if live_shear != 0.0:
        sign = -1.0 if wind_disp < -0.15 else 1.0
        fade = min(1.0, max(0.0, (ATM_TOP - h) / 35000.0))
        return sign * live_shear * (0.32 + 0.68 * math.exp(-0.5 * z * z)) * fade * (1.0 + 0.10 * wind_disp)
    return wind_disp * 26.0 * math.exp(-0.5 * z * z)


def orbit(r, vr, vt):
    E = 0.5 * (vr * vr + vt * vt) - MU / r
    h = r * vt
    e = math.sqrt(max(0.0, 1.0 + 2.0 * E * h * h / (MU * MU)))
    if E < 0:
        a = -MU / (2 * E)
        return a * (1 + e) - RB, a * (1 - e) - RB, e
    return 1e12, -RB, e


def simulate(step, payload=13.5, az=47.7, seed=None, live_shear=None, target_alt=None, tmax=900.0, verbose=False):
    rng = random.Random(seed)
    if seed is None:
        atm_d = thr_d = 1.0
        wind_d = 0.0
    else:
        atm_d = rng.uniform(0.985, 1.015)
        thr_d = rng.uniform(0.990, 1.010)
        wind_d = rng.uniform(-1.0, 1.0)
    if live_shear is None:
        live_shear = 0.0
    vrot = 465.1 * math.cos(math.radians(LAT))
    v_rot0 = vrot * math.sin(math.radians(az))  # tangential assist along azimuth
    r, th, vr, vt = RB, 0.0, 0.0, v_rot0
    fuel = [s["fuel"] for s in STAGES]
    stage = 0
    fairing = True
    m_total = BP_DRY + sum(fuel) + payload
    mass = m_total
    # dry mass bookkeeping: dropping S1 removes its dry mass + remaining fuel
    t = 0.0
    mem = {}
    peak_q = peak_g = peak_m = 0.0
    events = []
    tgt = target_alt if target_alt is not None else 400000.0
    out = None
    seco = False
    seps = []
    last = len(STAGES) - 1
    while t < tmax:
        alt = r - RB
        st = STAGES[stage]
        rho, p, asnd = atmosphere(alt, atm_d)
        vw = wind(alt, live_shear, wind_d)
        vair_t = vt - v_rot0 * (r / RB) - vw
        vair = math.hypot(vr, vair_t)
        q = 0.5 * rho * vair * vair
        mach = vair / asnd
        telem = dict(
            phase="ascent", body_id="earth", t=t, alt_m=alt, r_m=r, body_radius_m=RB, body_mu_m3_s2=MU,
            local_g_ms2=MU / (r * r), body_g_ms2=G0, rot_vel_ms=vrot, target_alt_m=tgt, downrange_m=th * RB,
            v_radial_ms=vr, v_tangential_ms=vt, v_air_ms=vair, wind_shear_ms=live_shear, speed_ms=math.hypot(vr, vt),
            orbital_speed_ms=math.hypot(vr, vt), mach=mach, dyn_pressure_pa=q, max_q_limit_pa=MAXQ,
            atm_pressure_pa=p, g_load=0.0, mass_t=mass, stage_idx=stage, stage_fuel_t=fuel[stage],
            engine_count=st["n"], single_engine_thrust_kn=st["f"], min_throttle=0.32,
            max_thrust_kn=st["n"] * st["f"], nozzle_eps=st["eps"], fairing_attached=fairing,
            isp_eff_s=isp_vac(st) * max(0.20, 1.0 - min(0.72, max(0.0, (p / 101325.0) * (0.045 + 0.0072 * st["eps"])))),
        )
        cmd = step(telem, mem)
        thr = cmd.get("throttle", 0.0)
        if thr != 0.0 and not (0.32 <= thr <= 1.0):
            raise ValueError("bad throttle %r" % thr)
        pitch = max(-90.0, min(90.0, cmd.get("pitch_deg", 90.0)))
        if cmd.get("fairing_jettison") and fairing:
            fairing = False
            mass -= FAIRING_T
            events.append("T+%.1f fairing jettison alt %.1f km" % (t, alt / 1000))
            if q > 0 and alt < ATM_TOP:
                pass
        if cmd.get("stage_sep") and stage < len(STAGES) - 1:
            events.append("T+%.1f stage %d sep alt %.1f km v_r %.0f v_t %.0f fuel %.1f t" % (t, stage + 1, alt / 1000, vr, vt - v_rot0, fuel[stage]))
            mass -= STAGES[stage]["dry"] + fuel[stage]
            seps.append(dict(t=t, stage=stage, fuel=fuel[stage], alt=alt, vr=vr, vt=vt, q=q))
            fuel[stage] = 0.0
            stage += 1
            st = STAGES[stage]
        act = cmd.get("active_engines", st["n"])
        if thr > 0.0 and fuel[stage] <= 0.0:
            thr = 0.0
        # RK4 over dt, controls held
        pr = math.radians(pitch)
        ive = isp_vac(st)
        loss = min(0.72, max(0.0, (p / 101325.0) * (0.045 + 0.0072 * st["eps"])))
        eta = max(0.20, 1.0 - loss)

        def deriv(s):
            rr, tt, vrr, vtt, mm = s
            hh = rr - RB
            rho_, p_, a_ = atmosphere(hh, atm_d)
            vw_ = wind(hh, live_shear, wind_d)
            vat = vtt - v_rot0 * (rr / RB) - vw_
            va = math.hypot(vrr, vat)
            eta_ = max(0.20, 1.0 - min(0.72, max(0.0, (p_ / 101325.0) * (0.045 + 0.0072 * st["eps"]))))
            if thr > 0.0:
                F = st["n"] * st["f"] * 1000.0 * eta_ * thr_d * min(1.0, max(0.32, thr)) * (act / st["n"])
                mdot = F / (ive * eta_ * G0) / 1000.0  # t/s
            else:
                F = 0.0
                mdot = 0.0
            D = 0.0
            if rho_ > 0 and va > 0:
                A = math.pi * (max(1.0, FAIRING_D) / 2) ** 2
                f = min(12.0, max(1.5, FAIRING_L / FAIRING_D))
                cdb = min(0.34, max(0.14, 0.34 / math.sqrt(f)))
                M = va / a_
                cdt = 0.28 * math.exp(-(((M - 1.05) / 0.32) ** 2))
                cds = 0.13 / math.sqrt(max(0.3, M * M - 0.85)) if M > 1.25 else 0.0
                cd = (cdb + cdt + cds) * (1.0 if fairing else 2.75)
                D = 0.5 * rho_ * va * va * cd * A
            m_kg = mm * 1000.0
            # drag opposes air-relative velocity
            if va > 1e-6:
                Dr = -D * vrr / va
                Dt = -D * vat / va
            else:
                Dr = Dt = 0.0
            Fr = F * math.sin(pr)
            Ft = F * math.cos(pr)
            dvr = (Fr + Dr) / m_kg - MU / (rr * rr) + vtt * vtt / rr
            dvt = (Ft + Dt) / m_kg - vrr * vtt / rr
            dth = vtt / rr - v_rot0 / RB
            return [vrr, dth, dvr, dvt, -mdot]

        s0 = [r, th, vr, vt, mass]
        k1 = deriv(s0)
        k2 = deriv([s0[i] + 0.5 * DT * k1[i] for i in range(5)])
        k3 = deriv([s0[i] + 0.5 * DT * k2[i] for i in range(5)])
        k4 = deriv([s0[i] + DT * k3[i] for i in range(5)])
        s1 = [s0[i] + DT / 6 * (k1[i] + 2 * k2[i] + 2 * k3[i] + k4[i]) for i in range(5)]
        used = s0[4] - s1[4]
        if thr > 0.0:
            if used > fuel[stage]:
                s1[4] = s0[4] - fuel[stage]
                used = fuel[stage]
            fuel[stage] -= used
        else:
            s1[4] = s0[4]
        # axial load estimate
        Fnow = (st["n"] * st["f"] * eta * thr_d * (min(1.0, max(0.32, thr)) if thr > 0 else 0.0) * (act / st["n"])) if thr > 0 else 0.0
        gl = Fnow / (mass * G0)
        peak_g = max(peak_g, gl)
        peak_q = max(peak_q, q)
        peak_m = max(peak_m, mach)
        # RUD checks
        fpa = math.atan2(vr, vair_t) if vair > 15.0 else math.pi / 2
        aoa = min(math.pi, abs(pr - fpa)) if vair > 40.0 else 0.0
        limit = MAXQ if fairing else 14000.0
        if q > limit:
            return dict(outcome="rud_maxq", t=t, q=q, events=events, peak_q=peak_q)
        if q > 5000.0 and q * math.sin(aoa) > 0.30 * MAXQ:
            return dict(outcome="rud_aoa", t=t, q=q, aoa=math.degrees(aoa), events=events, peak_q=peak_q)
        if gl > 13.0:
            return dict(outcome="rud_g", t=t, events=events)
        if alt < -1.0 and t > 5:
            return dict(outcome="crash", t=t, events=events, peak_q=peak_q)
        r, th, vr, vt, mass = s1
        t += DT
        if thr == 0.0 and t > 5 and stage >= 1:
            apo, peri, e = orbit(r, vr, vt)
            tal = max(tgt, ATM_TOP + 35000.0)
            if peri >= ATM_TOP + 35000.0 and e < 0.22 and apo < 4 * tal:
                left = sum(fuel[stage:])
                out = dict(outcome="success", t=t, apo=apo, peri=peri, e=e, stage=stage, leftover_t=left, s2_fuel=left,
                           mass_orbit_t=mass, peak_q=peak_q, peak_g=peak_g, events=events, seps=seps)
                return out
            if thr == 0.0 and t > 60 and alt > 100000 and cmd.get("_seco_seen") is None and seco is False:
                pass
        if cmd.get("throttle", 1.0) == 0.0 and stage >= 1 and t > 5:
            apo, peri, e = orbit(r, vr, vt)
            return dict(outcome="seco_bad_orbit", t=t, apo=apo, peri=peri, e=e, events=events, stage=stage, s2_fuel=fuel[stage])
        if stage == last and fuel[last] <= 0.0:
            apo, peri, e = orbit(r, vr, vt)
            return dict(outcome="out_of_fuel", t=t, apo=apo, peri=peri, e=e, events=events)
    return dict(outcome="timeout", t=t, events=events)


def load(path):
    spec = importlib.util.spec_from_file_location("prog", path)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m.step


if __name__ == "__main__":
    path = sys.argv[1] if len(sys.argv) > 1 else "ascent_v1.py"
    seed = None
    if "--seed" in sys.argv:
        seed = int(sys.argv[sys.argv.index("--seed") + 1])
    print(json.dumps(simulate(load(path), seed=seed), indent=1, default=str))
