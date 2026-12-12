#!/usr/bin/env python3
"""Departure planner for leo_return -> geo_ring / meo_ring. Read-only: uses the solver in astro/solver and the public /v1/health tick.

  python3 -I astro/highorbit/plan.py --to geo_ring --lead 6 --span 60
  python3 -I astro/highorbit/plan.py --to geo_ring --lead 3 --span 20 --assembly asm-37471 --probe      # free dv probe batch for ops/send.py
  python3 -I astro/highorbit/plan.py --to geo_ring --depart 1650 --assembly stage_a --kits sat_a,sat_b --mass 48.0 --isp 473.2

depart tick = the tick the action executes (send it one tick earlier). tof_hours is fixed per departure tick: re-run if the tick slips.
"""
import argparse, json, math, os, sys, urllib.request
HERE = os.path.dirname(os.path.abspath(__file__))
SOLVER = os.path.normpath(os.path.join(HERE, "..", "solver"))
sys.path.insert(0, SOLVER)
from ephemeris import Ephemeris, TICK_HOURS, default_catalog_path   # noqa: E402
from transfer import Transfer                                        # noqa: E402
sys.path.insert(0, HERE)
from tickscan import scan                                            # noqa: E402

API = "https://space-race.durableintel.com"


def live_tick():
    try:
        return json.load(urllib.request.urlopen(API + "/v1/health", timeout=10))["tick"]
    except Exception:
        return None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--to", default="geo_ring", choices=["geo_ring", "meo_ring"])
    ap.add_argument("--from", dest="origin", default="leo_return")
    ap.add_argument("--lead", type=int, default=6, help="ticks from now to the first possible departure")
    ap.add_argument("--span", type=int, default=60, help="window length in ticks")
    ap.add_argument("--depart", type=int, help="evaluate exactly this departure tick instead of searching")
    ap.add_argument("--tof", type=float, help="with --depart: evaluate exactly this tof_hours (model dv for a probe or a receipt check)")
    ap.add_argument("--assembly", default="STAGE_ID")
    ap.add_argument("--kits", default="")
    ap.add_argument("--mass", type=float, help="assembly mass in t at departure (dry + propellant + kits) to print propellant need")
    ap.add_argument("--isp", type=float, default=463.8)
    ap.add_argument("--probe", action="store_true", help="print a single free probe action for an assembly that has no propellant")
    ap.add_argument("--top", type=int, default=6)
    a = ap.parse_args()
    eph = Ephemeris(default_catalog_path())
    T = Transfer(eph, a.origin, a.to)
    now = live_tick()
    if now is None:
        print("no live tick (offline); pass --depart")
        if a.depart is None:
            return 1
    if a.depart is not None:
        lo = hi = a.depart
        res = []
        best = None
        if a.tof:
            r = T.evaluate(a.depart, a.tof)
            print("model dv at depart tick %d, tof %.3f h: eject %.3f + capture %.3f = %.3f km/s" % (a.depart, a.tof, r["dv_eject"], r["dv_capture"], r["dv_total"]))
            return 0
        for tf in [x * 0.02 for x in range(20, 3000)]:
            r = T.evaluate(a.depart, tf)
            if r and (best is None or r["dv_total"] < best["dv_total"]):
                best = r
        res = [best]
    else:
        start = now + a.lead
        tab = sorted(scan(a.to, start, a.span), key=lambda x: x[1])
        res = [T.evaluate(tk, tf) for tk, _, tf in tab[:a.top]]
        res.sort(key=lambda r: r["tick"])
        print("live tick %d, per-tick minimum dv over departure ticks %d..%d (best %d listed in time order)" % (now, start, start + a.span, a.top))
        print("dv varies from ~4.8 to >9 km/s tick by tick (LEO node moves 215 deg per tick): depart on one of these ticks, not on any other")
    kits = [k for k in a.kits.split(",") if k]
    print("%s -> %s   (solver model: point-to-point Lambert, assumption until the probe confirms)" % (a.origin, a.to))
    print(" #  depart  tof_hours  dv_eject  dv_capture  dv_total   arrive_tick")
    for i, r in enumerate(res, 1):
        # sensitivity to tof and tick
        d_tof = max(T.evaluate(r["tick"], r["tof_hours"] + 0.05)["dv_total"], T.evaluate(r["tick"], r["tof_hours"] - 0.05)["dv_total"]) - r["dv_total"]
        d_tick = [(T.evaluate(r["tick"] + k, r["tof_hours"]) or {"dv_total": float("nan")})["dv_total"] for k in (-1, 1)]
        line = "%2d  %6d  %9.3f  %8.3f  %10.3f  %8.3f   %.2f   (tof +-0.05 h costs <= %.0f m/s; same tof one tick off: %s km/s)" % (
            i, r["tick"], r["tof_hours"], r["dv_eject"], r["dv_capture"], r["dv_total"], r["arrive_tick"], d_tof * 1000, "/".join("%.2f" % x for x in d_tick))
        print(line)
        if a.mass:
            prop = a.mass * (1 - math.exp(-r["dv_total"] * 1.03 * 1000 / (a.isp * 9.80665)))
            print("      propellant for dv x 1.03 at %.1f t, Isp %.1f s: %.1f t" % (a.mass, a.isp, prop))
    b = min(res, key=lambda r: r["dv_total"]) if a.depart is None else res[0]
    print("\nfor a launch from Earth whose arrival must meet departure tick D: Earth launch executes at D-2 (arrival event comes one tick after the launch receipt), send it at D-3")
    act = {"kind": "launch_transit", "assembly_id": a.assembly, "destination_node": a.to, "tof_hours": round(b["tof_hours"], 3), "transfer_mode": "lambert"}
    if kits:
        act["kits"] = kits
    print("\nbest: action executes at tick %d, so send it at tick %d:" % (b["tick"], b["tick"] - 1))
    print(json.dumps(act))
    if a.probe:
        print("\nprobe batch (free, only valid if the stand-in assembly has no propellant): python3 ops/send.py highorbit-probe-%d 3 '%s'" % (b["tick"], json.dumps([act])))
    return 0


if __name__ == "__main__":
    sys.exit(main())
