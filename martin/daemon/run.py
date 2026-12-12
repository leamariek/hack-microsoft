"""1-tick fast loop.  `python -m daemon.run` (DRY-RUN by default; Ctrl-C to stop; restart any time).

Each loop: read new packets from data/stream.db (read-only) since the daemon's own cursor in
data/control.db, update state, reconcile receipts against sent intents, run the mission state
machine, send due intents (or log them in dry-run), print one status line per tick.

Live sending needs BOTH --live and --max-spend-usd. HITL test-stand runs additionally need
--allow-test-stand.
"""
from __future__ import annotations

import argparse
import json
import signal
import sqlite3
import statistics
import sys
import time
from pathlib import Path

from client.api import AmbiguousSubmit, ApiError, SpaceRaceClient
from .ledger import Ledger
from .market_watch import MarketWatch
from .missions import Due, FirstOrbit, Snapshot

ROOT = Path(__file__).resolve().parents[1]
QUIET_SEVERITIES = {"info", "debug", "notice", "ok", "success", None, ""}


class Stream:
    """Read-only view of the ingestor's stream.db."""

    def __init__(self, path: str | Path):
        self.db = sqlite3.connect(f"file:{Path(path).resolve()}?mode=ro", uri=True, check_same_thread=False)
        self.db.execute("PRAGMA query_only=ON")

    def tail(self) -> tuple[int, int]:
        r = self.db.execute("SELECT stream_epoch, seq FROM packets ORDER BY stream_epoch DESC, seq DESC LIMIT 1").fetchone()
        return (r[0], r[1]) if r else (0, 0)

    def read_after(self, epoch: int, seq: int, limit: int = 2000) -> list[tuple[int, dict, float]]:
        rows = self.db.execute(
            "SELECT stream_epoch, seq, tick, kind, data, received_at FROM packets "
            "WHERE (stream_epoch = ? AND seq > ?) OR stream_epoch > ? ORDER BY stream_epoch, seq LIMIT ?",
            (epoch, seq, epoch, limit)).fetchall()
        return [(e, {"seq": s, "tick": t, "kind": k, "data": json.loads(d)}, ra) for e, s, t, k, d, ra in rows]

    def latest_pulse(self) -> tuple[int, dict, float] | None:
        r = self.db.execute("SELECT stream_epoch, seq, tick, data, received_at FROM packets WHERE kind='telemetry_pulse' "
                            "ORDER BY stream_epoch DESC, seq DESC LIMIT 1").fetchone()
        return None if r is None else (r[0], {"seq": r[1], "tick": r[2], "kind": "telemetry_pulse",
                                              "data": json.loads(r[3])}, r[4])

    def tick_seconds(self, default: float = 2.5) -> float:
        ts = [r[0] for r in self.db.execute("SELECT received_at FROM packets WHERE kind='telemetry_pulse' "
                                            "ORDER BY stream_epoch DESC, seq DESC LIMIT 12")]
        d = [a - b for a, b in zip(ts, ts[1:]) if 0.2 < a - b < 60]
        return statistics.median(d) if len(d) >= 3 else default

    def flights_after(self, epoch: int, seq: int, assembly_id: str) -> list[dict]:
        rows = self.db.execute(
            "SELECT data FROM packets WHERE kind='flight_playback' AND ((stream_epoch = ? AND seq > ?) OR stream_epoch > ?) "
            "AND json_extract(data,'$.assembly_id') = ? ORDER BY stream_epoch, seq", (epoch, seq or 0, epoch, assembly_id))
        return [json.loads(r[0]) for r in rows]


