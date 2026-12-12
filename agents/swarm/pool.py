"""Steward pool: one small agent per asset, hundreds at a time, in one process.

A steward owns exactly one assembly. It wakes on that asset's own triggers (first sight, state change, fault,
heartbeat), reads that asset's telemetry and recent events, and proposes actions inside a steward's authority
(set_policy, repair_assembly, bind_site_autonomy). The guard decides, the executor sends. Model calls run
concurrently on a thread pool; database writes stay on the caller's thread.

Durability: each decision is an activity keyed by asset and trigger. A restart returns the recorded result
and does not call the model again. Model: claude-sonnet-5-5. Effort: SWARM_STEWARD_EFFORT when set, else the
model's own default. Nothing here sends a game action.
"""
from __future__ import annotations

import json
import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import guard
import llm
import store

HERE = Path(__file__).resolve().parent
MODEL = "claude-sonnet-5-5"
MAX_WORKERS = 20
HEARTBEAT_TICKS = 200

SYSTEM = ("You are the steward of one spacecraft of the company Star Fleet in the Space Race simulation. You own this "
          "asset only. From its telemetry, its lifecycle state and its recent events, say how it is doing and propose "
          "actions inside your authority: set_policy (duty_cycle 0 to 1.5: lower it to shed heat or save power), "
          "repair_assembly, bind_site_autonomy (a program from qualified_programs). Event messages often name the "
          "remedy: use it. Anything that spends money, moves or scraps the asset is outside your authority: set "
          "escalate and say why. Propose kind none when the asset is fine. One tick is 8.64 simulated hours.")

S, N, B = {"type": "string"}, {"type": "number"}, {"type": "boolean"}
SCHEMA = {"type": "object", "additionalProperties": False,
          "required": ["status", "assessment", "actions", "escalate", "escalate_reason"],
          "properties": {"status": {"type": "string", "enum": ["nominal", "watch", "critical"]}, "assessment": S,
                         "actions": {"type": "array", "items": {
                             "type": "object", "additionalProperties": False, "required": ["kind", "duty_cycle", "program", "reason"],
                             "properties": {"kind": {"type": "string", "enum": ["none", "set_policy", "repair_assembly", "bind_site_autonomy"]},
                                            "duty_cycle": N, "program": S, "reason": S}}},
                         "escalate": B, "escalate_reason": S}}


def rule(payload: dict) -> dict:
    """Deterministic fallback when the model is unreachable."""
    a, state = payload["telemetry"], payload["state"]
    acts = []
    if (a.get("health") or 1.0) < 0.9:
        acts.append({"kind": "repair_assembly", "duty_cycle": -1, "program": "", "reason": "health below 0.90"})
    if (a.get("bus_temp_k") or 0) > 345:
        acts.append({"kind": "set_policy", "duty_cycle": 0.5, "program": "", "reason": "bus above 345 K: halve duty"})
    return {"status": "critical" if state == "critical" else ("watch" if acts else "nominal"), "assessment": "rule only",
            "actions": acts or [{"kind": "none", "duty_cycle": -1, "program": "", "reason": ""}], "escalate": state == "critical",
            "escalate_reason": "critical state" if state == "critical" else ""}


def triggers(asset_id: str, prev: str | None, cur: str, tick: int, last_run: int | None) -> str | None:
    """Why this steward should wake now, as a key that is stable inside its window. None means sleep."""
    if prev is None:
        return "commissioning"
    if cur != prev and not (prev == "commissioning" and cur == "operating"):  # settling in is not news
        return f"{prev}>{cur}@{tick}"
    if cur in ("degraded", "critical"):
        return f"{cur}@{tick // 20}"       # while unhealthy: once per 20 ticks
    if last_run is None or tick - last_run >= HEARTBEAT_TICKS:
        return f"heartbeat@{tick // HEARTBEAT_TICKS}"
    return None


def asset_events(mdb, asset_id: str, label: str, tick: int, back: int = 60) -> list[str]:
    rows = mdb.execute("SELECT tick, data FROM packets WHERE kind='event' AND tick>=? ORDER BY tick DESC LIMIT 300", (tick - back,)).fetchall()
    out = []
    for t, d in rows:
        m = json.loads(d).get("message", "")
        if asset_id in m or (label and label in m):
            out.append(f"tick {t}: {m[:260]}")
        if len(out) >= 8:
            break
    return out[::-1]


