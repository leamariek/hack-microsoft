"""Transfer / launch planner on the local catalog snapshot (no network).

  plan_transfer.py --from leo_return --to llo_depot --tick 600 [--window-ticks 400]
                   [--isp 378 --mass-t 20] [--budget 5.0] [--top 5]
  plan_transfer.py --launch earth_spaceport_america --to leo_return
  plan_transfer.py --survey --from leo_return --tick 600 [--window-ticks 400] [--top 15]

Prints a table and JSON fragments for launch_transit (`tof_hours`, depart tick).
Server evaluates the transfer at depart_sim_hours = (tick at which the action executes) * 8.64.
"""
import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from astro.catalog import DEFAULT_CATALOG, load  # noqa: E402
from astro.launch import plan_launch  # noqa: E402
from astro.porkchop import search  # noqa: E402


def fmt_row(r):
    s = (f"{r['dest']:<22} {r['frame']:<6} dep {r['depart_tick']:>5}  tof {r['tof_hours']:>10.2f} h"
         f"  arr {r['arrive_tick']:>8.1f}  dv {r['dv_total']:6.3f} km/s"
         f"  (dep {r['dv_depart']:.3f} / arr {r['dv_arrive']:.3f} / surf {r['dv_surface']:.3f})")
    if "prop_t" in r:
        s += f"  prop {r['prop_t']:.2f} t"
    return s


def action_json(r):
    return {"depart_tick": r["depart_tick"], "destination_node": r["dest"],
            "tof_hours": round(r["tof_hours"], 3),
            "expected_dv_kms": round(r["dv_total"], 4)}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--from", dest="origin")
    ap.add_argument("--to", dest="dest")
    ap.add_argument("--tick", type=int)
    ap.add_argument("--window-ticks", type=int, default=400)
    ap.add_argument("--tick-step", type=int, default=None)
    ap.add_argument("--isp", type=float)
    ap.add_argument("--mass-t", type=float)
    ap.add_argument("--budget", type=float, help="dv budget km/s for the fastest-arrival option")
    ap.add_argument("--top", type=int, default=5)
    ap.add_argument("--launch", help="spaceport id")
    ap.add_argument("--survey", action="store_true")
    ap.add_argument("--catalog", default=str(DEFAULT_CATALOG))
    ap.add_argument("--json", action="store_true", help="JSON only")
    a = ap.parse_args()
    cat = load(a.catalog)

    if a.launch:
        res = plan_launch(a.launch, a.dest, cat)
        if not a.json:
            print(f"{a.launch} lat {res['lat']:.3f} corridor {res['corridor']} -> {a.dest} "
                  f"inc {res['target_inc']}")
            for o in res["exact_solutions"]:
                print(f"  exact az {o['az']:8.3f}  in_corridor={o['in_corridor']}  "
                      f"v_rot {o['v_rot_ms']:.1f} m/s")
            print(f"  CHOSEN launch_azimuth_deg {res['launch_azimuth_deg']}  inc_achieved "
                  f"{res['inc_achieved']:.3f}  dv_plane {res['dv_plane_ms']:.1f} m/s  "
                  f"v_rot {res['v_rot_ms']:.1f} m/s")
        print(json.dumps({"launch_azimuth_deg": res["launch_azimuth_deg"],
                          "destination_node": a.dest, "dv_plane_ms": round(res["dv_plane_ms"], 2)}))
        return

    if a.tick is None:
        a.tick = cat.tick
    if a.survey:
        rows = []
        for nid, n in cat.nodes.items():
            if nid == a.origin or nid == "earth" or nid.startswith("earth_"):
                continue  # Earth surface / spaceports are reached by entry or launch, not transit
            r = search(a.origin, nid, a.tick, a.window_ticks, tick_step=a.tick_step or 4,
                       n_tof=24, cat=cat, top=1, isp=a.isp, mass_t=a.mass_t)
            if r["best"]:
                rows.append(r["best"][0])
            else:
                print(f"  (no solution) {nid}", file=sys.stderr)
        rows.sort(key=lambda r: r["dv_total"])
        if not a.json:
            print(f"survey from {a.origin}, ticks {a.tick}..{a.tick + a.window_ticks}")
            for i, r in enumerate(rows[:a.top], 1):
                print(f"{i:>3}. " + fmt_row(r))
        print(json.dumps([action_json(r) for r in rows[:a.top]]))
        return

    r = search(a.origin, a.dest, a.tick, a.window_ticks, tick_step=a.tick_step, cat=cat,
               isp=a.isp, mass_t=a.mass_t, dv_budget=a.budget, top=a.top)
    if not a.json:
        print(f"{a.origin} -> {a.dest}  frame {r['frame']}  hohmann-ish tof "
              f"{r['hohmann_tof_h']:.1f} h  evaluated {r['evaluated']}")
        for row in r["best"]:
            print("  " + fmt_row(row))
        if r["fastest"]:
            print("  FASTEST under budget: " + fmt_row(r["fastest"]))
    out = {"best": [action_json(x) for x in r["best"]]}
    if r["fastest"]:
        out["fastest_under_budget"] = action_json(r["fastest"])
    print(json.dumps(out, indent=None if a.json else 1))


if __name__ == "__main__":
    main()
