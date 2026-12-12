"""Facts for the agents: our own database first, then the free public endpoints. Never a metered call."""
from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "ground"))
import env as _env  # noqa: E402
from client import Client  # noqa: E402

ORBIT_NODES = ("leo_return", "leo_freeflyer", "leo_equatorial", "sso_polar", "meo_ring", "geo_ring",
               "llo_depot", "lunar_gateway", "eml2_halo", "eml4_shipyard", "sel1_sentinel")
LOSS_WORDS = ("KESSLER", "shattered", "catastrophic", "RUD", "thermal runaway", "destroyed", "lost")


def open_all():
    cfg = _env.load()
    db = sqlite3.connect(f"file:{cfg['db']}?mode=ro", uri=True, timeout=30)
    return db, Client(cfg["api"], cfg["token"])


def pulse(db) -> dict:
    row = db.execute("SELECT data FROM packets WHERE kind='telemetry_pulse' ORDER BY tick DESC, seq DESC LIMIT 1").fetchone()
    return json.loads(row[0]) if row else {}


def events(db, lo: int, hi: int, limit=400) -> list[dict]:
    rows = db.execute("SELECT tick, data FROM packets WHERE kind='event' AND tick BETWEEN ? AND ? ORDER BY tick LIMIT ?", (lo, hi, limit))
    return [dict(json.loads(d), tick=t) for t, d in rows]


def loss_events(db, after_tick: int) -> list[dict]:
    out = []
    for e in events(db, after_tick + 1, 10**9, 2000):
        m = e.get("message", "")
        if e.get("category") == "impact" or any(w in m for w in LOSS_WORDS):
            out.append({"tick": e["tick"], "category": e.get("category"), "message": m[:240]})
    return out


def receipts(db, lo: int, hi: int, limit=200) -> list[dict]:
    rows = db.execute("SELECT tick, data FROM packets WHERE kind='action_receipt' AND tick BETWEEN ? AND ? ORDER BY tick LIMIT ?", (lo, hi, limit))
    out = []
    for t, d in rows:
        j = json.loads(d)
        out.append({"tick": t, "ok": j.get("ok"), "summary": str(j.get("summary", ""))[:200]})
    return out


def health_series(db, lo: int, hi: int, step=20) -> list[dict]:
    rows = db.execute("SELECT tick, data FROM packets WHERE kind='telemetry_pulse' AND tick BETWEEN ? AND ? AND tick % ? = 0 ORDER BY tick",
                      (lo, hi, step))
    out = []
    for t, d in rows:
        a = json.loads(d).get("assemblies") or []
        out.append({"tick": t, "count": len(a), "health": {x.get("label") or x.get("assembly_id"): x.get("health") for x in a if "health" in x}})
    return out


def node_risk(client) -> dict:
    cat = client.catalog()
    nodes = {n["id"]: {"debris_t": round(n.get("orbital_debris_t", 0.0), 2), "risk_pct": round(n.get("collision_risk_pct", 0.0), 2)}
             for n in cat.get("nodes", []) if n.get("id") in ORBIT_NODES}
    return {"tick": cat.get("tick"), "nodes": nodes}


def market(client) -> dict:
    m = client._request("GET", "/v1/market/macro", retry=True)
    sectors = m.get("sectors") or m.get("macro_economy", {}).get("sectors", {})
    return {k: {"price": round(v.get("clearing_price_usd", 0), 1), "world_supply": round(v.get("tick_world_supply", 0), 1),
                "demand_cap": round(v.get("demand_capacity", 0), 1)} for k, v in sectors.items()}


def standing(client) -> dict:
    lb = client._request("GET", "/v1/leaderboard", retry=True)
    rows = lb.get("leaderboard") or lb.get("rankings") or []
    cid = client.whoami().get("company_id")      # the company whose token we hold
    me = next((r for r in rows if r.get("score", {}).get("company_id") == cid), None)
    idle = sum(1 for r in rows if not r["score"].get("earth_orbit_achieved"))
    s = (me or {}).get("score", {})
    return {"tick": lb.get("tick"), "teams": len(rows), "rank": (me or {}).get("rank"), "nev": s.get("net_economic_value"),
            "cash": s.get("cash"), "debt": s.get("credit_debt"), "leader_nev": rows[0]["score"]["net_economic_value"] if rows else None,
            "idle_teams": idle, "idle_nev": next((r["score"]["net_economic_value"] for r in rows if not r["score"].get("earth_orbit_achieved")), None),
            "match_ticks": 10080}


def options_table() -> list[dict]:
    f = ROOT / "astro" / "highorbit" / "options_table.json"
    if not f.exists():
        return []
    keep = ("option", "vehicle", "launches", "sats", "orbit", "cash_usd", "per_sat_usd", "rev_per_tick", "note")
    rows = [{k: o.get(k) for k in keep} for o in json.loads(f.read_text())]
    return qualified_options() + rows


def qualified_options() -> list[dict]:
    """Delivery options for vehicles that passed the stand, priced from their flight profile (rocket, fuel, kit, 5% margin)."""
    q = json.loads((ROOT / "agents" / "swarm" / "qualified.json").read_text())
    out = []
    for f in sorted((ROOT / "ground" / "profiles").glob("*.json")):
        p = json.loads(f.read_text())
        v = q["vehicles"].get(p.get("rocket_blueprint"))
        if not v:
            continue
        for dest in p.get("destinations", {}):
            if dest not in v["to"]:
                continue
            for name, pay in p.get("payloads", {}).items():
                cost = round((p["est_cost"]["rocket"] + p["est_cost"]["fuel"] + pay["kit_usd"]) * 1.05)
                out.append({"option": f"QUALIFIED {p['rocket_blueprint']} with 1 {name} satellite", "vehicle": p["rocket_blueprint"],
                            "launches": 1, "sats": p.get("max_kits_per_rocket", 1), "orbit": dest, "cash_usd": cost, "per_sat_usd": cost,
                            "rev_per_tick": None, "note": "stand-qualified; cost from the flight profile incl. 5% margin; use this cost in est_cost_usd"})
    return out
