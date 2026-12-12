"""Autopilot controller: executes autopilot/plan.json one satellite at a time as a restartable
state machine. DRY-RUN by default (prints and logs, sends nothing).

Live sending needs ALL of: --live, --max-spend-usd N, --plan PATH. The file autopilot/STOP halts
sending at once. Hard rules (cannot be overridden by the plan):
  * never launch when the target orbit's collision risk > --risk-limit (default 20 %) or unknown,
    or when its debris rose by more than --debris-rise-t over the last two readings;
  * never send a spending step if cash after it would fall below --cash-floor (default $500k),
    or if total autopilot spend would exceed --max-spend-usd;
  * never advance on a failed receipt: the unit is halted and an alert is written (no retry);
  * launch only with clear weather and wind shear < 25 m/s, never with weather_override.

State lives in autopilot/data/state_<plan_id>.json; every batch has the deterministic key
ap-<plan_id>-u<unit>-<step>, so a resend after a crash is deduplicated by the server.
"""
from __future__ import annotations

import json
import sqlite3
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from client import actions as A

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
PAD = "earth_spaceport_america"
STOP_FILE = HERE / "STOP"

# What worked on the live server today (receipts 932..1610). Starter Lifter to leo_return.
STARTER = {
    "blueprint": "bp_starter_lifter_mk1", "ascent_program": "gnc-37417", "azimuth_deg": 47.72,
    "first_leg_node": "leo_return", "build_usd": 185_153.0, "fuel_usd": 110_000.0,
    "buy_t": {"lox": 415.0, "lch4": 91.0, "lh2": 16.0},
    "refuel_t": {"lox": 414.07, "lch4": 90.2, "lh2": 15.73},
}
# M3 from design/actions_plan.py (UNVERIFIED on the server: build price unknown, program name assumed).
M3 = {
    "blueprint": "meo_lifter_m3", "ascent_program": "ascent_m3", "azimuth_deg": 47.72,
    "first_leg_node": "leo_return", "build_usd": 360_000.0, "fuel_usd": 230_000.0,
    "buy_t": {"lox": 859.4, "lch4": 144.0, "lh2": 59.6},
    "refuel_t": {"lox": 858.4, "lch4": 143.0, "lh2": 58.6},
}

STEPS = ("build", "fuel", "refuel", "launch", "transfer", "deploy", "commission", "done")


@dataclass
class Limits:
    max_spend_usd: float = 0.0
    cash_floor: float = 500_000.0
    risk_limit_pct: float = 20.0
    debris_rise_t: float = 2.0
    max_shear_ms: float = 25.0
    receipt_timeout_ticks: int = 40
    flight_timeout_ticks: int = 60


class StreamView:
    """Read-only view of the ingestor's stream.db (or a test copy)."""

    def __init__(self, path: Path):
        self.path = Path(path)

    def _db(self):
        db = sqlite3.connect(f"file:{self.path.resolve()}?mode=ro", uri=True)
        return db

    def max_seq(self) -> int:
        with self._db() as db:
            r = db.execute("SELECT max(seq) FROM packets").fetchone()
        return int(r[0] or 0)

    def after(self, seq: int, kinds: tuple[str, ...]) -> list[dict]:
        q = f"SELECT seq, tick, kind, data FROM packets WHERE seq > ? AND kind IN ({','.join('?' * len(kinds))}) ORDER BY seq"
        with self._db() as db:
            rows = db.execute(q, (seq, *kinds)).fetchall()
        return [{"seq": s, "tick": t, "kind": k, "data": json.loads(d)} for s, t, k, d in rows]

    def pulses(self, n: int = 40) -> list[dict]:
        with self._db() as db:
            rows = db.execute("SELECT tick, data FROM packets WHERE kind='telemetry_pulse' ORDER BY seq DESC LIMIT ?", (n,)).fetchall()
        return [json.loads(d) | {"tick": t} for t, d in reversed(rows)]

    def events_since(self, tick: int) -> list[dict]:
        with self._db() as db:
            rows = db.execute("SELECT tick, data FROM packets WHERE kind='event' AND tick >= ? ORDER BY seq", (tick,)).fetchall()
        return [json.loads(d) | {"tick": t} for t, d in rows]

    def receipts_since(self, tick: int) -> list[dict]:
        with self._db() as db:
            rows = db.execute("SELECT tick, data FROM packets WHERE kind='action_receipt' AND tick >= ? ORDER BY seq", (tick,)).fetchall()
        return [json.loads(d) | {"tick": t} for t, d in rows]


