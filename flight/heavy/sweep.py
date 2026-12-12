import sys, json, time
from multiprocessing import Pool
import vehicle, cap, optim

def mk(v):
    n1 = max(6, int(math.ceil(v["F1"] / 4800.0))); n2 = max(2, int(math.ceil(v["F2"] / 4800.0)))
    return vehicle.make_spec(v["m1"], n1, v["F1"] / n1, v["e1"], v["m2"], n2, v["F2"] / n2, v["e2"], fd=v["fd"], fl=v["fl"])
import math
base = dict(m1=650, F1=26000, e1=30, m2=320, F2=9000, e2=120, fd=6.0, fl=16.0)
steps = dict(m1=[-60, 0], F1=[-4000, -2000], e1=[-12, 12], m2=[-60, 0], F2=[-3000, 3000], e2=[0, -30], fd=[-1.0, 1.0], fl=[0])
rng = {"m1": (300, 650), "F1": (6000, 26000), "e1": (8, 90), "m2": (60, 320), "F2": (1000, 12000), "e2": (8, 120), "fd": (4.0, 9.0), "fl": (10, 30)}
results = {}
def ev(pool, v, x0=None):
    key = json.dumps(v, sort_keys=True)
    if key in results: return results[key]
    spec = mk(v)
    p, x, b, tp, hist = cap.capacity(spec, pool, x0=x0, gens=20, iters=4)
    p = min(p, 80.0) if False else p
    c = vehicle.cost_proxy(spec) + cap.fuel_cost(spec)
    results[key] = (c / p, p, c, x, b)
    print(json.dumps(v), "cap %.1f  cost/t %.0f  margin %.1f" % (p, c / p, b), flush=True)
    return results[key]

if __name__ == "__main__":
    with Pool(24) as pool:
        cur = dict(base); best = ev(pool, cur)
        for sweep in range(3):
            improved = False
            for k in ("m1", "F1", "e1", "F2", "m2", "e2", "fd"):
                for d in steps[k]:
                    if d == 0: continue
                    cand = dict(cur)
                    cand[k] = min(rng[k][1], max(rng[k][0], cur[k] + d))
                    if cand[k] == cur[k]: continue
                    r = ev(pool, cand, x0=best[3])
                    if r[0] < best[0]:
                        best, cur, improved = r, cand, True
                        print("  NEW BEST", json.dumps(cur), round(r[0]), flush=True)
            if not improved: break
        print("FINAL", json.dumps(cur), best[:3], json.dumps([round(v, 2) for v in best[3]]))