class Daemon:
    def __init__(self, *, stream_db: Path, control_db: Path, mission_cfg: dict, client: SpaceRaceClient | None,
                 live: bool = False, max_spend_usd: float | None = None, allow_test_stand: bool = False,
                 cash_floor_usd: float = 500_000.0, alerts_log: Path = ROOT / "logs" / "alerts.log",
                 market_client: SpaceRaceClient | None = None, market_every: int = 8, out=print):
        if live and (max_spend_usd is None or max_spend_usd <= 0):
            raise SystemExit("--live requires --max-spend-usd > 0")
        if live and client is None:
            raise SystemExit("--live requires an API client")
        self.stream = Stream(stream_db)
        self.ledger = Ledger(control_db)
        self.client, self.live, self.max_spend = client, live, max_spend_usd or 0.0
        self.allow_test_stand, self.cash_floor = allow_test_stand, cash_floor_usd
        self.alerts_log = alerts_log
        self.out = out
        self.snap = Snapshot()
        self.last_pulse_wall: float | None = None
        self.last_tick_printed: int | None = None
        self.spent_this_run = 0.0
        self.cash_at_start: float | None = None
        self.kill_switch = False
        self.dry_logged: set[str] = set()
        self.alerted: set[str] = set()
        self.tick_s = self.stream.tick_seconds()
        self.mission = FirstOrbit(mission_cfg, self.ledger, dry_run=not live, alert=self.alert,
                                  flights=self.stream.flights_after)
        self.market = MarketWatch(market_client, Ledger(control_db), market_every, log=self.out) if market_client else None
        self._bootstrap()

    # setup ------------------------------------------------------------------------------
    def _bootstrap(self) -> None:
        lp = self.stream.latest_pulse()
        if lp:
            self._apply_pulse(lp[1])
            self.last_pulse_wall = lp[2]
        epoch, seq = self.ledger.cursor()
        if epoch < 0:                          # first start: tail the stream, do not replay history
            epoch, seq = self.stream.tail()
            self.ledger.set_cursor(epoch, seq)
        self.snap.epoch, self.snap.last_seq = epoch, seq
        self.cash_at_start = self.snap.cash

    # alerts -----------------------------------------------------------------------------
    def alert(self, msg: str, once_key: str | None = None) -> None:
        if once_key:
            if once_key in self.alerted:
                return
            self.alerted.add(once_key)
        line = f"{time.strftime('%Y-%m-%d %H:%M:%S')} T{self.snap.tick} ALERT {msg}"
        print(line, file=sys.stderr, flush=True)
        self.alerts_log.parent.mkdir(parents=True, exist_ok=True)
        with self.alerts_log.open("a") as f:
            f.write(line + "\n")

    # state ------------------------------------------------------------------------------
    def _apply_pulse(self, pkt: dict) -> None:
        d = pkt["data"]
        s = self.snap
        s.tick = d.get("tick", pkt.get("tick"))
        s.cash, s.debt = d.get("cash"), d.get("credit_debt")
        s.home_spaceport_id = d.get("home_spaceport_id") or s.home_spaceport_id
        w = d.get("home_weather") or {}
        s.clearance, s.wind_shear_ms, s.next_clear_eta_ticks = w.get("clearance"), w.get("wind_shear_ms"), w.get("next_clear_eta_ticks")
        s.in_transit = d.get("in_transit_count")
        s.assemblies = {a.get("assembly_id"): a for a in d.get("assemblies") or []}

    def _apply(self, epoch: int, pkt: dict, received_at: float) -> None:
        k, d = pkt["kind"], pkt.get("data") or {}
        if k == "telemetry_pulse":
            self._apply_pulse(pkt)
            self.last_pulse_wall = received_at
        elif k in ("action_receipt", "command_queued"):
            m = self.ledger.reconcile_packet(epoch, pkt)
            if k == "action_receipt" and d.get("ok") is False:
                who = m["intent"] if m and m.get("intent") else "unmatched/foreign"
                self.alert(f"failed receipt seq {pkt['seq']} ({who}): {d.get('summary')}")
            if m and m.get("note") and m.get("intent"):
                self.out(f"  reconcile seq {pkt['seq']} -> {m['intent']} ({m['note']})")
        elif k == "event":
            if (d.get("severity") or "").lower() not in QUIET_SEVERITIES:
                self.alert(f"event {d.get('severity')} {d.get('category')}: {d.get('message')}")
        elif k == "flight_playback":
            self.out(f"  flight_playback {d.get('id')} {d.get('assembly_id')} {d.get('phase')} -> {d.get('outcome')}: "
                     f"{d.get('diagnostic')}")

    # one loop iteration -----------------------------------------------------------------
    def poll(self, now: float | None = None) -> None:
        now = time.time() if now is None else now
        epoch, seq = self.ledger.cursor()
        pkts = self.stream.read_after(epoch, seq)
        for e, p, ra in pkts:
            if e != epoch:
                self.alert(f"stream epoch changed {epoch} -> {e}; intents sent in the old epoch cannot be matched",
                           once_key=f"epoch{e}")
            self._apply(e, p, ra)
            epoch, seq = e, p["seq"]
        self.snap.epoch, self.snap.last_seq = epoch, seq
        if self.cash_at_start is None:
            self.cash_at_start = self.snap.cash

        dues = self.mission.tick(self.snap)
        self._send(dues)
        self.ledger.set_cursor(epoch, seq)       # after mission/ledger writes: replay-safe

        self._checks(now)
        if self.market:
            self.market.maybe_run(self.snap.tick)
        if self.snap.tick is not None and self.snap.tick != self.last_tick_printed:
            self.last_tick_printed = self.snap.tick
            self.out(self.status_line())

    def _checks(self, now: float) -> None:
        if self.last_pulse_wall is not None and now - self.last_pulse_wall > 4 * self.tick_s:
            self.alert(f"ingestor stale: no new telemetry_pulse for {now - self.last_pulse_wall:.1f} s "
                       f"(> 4 ticks x {self.tick_s:.2f} s)", once_key=f"stale{int(self.last_pulse_wall)}")
        if self.snap.cash is not None and self.snap.cash < self.cash_floor:
            self.alert(f"cash ${self.snap.cash:,.0f} below floor ${self.cash_floor:,.0f}", once_key=f"floor{self.snap.tick}")
        if self.live and self.cash_at_start is not None and self.snap.cash is not None:
            drop = self.cash_at_start - self.snap.cash
            if drop > 1.5 * self.max_spend and not self.kill_switch:
                self.kill_switch = True
                self.alert(f"KILL SWITCH: cash fell ${drop:,.0f} this run (> 1.5 x ceiling ${self.max_spend:,.0f}); "
                           f"live sending stopped")

    # sending ----------------------------------------------------------------------------
    def _send(self, dues: list[Due]) -> None:
        if self.live:
            new_cost = sum(d.est_cost_usd for d in dues if not d.resend)
            if dues and self.spent_this_run + new_cost > self.max_spend:
                self.alert(f"spend ceiling: step '{dues[0].step}' needs est ${new_cost:,.0f}; this run has spent "
                           f"~${self.spent_this_run:,.0f} of ${self.max_spend:,.0f}; holding the whole step",
                           once_key=f"ceiling-{dues[0].step}-{dues[0].key}")
                dues = [d for d in dues if d.resend]
        for d in dues:
            if not self.live:
                if d.key not in self.dry_logged:
                    self.dry_logged.add(d.key)
                    show = {k: (f"<{len(v)} chars>" if k in ("source", "script") else v) for k, v in d.payload.items()}
                    self.out(f"  DRY-RUN would send [{d.step}] key={d.key} est=${d.est_cost_usd:,.0f} "
                             f"{json.dumps(show, separators=(',', ':'))}")
                continue
            if self.kill_switch:
                return
            if not d.resend and self.spent_this_run + d.est_cost_usd > self.max_spend:
                self.alert(f"spend ceiling: {d.intent_id} est ${d.est_cost_usd:,.0f} would take this run to "
                           f"${self.spent_this_run + d.est_cost_usd:,.0f} > ${self.max_spend:,.0f}; holding",
                           once_key=f"ceiling{d.intent_id}")
                continue
            if self.snap.cash is not None and self.snap.cash - d.est_cost_usd < self.cash_floor:
                self.alert(f"cash floor: {d.intent_id} would leave ${self.snap.cash - d.est_cost_usd:,.0f}; holding",
                           once_key=f"floorhold{d.intent_id}")
                continue
            if d.kind == "test_stand_flight":
                self._send_test_stand(d)
                continue
            self.ledger.mark_attempt(d.intent_id, self.snap.tick or 0, self.snap.epoch, self.snap.last_seq)
            try:
                res = self.client.post_actions([d.payload], d.key)
            except AmbiguousSubmit as exc:
                self.ledger.set_state(d.intent_id, "ambiguous", match_note=str(exc)[:200])
                self.alert(f"ambiguous submit {d.intent_id} (key {d.key}); will resend same key next tick")
                continue
            except ApiError as exc:
                if exc.status in (429, 503):
                    self.out(f"  {d.intent_id}: HTTP {exc.status}, retry next tick with same key")
                    continue
                self.ledger.set_state(d.intent_id, "failed", summary=f"HTTP {exc.status}: {exc.body}"[:500])
                self.alert(f"{d.intent_id} rejected HTTP {exc.status}: {exc.body}")
                continue
            if not d.resend:
                self.spent_this_run += d.est_cost_usd
            note = "deduplicated by server" if res.deduplicated else None
            self.ledger.set_state(d.intent_id, "sent", match_note=note)
            self.out(f"  SENT [{d.step}] {d.intent_id} key={d.key} queued={res.queued} dedup={res.deduplicated}")

    def _send_test_stand(self, d: Due) -> None:
        if not self.allow_test_stand:
            self.alert(f"{d.intent_id} needs a HITL test-stand run ($2,000); pass --allow-test-stand. Holding.",
                       once_key=f"ts{d.intent_id}")
            return
        body = {k: v for k, v in d.payload.items() if k != "kind"}
        self.ledger.mark_attempt(d.intent_id, self.snap.tick or 0, self.snap.epoch, self.snap.last_seq)
        try:
            res = self.client.test_stand_flight(body)
        except AmbiguousSubmit as exc:
            self.ledger.set_state(d.intent_id, "ambiguous", match_note=str(exc)[:200])
            self.alert(f"test stand {d.intent_id} ambiguous; NOT resending. Check cash for a $2,000 charge.")
            return
        except ApiError as exc:
            if exc.status in (429, 503):
                return
            self.ledger.set_state(d.intent_id, "failed", summary=f"HTTP {exc.status}: {exc.body}"[:500])
            return
        self.spent_this_run += d.est_cost_usd
        outcome = (res or {}).get("outcome")
        self.ledger.set_state(d.intent_id, "confirmed" if outcome == "success" else "failed",
                              summary=json.dumps({k: res.get(k) for k in ("outcome", "diagnostic") if k in res})[:500])

    # display ----------------------------------------------------------------------------
    def status_line(self) -> str:
        s = self.snap
        st = self.mission.state()
        asm = s.assemblies.get(self.mission.asm) or {}
        cash = f"${s.cash:,.0f}" if s.cash is not None else "?"
        debt = f"${s.debt:,.0f}" if s.debt is not None else "?"
        n = self.ledger.db.execute("SELECT state, COUNT(*) FROM intents GROUP BY state").fetchall()
        intents = ",".join(f"{a}:{b}" for a, b in n) or "none"
        return (f"{time.strftime('%H:%M:%S')} T{s.tick} cash {cash} debt {debt} | wx {s.clearance} shear "
                f"{s.wind_shear_ms} m/s | asm {len(s.assemblies)} {self.mission.asm} fuel {asm.get('fuel_t')} t "
                f"| transit {s.in_transit} | mission {self.mission.mid}:{st['step']}/{st['status']} | intents {intents}"
                f" | {'LIVE spent~$%s/%s' % (format(self.spent_this_run, ',.0f'), format(self.max_spend, ',.0f')) if self.live else 'DRY-RUN'}")


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description="Space Race fast-loop daemon (dry-run by default)")
    ap.add_argument("--live", action="store_true", help="actually POST actions (needs --max-spend-usd)")
    ap.add_argument("--max-spend-usd", type=float, default=None, help="per-run estimated spend ceiling")
    ap.add_argument("--allow-test-stand", action="store_true", help="permit $2,000 HITL flight stand runs")
    ap.add_argument("--cash-floor-usd", type=float, default=500_000.0)
    ap.add_argument("--mission", default=str(ROOT / "missions" / "first_orbit.json"))
    ap.add_argument("--stream-db", default=str(ROOT / "data" / "stream.db"))
    ap.add_argument("--control-db", default=str(ROOT / "data" / "control.db"))
    ap.add_argument("--market-every", type=int, default=8, help="ticks between public market pulls")
    ap.add_argument("--no-market", action="store_true")
    ap.add_argument("--duration", type=float, default=None, help="stop after N seconds (testing)")
    a = ap.parse_args(argv)
    if a.live and (a.max_spend_usd is None or a.max_spend_usd <= 0):
        ap.error("--live requires --max-spend-usd > 0")
    if a.allow_test_stand and not a.live:
        print("note: --allow-test-stand has no effect without --live", file=sys.stderr)

    cfg = json.loads(Path(a.mission).read_text())
    client = SpaceRaceClient.from_env(allow_writes=True) if a.live else None
    market_client = None if a.no_market else SpaceRaceClient.from_env(allow_writes=False)
    d = Daemon(stream_db=Path(a.stream_db), control_db=Path(a.control_db), mission_cfg=cfg, client=client,
               live=a.live, max_spend_usd=a.max_spend_usd, allow_test_stand=a.allow_test_stand,
               cash_floor_usd=a.cash_floor_usd, market_client=market_client, market_every=a.market_every)
    mode = f"LIVE (ceiling ${a.max_spend_usd:,.0f}, test stand {'ALLOWED' if a.allow_test_stand else 'blocked'})" \
        if a.live else "DRY-RUN (nothing is sent)"
    print(f"daemon start: {mode}; tick ~{d.tick_s:.2f} s; cursor {d.ledger.cursor()}")
    for line in d.mission.plan_lines(d.snap):
        print(line)
    stop = {"flag": False}
    signal.signal(signal.SIGINT, lambda *_: stop.__setitem__("flag", True))
    signal.signal(signal.SIGTERM, lambda *_: stop.__setitem__("flag", True))
    t0 = time.time()
    while not stop["flag"] and (a.duration is None or time.time() - t0 < a.duration):
        try:
            d.poll()
        except sqlite3.OperationalError as exc:      # ingestor checkpointing; try again
            print(f"  sqlite busy: {exc}", file=sys.stderr)
        time.sleep(min(0.5, d.tick_s / 4))
    print("daemon stopped")


if __name__ == "__main__":
    main()