def orbit_conditions(node_id: str, debris_db: Path | None, live_catalog: Path | None) -> dict:
    """Latest debris / risk readings for a node from debris.db and the saved free /v1/catalog GET."""
    pts = []
    if debris_db and Path(debris_db).exists():
        db = sqlite3.connect(f"file:{Path(debris_db).resolve()}?mode=ro", uri=True)
        pts += [(t, d, r) for t, d, r in db.execute(
            "SELECT tick, orbital_debris_t, collision_risk_pct FROM node_debris WHERE node_id=? ORDER BY tick", (node_id,))]
    if live_catalog and Path(live_catalog).exists():
        c = json.loads(Path(live_catalog).read_text())
        for n in c.get("nodes", []):
            if n["id"] == node_id:
                pts.append((c.get("tick", 0), n["orbital_debris_t"], n["collision_risk_pct"]))
    pts.sort()
    if not pts:
        return {"known": False}
    out = {"known": True, "tick": pts[-1][0], "debris_t": pts[-1][1], "risk_pct": pts[-1][2]}
    out["debris_rise_t"] = pts[-1][1] - pts[-2][1] if len(pts) >= 2 else 0.0
    return out


@dataclass
class Controller:
    plan: dict
    stream: StreamView
    client: object | None = None
    live: bool = False
    limits: Limits = field(default_factory=Limits)
    state_path: Path | None = None
    debris_db: Path | None = ROOT / "data" / "debris.db"
    live_catalog: Path | None = HERE / "data" / "live_catalog.json"
    stop_file: Path = STOP_FILE
    log: Callable[[str], None] = print
    good_ticks_fn: Callable | None = None      # (tick) -> [(tick, tof_hours, dv)] for the MEO leg

    def __post_init__(self):
        if self.live:
            if self.client is None:
                raise SystemExit("--live needs an API client")
            if self.limits.max_spend_usd <= 0:
                raise SystemExit("--live needs --max-spend-usd > 0")
        pid = self.plan.get("plan_id", "ap1")
        self.state_path = self.state_path or HERE / "data" / f"state_{pid}.json"
        self.state = self._load()
        self.sent: list[tuple[str, list[dict]]] = []      # dry-run and live: what was (or would be) sent
        self.alerts: list[str] = []

    # ------------------------------------------------------------------ plan
    @property
    def pid(self) -> str:
        return self.plan.get("plan_id", "ap1")

    def vehicle(self) -> dict:
        v = dict(STARTER if self.plan.get("orbit", "leo_return") == "leo_return" else M3)
        v.update(self.plan.get("vehicle", {}))
        return v

    def units(self) -> list[dict]:
        n, t = int(self.plan.get("n_sats", 0)), int(self.plan.get("tenders", 0))
        sat = {"kind": "sat", "blueprint": self.plan.get("blueprint", "beam_sat_1t"), "kit_usd": self.plan.get("kit_usd", 103_230.0)}
        ten = {"kind": "tender", "blueprint": self.plan.get("tender_blueprint", "repair_tender_mk1"), "kit_usd": 101_370.0}
        order = ([ten] * t + [sat] * n) if self.plan.get("tender_first", False) else ([sat] * n + [ten] * t)
        return [dict(u, idx=i) for i, u in enumerate(order)]

    def key(self, unit: int, step: str) -> str:
        return A.idem_key(f"ap-{self.pid}-u{unit}", step)

    # ------------------------------------------------------------------ state
    def _load(self) -> dict:
        if self.state_path and self.state_path.exists():
            return json.loads(self.state_path.read_text())
        return {"unit": 0, "step": "build", "ids": {}, "pending": None, "spent_usd": 0.0, "halted": None,
                "stop_buying": False, "start_tick": None, "rev_at_start": None}

    def _save(self) -> None:
        if self.live or self.state_path.parent.exists():
            self.state_path.parent.mkdir(parents=True, exist_ok=True)
            self.state_path.write_text(json.dumps(self.state, indent=1))

    def alert(self, msg: str) -> None:
        self.alerts.append(msg)
        self.log(f"ALERT {msg}")
        try:
            with open(self.state_path.parent / "alerts.log", "a") as f:
                f.write(f"{time.strftime('%H:%M:%S')} {msg}\n")
        except OSError:
            pass

    # ------------------------------------------------------------------ actions per step
    def batch(self, unit: dict, step: str) -> tuple[list[dict], float, int]:
        """(actions, estimated spend, receipts expected) for one step of one unit."""
        v, i = self.vehicle(), unit["idx"]
        ids = self.state["ids"].get(str(i), {})
        rocket = ids.get("rocket", f"<rocket_u{i}>")
        kit = ids.get("kit", f"{self.pid}_kit_{i}")
        sat = ids.get("sat", f"<sat_u{i}>")
        if step == "build":
            acts = [A.build_assembly(v["blueprint"], PAD, label=f"{self.pid}_lifter_{i}"),
                    A.build_assembly(unit["blueprint"], PAD, packed=True, label=f"{self.pid}_kit_{i}")]
            return acts, v["build_usd"] + unit["kit_usd"], 2
        if step == "fuel":
            acts = [A.bind_flight_software(rocket, "ascent", v["ascent_program"])]
            for c, q in v["buy_t"].items():
                acts += A.split_spot_buys(PAD, c, q)
            return acts, v["fuel_usd"], len(acts)
        if step == "refuel":
            r = v["refuel_t"]
            return [A.refuel_assembly(rocket, lox_tonnes=r["lox"], lch4_tonnes=r["lch4"], lh2_tonnes=r["lh2"])], 0.0, 1
        if step == "launch":
            return [A.launch_transit(rocket, v["first_leg_node"], launch_azimuth_deg=v["azimuth_deg"], kits=[kit],
                                     weather_override=False)], 0.0, 1
        if step == "transfer":
            tof = ids.get("tof_hours", 0.0) or 1.0
            return [A.launch_transit(rocket, self.plan["orbit"], tof_hours=tof)], 0.0, 1
        if step == "deploy":
            return [A.build("deploy_kit", kit_id=kit, label=f"{self.pid}_{unit['kind']}_{i}")], 0.0, 1
        if step == "commission":
            # receipts 1312 / 1610: beam_sat_autonomy_v1 = edge-37510 on the beam sat, v5 = edge-37738 on tenders
            prog = (self.plan.get("site_autonomy_program", "edge-37510") if unit["kind"] == "sat"
                    else self.plan.get("tender_autonomy_program", "edge-37738"))
            return [A.build("scrap_assembly", assembly_id=rocket),
                    A.build("bind_site_autonomy", assembly_id=sat, program_id=prog),
                    A.set_policy(sat, enabled=True, duty_cycle=1.0)], 0.0, 3
        raise ValueError(step)

    def preview(self) -> list[tuple[str, list[dict]]]:
        """The full action list for the next unit (placeholders where receipt ids are not known yet)."""
        u = self.units()[self.state["unit"]] if self.state["unit"] < len(self.units()) else None
        if u is None:
            return []
        out = []
        for s in STEPS[:-1]:
            if s == "transfer" and self.plan.get("orbit", "leo_return") == "leo_return":
                continue
            out.append((self.key(u["idx"], s), self.batch(u, s)[0]))
        return out

    # ------------------------------------------------------------------ gates
    def latest(self) -> dict:
        p = self.stream.pulses(1)
        return p[-1] if p else {}

    def gate(self, step: str, cost: float, pulse: dict) -> str | None:
        """Return None when the step may be sent, else the reason it is blocked."""
        if self.stop_file.exists():
            return "STOP file present"
        if self.state.get("halted"):
            return f"halted: {self.state['halted']}"
        if cost > 0:
            if self.state["stop_buying"] and step == "build":
                return "stop-buying rule tripped (realised marginal ROI below plan)"
            if self.state["spent_usd"] + cost > self.limits.max_spend_usd and self.live:
                return f"spend ceiling: {self.state['spent_usd'] + cost:,.0f} > {self.limits.max_spend_usd:,.0f}"
            cash = float(pulse.get("cash", 0.0))
            if cash - cost < self.limits.cash_floor:
                return f"cash floor: {cash:,.0f} - {cost:,.0f} < {self.limits.cash_floor:,.0f}"
        if step in ("build", "launch", "transfer"):
            target = self.plan.get("orbit", "leo_return")
            oc = orbit_conditions(target, self.debris_db, self.live_catalog)
            if not oc["known"]:
                return f"no debris/risk reading for {target}"
            if oc["risk_pct"] > self.limits.risk_limit_pct:
                return f"{target} collision risk {oc['risk_pct']:.1f} % > {self.limits.risk_limit_pct} %"
            if oc["debris_rise_t"] > self.limits.debris_rise_t:
                return f"{target} debris rising +{oc['debris_rise_t']:.1f} t"
        if step == "launch":
            w = pulse.get("home_weather", {})
            if w.get("clearance") != "clear":
                return f"weather {w.get('clearance')}"
            if float(w.get("wind_shear_ms", 99)) >= self.limits.max_shear_ms:
                return f"wind shear {w.get('wind_shear_ms'):.1f} m/s"
        if step == "transfer":
            fn = self.good_ticks_fn
            if fn is None:
                try:
                    from design.study import good_ticks as fn  # noqa: PLC0415
                except Exception as exc:  # noqa: BLE001
                    return f"no transfer planner ({type(exc).__name__})"
            t = int(pulse.get("tick", 0))
            good = [g for g in fn(t, 2) if g[0] == t]
            if not good:
                return "waiting for a good MEO departure tick"
            self.state["ids"].setdefault(str(self.state["unit"]), {})["tof_hours"] = good[0][1]
        return None

    # ------------------------------------------------------------------ receipts
    def check_pending(self) -> None:
        pend = self.state["pending"]
        if not pend:
            return
        rows = self.stream.after(pend["after_seq"], ("action_receipt", "flight_playback"))
        recs = [r for r in rows if r["kind"] == "action_receipt"][: pend["n"]]
        now = self.latest().get("tick", pend["tick"])
        if len(recs) < pend["n"]:
            if now - pend["tick"] > self.limits.receipt_timeout_ticks:
                self.halt(f"unit {self.state['unit']} step {pend['step']}: {len(recs)} of {pend['n']} receipts after "
                          f"{now - pend['tick']} ticks")
            return
        bad = [r for r in recs if not r["data"].get("ok")]
        if bad:
            self.halt(f"unit {self.state['unit']} step {pend['step']} failed: {bad[0]['data'].get('summary', '')[:160]}")
            return
        ids = self.state["ids"].setdefault(str(self.state["unit"]), {})
        for r in recs:
            cid = r["data"].get("created_id") or ""
            summ = r["data"].get("summary", "")
            if pend["step"] == "build" and cid.startswith("asm"):
                ids["rocket"] = cid
            elif pend["step"] == "build" and cid.startswith("kit"):
                ids["kit"] = cid
            elif pend["step"] == "deploy" and cid.startswith("asm"):
                ids["sat"] = cid
        if pend["step"] in ("launch",):
            flights = [r for r in rows if r["kind"] == "flight_playback"]
            fl = [f for f in flights if f["data"].get("assembly_id") == ids.get("rocket")]
            summ = recs[0]["data"].get("summary", "")
            if not fl and "ORBIT ACHIEVED" not in summ:
                if now - pend["tick"] > self.limits.flight_timeout_ticks:
                    self.halt(f"unit {self.state['unit']}: no flight outcome")
                return
            if fl and fl[-1]["data"].get("outcome") not in ("success", "orbit_achieved", "arrived"):
                self.halt(f"unit {self.state['unit']}: flight outcome {fl[-1]['data'].get('outcome')}")
                return
        self.log(f"receipts ok: unit {self.state['unit']} step {pend['step']}")
        self.state["pending"] = None
        self.advance()

    def advance(self) -> None:
        s = STEPS.index(self.state["step"]) + 1
        nxt = STEPS[s]
        if nxt == "transfer" and self.plan.get("orbit", "leo_return") == "leo_return":
            nxt = "deploy"
        if nxt == "done":
            self.state["unit"] += 1
            nxt = "build"
        self.state["step"] = nxt
        self._save()

    def halt(self, why: str) -> None:
        self.state["halted"] = why
        self.state["pending"] = None
        self._save()
        self.alert(why)

    # ------------------------------------------------------------------ one loop
    def step(self) -> str:
        """Run one control cycle. Returns a status word."""
        if self.stop_file.exists():
            self.log("STOP file present: nothing sent")
            return "stopped"
        self.check_pending()
        if self.state.get("halted"):
            return "halted"
        if self.state["pending"]:
            return "waiting"
        if self.state["unit"] >= len(self.units()):
            return "complete"
        unit = self.units()[self.state["unit"]]
        step = self.state["step"]
        acts, cost, n = self.batch(unit, step)
        pulse = self.latest()
        why = self.gate(step, cost, pulse)
        key = self.key(unit["idx"], step)
        if why:
            self.log(f"hold u{unit['idx']} {step}: {why}")
            return "blocked"
        if step == "transfer":
            acts, cost, n = self.batch(unit, step)
        self.sent.append((key, acts))
        if not self.live:
            self.log(f"DRY-RUN would send {key}: " + json.dumps(acts))
            return "dry-run"
        if self.stop_file.exists():
            return "stopped"
        after = self.stream.max_seq()
        try:
            res = self.client.post_actions(acts, key)
        except Exception as exc:  # noqa: BLE001  (ApiError, AmbiguousSubmit, transport)
            self.halt(f"send {key} failed: {type(exc).__name__}: {str(exc)[:160]} (not retried)")
            return "halted"
        if not res.ok:
            self.halt(f"send {key} rejected: {res.raw}")
            return "halted"
        self.state["spent_usd"] += cost
        self.state["pending"] = {"step": step, "key": key, "after_seq": after, "n": n,
                                 "tick": int(pulse.get("tick", 0)), "dedup": res.deduplicated}
        if self.state["start_tick"] is None:
            self.state["start_tick"] = int(pulse.get("tick", 0))
            self.state["rev_at_start"] = float(pulse.get("beamed_power_revenue_usd", 0.0)) + float(pulse.get("orbital_compute_revenue_usd", 0.0))
        self._save()
        self.log(f"sent {key} queued={res.queued} dedup={res.deduplicated}")
        return "sent"

    # ------------------------------------------------------------------ watchdog
    def watchdog(self) -> dict:
        ps = self.stream.pulses(40)
        if not ps:
            return {"alerts": ["no telemetry"]}
        last = ps[-1]
        rev = lambda p: float(p.get("beamed_power_revenue_usd", 0.0)) + float(p.get("orbital_compute_revenue_usd", 0.0))
        span = max(1, last["tick"] - ps[0]["tick"])
        rev_tick = (rev(last) - rev(ps[0])) / span
        ours = [a for a in last.get("assemblies", []) if str(a.get("label", "")).startswith(self.pid)]
        sats = [a for a in ours if "_sat_" in a.get("label", "")]
        out = {"tick": last["tick"], "cash": last.get("cash"), "fleet": [(a.get("label"), a.get("health")) for a in ours],
               "rev_per_tick": round(rev_tick, 1), "alerts": []}
        if self.state.get("start_tick") is not None and self.state["spent_usd"] > 0:
            out["rolling_roi"] = round((rev(last) - (self.state["rev_at_start"] or 0.0)) / self.state["spent_usd"], 3)
        # health falling faster than the plan assumed
        assumed = float(self.plan.get("assumed_wear_per_tick", 1e-4))
        first = {a["assembly_id"]: (ps[0]["tick"], a.get("health", 0)) for a in ps[0].get("assemblies", [])}
        for a in ours:
            if a["assembly_id"] in first:
                t0, h0 = first[a["assembly_id"]]
                rate = (h0 - a.get("health", 0)) / max(1, last["tick"] - t0)
                if rate > 3 * assumed and rate > 2e-4:
                    out["alerts"].append(f"{a.get('label')} health falling {rate:.5f}/tick (plan {assumed:.5f})")
            if a.get("health", 1) <= 0.15:
                out["alerts"].append(f"{a.get('label')} at health {a.get('health')}: scrap before it becomes a wreck")
        oc = orbit_conditions(self.plan.get("orbit", "leo_return"), self.debris_db, self.live_catalog)
        if oc.get("known") and oc["debris_rise_t"] > self.limits.debris_rise_t:
            out["alerts"].append(f"debris rising at {self.plan.get('orbit')}: +{oc['debris_rise_t']:.1f} t")
        if oc.get("known") and oc["risk_pct"] > self.limits.risk_limit_pct:
            out["alerts"].append(f"collision risk {oc['risk_pct']:.1f} % at {self.plan.get('orbit')}")
        t0 = last["tick"] - 40
        for e in self.stream.events_since(t0):
            m = e.get("message", "")
            if "[thermal_bus]" in m or e.get("category") == "thermal_runaway":
                out["alerts"].append(f"thermal: {m[:120]}")
        for r in self.stream.receipts_since(t0):
            s = r.get("summary", "")
            if "avionics (have 0.00t)" in s or "requires co-located robotic" in s:
                out["alerts"].append(f"repair consumables: {s[:120]}")
                break
        # stop-buying rule: realised revenue per satellite well below the plan after 50 ticks in service
        exp = float(self.plan.get("assumed_rev_per_sat_tick", 0.0))
        if sats and exp > 0 and self.state.get("start_tick") is not None and last["tick"] - self.state["start_tick"] > 50:
            per_sat = rev_tick / len(sats)
            if per_sat < 0.5 * exp:
                if not self.state["stop_buying"]:
                    self.alert(f"realised ${per_sat:,.0f}/sat/tick < half of plan ${exp:,.0f}: no more satellites")
                self.state["stop_buying"] = True
                self._save()
        for a in out["alerts"]:
            self.log(f"WATCH {a}")
        return out
