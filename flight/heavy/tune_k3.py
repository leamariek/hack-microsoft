"""Evolution-strategy tuner for ascent_k3 on the N-stage twin (k3.py vehicle). Writes the tuned constants to k3_tuned.json.
Usage: python3 tune_k3.py [gens]"""
import json, math, os, random, sys
from multiprocessing import Pool
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import k3, run_cfg

TEMPLATE = os.path.join(HERE, "ascent_k3_template.py")
SCEN = [(None, 6.04), (11, 32.0), (12, 52.0), (13, 0.0), (14, 17.8), (15, 52.0), (16, 6.04), (17, 32.0), (18, 17.8), (19, 52.0), (22, 52.0), (42, 32.0), (2, 52.0), (8, 52.0)]
NP = 9


def tp_for():
    tw = k3.configure()
    s1 = tw.STAGES[0]
    t1 = s1["fuel"] / (s1["n"] * s1["f"] / (tw.isp_vac(s1) * 0.93 * 9.80665))
    return [8.0] + [8.0 + (t1 * 1.1 - 8.0) * u for u in (0.07, 0.18, 0.3, 0.42, 0.54, 0.66, 0.78, 0.89, 1.0)]


def consts(x, tp):
    return dict(TP=tp, PV=[90.0] + [round(v, 4) for v in x[:NP]], SEPFUEL=0.5, QT=0.7, G1MAX=6.0, G2MAX=4.0, NST=3, AOAK=0.6,
                HT=round(x[NP] * 1e3, 1), PERI_CUT=185000.0, APO_MAX=800000.0, AB=round(x[NP + 1], 4), VRMAX=round(x[NP + 2], 2))


def run(x, tp, seed, shear):
    tw = k3.configure()
    f = run_cfg.make(TEMPLATE, **consts(x, tp))
    return tw.simulate(f, payload=k3.PAYLOAD_T, az=k3.AZIMUTH, seed=seed, live_shear=shear, tmax=1500.0)


def score(r):
    if r["outcome"] != "success":
        if "peri" in r:
            return -100 + max(-6000, min(r["peri"] / 1000, 190)) / 10 - min(max(0, r["apo"] / 1000 - 800), 20000) / 500
        return -300 + min(r.get("t", 0.0), 400.0) / 10.0
    if r["stage"] != 2:
        return -50
    pen = max(0.0, r["peak_q"] - 32000) / 500
    return r["leftover_t"] - pen


def one(a):
    x, tp, sc = a
    return score(run(x, tp, *sc))


def evaluate(pool, x, tp):
    return min(pool.map(one, [(x, tp, s) for s in SCEN]))


def clampx(x):
    y = list(x)
    for j in range(NP):
        y[j] = min(90.0, max(-10.0, y[j]))
    y[NP] = min(300.0, max(170.0, y[NP])); y[NP + 1] = max(0.3, y[NP + 1]); y[NP + 2] = min(900.0, max(100.0, y[NP + 2]))
    return y


if __name__ == "__main__":
    gens = int(sys.argv[1]) if len(sys.argv) > 1 else 40
    tp = tp_for()
    out = os.path.join(HERE, "k3_tuned.json")
    x = json.load(open(out))["x"] if os.path.exists(out) else [86.0, 80, 72, 62, 52, 43, 35, 28, 22, 190, 3.0, 700]
    scale = [1.5] * NP + [8.0, 0.25, 25.0]
    rng = random.Random(7)
    with Pool(min(24, os.cpu_count())) as pool:
        bv = evaluate(pool, x, tp)
        print("start", round(bv, 3), flush=True)
        for g in range(gens):
            cands = []
            for _ in range(32):
                y = list(x)
                for _ in range(rng.choice((1, 2, 3, 4))):
                    j = rng.randrange(len(y)); y[j] += rng.gauss(0, scale[j] * (0.5 if g > gens // 2 else 1.0))
                cands.append(clampx(y))
            jobs = [(c, tp, s) for c in cands for s in SCEN]
            vals = pool.map(one, jobs)
            per = [min(vals[i * len(SCEN):(i + 1) * len(SCEN)]) for i in range(len(cands))]
            i = max(range(len(per)), key=lambda k: per[k])
            if per[i] > bv:
                x, bv = cands[i], per[i]
                json.dump(dict(x=x, tp=tp, worst_leftover_t=bv), open(out, "w"))
            print("gen", g, round(bv, 3), flush=True)
    json.dump(dict(x=x, tp=tp, worst_leftover_t=bv), open(out, "w"))
