"""Dispersion sweep in the twin. Usage: python3 dispersion.py program.py [nseeds]"""
import sys; sys.path.insert(0, '.')
import twin, run_cfg
def sweep(path, n=50, shears=(0.0, 6.04, 32.0, 52.0)):
    f = run_cfg.make(path)
    worst = None; fails = 0; tot = 0; rows = []
    for sh in shears:
        for sd in [None] + list(range(1, n + 1)):
            r = twin.simulate(f, seed=sd, live_shear=sh)
            tot += 1
            ok = r['outcome'] == 'success'
            if not ok: fails += 1; rows.append((sh, sd, r['outcome']))
            else:
                key = (r['s2_fuel'])
                if worst is None or key < worst[0]: worst = (key, sh, sd, r['peak_q'], r['peri'], r['apo'])
    return tot, fails, worst, rows
if __name__ == "__main__":
    print(sweep(sys.argv[1], int(sys.argv[2]) if len(sys.argv) > 2 else 50))
