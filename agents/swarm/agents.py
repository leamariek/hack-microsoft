"""The five agents of Star Fleet. Each has one job, one trigger, one typed output.

An agent never sends a game action. It reads facts, decides, and writes a decision. guard.py turns a
mission proposal into an order or refuses it. The executor in ground/ is the only sender.
Each agent also has a deterministic rule so the swarm keeps deciding when Claude is unreachable.
"""
from __future__ import annotations

import json
from pathlib import Path

import context as cx
import guard
import llm
import store

HERE = Path(__file__).resolve().parent
ROLE = ("You are one agent in the swarm that runs the space company Star Fleet in the Space Race simulation. "
        "Decide from the facts given, in plain words, with numbers. You propose, a deterministic guard enforces policy, "
        "a separate executor sends actions. One tick is 8.64 simulated hours. ")


def _obj(props: dict) -> dict:
    return {"type": "object", "properties": props, "required": list(props), "additionalProperties": False}


S, N, B = {"type": "string"}, {"type": "number"}, {"type": "boolean"}


def _decide(db, tick, agent, trigger, key, system, payload, schema, rule):
    """Claude first, deterministic rule as fallback. Returns the output dict and its source."""
    r = llm.ask(ROLE + system, payload, schema)
    if r and "data" in r:
        return r["data"], "claude", r
    out = rule(payload)
    why = "no credentials" if r is None else r.get("error", "error")
    return out, f"rule ({why})", {"model": "", "latency_ms": 0, "usage": (0, 0)}


# ---------------- Sentinel ----------------
SENTINEL_SCHEMA = _obj({
    "nodes": {"type": "array", "items": _obj({"node": S, "verdict": {"type": "string", "enum": ["go", "hold", "no_go"]}, "reason": S})},
    "recommended_node": S, "market_note": S, "summary": S})


def sentinel_rule(p):
    lim = p["policy"]["max_collision_risk_pct"]
    nodes = [{"node": n, "verdict": "go" if v["risk_pct"] <= lim and n not in p["policy"]["forbidden_nodes"] else "no_go",
              "reason": f"risk {v['risk_pct']}% vs limit {lim}%, debris {v['debris_t']} t"} for n, v in p["node_risk"].items()]
    go = [n["node"] for n in nodes if n["verdict"] == "go" and n["node"] in ("geo_ring", "meo_ring")]
    return {"nodes": nodes, "recommended_node": go[0] if go else "", "market_note": "", "summary": "rule: risk limit only"}


def sentinel(db, mdb, client, tick):
    risk = cx.node_risk(client)
    for n, v in risk["nodes"].items():
        db.execute("INSERT OR IGNORE INTO samples VALUES (?,?,?,?)", (tick, n, v["debris_t"], v["risk_pct"]))
    trend = {}
    for n in risk["nodes"]:
        rows = db.execute("SELECT tick, debris_t, risk_pct FROM samples WHERE node=? ORDER BY tick DESC LIMIT 6", (n,)).fetchall()
        trend[n] = [{"tick": t, "debris_t": d, "risk_pct": r} for t, d, r in reversed(rows)]
    payload = {"tick": tick, "policy": guard.load("policy.json"), "node_risk": risk["nodes"], "trend": trend,
               "market": cx.market(client), "home_weather": cx.pulse(mdb).get("home_weather")}
    out, src, meta = _decide(db, tick, "sentinel", "interval", f"sentinel:{tick // 40}",
                             "Your job: sentinel. Give a go, hold or no_go for every orbital node from collision risk, debris trend and "
                             "the policy limit, name the best node for earning hardware (beamed energy or compute) and note what the "
                             "market prices mean. A node above the policy risk limit or on the forbidden list is always no_go. "
                             "Our fleet of six was destroyed in leo_return when debris rose from 7.5 t to 76 t.",
                             payload, SENTINEL_SCHEMA, sentinel_rule)
    for n in out["nodes"]:  # the guard has the last word: an agent cannot wave a risky node through
        v = risk["nodes"].get(n["node"])
        if v and n["verdict"] == "go" and (v["risk_pct"] > payload["policy"]["max_collision_risk_pct"] or n["node"] in payload["policy"]["forbidden_nodes"]):
            n["verdict"], n["reason"] = "no_go", "overruled by guard: " + n["reason"]
    store.record(db, tick, "sentinel", "every 40 ticks", f"sentinel:{tick // 40}", out, model=meta["model"], source=src,
                 latency_ms=meta["latency_ms"], usage=meta["usage"])
    store.kv_set(db, "sentinel", {"tick": tick, "out": out, "risk": {n: v["risk_pct"] for n, v in risk["nodes"].items()}})
    return out


# ---------------- Post-mortem ----------------
PM_SCHEMA = _obj({
    "incident": S, "cause": S, "timeline": {"type": "array", "items": S}, "contributing": {"type": "array", "items": S},
    "what_would_have_saved_it": S,
    "rule_changes": {"type": "array", "items": _obj({"rule": S, "param": S, "value": N})},
    "confidence": {"type": "string", "enum": ["low", "medium", "high"]}})


