"""Evolution-strategy tuner for the heavy ascent program in the twin. Usage: see main()."""
import sys, json, random, math, os
from multiprocessing import Pool
import vehicle, run_cfg

SCEN = [(None, 6.04), (11, 32.0), (12, 52.0), (13, 0.0), (14, 32.0), (15, 52.0), (16, 6.04), (17, 32.0)]
NP = 9  # free PV knots after the first (90 deg)

def prog(x, tp, extra):
    pv = [90.0] + list(x[:NP])
    return run_cfg.make(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'ascent_template.py'), TP=tp, PV=pv,
                        SEPFUEL=extra.get("sepfuel", 0.5), QT=extra.get("qt", 0.7), G1MAX=extra.get("g1", 6.0), G2MAX=extra.get("g2", 4.0),
                        HT=x[NP] * 1e3, PERI_CUT=185000.0, APO_MAX=800000.0, AB=x[NP + 1], VRMAX=x[NP + 2])

def score_one(args):
    spec, x, tp, payload, extra, scen = args
    tw = vehicle.configure(spec)
    f = prog(x, tp, extra)
    r = tw.simulate(f, payload=payload, seed=scen[0], live_shear=scen[1])
    if r["outcome"] != "success":
        if "peri" in r:
            return -100 + max(-6000, min(r["peri"] / 1000, 190)) / 10 - min(max(0, r["apo"] / 1000 - 800), 20000) / 500, r
        return -200, r
    pen = 0.0
    if r["peak_q"] > 44000: pen += (r["peak_q"] - 44000) / 1000
    return r["s2_fuel"] - pen, r

def evaluate(spec, x, tp, payload, extra, pool=None, scen=SCEN):
    jobs = [(spec, x, tp, payload, extra, s) for s in scen]
    res = pool.map(score_one, jobs) if pool else [score_one(j) for j in jobs]
    return min(r[0] for r in res), res

def clampx(x):
    y = list(x)
    for j in range(NP): y[j] = min(90.0, max(-10.0, y[j]))
    y[NP] = min(300.0, max(170.0, y[NP])); y[NP + 1] = max(0.3, y[NP + 1]); y[NP + 2] = min(700.0, max(100.0, y[NP + 2]))
    return y

def es(spec, tp, payload, x0, extra, gens=60, pop=48, seed=1, pool=None, sig=None):
    rng = random.Random(seed)
    scale = sig or [1.5] * NP + [8.0, 0.25, 25.0]
    best, bv = list(x0), evaluate(spec, x0, tp, payload, extra, pool)[0]
    for g in range(gens):
        cands = []
        for _ in range(pop):
            y = list(best)
            for _ in range(rng.choice((1, 2, 3, 4))):
                j = rng.randrange(len(y)); y[j] += rng.gauss(0, scale[j] * (0.5 if g > gens // 2 else 1.0))
            cands.append(clampx(y))
        vals = pool.map(score_cand, [(spec, c, tp, payload, extra) for c in cands])
        i = max(range(len(vals)), key=lambda k: vals[k])
        if vals[i] > bv: best, bv = cands[i], vals[i]
    return best, bv

def score_cand(a):
    spec, c, tp, payload, extra = a
    return evaluate(spec, c, tp, payload, extra)[0]

if __name__ == "__main__":
    pass
