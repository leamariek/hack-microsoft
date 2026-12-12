#!/usr/bin/env python3
"""Star Fleet financial tracker. Free to run: reads ground/match.db and the public leaderboard.

Run once:      python3 finance/track.py
Run and watch: python3 finance/track.py --watch 30
Writes finance/LEDGER.md and appends one row per run to finance/history.csv.
"""
import json
import sqlite3
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DB = ROOT / "ground" / "match.db"
API = "https://space-race.durableintel.com"
NAME = "Star Fleet"
START_CASH = 4_000_000.0


def get(path):
    return json.loads(urllib.request.urlopen(API + path, timeout=10).read())


def snapshot():
    db = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
    pulses = [(t, json.loads(d)) for t, d in db.execute(
        "select tick, data from packets where kind='telemetry_pulse' order by stream_epoch, seq")]
    receipts = [(t, json.loads(d)) for t, d in db.execute(
        "select tick, data from packets where kind='action_receipt' order by stream_epoch desc, seq desc limit 12")]
    first_t, first = pulses[0]
    last_t, last = pulses[-1]
    # Cash moves, grouped: revenue ticks up, spending ticks down
    moves, prev = [], None
    for t, p in pulses:
        if prev is not None and abs(p["cash"] - prev) > 0.01:
            moves.append((t, p["cash"] - prev))
        prev = p["cash"]
    span = max(1, last_t - first_t)
    recent = [m for m in moves if m[0] > last_t - 100]
    lb = get("/v1/leaderboard")
    board = [r["score"] for r in lb["leaderboard"]]
    me = next((i for i, s in enumerate(board) if s["name"] == NAME), None)
    macro = get("/v1/market/macro")
    sectors = macro.get("sectors") or macro["macro_economy"]["sectors"]
    return {
        "tick": last_t, "left": 10080 - last_t, "cash": last["cash"], "debt": last.get("credit_debt", 0.0),
        "compute_rev": last.get("orbital_compute_revenue_usd", 0.0), "power_rev": last.get("beamed_power_revenue_usd", 0.0),
        "spent_total": START_CASH - last["cash"],
        "net_per_tick_100": sum(m[1] for m in recent) / 100,
        "in_100": sum(m[1] for m in recent if m[1] > 0), "out_100": -sum(m[1] for m in recent if m[1] < 0),
        "tracked_since": first_t, "tracked_change": last["cash"] - first["cash"], "span": span,
        "rank": None if me is None else me + 1, "teams": len(board),
        "nev": None if me is None else board[me]["net_economic_value"],
        "leader": board[0]["name"], "leader_nev": board[0]["net_economic_value"],
        "in_orbit": sum(1 for s in board if s["earth_orbit_achieved"]),
        "top": [(s["name"], s["net_economic_value"], s["earth_orbit_achieved"]) for s in board[:5]],
        "sectors": {k: (v["clearing_price_usd"], v["tick_world_supply"], v["demand_capacity"]) for k, v in sectors.items()},
        "receipts": receipts, "assemblies": len(last.get("assemblies", [])), "weather": last.get("home_weather", {}).get("clearance"),
    }


def render(s):
    f = lambda x: f"{x:,.0f}"
    lines = [
        f"# Star Fleet ledger, tick {s['tick']} ({s['left']} ticks left)",
        "",
        "| | USD |", "|---|---|",
        f"| Cash | {f(s['cash'])} |",
        f"| Credit debt | {f(s['debt'])} |",
        f"| Net economic value (rank {s['rank']} of {s['teams']}) | {f(s['nev']) if s['nev'] else 'n/a'} |",
        f"| Leader: {s['leader']} | {f(s['leader_nev'])} |",
        f"| Spent since start | {f(s['spent_total'])} |",
        f"| Compute revenue, total | {f(s['compute_rev'])} |",
        f"| Beamed power revenue, total | {f(s['power_rev'])} |",
        f"| Last 100 ticks: in / out / net per tick | {f(s['in_100'])} / {f(s['out_100'])} / {s['net_per_tick_100']:,.1f} |",
        "",
        f"Teams in orbit: {s['in_orbit']} of {s['teams']}. Our assemblies: {s['assemblies']}. Home weather: {s['weather']}.",
        "",
        "## Top 5", "", "| Team | NEV | Orbit |", "|---|---|---|",
    ] + [f"| {n} | {f(v)} | {'yes' if o else 'no'} |" for n, v, o in s["top"]] + [
        "", "## Markets", "", "| Sector | Price | World supply | Demand cap |", "|---|---|---|---|",
    ] + [f"| {k} | {f(p)} | {q:.1f} | {c:.1f} |" for k, (p, q, c) in s["sectors"].items()] + [
        "", "## Last action receipts", "",
    ] + ([f"- tick {t}: {'ok' if r.get('ok') else 'FAILED'}: {r.get('summary', '')[:140]}" for t, r in s["receipts"]] or ["- none yet"])
    return "\n".join(lines) + "\n"


def run():
    s = snapshot()
    out = render(s)
    (ROOT / "finance" / "LEDGER.md").write_text(out)
    hist = ROOT / "finance" / "history.csv"
    if not hist.exists():
        hist.write_text("tick,cash,debt,nev,rank,compute_rev,power_rev\n")
    with hist.open("a") as h:
        h.write(f"{s['tick']},{s['cash']:.2f},{s['debt']:.2f},{s['nev'] or 0:.2f},{s['rank']},{s['compute_rev']:.2f},{s['power_rev']:.2f}\n")
    print(out)


if __name__ == "__main__":
    if len(sys.argv) > 2 and sys.argv[1] == "--watch":
        while True:
            run()
            time.sleep(float(sys.argv[2]))
    else:
        run()