class Pool:
    def __init__(self, db, durable, ask=llm.ask, max_workers: int = MAX_WORKERS):
        self.db, self.d, self.ask, self.max_workers = db, durable, ask, max_workers

    def due(self, pulse: dict, mdb=None) -> list[dict]:
        """Observe every asset, journal its lifecycle, and return the stewards that should wake."""
        tick = pulse.get("tick") or 0
        seen = {}
        for a in pulse.get("assemblies") or []:
            seen[a["assembly_id"]] = a
        known = self.d.assets()
        jobs = []
        for aid in set(seen) | {k for k, v in known.items() if v["state"] != "lost"}:
            a = seen.get(aid)
            label = (a or {}).get("label") or known.get(aid, {}).get("label") or ""
            prev, cur = self.d.observe_asset(aid, a, tick, label)
            if cur == "lost":
                continue  # a lost asset is the post-mortem agent's case
            trig = triggers(aid, prev, cur, tick, store.kv_get(self.db, f"steward:{aid}:ran"))
            if not trig:
                continue
            key = f"steward:{aid}:{trig}"
            if self.d.activity_result(key) is not None:
                continue  # decided before a restart: never decide twice
            jobs.append({"asset_id": aid, "key": key, "trigger": trig, "tick": tick,
                         "payload": {"tick": tick, "asset_id": aid, "label": label, "state": cur, "previous_state": prev,
                                     "telemetry": a, "recent_events": asset_events(mdb, aid, label, tick) if mdb is not None else [],
                                     "qualified_programs": list(guard.load("qualified.json").get("autonomy", {}))}})
        return jobs

    def _decide(self, job: dict) -> dict:
        r = self.ask(SYSTEM, job["payload"], SCHEMA, max_tokens=1500, model=MODEL, effort=os.environ.get("SWARM_STEWARD_EFFORT"))
        if r and "data" in r:
            return {"job": job, "out": r["data"], "source": "claude", "meta": r}
        why = "no credentials" if r is None else r.get("error", "error")
        return {"job": job, "out": rule(job["payload"]), "source": f"rule ({why})", "meta": {"model": "", "latency_ms": 0, "usage": (0, 0)}}

    def run(self, jobs: list[dict], asset_ids: set) -> list[dict]:
        """Decide all due stewards concurrently, then journal, guard and file the proposals on this thread."""
        if not jobs:
            return []
        with ThreadPoolExecutor(max_workers=self.max_workers) as ex:
            results = list(ex.map(self._decide, jobs))
        done = []
        for r in results:
            job, out = r["job"], r["out"]
            verdicts = []
            for act in out["actions"]:
                act = dict(act, assembly_id=job["asset_id"])
                verdict, why = guard.check_asset_action(act, asset_ids)
                verdicts.append({"action": act, "guard": verdict, "reason": why})
                if verdict == "accepted":
                    (HERE / "orders").mkdir(exist_ok=True)
                    name = f"asset-{job['asset_id']}-{job['tick']}-{act['kind']}.json"
                    (HERE / "orders" / name).write_text(json.dumps({"tick": job["tick"], "asset_action": act, "guard": why}, indent=1))
            out = dict(out, guard_on_actions=verdicts)
            if not self.d.record_activity(f"asset:{job['asset_id']}", job["key"], job["tick"], "steward", out):
                continue  # another pass recorded it first
            guard_sum = ",".join(sorted({v["guard"] for v in verdicts})) or "n/a"
            store.record(self.db, job["tick"], "steward", f"{job['asset_id']} {job['trigger']}", job["key"], out, guard=guard_sum,
                         model=r["meta"].get("model", ""), source=r["source"], latency_ms=r["meta"].get("latency_ms", 0),
                         usage=r["meta"].get("usage", (0, 0)))
            store.kv_set(self.db, f"steward:{job['asset_id']}:ran", job["tick"])
            done.append({"asset_id": job["asset_id"], "status": out["status"], "escalate": out["escalate"], "guard": guard_sum})
        return done
