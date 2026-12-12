"""Round-trip porkchop for the mining targets: LEO -> target -> direct Earth entry.

Outputs astro/mining/roundtrip.json. dv terms (km/s):
 dv_eject: Oberth burn from 400 km LEO for the outbound vinf
 dv_arr:   match velocity at the target (microgravity, no capture well)
 dv_dep:   leave the target (vinf of the return leg)
 entry:    Earth entry speed = sqrt(vinf^2 + 11.0^2) at 110 km (no burn, direct entry)
"""
import json, math, sys
import numpy as np
import orbits as o

TARGETS = ["nea_apophis", "nea_kamooalewa", "nea_bennu", "nea_ryugu", "nea_itokawa", "nea_eros",
           "nea_didymos", "nea_1986da", "belt_psyche", "belt_ceres", "belt_vesta"]
T0, T1, STEP = 1000, 8200, 8
TOFS = list(range(30, 1000, 16))
LIM = [1000, 1500, 2000, 3000, 4500]


def leg(src, dst, deps, tofs):
    """For each arrival bucket keep the min-dv leg. Returns dict arrival_tick -> (vinf_dep, vinf_arr, dep, tof)."""
    best = {}
    for d in deps:
        for tof in tofs:
            r = o.transfer_dv(src, dst, d, tof)
            if r is None:
                continue
            a = d + tof
            key = a // STEP
            c = r[0] + r[1]
            if key not in best or c < best[key][0]:
                best[key] = (c, r[0], r[1], d, tof)
    return best


def main():
    out = {}
    deps = range(T0, T1, STEP)
    for tg in TARGETS:
        outb = leg("earth", tg, deps, TOFS)
        # return: depart target at d, arrive Earth. keyed by departure for pairing
        ret = {}
        for d in deps:
            for tof in TOFS:
                r = o.transfer_dv(tg, "earth", d, tof)
                if r is None:
                    continue
                # r[0]: vinf at target departure, r[1]: vinf at Earth arrival
                c = r[0] + 0.15 * r[1]
                k = d // STEP
                if k not in ret or c < ret[k][0]:
                    ret[k] = (c, r[0], r[1], d, tof)
        res = {}
        for lim in LIM:
            best = None
            for ka, (c1, vd, va, d1, t1) in outb.items():
                dv_e = o.oberth(vd, o.MU_E, o.R_LEO)
                arr = d1 + t1
                for kr, (c2, vd2, va2, d2, t2) in ret.items():
                    if d2 < arr + 24:
                        continue
                    if d2 + t2 - d1 > lim:
                        continue
                    tot = dv_e + va + vd2
                    if best is None or tot < best["dv_total"]:
                        best = dict(dv_total=tot, dv_eject=dv_e, vinf_dep=vd, dv_arr=va, dv_back=vd2,
                                    vinf_earth=va2, entry_kms=math.sqrt(va2 ** 2 + 11.0 ** 2),
                                    dep_tick=d1, tof_out=t1, arr_tick=arr, stay=d2 - arr,
                                    ret_dep=d2, tof_back=t2, end_tick=d2 + t2, duration=d2 + t2 - d1)
            res[str(lim)] = best
        out[tg] = res
        b = res["4500"]
        print(tg, {k: (round(v, 2) if isinstance(v, float) else v) for k, v in (b or {}).items()}, flush=True)
    json.dump(out, open("roundtrip.json", "w"), indent=1)


if __name__ == "__main__":
    main()
