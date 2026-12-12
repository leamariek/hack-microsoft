#!/usr/bin/env python3
"""Launch-cycle daemon: repeats build, fuel, launch, deploy, bind, dispose, unattended.

  python3 ground/cycle.py --dry-run                  # reads match.db only, prints the next batch, sends nothing
  python3 ground/cycle.py --live [--resume]          # lead only, needs ground/state/cycle_approval.json

One wave flies K rockets (K = cash and cap permitting, at most 4: the server allows 4 surface launches per tick).
Phases, each one batch of at most 64 actions, each sent only after the previous one is confirmed:

  build   rocket + packed kit per rocket                 (spends)
  bind    ascent flight software on each rocket
  buy     propellant at the pad                          (spends)
  refuel  load the rockets from pad inventory
  launch  weather gated, never weather_override          (scrub: hold, re-send under a new key)
  arrive  no send: waits for "<rocket> arrived at leo_return" in the CURRENT stream epoch
  deploy  deploy_kit at the destination
  activate bind autonomy, set_policy, scrap the spent stage

Safety rules (each one has a test in ground/tests/test_cycle.py):
- State is a JSON file written before every send. A restart re-sends the same idempotency key (deduplicated by
  the server), never a new one, and never re-sends after a timeout.
- Receipts are matched in order and checked against a regex per action. An ok receipt that does not match
  (a manual action, a ghost from a rollback) stops the daemon loudly.
- A stream epoch change is a server rollback. The daemon sends nothing, waits for the replay to settle, stops
  if ghost receipts of the discarded timeline executed, else drops every step whose receipt tick lies in the
  discarded window and redoes it under a new key (epoch is part of the key).
- Cash floor, cumulative spend cap and wave count come from the lead's approval file. A stale feed holds, and the
  daemon sends nothing until it has seen the feed advance once after its own start.
- Debris gate: before a wave starts and before every step up to and including launch, the destination's
  collision risk must be known and at or below max_collision_risk_pct. LEO went from 37% to 100% between ticks
  1530 and 1670 and killed the fleet: a satellite launched into that loses about 2% health per tick.
- Receipts of the keeper (repairs) are skipped by pattern instead of being counted as ours.
- STOP file: soft (default) halts before any new spend or launch; steps after launch (deploy, bind, scrap)
  still finish because an undisposed stage shatters. A STOP file containing "hard" stops everything now.
- A stopped daemon refuses to start again without --resume.
"""
from __future__ import annotations

import argparse
import fcntl
import json
import math
import os
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import matchdb  # noqa: E402
from client import ApiError, idempotency_key  # noqa: E402

STATE_DIR = Path(__file__).resolve().parent / "state"
SCRUB_RE = re.compile(r"scrub|weather hold|held on pad|aborted safely", re.I)
PHASES = ["build", "bind", "buy", "refuel", "launch", "arrive", "deploy", "activate"]
PRE_LAUNCH = {"build", "bind", "buy", "refuel", "launch"}
FLAG_PHASE = {"asm": "build", "kit": "build", "bound": "bind", "fueled": "refuel", "launched": "launch",
              "arrived": "arrive", "sat": "deploy", "autonomy": "activate", "policy": "activate", "scrapped": "activate"}
MAX_PER_TICK_LAUNCHES = 4

DEFAULTS = {
    "approved": False, "max_waves": 0, "wave_max": 1, "cash_floor": 500000.0, "spend_cap": 0.0,
    "rocket_blueprint": "bp_starter_lifter_mk1", "sat_blueprint": "compute_sat_mk1",
    "node": "earth_spaceport_america", "destination": "leo_return", "azimuth_deg": 47.72,
    "ascent_program": "ascent_v1", "booster_program": None, "autonomy_program": "compute_sat_autonomy_v4",
    "per_rocket_t": {"lox": 415.0, "lch4": 91.0, "lh2": 16.0},
    "refuel_t": {"lox_tonnes": 414.07, "lch4_tonnes": 90.2, "lh2_tonnes": 15.73}, "fuel_full_t": 520.0,
    "est_cost": {"rocket": 185153.0, "kit": 172050.0, "fuel": 106439.0}, "cost_margin": 1.05,
    "max_shear_ms": 32.0, "clearance_ok": ["clear"],
    "receipt_timeout_ticks": 30, "arrival_timeout_ticks": 40, "settle_ticks": 6, "settle_timeout_ticks": 200,
    "cash_wait_ticks": 600, "stale_s": 30.0, "gap_ticks": 0,
    # Debris gate: no wave starts and nothing is spent or launched while the destination's collision risk (free
    # GET /v1/catalog, at most one pull per risk_poll_ticks) is above the limit or unknown. null disables the gate.
    "max_collision_risk_pct": 15.0, "risk_poll_ticks": 10,
    # Receipts of our other senders (ops/keeper.py repairs) share the stream: they are skipped, never matched.
    "ignore_receipt_re": r"robotic repair|off-Earth repair|cannot be field-repaired",
}


class Halt(Exception):
    """Loud stop: persisted, nothing is retried."""

    def __init__(self, reason, kind="failure"):
        super().__init__(reason)
        self.reason, self.kind = reason, kind


class Rollback(Exception):
    def __init__(self, new_epoch):
        super().__init__(f"epoch -> {new_epoch}")
        self.new_epoch = new_epoch


def write_json(path: Path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, indent=1))
    os.replace(tmp, path)


