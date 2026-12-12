"""Durable layer of the swarm: every mission, every asset and every agent decision is a journaled workflow.

Built on the journal and engine in agents/durable/workflows.py (receipt-only advance, outbox mirror to the
Durable Intelligence API). This module adds:

- MISSION: the step workflow for a mission beyond LEO. The executor asks intent(), sends, calls mark_sent();
  a step completes only on the matching action_receipt in ground/match.db.
- Asset lifecycle: commissioning, operating, degraded, critical, lost. Transitions come from telemetry.
- activity(): an agent decision runs exactly once per key. After a crash or restart the recorded result is
  returned and the model is not called again.
- flush(): mirrors unsent journal rows to Durable with their key as Idempotency-Key. An outage never blocks a step.

Nothing here sends a game action.
"""
from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "durable"))
import workflows as wf  # noqa: E402
from durable_client import DurableClient  # noqa: E402

JOURNAL = HERE / "journal.db"

# Receipt patterns marked SEEN are copied from real receipts in match.db. UNVERIFIED ones are tightened after the
# first real receipt: until then a step that never matches ends FAILED at its deadline and is never re-sent.
MISSION = [
    wf.Step("register_vehicle", [(r"^designed parametric vehicle '.+' \(bp-\d+", 1)], param="register_vehicle", deadline_ticks=20,
            note="SEEN at tick 2101"),
    wf.Step("build_vehicle", [(r"^built '.+' \(asm-\d+\)", 1)], spend=True, deadline_ticks=20, note="SEEN"),
    wf.Step("pack_kits", [(r"^packed payload kit '.+' \(kit-\d+", 1)], spend=True, deadline_ticks=20, note="SEEN, one per kit"),
    wf.Step("bind_ascent", [(r"^bound Ascent GNC '.+' \(gnc-\d+\) to ", 1)], deadline_ticks=20, note="SEEN"),
    wf.Step("buy_fuel", [(r"^bought [\d.]+t (lox|lch4|lh2) at ", 2)], spend=True, gate="cash:250000", lease="acquire:pad",
            deadline_ticks=20, note="SEEN; hydrolox stack buys lox and lh2"),
    wf.Step("refuel", [(r"^refueled .+ onboard now", 1)], deadline_ticks=20, note="SEEN"),
    wf.Step("launch", [(r"^ORBIT ACHIEVED", 1)], spend=True, gate="clear_weather", deadline_ticks=30, lease="release:pad", note="SEEN"),
    wf.Step("transfer", [(r"(departed|launched|transit).+(meo_ring|geo_ring|lunar_gateway|eml2_halo|sel1_sentinel)", 1)],
            deadline_ticks=6, note="UNVERIFIED text. Leaves LEO in the deploy window: every tick there is debris exposure"),
    wf.Step("arrive", [(r"arrived at (meo_ring|geo_ring|lunar_gateway|eml2_halo|sel1_sentinel)", 1)], deadline_ticks=400,
            note="UNVERIFIED text; arrival is an event, the executor also checks the asset's node in telemetry"),
    wf.Step("deploy_kits", [(r"^deployed kit .+ at \w+", 1)], deadline_ticks=40, note="SEEN, one per kit"),
    wf.Step("bind_autonomy", [(r"^bound Edge Site Autonomy ", 1), (r"^updated policy on ", 1)], deadline_ticks=40, note="SEEN"),
    wf.Step("dispose_stage", [(r"^scrapped '.+' \(asm-\d+\)", 1)], deadline_ticks=30, note="SEEN at tick 1432"),
]
wf.STEPS["mission"] = MISSION

ASSET_STATES = ("commissioning", "operating", "degraded", "critical", "lost")


def classify(a: dict | None, prev: str | None) -> str:
    """Asset state from one telemetry record (any of the three link tiers)."""
    if a is None:
        return "lost"
    if a.get("status") == "blackout":
        return prev or "operating"  # no data is not a state change
    health = a.get("health")
    if health is None:
        bucket = a.get("health_bucket", "nominal")
        health = {"nominal": 1.0, "degraded": 0.8, "critical": 0.4}.get(bucket, 1.0)
    fault = a.get("has_fault") or a.get("fault_flag")
    temp = a.get("bus_temp_k")
    hot = temp is not None and (temp > 345 or temp < 238)
    power = a.get("power_ratio")
    low_power = (power is not None and power < 0.8) or a.get("power_ok") is False
    if health < 0.6 or (temp is not None and temp > 385):
        return "critical"
    if health < 0.9 or fault or hot or low_power:
        return "degraded"
    return "operating"


