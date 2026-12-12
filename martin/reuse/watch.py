"""Read-only watcher: what to do with each of our rockets sitting in orbit.

    PYTHONPATH=. .venv/bin/python -m reuse.watch            # human table + action bodies to send by hand
    PYTHONPATH=. .venv/bin/python -m reuse.watch --json     # machine output (autopilot can also import reuse.policy.decide)
    PYTHONPATH=. .venv/bin/python -m reuse.watch --loop 5   # re-read every 5 s (Ctrl-C to stop; restartable)
    PYTHONPATH=. .venv/bin/python -m reuse.watch --sample   # canned safe-node / dirty-node cases

It NEVER sends anything. It opens data/stream.db read-only, reads the newest local catalog and market
snapshot for node debris and p2p bids, and appends new alerts to logs/reuse_alerts.log (deduplicated,
so a restart does not repeat them).
"""
from __future__ import annotations

import argparse
import glob
import json
import re
import sqlite3
import time
from pathlib import Path

from reuse.policy import MATCH_TICKS, Craft, RocketState, decide

ROOT = Path(__file__).resolve().parents[1]
STREAM = ROOT / "data" / "stream.db"
DEBRIS = ROOT / "data" / "debris.db"
CATALOG = ROOT / "autopilot" / "data" / "live_catalog.json"
LOG = ROOT / "logs" / "reuse_alerts.log"
ROCKET_LABEL = re.compile(r"^(lifter_|meo_)|Starter Lifter", re.I)
OWN_CRAFT_VALUE_GUESS = 200_000.0     # value of a co-located own satellite when we know nothing better
WARN_KINDS = ("cryo_ullage", "coolant_loop", "thermal_bus", "avionics_seu")


def _ro(path):
    return sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5)


def node_conditions() -> dict:
    """node_id -> (debris_t, risk_pct, tick, source). Freshest of live catalog and debris.db."""
    out = {}
    try:
        c = _ro(DEBRIS)
        for tick, node, deb, risk in c.execute(
                "SELECT tick,node_id,orbital_debris_t,collision_risk_pct FROM node_debris "
                "WHERE tick=(SELECT max(tick) FROM node_debris)"):
            out[node] = (deb, risk, tick, "debris.db")
    except sqlite3.Error:
        pass
    try:
        cat = json.loads(CATALOG.read_text())
        t = cat.get("tick")
        for n in cat.get("nodes", []):
            if n["id"] not in out or (t or 0) >= out[n["id"]][2]:
                out[n["id"]] = (n.get("orbital_debris_t"), n.get("collision_risk_pct"), t, "live_catalog")
    except (OSError, ValueError, KeyError):
        pass
    return out


def p2p_bids(node_id) -> tuple[dict, dict]:
    files = sorted(glob.glob(str(ROOT / "data" / "market" / "snapshot_*.json")),
                   key=lambda f: int(re.findall(r"(\d+)", Path(f).name)[0]))
    bids, asks = {}, {}
    if not files:
        return bids, asks
    try:
        snap = json.loads(Path(files[-1]).read_text())
        for o in snap.get("orderbook", {}).get("orders", []):
            c, px = o["commodity"], float(o["limit_price"])
            if o["side"] == "buy" and o["node_id"] == node_id:
                bids[c] = max(bids.get(c, 0.0), px)
            elif o["side"] == "sell":
                asks[c] = min(asks.get(c, 1e18), px)
    except (OSError, ValueError, KeyError):
        pass
    return bids, asks


def read_states(con) -> tuple[list, int | None]:
    row = con.execute("SELECT tick, data FROM packets WHERE kind='telemetry_pulse' ORDER BY seq DESC LIMIT 1").fetchone()
    if not row:
        return [], None
    tick, data = row[0], json.loads(row[1])
    asms = data.get("assemblies") or []
    cash = data.get("cash")
    nodes = node_conditions()
    states = []
    for a in asms:
        if not ROCKET_LABEL.search(a.get("label") or "") or a.get("in_transit"):
            continue
        node = a.get("node_id") or ""
        if node.startswith("earth"):
            continue
        aid = a["assembly_id"]
        arr = con.execute("SELECT max(tick) FROM v_events WHERE category='logistics' AND message LIKE ? "
                          "AND message LIKE ?", (f"%{aid}%", f"%arrived at {node}%")).fetchone()[0]
        warns = [r[0] for r in con.execute(
            "SELECT message FROM v_events WHERE message LIKE ? AND tick >= ?", (f"%({aid})%", arr or 0))]
        kinds = sorted({k for m in warns for k in WARN_KINDS if f"[{k}]" in m}
                       | ({"thermal_bus"} if any("THERMAL RUNAWAY" in m for m in warns) else set()))
        deb, risk, ntick, src = nodes.get(node, (None, None, None, "none"))
        others = [Craft(assembly_id=o["assembly_id"], label=o.get("label", ""), own=True,
                        value_usd=0.0 if ROCKET_LABEL.search(o.get("label") or "") else OWN_CRAFT_VALUE_GUESS)
                  for o in asms if o is not a and o.get("node_id") == node and not o.get("in_transit")]
        fuel = float(a.get("fuel_t") or 0.0)
        bids, asks = p2p_bids(node)
        states.append(RocketState(
            event="in_orbit", assembly_id=aid, label=a.get("label"),
            vehicle="m3" if (a.get("label") or "").lower().startswith("meo_") else "starter",
            node_id=node, node_debris_t=deb, node_risk_pct=risk, health=a.get("health"),
            bus_temp_k=a.get("bus_temp_k"), warnings=kinds,
            # pulse gives total fuel only: split as hydrolox (upper stage) 0.857 lox / 0.143 lh2
            propellant_t={"lox": fuel * 0.857, "lh2": fuel * 0.143},
            co_located=others, ticks_since_arrival=(tick - arr) if arr is not None else None,
            current_tick=tick, data_tick=ntick, cash=cash, ticks_left=MATCH_TICKS - tick,
            p2p_bids=bids, p2p_asks=asks))
    return states, tick


