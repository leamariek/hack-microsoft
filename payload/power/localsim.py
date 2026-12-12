"""Local surrogate (no test stand): runs step_site_power_v1.py against the physics.md bus model for the 2T 1R satellite.
Energy beamed per tick = sum(420 kW * duty) * 8.64 h * coupling * sunlit. Bus: Stefan-Boltzmann rejection with louver, MLI leak."""
import json, math, sys
sys.path.insert(0, '/home/lea/hack_microsoft/payload/power')
from thermal import OPTS, rej
SRC = open('/home/lea/hack_microsoft/payload/power/step_site_power_v1.py').read()
def clamp(x, lo, hi): return max(lo, min(hi, x))
ns = {'clamp': clamp, 'max': max, 'min': min, 'abs': abs}
exec(SRC, ns)
step_site = ns['step_site']
OPT = [o for o in OPTS if o['name'].startswith('2T 1R')][0]
MASS, CAP, HEAT_FULL = OPT['mass_t'], OPT['reject_cap_kw'], OPT['heat_kw']
def run(label, ticks=72, sun=0.66, coupling=0.62, Ts_sun=245.0, heat_mult=1.0, loopA_fail_from=None, cme_at=None, risk=24.0, start_T=290.0):
    mem, T, bat = {}, start_T, 170.0
    mwh = 0.0; maxT = 0.0; minDuty = 1.0; overheat = 0; evade = 0; duties = []
    for t in range(ticks):
        telem = dict(tick=t, bus_temp_k=T, battery_kwh=bat, battery_cap_kwh=170.0, collision_risk_pct=risk,
                     loop_a_kpa=(60.0 if (loopA_fail_from is not None and t >= loopA_fail_from) else 240.0), loop_b_kpa=240.0,
                     flare_active=False, cme_eta_ticks=(max(0, cme_at - t) if cme_at is not None and t <= cme_at else 0),
                     health=1.0, solar_gen_kw=840 * sun)
        cmd = step_site(telem, mem)
        duty = cmd['duty_cycle']
        # coolant loop A failed and not selected: half the radiator capacity is lost (surrogate of the stand's loop leak)
        cap = CAP * (0.5 if (loopA_fail_from is not None and t >= loopA_fail_from and cmd.get('coolant_loop') in ('loop_a',)) else 1.0)
        heat = (HEAT_FULL - 3.0) * duty * sun * heat_mult + 3.0 * 1.0 + (0.0)
        Ts = sun * Ts_sun + (1 - sun) * 195.0
        for _ in range(8):
            T += (heat - rej(cap, MASS, T, Ts, 210.0)) / 400.0 * 0.5   # thermal mass surrogate, 8 substeps
        mwh += 840 * duty * 8.64 / 1000 * coupling * sun
        maxT = max(maxT, T); minDuty = min(minDuty, duty); duties.append(duty)
        overheat += T > 345.0; evade += bool(cmd.get('evade_conjunction'))
    return dict(case=label, ticks=ticks, mwh_per_tick=round(mwh / ticks, 3), max_bus_k=round(maxT, 1), final_bus_k=round(T, 1),
                min_duty=round(minDuty, 2), mean_duty=round(sum(duties) / len(duties), 3), overheat_ticks=overheat, evade_ticks=evade)
if __name__ == '__main__':
    rows = [run('nominal leo_return'), run('hot sink 265 K, heat +20%', Ts_sun=265.0, heat_mult=1.2),
            run('loop A fails at tick 10', loopA_fail_from=10), run('CME at tick 30', cme_at=30),
            run('radiator derated 50% (one loop, hot)', Ts_sun=265.0, heat_mult=1.5, loopA_fail_from=0),
            run('cold start 230 K', start_T=230.0),
            run('stress: heat x3.5, hot sink, one loop', Ts_sun=265.0, heat_mult=3.5, loopA_fail_from=0)]
    for r in rows: print(r)
    json.dump(rows, open('/home/lea/hack_microsoft/payload/power/localsim.json', 'w'), indent=1)