class Durable:
    def __init__(self, match_db: sqlite3.Connection, journal_path: Path = JOURNAL, client: DurableClient | None = None):
        self.j = wf.Journal(journal_path)
        self.stream = wf.Stream(match_db)
        self.client = client if client is not None else DurableClient()
        self.engine = wf.Engine(self.j, self.stream, self.client)

    # ---- missions ----
    def start_mission(self, order_id: str, order: dict, register_vehicle: bool) -> dict:
        return self.engine.start(f"mission:{order_id}", "mission", {"order": order, "register_vehicle": register_vehicle})

    def missions(self) -> list[dict]:
        out = []
        for st in self.j.all():
            if st["wf"] == "mission":
                step = self.engine._step(st)
                out.append({"id": st["id"], "status": st["status"], "phase": st["phase"], "step": step.name if step else "done",
                            "reason": st["reason"], "destination": st["params"].get("order", {}).get("destination")})
        return out

    def advance_all(self) -> None:
        for st in self.j.all():
            if st["wf"] == "mission" and st["status"] == "running":
                self.engine.advance(st["id"])

    # ---- assets ----
    def asset_state(self, asset_id: str) -> str | None:
        st = self.j.get(f"asset:{asset_id}")
        return st["phase"] if st else None

    def observe_asset(self, asset_id: str, record: dict | None, tick: int, label: str = "") -> tuple[str | None, str]:
        """Journal a lifecycle transition. Returns (previous, current). The first sight is `commissioning`."""
        iid = f"asset:{asset_id}"
        st = self.j.get(iid)
        if st is None:
            if record is None:
                return None, "lost"
            st = {"id": iid, "wf": "asset", "params": {"label": label}, "step_index": 0, "phase": "commissioning", "status": "running",
                  "reason": None, "epoch": self.stream.epoch(), "cursor_seq": 0, "sent_tick": None, "last_tick": tick}
            self.j.log(iid, tick, "asset_state", {"from": None, "to": "commissioning", "label": label}, f"{iid}:commissioning")
            self.j.save(st)
            return None, "commissioning"
        prev = st["phase"]
        cur = classify(record, prev)
        if cur != prev:
            st["phase"], st["last_tick"] = cur, tick
            if cur == "lost":
                st["status"] = "done"
            self.j.log(iid, tick, "asset_state", {"from": prev, "to": cur}, f"{iid}:{prev}>{cur}:{tick}")
            self.j.save(st)
        return prev, cur

    def assets(self) -> dict:
        return {st["id"][6:]: {"state": st["phase"], "label": st["params"].get("label"), "since_tick": st["last_tick"]}
                for st in self.j.all() if st["wf"] == "asset"}

    # ---- agent decisions as exactly-once activities ----
    def activity_result(self, key: str):
        row = self.j.db.execute("SELECT data FROM history WHERE key=?", (f"activity:{key}",)).fetchone()
        return json.loads(row[0])["result"] if row else None

    def record_activity(self, instance: str, key: str, tick: int, agent: str, result: dict) -> bool:
        return self.j.log(instance, tick, "agent_decision", {"agent": agent, "result": result}, f"activity:{key}")

    # ---- mirror ----
    def flush(self) -> dict:
        sent, pending = self.j.flush(self.client)
        return {"durable_enabled": self.client.enabled, "mirrored_now": sent, "pending": pending,
                "last_error": getattr(self.client, "last_error", None)}

    def status(self) -> dict:
        total = self.j.db.execute("SELECT COUNT(*) FROM history").fetchone()[0]
        pending = self.j.db.execute("SELECT COUNT(*) FROM history WHERE mirrored=0").fetchone()[0]
        err = getattr(self.client, "last_error", None)
        if not self.client.enabled:
            api = "not configured (DURABLE_API_URL and DURABLE_API_KEY in .env)"
        else:
            api = "configured, last send failed" if err else "configured"  # wire proven only by run.py probe --post
        return {"durable_api": api, "durable_last_error": err, "journal_rows": total, "rows_not_yet_mirrored": pending,
                "missions": self.missions(), "assets": self.assets()}