def _logged_keys() -> set:
    try:
        return {ln.split(" | ")[1] for ln in LOG.read_text().splitlines() if " | " in ln}
    except OSError:
        return set()


def alert(tick, st, d):
    LOG.parent.mkdir(parents=True, exist_ok=True)
    key = f"{st.assembly_id}:{d.action}:{d.urgency.split(':')[0]}"
    if key in _logged_keys():
        return False
    with LOG.open("a") as f:
        f.write(f"tick {tick} | {key} | {st.label} at {st.node_id} | {d.reason} | send: "
                f"{json.dumps(d.actions)}\n")
    return True


def render(st, d) -> str:
    lines = [f"{st.label} ({st.assembly_id}) at {st.node_id}: risk {st.node_risk_pct}% "
             f"debris {st.node_debris_t} t, health {st.health}, bus {st.bus_temp_k} K, "
             f"{st.ticks_since_arrival} ticks since arrival, warnings {st.warnings or '-'}",
             f"  DECISION {d.action.upper()}  [{d.urgency}]  {d.reason}"]
    for r in d.ev_table:
        flag = "*" if r["chosen"] else (" " if r["feasible"] else "x")
        lines.append(f"   {flag} {r['option']:<20} EV ${r['ev_usd']:>12,.0f}   {r['note']}")
    for n in d.notes:
        lines.append(f"  note: {n}")
    lines.append("  operator sends (POST /v1/company/actions), NOT sent by this tool:")
    for a in d.actions:
        lines.append("   " + json.dumps(a))
    return "\n".join(lines)


def sample_states():
    """The two cases we meet next: a spent rocket at a safe node (meo_ring) and at a dirty node (leo_return)."""
    out = []
    for veh, label, prop in (("starter", "lifter_6", {"lox": 8.0, "lh2": 1.4}),
                             ("m3", "meo_lifter_1", {"lox": 4.0, "lh2": 0.7})):
        common = dict(event="in_orbit", label=label, assembly_id=f"asm-SAMPLE-{veh}", vehicle=veh,
                      health=0.98, bus_temp_k=281.0, warnings=["cryo_ullage"], ticks_since_arrival=2,
                      propellant_t=prop, current_tick=1990, ticks_left=8090)
        out.append(RocketState(node_id="meo_ring", node_debris_t=0.7, node_risk_pct=1.3,
                               planned_assets_usd_at_node=686_000.0, **common))
        out.append(RocketState(node_id="leo_return", node_debris_t=26.7, node_risk_pct=100.0, **common))
    return out


def once(as_json=False, sample=False):
    if sample:
        states, tick = sample_states(), 1990
    else:
        con = _ro(STREAM)
        states, tick = read_states(con)
        con.close()
    out = []
    for st in states:
        d = decide(st)
        if not sample:
            alert(tick, st, d)
        out.append((st, d))
    if as_json:
        print(json.dumps({"tick": tick, "rockets": [
            {"assembly_id": s.assembly_id, "label": s.label, "node_id": s.node_id, **d.to_dict()}
            for s, d in out]}, default=str))
    else:
        print(f"reuse.watch tick {tick}: {len(out)} rocket(s) in orbit" + (" (SAMPLE)" if sample else ""))
        for s, d in out:
            print(render(s, d))
    return out


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--sample", action="store_true")
    ap.add_argument("--loop", type=float, default=0.0)
    a = ap.parse_args(argv)
    while True:
        once(a.json, a.sample)
        if a.loop <= 0:
            break
        time.sleep(a.loop)


if __name__ == "__main__":
    main()
