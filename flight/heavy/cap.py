"""capacity(spec): tune ascent program and find the payload that leaves MARGIN t of Stage 2 fuel (min over scenarios)."""
import sys, json, time, math
from multiprocessing import Pool
import vehicle, optim

FUEL_PRICE = {"hydrolox": 0.857 * 158 + 0.143 * 622, "methalox": 0.78 * 158 + 0.22 * 340, "kerolox": 0.72 * 158 + 0.28 * 330}

def tp_for(spec):
    tw = vehicle.configure(spec)
    s1 = tw.STAGES[0]
    F = s1["n"] * s1["f"]
    isp = tw.isp_vac(s1) * 0.93
    t1 = s1["fuel"] / (F / (isp * 9.80665))
    return [8.0] + [8.0 + (t1 * 1.1 - 8.0) * u for u in (0.07, 0.18, 0.3, 0.42, 0.54, 0.66, 0.78, 0.89, 1.0)], t1

X0 = [88.0, 84, 76, 66, 55, 45, 36, 28, 20, 190, 3.0, 589]

def capacity(spec, pool, p0=55.0, margin=8.0, x0=None, gens=30, iters=3, extra=None):
    extra = extra or {}
    tp, t1 = tp_for(spec)
    x = x0 or X0
    p = p0
    hist = []
    for it in range(iters):
        x, b = optim.es(spec, tp, p, x, extra, gens=gens, pop=48, seed=it + 1, pool=pool)
        hist.append((round(p, 1), round(b, 2)))
        if b < -50:
            p = p * 0.8
            continue
        # fuel to payload: ~1.0 t of Stage 2 leftover buys about 0.5 t payload (refined by iteration)
        p = p + (b - margin) * 0.5
    return p, x, b, tp, hist

def fuel_cost(spec):
    s = vehicle.stages_of(spec)
    return sum(st["fuel"] * FUEL_PRICE[st["prop"]] for st in s)

if __name__ == "__main__":
    with Pool(24) as pool:
        for name, spec in [("base_hyd", vehicle.make_spec(650, 33, 26000/33, 30, 320, 6, 1500, 120)),
                           ("base_meth", vehicle.make_spec(650, 33, 26000/33, 30, 320, 6, 1500, 120, s1prop="methalox"))]:
            t = time.time()
            p, x, b, tp, hist = capacity(spec, pool)
            c = vehicle.cost_proxy(spec) + fuel_cost(spec)
            print(name, round(p, 1), round(b, 2), hist, "cost/t", round(c / p), "dry", round(vehicle.dry_total(spec), 1), round(time.time() - t), flush=True)
