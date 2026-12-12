"""Grid search over (depart_tick, tof_hours) with local refinement."""
import math

from .catalog import load
from .kepler import HOURS_PER_TICK
from .transfer import characteristic_tof_hours, transfer_cost

TOF_MIN, TOF_MAX = 1.0, 200000.0


def tof_grid(th, n=36, lo=0.25, hi=2.5):
    """Log-spaced TOFs around the Hohmann time th (hours), clamped to the server range."""
    a, b = math.log(max(TOF_MIN, th * lo)), math.log(min(TOF_MAX, max(th * hi, TOF_MIN * 2)))
    return [math.exp(a + (b - a) * i / (n - 1)) for i in range(n)]


def search(origin, dest, tick, window_ticks=400, tick_step=None, n_tof=36, cat=None,
           isp=None, mass_t=None, dv_budget=None, top=5, refine=True):
    """Returns dict(best=[...top by dv_total], fastest=option or None, evaluated=int)."""
    cat = cat or load()
    th, frame = characteristic_tof_hours(cat, origin, dest, tick * HOURS_PER_TICK)
    if tick_step is None:
        tick_step = max(1, window_ticks // 100)
    tofs = tof_grid(th, n_tof)
    res = []
    for dt in range(0, window_ticks + 1, tick_step):
        for tof in tofs:
            r = transfer_cost(origin, dest, tick + dt, tof, cat)
            if r:
                res.append(r)
    n_eval = len(res)
    if not res:
        return dict(best=[], fastest=None, evaluated=0, frame=frame, hohmann_tof_h=th)
    res.sort(key=lambda r: r["dv_total"])
    # refine the top candidates: neighbouring ticks (step 1) and finer tof
    if refine:
        seeds = []
        for r in res:
            if all(abs(r["depart_tick"] - s["depart_tick"]) > tick_step for s in seeds):
                seeds.append(r)
            if len(seeds) >= max(top, 5):
                break
        extra = []
        for s in seeds:
            for dtk in range(-tick_step, tick_step + 1):
                dk = s["depart_tick"] + dtk
                if dk < tick or dk > tick + window_ticks:
                    continue
                for f in (0.85, 0.9, 0.95, 0.975, 1.0, 1.025, 1.05, 1.1, 1.15):
                    tof = min(TOF_MAX, max(TOF_MIN, s["tof_hours"] * f))
                    r = transfer_cost(origin, dest, dk, tof, cat)
                    if r:
                        extra.append(r)
        res.extend(extra)
        n_eval += len(extra)
        res.sort(key=lambda r: r["dv_total"])
    best, seen = [], []
    for r in res:
        if any(abs(r["depart_tick"] - s) <= max(2, tick_step) for s in seen):
            continue
        seen.append(r["depart_tick"])
        best.append(r)
        if len(best) >= top:
            break
    fastest = None
    if dv_budget is not None:
        ok = [r for r in res if r["dv_total"] <= dv_budget]
        if ok:
            fastest = min(ok, key=lambda r: r["arrive_sim_hours"])
    if isp and mass_t:
        from .transfer import tsiolkovsky_prop
        for r in best + ([fastest] if fastest else []):
            r["prop_t"] = tsiolkovsky_prop(r["dv_total"], isp, mass_t)
            r["final_mass_t"] = mass_t - r["prop_t"]
    return dict(best=best, fastest=fastest, evaluated=n_eval, frame=frame, hohmann_tof_h=th)
