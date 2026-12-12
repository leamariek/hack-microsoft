"""50-seed dispersion sweep of a program on the k3 vehicle in the N-stage twin, across live wind-shear cases.
Writes the evidence JSON that agents/swarm/stand.py checks. Usage: python3 sweep_k3.py PROGRAM OUT.json"""
import hashlib, json, os, sys
from multiprocessing import Pool
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import k3, run_cfg, twin_n

SHEARS = (0.0, 6.04, 17.8, 32.0, 52.0)
SEEDS = list(range(1, 51))


def one(a):
    path, seed, shear = a
    tw = k3.configure()
    r = tw.simulate(run_cfg.make(path), payload=k3.PAYLOAD_T, az=k3.AZIMUTH, seed=seed, live_shear=shear, tmax=1500.0)
    ok = r["outcome"] == "success" and r.get("stage") == len(tw.STAGES) - 1
    return dict(seed=seed, shear=shear, ok=ok, outcome=r["outcome"], leftover_t=round(r.get("leftover_t", 0.0), 3),
                mass_orbit_t=round(r.get("mass_orbit_t", 0.0), 3), peri_km=round(r.get("peri", 0) / 1000, 1),
                apo_km=round(r.get("apo", 0) / 1000, 1), e=round(r.get("e", 1), 4), peak_q=round(r.get("peak_q", 0)), peak_g=round(r.get("peak_g", 0), 2))


if __name__ == "__main__":
    path, out = sys.argv[1], sys.argv[2]
    src = open(path).read()
    jobs = [(path, s, sh) for sh in SHEARS for s in [None] + SEEDS]
    with Pool(min(24, os.cpu_count())) as p:
        rows = p.map(one, jobs)
    seeds_ok = [s for s in SEEDS if all(r["ok"] for r in rows if r["seed"] == s)]
    good = [r for r in rows if r["ok"]]
    worst = min(good, key=lambda r: r["leftover_t"]) if good else None
    ev = dict(program=os.path.relpath(path, os.path.join(HERE, "..", "..")), program_sha256=hashlib.sha256(src.encode()).hexdigest(),
              vehicle=k3.action()["name"], blueprint_action=k3.action(), payload_t=k3.PAYLOAD_T, azimuth_deg=k3.AZIMUTH,
              twin="flight/heavy/twin_n.py", shears_ms=list(SHEARS), seeds=len(SEEDS), passed=len(seeds_ok),
              runs=len(rows), runs_passed=len(good), nominal_included=True,
              min_leftover_t=worst["leftover_t"] if worst else 0.0, worst_case=worst,
              max_peak_q=max(r["peak_q"] for r in rows), max_peak_g=max(r["peak_g"] for r in rows),
              min_peri_km=min(r["peri_km"] for r in good) if good else None, max_e=max(r["e"] for r in good) if good else None,
              failures=[r for r in rows if not r["ok"]])
    json.dump(ev, open(out, "w"), indent=1)
    print(json.dumps({k: ev[k] for k in ("seeds", "passed", "runs", "runs_passed", "min_leftover_t", "worst_case", "max_peak_q", "max_peak_g", "min_peri_km", "max_e")}))
