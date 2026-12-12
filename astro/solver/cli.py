#!/usr/bin/env python3
"""Command line for the transfer solver.

  python3 astro/solver/cli.py windows --to mars_phobos
  python3 astro/solver/cli.py windows --from leo_return --to llo_depot --start 910 --window 80
  python3 astro/solver/cli.py windows --to geo_ring --json
  python3 astro/solver/cli.py check            # propagator vs catalog snapshot state vectors
  python3 astro/solver/cli.py nodes            # list node ids

No network, no server calls. The start tick defaults to the newest tick in ground/match.db
(read only) plus one, the earliest tick an action sent now can execute at.
"""
import argparse
import json
import os
import sqlite3
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from ephemeris import Ephemeris, TICK_HOURS, default_catalog_path  # noqa: E402
from kepler import to_server_frame  # noqa: E402
from transfer import Transfer, MATCH_TICKS  # noqa: E402
from vec import sub, norm  # noqa: E402


def latest_tick():
    db = os.path.normpath(os.path.join(HERE, "..", "..", "ground", "match.db"))
    if not os.path.exists(db):
        return None
    try:
        con = sqlite3.connect("file:%s?mode=ro" % db, uri=True)
        row = con.execute("select max(tick) from packets").fetchone()
        con.close()
        return row[0]
    except sqlite3.Error:
        return None


def fmt_row(i, r):
    return "%2d  %6d  %9.1f  %9.2f  %9.1f %8.2f  %8.3f  %8.3f  %8.3f  %6.3f  %6.3f  %s" % (
        i, r["tick"], r["tick"] * TICK_HOURS, r["arrive_tick"], r["tof_hours"],
        r["tof_hours"] / 24.0, r["dv_eject"], r["dv_capture"], r["dv_total"],
        r["vinf_depart"], r["vinf_arrive"], "pro" if r["prograde"] else "retro")


def cmd_windows(a):
    eph = Ephemeris(a.catalog)
    if a.start is None:
        now = latest_tick()
        a.start = (now + 1) if now is not None else int(eph.snapshot_tick or 0) + 1
    T = Transfer(eph, a.origin, a.to, a.park_from, a.park_to)
    tof = (a.tof_min, a.tof_max) if a.tof_min and a.tof_max else None
    res = T.windows(a.start, a.window, tof, n=a.top, min_sep=a.sep)
    if a.json:
        out = [dict(r, depart_sim_hours=r["tick"] * TICK_HOURS,
                    launch_transit=dict(destination_node=a.to, tof_hours=round(r["tof_hours"], 3),
                                        transfer_mode="lambert", depart_tick=r["tick"]))
               for r in res]
        print(json.dumps(dict(frame=T.frame, origin=a.origin, to=a.to, windows=out), indent=1))
        return 0 if res else 1
    print("%s -> %s   frame: %s   departure ticks %d..%d" % (
        a.origin, a.to, T.frame, a.start, min(a.start + (a.window or T.default_window()), MATCH_TICKS - 1)))
    for lab, e in (("depart", T.dep), ("arrive", T.arr)):
        print("  %s: %s%s%s" % (lab, e.kind + (" " + e.body if e.body else ""),
                                 (" r_p=%.1f km" % e.park_radius) if e.park_radius else "",
                                 ("  [%s]" % e.note) if e.note else ""))
    if not res:
        print("no feasible window found")
        return 1
    print(" #    tick  dep_hours  arr_tick  tof_hours  tof_days  dv_eject  dv_capt  dv_total  vinf_d  vinf_a  sense")
    for i, r in enumerate(res, 1):
        print(fmt_row(i, r))
    b = res[0]
    print("\nbest: send launch_transit at tick %d with destination_node=%s, tof_hours=%.3f "
          "(dv %.3f km/s: eject %.3f + capture %.3f)" % (
              b["tick"], a.to, b["tof_hours"], b["dv_total"], b["dv_eject"], b["dv_capture"]))
    return 0


def cmd_check(a):
    eph = Ephemeris(a.catalog)
    tick = eph.snapshot_tick
    groups = {}
    for n in eph.catalog["nodes"]:
        nid = n["id"]
        if nid not in eph.nodes or not n.get("state_vector"):
            continue
        p, _ = eph.helio(nid, tick)
        err = norm(sub(to_server_frame(p), n["state_vector"]["pos_km"]))
        key = "%s/%s" % (n["orbital_elements"]["parent"], n["kind"])
        groups.setdefault(key, []).append((err, nid))
    print("catalog tick %s; position error of the propagator vs state_vector.pos_km (km)" % tick)
    for k in sorted(groups):
        w = max(groups[k])
        print("  %-28s n=%-3d worst %12.3f  (%s)" % (k, len(groups[k]), w[0], w[1]))
    return 0


def cmd_nodes(a):
    eph = Ephemeris(a.catalog)
    for nid, n in eph.nodes.items():
        print("%-26s %-8s parent %s" % (nid, n["kind"], n["orbital_elements"]["parent"]))
    return 0


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--catalog", default=default_catalog_path())
    sub_ = p.add_subparsers(dest="cmd")
    w = sub_.add_parser("windows", help="best departure windows")
    w.add_argument("--from", dest="origin", default="leo_return")
    w.add_argument("--to", required=True)
    w.add_argument("--start", type=int, help="first departure tick (default: newest match.db tick + 1)")
    w.add_argument("--window", type=int, help="departure window in ticks (default: about one synodic period)")
    w.add_argument("--tof-min", type=float, help="hours")
    w.add_argument("--tof-max", type=float, help="hours")
    w.add_argument("--top", type=int, default=5)
    w.add_argument("--sep", type=int, help="minimum tick separation between listed windows")
    w.add_argument("--park-from", type=float, help="override departure parking radius, km")
    w.add_argument("--park-to", type=float, help="override arrival parking radius, km")
    w.add_argument("--json", action="store_true")
    w.set_defaults(fn=cmd_windows)
    c = sub_.add_parser("check", help="propagator vs catalog snapshot")
    c.set_defaults(fn=cmd_check)
    n = sub_.add_parser("nodes", help="list node ids")
    n.set_defaults(fn=cmd_nodes)
    a = p.parse_args(argv)
    if not a.cmd:
        p.print_help()
        return 2
    return a.fn(a)


if __name__ == "__main__":
    sys.exit(main())