def load_config(path: Path | None, overrides: dict | None = None) -> dict:
    cfg = json.loads(json.dumps(DEFAULTS))
    raw = json.loads(path.read_text()) if path and path.exists() else {}
    for src in (raw, overrides or {}):
        unknown = set(src) - set(DEFAULTS)
        if unknown:
            raise ValueError(f"unknown approval keys {sorted(unknown)}")
        cfg.update(src)
    return cfg


def validate_live(cfg: dict) -> list[str]:
    errs = []
    if cfg.get("approved") is not True:
        errs.append("approval file missing or approved != true")
    if not cfg["spend_cap"] > 0:
        errs.append("spend_cap must be > 0")
    if not cfg["max_waves"] > 0:
        errs.append("max_waves must be > 0")
    if not 1 <= cfg["wave_max"] <= MAX_PER_TICK_LAUNCHES:
        errs.append(f"wave_max must be 1..{MAX_PER_TICK_LAUNCHES} (server cap: 4 surface launches per tick)")
    if cfg["cash_floor"] < 0:
        errs.append("cash_floor must be >= 0")
    return errs


# ---------------------------------------------------------------- planning (pure, shared with --dry-run)

def labels(wave_no: int, i: int, attempt: int) -> dict:
    s = f"r{attempt}" if attempt else ""
    return {"rocket": f"rk{wave_no}_{i}{s}", "kit": f"kt{wave_no}_{i}{s}", "sat": f"sat{wave_no}_{i}{s}"}


def _flag(r: dict, name: str):
    return (r.get("f") or {}).get(name)


def unit_cost(cfg: dict, learned: dict | None) -> float:
    c = dict(cfg["est_cost"])
    c.update(learned or {})
    return c["rocket"] + c["kit"] + c["fuel"]


def fuel_chunks(cfg: dict, k: int) -> list[dict]:
    """spot_trade is capped at 500 t per action: split each commodity into equal chunks."""
    out = []
    for com, per in cfg["per_rocket_t"].items():
        total = per * k
        n = max(1, math.ceil(total / 500.0))
        for j in range(n):
            out.append({"id": f"{com}{j}", "commodity": com, "t": round(total / n, 2)})
    return out


def plan_phase(phase: str, cfg: dict, w: dict) -> list[dict]:
    """Items still missing for this phase. Empty list means the phase is complete."""
    node, dest = cfg["node"], cfg["destination"]
    plan = []
    for r in w["rockets"]:
        i, lab = r["i"], labels(w["no"], r["i"], w["attempt"])
        if phase == "build" and not _flag(r, "asm"):
            plan.append({"tag": "rocket_build", "r": i, "critical": True,
                         "a": {"kind": "build_assembly", "blueprint_id": cfg["rocket_blueprint"], "node_id": node,
                               "label": lab["rocket"]},
                         "re": rf"built '{re.escape(lab['rocket'])}' \((asm[\w-]+)\)"})
        if phase == "build" and not _flag(r, "kit"):
            plan.append({"tag": "kit_build", "r": i, "critical": True,
                         "a": {"kind": "build_assembly", "blueprint_id": cfg["sat_blueprint"], "node_id": node,
                               "packed": True, "label": lab["kit"]},
                         "re": rf"packed payload kit '{re.escape(lab['kit'])}' \((kit[\w-]+)"})
        if phase == "bind" and not _flag(r, "bound"):
            progs = [("ascent", cfg["ascent_program"])] + ([("booster_landing", cfg["booster_program"])]
                                                          if cfg.get("booster_program") else [])
            for ph, prog in progs:
                plan.append({"tag": "bind", "r": i, "critical": True,
                             "a": {"kind": "bind_flight_software", "assembly_id": _flag(r, "asm")["v"], "phase": ph,
                                   "program_id": prog},
                             "re": rf"bound .*'{re.escape(prog)}'.* to {re.escape(_flag(r, 'asm')['v'])}\b"})
        if phase == "refuel" and not _flag(r, "fueled"):
            plan.append({"tag": "refuel", "r": i, "critical": True,
                         "a": {"kind": "refuel_assembly", "assembly_id": _flag(r, "asm")["v"], **cfg["refuel_t"]},
                         "re": rf"refueled {re.escape(_flag(r, 'asm')['v'])} at {re.escape(node)}: onboard now ([\d.]+)t total"})
        if phase == "deploy" and not _flag(r, "sat"):
            plan.append({"tag": "deploy", "r": i, "critical": True,
                         "a": {"kind": "deploy_kit", "kit_id": _flag(r, "kit")["v"], "label": lab["sat"]},
                         "re": rf"deployed kit \S+ as '{re.escape(lab['sat'])}' \((asm[\w-]+)\) at {re.escape(dest)}\b"})
        if phase == "activate":
            sat = _flag(r, "sat")["v"] if _flag(r, "sat") else None
            if sat and not _flag(r, "autonomy"):
                plan.append({"tag": "autonomy", "r": i, "critical": True,
                             "a": {"kind": "bind_site_autonomy", "assembly_id": sat, "program_id": cfg["autonomy_program"]},
                             "re": rf"bound Edge Site Autonomy '{re.escape(cfg['autonomy_program'])}'.* to {re.escape(sat)}\b"})
            if sat and not _flag(r, "policy"):
                plan.append({"tag": "policy", "r": i, "critical": True,
                             "a": {"kind": "set_policy", "assembly_id": sat, "enabled": True, "duty_cycle": 1.0},
                             "re": rf"updated policy on {re.escape(sat)}\b"})
            if not _flag(r, "scrapped"):
                plan.append({"tag": "scrap", "r": i, "critical": False,
                             "a": {"kind": "scrap_assembly", "assembly_id": _flag(r, "asm")["v"]}, "re": r".*"})
    if phase == "buy":
        for ch in fuel_chunks(cfg, len(w["rockets"])):
            if ch["id"] not in w.get("bought", {}):
                plan.append({"tag": "buy", "r": None, "chunk": ch["id"], "critical": True,
                             "a": {"kind": "spot_trade", "node_id": node, "commodity": ch["commodity"],
                                   "delta_tonnes": ch["t"]},
                             "re": rf"bought [\d.]+t {ch['commodity']} at {re.escape(node)} for \$([\d,]+)"})
    if phase == "launch":
        todo = [r for r in w["rockets"] if not _flag(r, "launched")][:MAX_PER_TICK_LAUNCHES]
        for r in todo:
            plan.append({"tag": "launch", "r": r["i"], "critical": True,
                         "a": {"kind": "launch_transit", "assembly_id": _flag(r, "asm")["v"], "destination_node": dest,
                               "launch_azimuth_deg": cfg["azimuth_deg"], "kits": [_flag(r, "kit")["v"]]},
                         "re": r"ORBIT ACHIEVED"})
    return plan