def pm_rule(p):
    return {"incident": f"{len(p['loss_events'])} loss events, ticks {p['window'][0]} to {p['window'][1]}", "cause": "not analysed: Claude unreachable",
            "timeline": [f"tick {e['tick']}: {e['message'][:120]}" for e in p["loss_events"][:8]], "contributing": [],
            "what_would_have_saved_it": "", "rule_changes": [], "confidence": "low"}


def post_mortem(db, mdb, client, tick):
    if not llm.available()[0]:
        return None  # an incident is analysed once, by Claude: wait for credentials instead of spending the key on a rule
    after = store.kv_get(db, "pm_after_tick", 0)
    losses = cx.loss_events(mdb, after)
    if not losses:
        return None
    lo, hi = losses[0]["tick"], losses[-1]["tick"]
    key = f"postmortem:{lo}:{hi}"
    if store.seen(db, key):
        return None
    payload = {"tick": tick, "window": [lo, hi], "loss_events": losses[:40], "health_series": cx.health_series(mdb, max(0, lo - 300), hi + 20),
               "receipts": [r for r in cx.receipts(mdb, max(0, lo - 300), hi + 20, 400) if not r["ok"] or "repair" in r["summary"]][-40:],
               "node_risk_now": cx.node_risk(client)["nodes"], "policy": guard.load("policy.json"),
               "tunable_params": list(guard.TIGHTER)}
    out, src, meta = _decide(db, tick, "post_mortem", "loss events", key,
                             "Your job: post-mortem. From the evidence, state what was lost, the cause, a short timeline, what would have "
                             "saved the hardware, and rule changes. A rule change names one of tunable_params and a value, and should "
                             "tighten the envelope so this loss cannot repeat. Say what the evidence does not show.",
                             payload, PM_SCHEMA, pm_rule)
    if not src.startswith("claude"):
        return None  # Claude failed this time: try again on the next pass
    applied = []
    for ch in out.get("rule_changes", []):
        verdict, why = guard.check_policy_change(ch)
        if verdict == "accepted":
            guard.apply_policy_change(ch)
        applied.append({"change": ch, "guard": verdict, "reason": why})
    out["guard_on_rule_changes"] = applied
    store.record(db, tick, "post_mortem", f"{len(losses)} loss events", key, out, guard="see rule changes", model=meta["model"],
                 source=src, latency_ms=meta["latency_ms"], usage=meta["usage"])
    store.kv_set(db, "pm_after_tick", hi)
    return out


# ---------------- Treasurer ----------------
TR_SCHEMA = _obj({"verdict": {"type": "string", "enum": ["go", "hold"]}, "available_usd": N, "max_units": N,
                  "break_even_ticks_allowed": N, "reason": S})


def _money(mdb, client, db):
    p, s, pol = cx.pulse(mdb), cx.standing(client), guard.load("policy.json")
    cash = p.get("cash") or s.get("cash") or 0.0
    spent = store.kv_get(db, "spent_by_swarm", 0.0)
    cap = pol.get("spend_cap_usd")
    avail = max(0.0, min(cap - spent if cap is not None else float("inf"), cash - pol["cash_floor_usd"]))
    return {"cash": cash, "debt": p.get("credit_debt", 0.0), "spent_by_swarm": spent, "available_usd": round(avail),
            "standing": s, "policy": pol, "ticks_left": max(0, 10080 - (p.get("tick") or 0)),
            "ticks_to_finals_1630": store.kv_get(db, "ticks_to_finals", None)}


