"""Orchestrator (Claude Fable 5.2): every pass it reads the whole company state, decides what needs doing now, wakes the
standing agents that should act, and creates or retires specialist agents. Specialists are proposal-only: their output
goes to the decision log and, for missions, through the guard. Nothing here sends a game action.
"""
from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor

import context as cx
import guard
import llm
import store

MODELS = {"claude-fable-5-2", "claude-opus-5-5", "claude-sonnet-5-5"}
MAX_SPECIALISTS = 12
S, N = {"type": "string"}, {"type": "number"}


def _obj(p):
    return {"type": "object", "properties": p, "required": list(p), "additionalProperties": False}


ORCH = _obj({"situation": S, "priorities": {"type": "array", "items": S},
             "wake": {"type": "array", "items": {"type": "string", "enum": ["sentinel", "post_mortem", "treasurer", "planner", "flight_software"]}},
             "create_agents": {"type": "array", "items": _obj({"name": S, "model": {"type": "string", "enum": sorted(MODELS)},
                                                                "goal": S, "every_ticks": N})},
             "retire_agents": {"type": "array", "items": S}})
SPEC = _obj({"findings": S, "proposals": {"type": "array", "items": _obj({"kind": S, "detail": S, "est_cost_usd": N})}})
SYSTEM = ("You orchestrate the agent team of the space company Star Flex in the Space Race simulation. Goal: the highest net "
          "economic value and the furthest reach by the end of the match, inside the owners' policy. Each pass, from the state "
          "given: say what is happening, list what needs doing now in priority order, wake the standing agents that should act "
          "this pass, create specialist agents for work nobody covers (one clear goal each, the cheapest model that can do it: "
          "Sonnet for watching and routine, Opus for engineering, Fable for judgement), and retire specialists whose goal is done. "
          "Use the measured facts in the state, never older estimates. Agents propose; a guard and the owners' policy decide spending.")


def digest(db, mdb, client, tick) -> dict:
    p = cx.pulse(mdb)
    return {"tick": tick, "cash": p.get("cash"), "assets": p.get("assemblies"), "weather": p.get("home_weather"),
            "standing": cx.standing(client), "node_risk": cx.node_risk(client)["nodes"], "market": cx.market(client),
            "policy": guard.load("policy.json"), "qualified": {k: v for k, v in guard.load("qualified.json").items() if k != "retired_star_fleet"},
            "receipts": cx.receipts(mdb, tick - 40, tick, 30), "events": [e.get("message", "")[:200] for e in cx.events(mdb, tick - 40, tick, 30)],
            "recent_decisions": [{k: d[k] for k in ("tick", "agent", "guard")} | {"out": json.dumps(d["output"])[:300]} for d in store.recent(db, 12)],
            "specialists": store.kv_get(db, "specialists", {}),
            "measured_facts": open(cx.ROOT / "README.md").read().split("## What the swarm has learned")[1].split("## Running")[0][:4000]}


def orchestrate(db, mdb, client, tick):
    state = digest(db, mdb, client, tick)
    r = llm.ask(SYSTEM, state, ORCH, max_tokens=6000, model="claude-fable-5-2")
    if not r or "data" not in r:
        return None
    out, specs = r["data"], store.kv_get(db, "specialists", {})
    for name in out["retire_agents"]:
        specs.pop(name, None)
    for a in out["create_agents"]:
        if a["model"] in MODELS and (a["name"] in specs or len(specs) < MAX_SPECIALISTS):
            specs[a["name"]] = {"model": a["model"], "goal": a["goal"][:800], "every_ticks": max(2, int(a["every_ticks"])), "since": tick}
    store.kv_set(db, "specialists", specs)
    for name in out["wake"]:
        store.kv_set(db, f"ran:{name}", -10**9)
    store.record(db, tick, "orchestrator", "every pass", f"orch:{tick}", out, model=r["model"], source="claude",
                 latency_ms=r["latency_ms"], usage=r["usage"])
    due = [(n, s) for n, s in specs.items() if tick - store.kv_get(db, f"ran:spec:{n}", -10**9) >= s["every_ticks"]]

    def run(item):
        n, s = item
        sysmsg = f"You are the specialist agent '{n}' of the space company Star Flex. Your one goal: {s['goal']} Report findings and concrete proposals with costs. You propose only."
        return n, s, llm.ask(sysmsg, state, SPEC, max_tokens=4000, model=s["model"], effort=None)

    with ThreadPoolExecutor(max_workers=8) as ex:
        for n, s, res in ex.map(run, due):
            if res and "data" in res:
                store.record(db, tick, f"spec:{n}", f"every {s['every_ticks']} ticks", f"spec:{n}:{tick}", res["data"],
                             model=res["model"], source="claude", latency_ms=res["latency_ms"], usage=res["usage"])
            store.kv_set(db, f"ran:spec:{n}", tick)
    return {"summary": f"{out['situation'][:160]} | wake {out['wake']} | specialists {sorted(specs)}"}