def phase_complete(phase: str, cfg: dict, w: dict) -> bool:
    if phase == "arrive":
        return all(_flag(r, "arrived") for r in w["rockets"])
    if phase == "activate":
        return all(_flag(r, "sat") and _flag(r, "autonomy") and _flag(r, "policy")
                   and (_flag(r, "scrapped") or _flag(r, "scrap_failed")) for r in w["rockets"])
    return not plan_phase(phase, cfg, w)


def new_wave(no: int, k: int) -> dict:
    return {"no": no, "k": k, "attempt": 0, "step": None, "n_steps": {}, "bought": {}, "disposal_failed": [],
            "rockets": [{"i": i, "f": {}} for i in range(k)]}


def wave_cost(w: dict) -> float:
    c = sum((f.get("cost") or 0) for r in w["rockets"] for f in r["f"].values() if isinstance(f, dict))
    return c + sum(b.get("cost", 0) for b in w.get("bought", {}).values())


def log_line(logf: Path | None, event: str, **kw):
    rec = {"t": round(time.time(), 3), "event": event, **kw}
    print(json.dumps(rec, separators=(",", ":")), flush=True)
    if logf:
        logf.parent.mkdir(parents=True, exist_ok=True)
        with logf.open("a") as f:
            f.write(json.dumps(rec, separators=(",", ":")) + "\n")


# ---------------------------------------------------------------- the daemon

