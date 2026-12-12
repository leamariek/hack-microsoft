"""Debris advisor: where can an assembly at a risky node go, and what would it cost? Sends nothing.

  .venv/bin/python -m debris.advisor --assembly asm-37471
  .venv/bin/python -m debris.advisor --assembly asm-37471 --tick now --dry-mass-t 6 --isp 455 --prop-t 2
  options: --from NODE (override the node from stream.db), --max-risk 15 (destination filter, percent),
           --window-ticks 60, --top 3, --no-propulsion, --carrier-* (repack-and-carry vehicle numbers)

Risk comes from data/debris.db (run debris.monitor first). Delta-v, depart tick and tof_hours come
from the repo's planner (astro.porkchop.search over spacerace-docs/catalog.json J2000 elements).
The printed launch_transit JSON is for the operator to send by hand AT the depart tick: the server
evaluates the transfer at the tick the action executes (actions.md, physics.md section 3).
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from astro.catalog import DEFAULT_CATALOG, G0, load  # noqa: E402
from astro.porkchop import search  # noqa: E402
from debris.monitor import DEBRIS_DB, STREAM_DB, DebrisDB, our_assemblies, stream_connect  # noqa: E402

# Starter Lifter Mk-I upper stage at leo_return (operator-supplied numbers; check before use)
CARRIER_ID = "asm_starter_lifter_1"
CARRIER_PROP_T, CARRIER_ISP, CARRIER_DRY_T = 10.0, 464.0, 14.2


def prop_for(dv_kms, isp_s, dry_t):
    """Propellant (t) to give dry_t a total dv, arriving with empty tanks (Tsiolkovsky)."""
    return dry_t * (math.exp(dv_kms * 1000.0 / (isp_s * G0)) - 1.0)


def max_payload(dv_kms, isp_s, dry_t, prop_t):
    """Largest payload (t) that dry_t + prop_t can push through dv_kms."""
    r = math.exp(dv_kms * 1000.0 / (isp_s * G0))
    return (dry_t + prop_t) / r - dry_t


def rank(origin, tick, levels, cur_risk, max_risk, window, top, cat):
    rows = []
    for nid, (deb, risk) in levels.items():
        if nid in (origin, "sun") or nid not in cat.nodes or cat.nodes[nid].get("kind") != "orbital":
            continue
        if risk > max_risk or risk >= cur_risk:
            continue
        r = search(origin, nid, tick, window, tick_step=max(1, window // 30), n_tof=20, cat=cat, top=1)
        if not r["best"]:
            continue
        b = r["best"][0]
        rows.append(dict(dest=nid, debris_t=deb, risk_pct=risk, depart_tick=b["depart_tick"],
                         tof_hours=b["tof_hours"], dv_kms=b["dv_total"], frame=b["frame"]))
    rows.sort(key=lambda r: (r["dv_kms"], r["risk_pct"]))
    return rows[:top] if top else rows


def advise(asm_id, *, tick=None, origin=None, dry_mass_t=None, isp=None, prop_t=None,
           no_propulsion=False, max_risk=15.0, window=60, top=3, debris_db=DEBRIS_DB,
           stream_db=STREAM_DB, catalog=DEFAULT_CATALOG, carrier=(CARRIER_ID, CARRIER_PROP_T,
           CARRIER_ISP, CARRIER_DRY_T), out=print):
    cat = load(catalog)
    ddb = DebrisDB(debris_db)
    ptick, asms = our_assemblies(stream_connect(stream_db))
    asm = next((a for a in asms if a.get("assembly_id") == asm_id or a.get("label") == asm_id), {})
    origin = origin or asm.get("node_id")
    if not origin:
        out(f"ERROR: {asm_id} not in the latest telemetry_pulse and no --from given")
        return None
    if tick is None:
        tick = ptick if ptick is not None else (ddb.latest_tick() or cat.tick)
    if prop_t is None:
        prop_t = asm.get("fuel_t")
    levels = ddb.latest_levels()
    if origin not in levels:
        out(f"ERROR: no debris data for {origin} in {debris_db}; run `python -m debris.monitor --once` first")
        return None
    deb0, risk0 = levels[origin]
    st = ddb.node_stats(origin)
    out(f"Assembly {asm.get('label') or asm_id} ({asm.get('assembly_id', asm_id)}) at {origin}, tick {tick}; "
        f"debris data from tick {ddb.latest_tick()}")
    tr = "n/a" if st["trend_t_per_tick"] is None else f"{st['trend_t_per_tick']:+.4f} t/tick"
    out(f"  here: debris {deb0:.2f} t, collision risk {risk0:.1f}%, trend {tr}, "
        f"impacts seen {st['impacts']} ({st['impacts_per_100']:.2f} per 100 ticks)")
    if st["our_hits"]:
        rate = st["our_hit_rate"]
        out(f"  OUR assemblies hit here: {st['our_hits']} (from impacts + stream events); empirical rate "
            + (f"{rate:.4f} per assembly-tick over {st['our_assembly_ticks']:.0f} watched assembly-ticks (small sample)"
               if rate else "n/a (not enough watched assembly-ticks yet)"))
    out("  NOTE: per-tick hit probability behind collision_risk_pct is UNKNOWN (not documented).")

    rows = rank(origin, tick, levels, risk0, max_risk, window, top, cat)
    if not rows:
        out(f"  No orbital node with risk <= {max_risk:g}% and below the current {risk0:.1f}% "
            f"has a transfer solution in ticks {tick}..{tick + window}.")
    can_move = False
    reason = None
    if no_propulsion:
        reason = "no propulsion module (--no-propulsion)"
    elif prop_t is None:
        reason = "propellant on board unknown (pass --prop-t)"
    elif prop_t <= 0.0:
        reason = f"0 t propellant on board (stream fuel_t = {prop_t}); module list is not in the stream"
    out("")
    out(f"Safer destinations (risk <= {max_risk:g}%, cheapest dv first; planner = astro.porkchop, "
        f"single-rev Lambert, LEO plane changes are expensive):")
    for i, r in enumerate(rows, 1):
        need = None
        line = (f"  {i}. {r['dest']:<15} risk {r['risk_pct']:5.1f}%  debris {r['debris_t']:6.2f} t  "
                f"dv {r['dv_kms']:.3f} km/s  depart tick {r['depart_tick']}  tof {r['tof_hours']:.3f} h")
        if dry_mass_t and isp:
            need = prop_for(r["dv_kms"], isp, dry_mass_t)
            line += f"  propellant {need:.2f} t (dry {dry_mass_t:g} t, Isp {isp:g} s)"
            r["prop_needed_t"] = need
        out(line)
        out("     action (send AT depart tick): " + json.dumps(
            {"kind": "launch_transit", "assembly_id": asm.get("assembly_id", asm_id),
             "destination_node": r["dest"], "tof_hours": round(r["tof_hours"], 3)}))
    if reason is None and rows:
        if not (dry_mass_t and isp):
            reason = "dry mass / Isp unknown (pass --dry-mass-t and --isp to check propellant)"
        else:
            ok = [r for r in rows if r["prop_needed_t"] <= prop_t]
            if ok:
                can_move = True
                out(f"\nCAN MOVE ITSELF: {prop_t:.2f} t on board covers option(s) "
                    + ", ".join(r["dest"] for r in ok) + ".")
            else:
                reason = (f"propellant short: {prop_t:.2f} t on board, cheapest option needs "
                          f"{min(r['prop_needed_t'] for r in rows):.2f} t")
    if not can_move:
        out(f"\nCANNOT MOVE ITSELF: {reason or 'no destination found'}.")
        out("Alternatives:")
        out("  a) Rely on onboard evade_conjunction: bind site_sw/debris_guard.py (or powersat_v2.py). "
            "Cost of an evasion is UNKNOWN; qualify first with one $750 kessler_debris stand run.")
        cid, cprop, cisp, cdry = carrier
        present = {a.get("assembly_id"): a for a in asms}
        if cid not in present:
            others = [a for a in asms if a.get("node_id") == origin and a.get("assembly_id") != asm.get("assembly_id")
                      and (a.get("fuel_t") or 0) > 0 and not a.get("in_transit")]
            if others:
                best = max(others, key=lambda a: a.get("fuel_t") or 0)
                out(f"     (carrier {cid} is not in the latest pulse; using co-located {best.get('label')} "
                    f"({best['assembly_id']}) with fuel_t {best.get('fuel_t')} t; Isp {cisp:g} s and dry {cdry:g} t "
                    f"are ASSUMED Starter Lifter numbers, override with --carrier-*)")
                cid, cprop = best["assembly_id"], float(best.get("fuel_t") or 0)
        out(f"  b) Repack and carry: repack_assembly {{\"assembly_id\": \"{asm.get('assembly_id', asm_id)}\"}}, "
            f"then launch_transit the carrier {cid} with kits [<kit id>] and deploy_kit at the destination.")
        same_node = any(a.get("assembly_id") == cid and a.get("node_id") == origin for a in asms)
        out(f"     Carrier {cid}: ~{cprop:g} t hydrolox, Isp ~{cisp:g} s, dry ~{cdry:g} t "
            f"({'co-located' if same_node else 'NOT seen at ' + origin + ' in the latest pulse'}).")
        for r in rows:
            mp = max_payload(r["dv_kms"], cisp, cdry, cprop)
            ok = mp > (dry_mass_t or 0.0)
            out(f"     -> {r['dest']:<15} dv {r['dv_kms']:.3f} km/s: carrier can push at most "
                f"{max(mp, 0):.2f} t payload" + (f" ({'enough' if ok else 'NOT enough'} for {dry_mass_t:g} t)"
                                                 if dry_mass_t else " (pass --dry-mass-t to check)"))
            if mp > 0 and (not dry_mass_t or ok):
                out("        carrier action (after repack, AT depart tick): " + json.dumps(
                    {"kind": "launch_transit", "assembly_id": cid, "destination_node": r["dest"],
                     "tof_hours": round(r["tof_hours"], 3), "kits": ["<kit id from repack receipt>"]}))
        out("  c) Accept the risk and keep auto_repair on (the guard does this); watch debris.monitor alerts.")
    return dict(origin=origin, risk_pct=risk0, can_move=can_move, reason=reason, options=rows)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--assembly", required=True)
    ap.add_argument("--tick", default="now", help="'now' (latest pulse tick) or an integer tick")
    ap.add_argument("--from", dest="origin")
    ap.add_argument("--dry-mass-t", type=float)
    ap.add_argument("--isp", type=float)
    ap.add_argument("--prop-t", type=float, help="propellant on board (default: fuel_t from stream)")
    ap.add_argument("--no-propulsion", action="store_true")
    ap.add_argument("--max-risk", type=float, default=15.0)
    ap.add_argument("--window-ticks", type=int, default=60)
    ap.add_argument("--top", type=int, default=3)
    ap.add_argument("--carrier-id", default=CARRIER_ID)
    ap.add_argument("--carrier-prop-t", type=float, default=CARRIER_PROP_T)
    ap.add_argument("--carrier-isp", type=float, default=CARRIER_ISP)
    ap.add_argument("--carrier-dry-t", type=float, default=CARRIER_DRY_T)
    ap.add_argument("--debris-db", default=str(DEBRIS_DB))
    ap.add_argument("--stream-db", default=str(STREAM_DB))
    a = ap.parse_args(argv)
    tick = None if a.tick == "now" else int(a.tick)
    advise(a.assembly, tick=tick, origin=a.origin, dry_mass_t=a.dry_mass_t, isp=a.isp, prop_t=a.prop_t,
           no_propulsion=a.no_propulsion, max_risk=a.max_risk, window=a.window_ticks, top=a.top,
           debris_db=a.debris_db, stream_db=a.stream_db,
           carrier=(a.carrier_id, a.carrier_prop_t, a.carrier_isp, a.carrier_dry_t))


if __name__ == "__main__":
    main()
