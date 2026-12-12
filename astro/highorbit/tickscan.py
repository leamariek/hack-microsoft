"""Per-tick minimum dv leo_return -> geo_ring / meo_ring over a long span, to size the wait and the propellant margin.
Run: python3 -I tickscan.py [start] [n]"""
import json, math, os, sys
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "solver"))
from ephemeris import Ephemeris, default_catalog_path
from transfer import Transfer

def scan(to, start, n, tmax=40.0):
    T = Transfer(Ephemeris(default_catalog_path()), "leo_return", to)
    out = []
    for tk in range(start, start + n):
        best = (1e9, None)
        tof = 1.0
        while tof < tmax:
            r = T.evaluate(tk, tof)
            if r and r["dv_total"] < best[0]:
                best = (r["dv_total"], tof)
            tof += 0.1 if tof < 12 else 0.5
        # refine
        lo, hi = max(1.0, best[1] - 0.2), best[1] + 0.2
        for k in range(41):
            tf = lo + (hi - lo) * k / 40.0
            r = T.evaluate(tk, tf)
            if r and r["dv_total"] < best[0]:
                best = (r["dv_total"], tf)
        out.append((tk, best[0], best[1]))
    return out

if __name__ == "__main__":
    start = int(sys.argv[1]) if len(sys.argv) > 1 else 1550
    n = int(sys.argv[2]) if len(sys.argv) > 2 else 240
    res = {}
    for to in ("geo_ring", "meo_ring"):
        s = scan(to, start, n)
        res[to] = s
        dv = sorted(x[1] for x in s)
        print(to, "ticks", start, "to", start + n - 1, "min %.3f  p10 %.3f  median %.3f  p90 %.3f" % (dv[0], dv[len(dv) // 10], dv[len(dv) // 2], dv[9 * len(dv) // 10]))
        for thr in (4.9, 5.0, 5.1, 5.2, 5.4, 5.6, 6.0):
            ok = [x[0] for x in s if x[1] <= thr]
            # longest wait until a tick at or below thr from a random start
            gaps = []
            for i in range(len(s)):
                nxt = next((j for j in range(i, len(s)) if s[j][1] <= thr), None)
                gaps.append((nxt - i) if nxt is not None else len(s) - i)
            print("   dv <= %.1f km/s: %d of %d ticks, mean wait %.1f ticks, worst wait %d" % (thr, len(ok), n, sum(gaps) / len(gaps), max(gaps)))
    json.dump(res, open(os.path.join(HERE, "tickscan_%d_%d.json" % (start, n)), "w"))