class CycleDaemon:
    def __init__(self, cfg: dict, client, db, state_dir: Path = STATE_DIR, sleep=time.sleep, clock=time.time,
                 poll_s: float = 0.5, on_poll=None, resume: bool = False):
        self.cfg, self.client, self.db = cfg, client, db
        self.dir, self.sleep, self.clock, self.poll_s, self.on_poll = state_dir, sleep, clock, poll_s, on_poll
        self.path = state_dir / "cycle.json"
        self.stop_path = state_dir / "STOP"
        self.logf = state_dir / "cycle.log.jsonl"
        self.resume = resume
        self._seen = (matchdb.head(db)[0], matchdb.latest_tick(db))
        self._last_adv = float("-inf")  # stale until the feed is seen advancing: a frozen feed at start sends nothing
        self._held = set()
        self._risk = None  # {"tick", "risk_pct", "debris_t"} of the destination, from the catalog
        self._risk_try_tick = None
        self._ignore = re.compile(cfg["ignore_receipt_re"]) if cfg.get("ignore_receipt_re") else None
        self.st = json.loads(self.path.read_text()) if self.path.exists() else {
            "version": 1, "session": f"s{int(time.time())}", "status": "new", "reason": None, "epoch": None,
            "next_wave": 1, "waves_done": 0, "launches": 0, "spent_closed": 0.0, "unit": {}, "wave": None,
            "last_wave_tick": 0, "history": []}

    # ---- plumbing
    def log(self, event, **kw):
        log_line(self.logf, event, **kw)

    def save(self):
        self.st["updated"] = time.time()
        write_json(self.path, self.st)

    @property
    def w(self):
        return self.st["wave"]

    def epoch(self) -> int:
        return matchdb.head(self.db)[0]

    def tick(self) -> int:
        return matchdb.latest_tick(self.db, self.epoch())

    def pulse(self):
        return matchdb.pulse_in_epoch(self.db, self.epoch())

    def spent(self) -> float:
        return self.st["spent_closed"] + (wave_cost(self.w) if self.w else 0.0)

    def _idle(self):
        if self.on_poll:
            self.on_poll()
        self.sleep(self.poll_s)
        if self.on_poll:  # again after the wait, so a hook sees the tick that just landed before the next send
            self.on_poll()
        cur = (self.epoch(), self.tick())
        if cur != self._seen:
            self._seen, self._last_adv = cur, self.clock()

    def stale(self) -> bool:
        return self.clock() - self._last_adv > self.cfg["stale_s"]

    def _receipts(self, epoch, after_seq):
        got = matchdb.receipts_in_epoch(self.db, epoch, after_seq)
        if self._ignore:
            got = [g for g in got if not self._ignore.search(str(g["data"].get("summary")))]
        return got

    def debris_ok(self) -> bool:
        """True when the destination's collision risk is known, fresh and within the limit."""
        lim = self.cfg.get("max_collision_risk_pct")
        if lim is None:
            return True
        t, every = self.tick(), max(1, int(self.cfg["risk_poll_ticks"]))
        if self._risk_try_tick is None or t - self._risk_try_tick >= every or t < self._risk_try_tick:
            self._risk_try_tick = t
            try:
                cat = self.client.catalog()
                node = next((n for n in cat.get("nodes") or [] if n.get("id") == self.cfg["destination"]), None)
                if node is not None and node.get("collision_risk_pct") is not None:
                    self._risk = {"tick": t, "risk_pct": float(node["collision_risk_pct"]),
                                  "debris_t": node.get("orbital_debris_t")}
                    self.st["debris"] = {**self._risk, "limit_pct": lim, "node": self.cfg["destination"]}
                    self.save()
            except Exception as e:  # no reading is a hold, never a go
                self.log("CATALOG_ERROR", error=type(e).__name__)
        r = self._risk
        fresh = r is not None and 0 <= t - r["tick"] <= 3 * every
        if fresh and r["risk_pct"] <= lim:
            self._release("HOLD_DEBRIS")
            return True
        self._hold_log("HOLD_DEBRIS", node=self.cfg["destination"], limit_pct=lim,
                       risk_pct=r["risk_pct"] if fresh else None, debris_t=r["debris_t"] if fresh else None)
        return False

    def _hold_log(self, name, **kw):
        if name not in self._held:
            self._held.add(name)
            self.log(name, **kw)

    def _release(self, name):
        if name in self._held:
            self._held.discard(name)
            self.log(name + "_END")

    def stop_mode(self):
        if not self.stop_path.exists():
            return None
        return "hard" if "hard" in self.stop_path.read_text().lower() else "soft"

    def _sync(self):
        e = self.epoch()
        if self.st["epoch"] is None:
            self.st["epoch"] = e
            self.save()
        elif e != self.st["epoch"]:
            raise Rollback(e)

    # ---- main loop
    def run(self) -> str:
        if self.st["status"] == "stopped" and self.st.get("reason_kind") != "stop_file" and not self.resume:
            self.log("REFUSED", reason=self.st["reason"], hint="read the reason, fix the cause, restart with --resume")
            return "refused"
        self.st.update(status="running", reason=None, reason_kind=None)
        self.save()
        self.log("START", session=self.st["session"], wave=self.st["next_wave"], resumed=bool(self.w))
        while True:
            try:
                self._sync()
                res = self._step()
                if res:
                    return res
            except Rollback as rb:
                try:
                    self._recover(rb.new_epoch)
                except Halt as h:
                    return self._halt(h)
            except Halt as h:
                return self._halt(h)

    def _halt(self, h: Halt) -> str:
        self.st.update(status="stopped", reason=h.reason, reason_kind=h.kind)
        self.save()
        self.log("STOPPED" if h.kind != "stop_file" else "STOPPED_BY_FILE", reason=h.reason)
        return "stopped"

    def _step(self):
        if self.w is None:
            return self._start_wave()
        phase = self._phase()
        if phase is None:
            return self._close_wave()
        if phase == "arrive":
            self._wait_arrival()
        else:
            self._send_phase(phase)
        return None

    def _phase(self):
        for p in PHASES:
            if not phase_complete(p, self.cfg, self.w):
                return p
        return None

    # ---- wave start and close
    def _start_wave(self):
        cfg = self.cfg
        mode = self.stop_mode()
        if mode:
            raise Halt("stop file present, no new wave", "stop_file")
        if self.st["waves_done"] >= cfg["max_waves"]:
            self.st.update(status="finished", reason="max_waves reached")
            self.save()
            self.log("FINISHED", reason="max_waves reached", waves=self.st["waves_done"])
            return "finished"
        start_tick = self.tick()
        while True:
            self._sync()
            if self.stop_mode():
                raise Halt("stop file present while waiting for cash", "stop_file")
            p = self.pulse()
            if p is None:
                self._hold_log("HOLD_NO_PULSE")
                self._idle()
                continue
            if self.stale():
                self._hold_log("HOLD_STALE")
                self._idle()
                continue
            self._release("HOLD_STALE")
            if not self.debris_ok():
                self._idle()
                continue
            per = unit_cost(cfg, self.st["unit"]) * cfg["cost_margin"]
            cash = p["data"]["cash"]
            k_cap = int((cfg["spend_cap"] - self.spent()) // per)
            if k_cap < 1:
                self.st.update(status="finished", reason="spend cap reached")
                self.save()
                self.log("FINISHED", reason="spend cap reached", spent=self.spent(), cap=cfg["spend_cap"])
                return "finished"
            k_cash = int((cash - cfg["cash_floor"]) // per)
            k = min(cfg["wave_max"], k_cap, k_cash, MAX_PER_TICK_LAUNCHES)
            if k >= 1:
                break
            self._hold_log("HOLD_CASH", cash=cash, floor=cfg["cash_floor"], need_per_launch=round(per))
            if self.tick() - start_tick > cfg["cash_wait_ticks"]:
                self.st.update(status="finished", reason="cash floor: waited too long")
                self.save()
                self.log("FINISHED", reason="cash floor")
                return "finished"
            self._idle()
        self._release("HOLD_CASH")
        self.st["wave"] = new_wave(self.st["next_wave"], k)
        self.st["epoch"] = self.epoch()
        self.save()
        self.log("WAVE_START", wave=self.w["no"], k=k, cash=cash, est_per_launch=round(per))
        return None

    def _close_wave(self):
        w = self.w
        cost = wave_cost(w)
        if w["k"] and cost:
            fuel = sum(b.get("cost", 0) for b in w["bought"].values())
            rocket = [r["f"]["asm"]["cost"] for r in w["rockets"] if (r["f"].get("asm") or {}).get("cost")]
            kit = [r["f"]["kit"]["cost"] for r in w["rockets"] if (r["f"].get("kit") or {}).get("cost")]
            if rocket and kit and fuel:
                self.st["unit"] = {"rocket": sum(rocket) / len(rocket), "kit": sum(kit) / len(kit), "fuel": fuel / w["k"]}
        self.st["spent_closed"] += cost
        self.st["waves_done"] += 1
        self.st["launches"] += w["k"]
        self.st["next_wave"] = w["no"] + 1
        self.st["last_wave_tick"] = self.tick()
        rec = {"wave": w["no"], "k": w["k"], "cost": cost, "sats": [r["f"]["sat"]["v"] for r in w["rockets"]],
               "tick": self.tick(), "epoch": self.epoch()}
        self.st["history"] = (self.st["history"] + [rec])[-50:]
        failed = w["disposal_failed"]
        self.st["wave"] = None
        self.save()
        self.log("WAVE_DONE", **rec)
        if failed:
            raise Halt(f"stage disposal failed for {failed}: spent stages left in orbit shatter within about 120 "
                       "ticks; lead decides (move or retry scrap), then restart with --resume")
        if self.cfg["gap_ticks"]:
            t0 = self.tick()
            while self.tick() - t0 < self.cfg["gap_ticks"]:
                self._sync()
                self._idle()
        return None

    # ---- gates
    def _spend_est(self, phase) -> float:
        u = dict(self.cfg["est_cost"])
        u.update(self.st["unit"] or {})
        k = self.w["k"]
        return {"build": k * (u["rocket"] + u["kit"]), "buy": k * u["fuel"]}.get(phase, 0.0) * self.cfg["cost_margin"]

    def _gate(self, phase):
        t0 = self.tick()
        while True:
            self._sync()
            mode = self.stop_mode()
            if mode == "hard" or (mode and phase in PRE_LAUNCH):
                raise Halt(f"stop file present before {phase} (wave {self.w['no']} resumable)", "stop_file")
            p = self.pulse()
            if p is None:
                self._hold_log("HOLD_NO_PULSE")
                self._idle()
                continue
            if self.stale():
                self._hold_log("HOLD_STALE")
                self._idle()
                continue
            self._release("HOLD_STALE")
            if phase in PRE_LAUNCH and not self.debris_ok():
                self._idle()
                continue
            d = p["data"]
            est = self._spend_est(phase)
            if est and d["cash"] - est < self.cfg["cash_floor"]:
                self._hold_log("HOLD_CASH", phase=phase, cash=d["cash"], need=round(est))
                if self.tick() - t0 > self.cfg["cash_wait_ticks"]:
                    raise Halt(f"cash floor: {d['cash']:.0f} - {est:.0f} < {self.cfg['cash_floor']:.0f} before {phase}")
                self._idle()
                continue
            if phase == "launch":
                wx = d.get("home_weather") or {}
                shear = wx.get("wind_shear_ms")
                if wx.get("clearance") not in self.cfg["clearance_ok"] or shear is None or shear > self.cfg["max_shear_ms"]:
                    self._hold_log("HOLD_WEATHER", clearance=wx.get("clearance"), shear=shear)
                    self._idle()
                    continue
                self._release("HOLD_WEATHER")
            if phase == "deploy":
                bad = [r for r in self.w["rockets"] if not _flag(r, "sat") and not self._arrival_ok(r, d)]
                if bad:
                    self._hold_log("HOLD_ARRIVAL", rockets=[_flag(r, "asm")["v"] for r in bad])
                    if self.tick() - t0 > self.cfg["arrival_timeout_ticks"]:
                        raise Halt("deploy gate: arrival evidence in the current epoch missing "
                                   f"for {[_flag(r, 'asm')['v'] for r in bad]}")
                    self._idle()
                    continue
                self._release("HOLD_ARRIVAL")
            self._release("HOLD_CASH")
            return

    # ---- send a phase
    def _send_phase(self, phase):
        w = self.w
        while True:
            if w["step"] is None:
                self._gate(phase)
                plan = plan_phase(phase, self.cfg, w)
                if not plan:
                    return
                n = w["n_steps"][phase] = w["n_steps"].get(phase, 0) + 1
                e = self.epoch()
                key = idempotency_key("cyc", self.st["session"], w["no"], phase, f"e{e}a{w['attempt']}n{n}")
                w["step"] = {"phase": phase, "key": key, "epoch": e, "cursor_seq": matchdb.head(self.db)[1],
                             "sent_tick": self.tick(), "state": "sending", "plan": plan}
                self.save()  # persisted before the send: a crash re-sends the same key
            step = w["step"]
            if step["state"] == "sending":
                self._post(step)
            res = self._await(step)
            w["step"] = None
            self.save()
            if res == "scrub":
                self.log("RECEIPT_SCRUB", wave=w["no"])
                continue
            return

    def _post(self, step):
        actions = [p["a"] for p in step["plan"]]
        self.log("SEND", phase=step["phase"], key=step["key"], kinds=[a["kind"] for a in actions])
        try:
            r = self.client.send_actions(actions, step["key"])
        except ApiError as e:
            raise Halt(f"send rejected ({step['phase']}): {e}")
        except Exception as e:  # ambiguous transport state: the same key is safe to repeat
            raise Halt(f"send uncertain ({type(e).__name__}): key {step['key']} is safe to repeat (--resume)")
        step["state"] = "sent"
        self.save()
        self.log("SENT", phase=step["phase"], queued=r.get("queued"), dedup=r.get("deduplicated"))

    def _await(self, step):
        n = len(step["plan"])
        while True:
            self._sync()
            got = self._receipts(step["epoch"], step["cursor_seq"])
            if len(got) >= n:
                return self._apply(step, got[:n])
            if self.tick() - step["sent_tick"] > self.cfg["receipt_timeout_ticks"]:
                raise Halt(f"no receipts for {step['phase']} within {self.cfg['receipt_timeout_ticks']} ticks "
                           f"({len(got)}/{n}); NOT re-sending, check the stream")
            if self.stop_mode() == "hard":
                raise Halt("hard stop file while waiting for receipts", "stop_file")
            self._idle()

    def _apply(self, step, got):
        errs, scrub = [], False
        for pa, g in zip(step["plan"], got):
            d, summ = g["data"], str(g["data"].get("summary"))
            if d.get("command_id") or d.get("queued_for_pass_tick") is not None:
                errs.append(f"{pa['tag']}: command queued for an off-Earth pass ({summ!r}); queued commands are not handled")
                continue
            if d.get("ok"):
                m = re.search(pa["re"], summ)
                if not m:
                    errs.append(f"unexpected ok receipt for {pa['tag']}: {summ!r} (foreign action or ghost of a rollback)")
                    continue
                err = self._record(pa, m, d, g)
                if err:
                    errs.append(err)
            elif pa["tag"] == "launch" and SCRUB_RE.search(summ):
                scrub = True
            elif not pa["critical"]:
                self.w["disposal_failed"].append(_flag(self.w["rockets"][pa["r"]], "asm")["v"])
                self.w["rockets"][pa["r"]]["f"]["scrap_failed"] = {"t": g["tick"], "e": step["epoch"], "v": summ}
                self.log("NONCRITICAL_FAILURE", tag=pa["tag"], summary=summ)
            else:
                errs.append(f"failed receipt ({pa['tag']}) at tick {g['tick']}: {summ}")
        self.w["step"] = None
        self.save()
        if errs:
            raise Halt("; ".join(errs))
        return "scrub" if scrub else "ok"

    def _record(self, pa, m, d, g):
        w, tag, e = self.w, pa["tag"], self.epoch()
        base = {"t": g["tick"], "e": e}
        cost = None
        cm = re.search(r"for \$([\d,]+)", str(d.get("summary")))
        if cm:
            cost = float(cm.group(1).replace(",", ""))
        r = w["rockets"][pa["r"]] if pa["r"] is not None else None
        if tag == "rocket_build":
            r["f"]["asm"] = {**base, "v": m.group(1), "cost": cost}
        elif tag == "kit_build":
            r["f"]["kit"] = {**base, "v": m.group(1), "cost": cost}
        elif tag == "bind":
            r["f"]["bound"] = base
        elif tag == "buy":
            w["bought"][pa["chunk"]] = {**base, "cost": cost}
        elif tag == "refuel":
            if float(m.group(1)) < self.cfg["fuel_full_t"] - 1.0:
                return f"refuel short: {m.group(1)} t onboard, need {self.cfg['fuel_full_t']} t (launch would fail)"
            r["f"]["fueled"] = base
        elif tag == "launch":
            r["f"]["launched"] = {**base, "trn": d.get("created_id")}
        elif tag == "deploy":
            r["f"]["sat"] = {**base, "v": m.group(1)}
        elif tag == "autonomy":
            r["f"]["autonomy"] = base
        elif tag == "policy":
            r["f"]["policy"] = base
        elif tag == "scrap":
            r["f"]["scrapped"] = base
        return None

    # ---- arrival
    def _at_destination(self, asm, pulse_data) -> bool:
        for x in pulse_data.get("assemblies", []):
            if x.get("assembly_id") == asm:
                return x.get("node_id") == self.cfg["destination"] and not x.get("in_transit")
        return False

    def _arrival_ok(self, r, pulse_data) -> bool:
        a = _flag(r, "arrived")
        if not a:
            return False
        if a["e"] == self.epoch():
            return True  # arrival event seen in the current epoch
        # the arrival predates a rollback (tick before the discarded window): current-epoch state is the evidence
        return self._at_destination(_flag(r, "asm")["v"], pulse_data)

    def _wait_arrival(self):
        w = self.w
        t_launch = max(_flag(r, "launched")["t"] for r in w["rockets"])
        while True:
            self._sync()
            e = self.epoch()
            evs = matchdb.events_in_epoch(self.db, e, 0)
            p = self.pulse()
            for r in w["rockets"]:
                if _flag(r, "arrived"):
                    continue
                asm = _flag(r, "asm")["v"]
                rx = re.compile(rf"^{re.escape(asm)} arrived at {re.escape(self.cfg['destination'])}\b")
                hit = next((ev for ev in evs if rx.search(str(ev["data"].get("message")))), None)
                if hit:
                    r["f"]["arrived"] = {"t": hit["tick"], "e": e}
                    self.log("ARRIVED", rocket=asm, tick=hit["tick"], epoch=e)
                elif p and _flag(r, "launched")["e"] != e and self._at_destination(asm, p["data"]):
                    # launched before a rollback that kept the launch: no event replayed, state shows it there
                    r["f"]["arrived"] = {"t": p["tick"], "e": _flag(r, "launched")["e"]}
                    self.log("ARRIVED_BY_STATE", rocket=asm, tick=p["tick"], epoch=e)
            self.save()
            if phase_complete("arrive", self.cfg, w):
                return
            if self.tick() - t_launch > self.cfg["arrival_timeout_ticks"]:
                missing = [_flag(r, "asm")["v"] for r in w["rockets"] if not _flag(r, "arrived")]
                raise Halt(f"no arrival evidence in epoch {e} for {missing} within {self.cfg['arrival_timeout_ticks']} "
                           "ticks of launch; deploy NOT sent")
            if self.stop_mode() == "hard":
                raise Halt("hard stop file while waiting for arrival", "stop_file")
            self._idle()

    # ---- rollback recovery
    def _recover(self, new_epoch: int):
        old = self.st["epoch"]
        while True:
            rb = matchdb.epoch_first_tick(self.db, new_epoch)
            old_max = matchdb.latest_tick(self.db, old)
            target = max((rb or 0) + self.cfg["settle_ticks"], old_max + 1)
            self.log("ROLLBACK", old_epoch=old, new_epoch=new_epoch, discarded_from_tick=rb, old_last_tick=old_max,
                     settle_until_tick=target)
            polls = 0
            while self.tick() < target and self.epoch() == new_epoch:
                if self.stop_mode() == "hard":
                    raise Halt("hard stop file during rollback settle", "stop_file")
                polls += 1
                if polls > self.cfg["settle_timeout_ticks"] * 4:
                    raise Halt(f"rollback settle timed out at tick {self.tick()} < {target}")
                self._idle()
            if self.epoch() != new_epoch:  # a second rollback while settling: restart with the newest epoch
                old, new_epoch = new_epoch, self.epoch()
                continue
            break
        ghosts = self._receipts(new_epoch, 0)
        if ghosts:
            raise Halt(f"rollback to epoch {new_epoch}: {len(ghosts)} receipts of the discarded timeline executed again "
                       f"({[g['data'].get('summary') for g in ghosts][:3]}); state unknown, lead reconciles "
                       "(the replayed actions may have run against the wrong world)")
        w = self.w
        if w is None:
            if rb is not None and self.st["last_wave_tick"] >= rb and self.st["history"] and \
                    self.st["history"][-1]["epoch"] == old:
                raise Halt(f"rollback discarded finished wave {self.st['history'][-1]['wave']} (ticks >= {rb}): "
                           "its satellites no longer exist; lead reconciles")
            self.st["epoch"] = new_epoch
            self.save()
            return
        lost = self._drop_lost(w, rb, new_epoch)
        w["attempt"] += 1
        w["step"] = None
        self.st["epoch"] = new_epoch
        self.save()
        self.log("ROLLBACK_RECOVERED", wave=w["no"], lost_from=lost, phase_now=self._phase(), spent=self.spent())

    def _drop_lost(self, w, rb, new_epoch):
        """Clear every flag recorded in the discarded window, and everything after the first lost phase."""
        first = None
        if w["step"]:
            first = PHASES.index(w["step"]["phase"])
        for r in w["rockets"]:
            for name, f in r["f"].items():
                if isinstance(f, dict) and f["e"] != new_epoch and rb is not None and f["t"] >= rb:
                    i = PHASES.index(FLAG_PHASE.get(name, "activate"))
                    first = i if first is None else min(first, i)
        for cid, b in w["bought"].items():
            if rb is not None and b["t"] >= rb:
                i = PHASES.index("buy")
                first = i if first is None else min(first, i)
        if first is None:
            return None
        for r in w["rockets"]:
            for name in list(r["f"]):
                if PHASES.index(FLAG_PHASE.get(name, "activate")) >= first:
                    del r["f"][name]
        if first <= PHASES.index("buy"):
            w["bought"] = {}
        w["disposal_failed"] = []
        return PHASES[first]


# ---------------------------------------------------------------- dry run

def dry_run(cfg: dict, db, state_dir: Path = STATE_DIR) -> dict:
    """Reads match.db and the state file. Writes nothing, imports no client, sends nothing."""
    e = matchdb.head(db)[0]
    p = matchdb.pulse_in_epoch(db, e)
    st = json.loads((state_dir / "cycle.json").read_text()) if (state_dir / "cycle.json").exists() else None
    out = {"dry_run": True, "sent": False, "epoch": e, "tick": matchdb.latest_tick(db, e)}
    if not p:
        return {**out, "go": False, "reason": "no telemetry pulse in the current epoch"}
    d = p["data"]
    wx = d.get("home_weather") or {}
    learned = (st or {}).get("unit")
    per = unit_cost(cfg, learned) * cfg["cost_margin"]
    spent = (st or {}).get("spent_closed", 0.0)
    cap = cfg["spend_cap"] if cfg["spend_cap"] > 0 else float("inf")
    k_cash = int((d["cash"] - cfg["cash_floor"]) // per)
    k_cap = int((cap - spent) // per) if cap != float("inf") else 99
    k = max(0, min(cfg["wave_max"], k_cash, k_cap, MAX_PER_TICK_LAUNCHES))
    blockers = []
    if cfg["approved"] is not True:
        blockers.append("no approval file: --live would refuse")
    if cfg["spend_cap"] <= 0:
        blockers.append("spend_cap not set")
    if k < 1:
        blockers.append(f"cash {d['cash']:.0f} - floor {cfg['cash_floor']:.0f} buys no launch at {per:.0f} each" if k_cash < 1
                        else "spend cap reached")
    if (state_dir / "STOP").exists():
        blockers.append("STOP file present")
    stale_eta = None
    out["world"] = {"cash": d["cash"], "weather": wx.get("clearance"), "wind_shear_ms": wx.get("wind_shear_ms"),
                    "launch_weather_ok": wx.get("clearance") in cfg["clearance_ok"]
                    and (wx.get("wind_shear_ms") or 99) <= cfg["max_shear_ms"],
                    "assemblies": [{k_: a.get(k_) for k_ in ("assembly_id", "label", "node_id", "health")}
                                   for a in d.get("assemblies", [])]}
    out["budget"] = {"est_per_launch_incl_margin": round(per), "cash_floor": cfg["cash_floor"], "spend_cap": cfg["spend_cap"],
                     "spent_so_far": spent, "wave_size_k": k, "wave_estimate": round(per * k),
                     "cash_after_wave": round(d["cash"] - per * k)}
    wave = (st or {}).get("wave")
    preview = False
    if wave:
        out["resuming_wave"] = {"no": wave["no"], "k": wave["k"], "attempt": wave["attempt"]}
    else:
        wave = new_wave((st or {}).get("next_wave", 1), max(k, 1))
        preview = True
        for r in wave["rockets"]:  # placeholder ids so later phases render
            r["f"] = {}
    out["go"] = not blockers
    out["blockers"] = blockers
    if st and st.get("status") == "stopped":
        out["blockers"].append(f"daemon stopped: {st.get('reason')} (needs --resume)")
        out["go"] = False
    phase = next((x for x in PHASES if not phase_complete(x, cfg, wave)), None)
    if phase == "arrive":
        out["next_batch"] = {"phase": "arrive", "note": "no send: waiting for the arrival event in the current epoch"}
    elif phase:
        plan = plan_phase(phase, cfg, wave)
        n = wave.get("n_steps", {}).get(phase, 0) + 1
        key = idempotency_key("cyc", (st or {}).get("session", "dry"), wave["no"], phase,
                              f"e{e}a{wave['attempt']}n{n}")
        out["next_batch"] = {"phase": phase, "key": key, "n_actions": len(plan),
                             "actions": [p_["a"] for p_ in plan], "expect": [p_["re"] for p_ in plan],
                             "spend_estimate": 0 if phase not in ("build", "buy") else round(
                                 per * k * (0.6 if phase == "build" else 0.23))}
    ph_notes = {"build": "rocket + packed kit per rocket", "bind": "ascent flight software on each rocket",
                "buy": "lox, lch4, lh2 for K rockets, <= 500 t per trade", "refuel": "load rockets from pad inventory",
                "launch": "only when clearance in %s and shear <= %s; never weather_override" % (
                    cfg["clearance_ok"], cfg["max_shear_ms"]),
                "arrive": "no send: arrival event in the current stream epoch",
                "deploy": "deploy_kit with the kit id from the build receipt, only after arrival",
                "activate": "bind autonomy, set_policy, scrap the spent stage"}
    out["following"] = [{"phase": x, "what": ph_notes[x]} for x in PHASES if x != phase]
    out["preview_only"] = preview
    return out


# ---------------------------------------------------------------- CLI

def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--dry-run", action="store_true")
    g.add_argument("--live", action="store_true")
    ap.add_argument("--resume", action="store_true", help="acknowledge a stopped daemon and continue")
    ap.add_argument("--state-dir", default=str(STATE_DIR))
    ap.add_argument("--wave-max", type=int)
    ap.add_argument("--cash-floor", type=float)
    ap.add_argument("--spend-cap", type=float)
    ap.add_argument("--max-waves", type=int)
    ap.add_argument("--status-port", type=int, default=0)
    a = ap.parse_args(argv)
    sd = Path(a.state_dir)
    over = {k: v for k, v in {"wave_max": a.wave_max, "cash_floor": a.cash_floor, "spend_cap": a.spend_cap,
                              "max_waves": a.max_waves}.items() if v is not None}
    import env
    cfg_env = env.load()
    db = matchdb.connect(cfg_env["db"])
    if a.dry_run:
        cfg = load_config(sd / "cycle_approval.json", over)
        print(json.dumps(dry_run(cfg, db, sd), indent=1))
        return 0
    cfg = load_config(sd / "cycle_approval.json", over)
    errs = validate_live(cfg)
    if errs:
        print("REFUSED: " + "; ".join(errs), file=sys.stderr)
        return 1
    sd.mkdir(parents=True, exist_ok=True)
    lock = open(sd / "cycle.lock", "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        print("REFUSED: another cycle daemon holds ground/state/cycle.lock", file=sys.stderr)
        return 1
    from client import Client
    if a.status_port:
        import threading
        import status
        srv = status.make_server(cfg_env["db"], "127.0.0.1", a.status_port, state_dir=sd)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
    d = CycleDaemon(cfg, Client(cfg_env["api"], cfg_env["token"]), db, sd, resume=a.resume)
    res = d.run()
    return 0 if res == "finished" else 2


if __name__ == "__main__":
    sys.exit(main())
