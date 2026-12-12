"""Round trip best dv by outbound-departure bin and duration cap. Writes windows.json"""
import json, math, pickle
import orbits as o
from porkchop import leg, TARGETS, T0, T1, STEP, TOFS
deps = range(T0, T1, STEP)
res = {}
for tg in TARGETS:
    outb = leg("earth", tg, deps, TOFS)
    ret = {}
    for d in deps:
        for tof in TOFS:
            r = o.transfer_dv(tg, "earth", d, tof)
            if r is None:
                continue
            c = r[0] + 0.15 * r[1]
            k = d // STEP
            if k not in ret or c < ret[k][0]:
                ret[k] = (c, r[0], r[1], d, tof)
    rows = []
    for ka, (c1, vd, va, d1, t1) in outb.items():
        dv_e = o.oberth(vd, o.MU_E, o.R_LEO)
        arr = d1 + t1
        for kr, (c2, vd2, va2, d2, t2) in ret.items():
            if d2 < arr + 24:
                continue
            rows.append((d1, t1, d2 - arr, t2, dv_e, va, vd2, va2, d2 + t2 - d1))
    res[tg] = rows
    print(tg, len(rows), flush=True)
pickle.dump(res, open("rows.pkl", "wb"))