def tr_rule(p):
    return {"verdict": "go" if p["available_usd"] > 400000 else "hold", "available_usd": p["available_usd"],
            "max_units": p["available_usd"] // 480000, "break_even_ticks_allowed": p["ticks_left"] // 2, "reason": "rule: cap and floor only"}


def treasurer(db, mdb, client, tick):
    payload = dict(_money(mdb, client, db), tick=tick)
    key = f"treasurer:{tick // 100}"
    out, src, meta = _decide(db, tick, "treasurer", "interval", key,
                             "Your job: treasurer. Decide whether the company may spend on a new mission now, how much, and how many "
                             "satellites at about 480,000 USD each that allows. available_usd is already capped by the spend cap and "
                             "the cash floor and you may not exceed it. Net economic value is cash plus hardware in orbit (active "
                             "off-Earth hardware counts 1.10 times, a wreck 0.05 times) minus debt. Give the longest payback in ticks "
                             "you accept given the ticks left.",
                             payload, TR_SCHEMA, tr_rule)
    out["available_usd"] = min(float(out["available_usd"]), payload["available_usd"])
    store.record(db, tick, "treasurer", "every 100 ticks", key, out, model=meta["model"], source=src,
                 latency_ms=meta["latency_ms"], usage=meta["usage"])
    store.kv_set(db, "treasurer", {"tick": tick, "out": out, "cash": payload["cash"]})
    return out


# ---------------- Mission planner ----------------
PL_SCHEMA = _obj({"decision": {"type": "string", "enum": ["fly", "hold"]}, "destination": S, "vehicle": S, "option": S,
                  "payload": S, "count": N, "est_cost_usd": N, "est_rev_per_tick": N, "payback_ticks": N,
                  "needs_qualification": {"type": "array", "items": S}, "reason": S})


def pl_rule(p):
    return {"decision": "hold", "destination": "", "vehicle": "", "option": "", "payload": "", "count": 0, "est_cost_usd": 0,
            "est_rev_per_tick": 0, "payback_ticks": 0, "needs_qualification": [], "reason": "rule: no planning without Claude"}


def planner(db, mdb, client, tick):
    sen, tr = store.kv_get(db, "sentinel"), store.kv_get(db, "treasurer")
    if not sen or not tr:
        return None
    key = f"planner:{tick // 50}"
    if store.seen(db, key):
        return None
    money = _money(mdb, client, db)
    payload = {"tick": tick, "sentinel": sen["out"], "treasurer": tr["out"], "market": cx.market(client),
               "delivery_options": cx.options_table(), "qualified": guard.load("qualified.json"), "policy": money["policy"],
               "ticks_left": money["ticks_left"], "open_orders": [f.name for f in (HERE / "orders").glob("*.json")]}
    out, src, meta = _decide(db, tick, "planner", "sentinel and treasurer current", key,
                             "Your job: mission planner. Choose the next mission or hold. Pick a destination the sentinel marked go, "
                             "a delivery option from delivery_options (unreviewed study numbers: say so), the payload (beamed-energy "
                             "transmitter or compute cluster, from the market), the count the treasurer allows, cost, income per tick "
                             "and payback. In vehicle give the blueprint id if it exists in qualified, else a short name. List in "
                             "needs_qualification every vehicle or program that is not in qualified.",
                             payload, PL_SCHEMA, pl_rule)
    facts = {"cash": money["cash"], "spent": money["spent_by_swarm"], "node_risk": sen["risk"]}
    verdict, why = guard.check_mission(out, facts)
    store.record(db, tick, "planner", "sentinel go and treasurer verdict", key, out, guard=verdict, guard_reason=why,
                 model=meta["model"], source=src, latency_ms=meta["latency_ms"], usage=meta["usage"])
    if verdict == "accepted":
        (HERE / "orders" / f"order-{tick}.json").write_text(json.dumps({"tick": tick, "order": out, "guard": why}, indent=1))
    store.kv_set(db, "planner", {"tick": tick, "out": out, "guard": verdict, "guard_reason": why})
    return out


# ---------------- Flight software ----------------
FS_SCHEMA = _obj({"target": S, "existing_assets": {"type": "array", "items": S},
                  "work_items": {"type": "array", "items": _obj({"item": S, "tool": S, "pass_signal": S})},
                  "stand_runs_needed": N, "risk": S, "summary": S})


def fs_rule(p):
    return {"target": ", ".join(p["needs_qualification"]), "existing_assets": [], "work_items": [], "stand_runs_needed": 0,
            "risk": "", "summary": "rule: qualification list only"}


def flight_software(db, mdb, client, tick):
    pl = store.kv_get(db, "planner")
    need = (pl or {}).get("out", {}).get("needs_qualification") or []
    if not need:
        return None
    key = "flightsw:" + "|".join(sorted(need))[:150]
    if store.seen(db, key):
        return None
    root = cx.ROOT
    assets = [str(p.relative_to(root)) for d in ("flight/ascent", "flight/heavy", "flight/booster", "astro/highorbit", "astro/solver", "payload/power", "martin/tools", "martin/sim")
              for p in sorted((root / d).glob("*.py"))][:80]
    q = guard.load("qualified.json")
    payload = {"tick": tick, "mission": pl["out"], "needs_qualification": need, "repo_assets": assets, "qualified": q,
               "stand": {"flight_usd": 2000, "autonomy_usd": 750, "runs_left": guard.load("policy.json")["max_stand_runs"] - q["stand_runs_used"]},
               "rules": ["lint and local twin pass before any paid stand run", "never retry a stand run after an ambiguous transport error",
                         "ascent needs an explicit throttle 0.0 cutoff inside a valid orbit", "orbital transfers need an explicit tof_hours"]}
    out, src, meta = _decide(db, tick, "flight_software", "planner needs qualification", key,
                             "Your job: flight-software agent. Turn the planner's qualification needs into a qualification plan: which "
                             "existing files to start from, the work items in order, the tool that checks each and its pass signal, and "
                             "how many paid stand runs are needed at most.",
                             payload, FS_SCHEMA, fs_rule)
    store.record(db, tick, "flight_software", "planner needs: " + ", ".join(need)[:120], key, out, model=meta["model"], source=src,
                 latency_ms=meta["latency_ms"], usage=meta["usage"])
    (HERE / "orders" / "qualification-request.json").write_text(json.dumps({"tick": tick, "request": out}, indent=1))
    return out
