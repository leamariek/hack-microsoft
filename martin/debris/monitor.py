"""Debris monitor: polls the free GET /v1/catalog and keeps per-node debris history in data/debris.db.

  .venv/bin/python -m debris.monitor                 # runs until Ctrl-C (safe to restart)
  .venv/bin/python -m debris.monitor --once          # one pull, prints the ranked node table
  options: --every-ticks 4  --risk-alert 30  --rise-t 1.0  --catalog-file X.json (offline ingest)

Only free GETs (/v1/catalog, /v1/health). Never touches /v1/company/telemetry or /state, never POSTs.
Reads our assemblies from the latest telemetry_pulse in data/stream.db (opened read-only) and scans
event packets for debris / collision / conjunction words.
Alerts: stderr + logs/debris_alerts.log, one line each, deduplicated (keys kept in debris.db).
"""
from __future__ import annotations

import argparse
import json
import re
import sqlite3
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEBRIS_DB = ROOT / "data" / "debris.db"
STREAM_DB = ROOT / "data" / "stream.db"
ALERT_LOG = ROOT / "logs" / "debris_alerts.log"
TREND_WINDOW = 50
WORDS = re.compile(r"debris|collision|conjunction|kessler|evad|impact|shrapnel", re.I)

SCHEMA = """
CREATE TABLE IF NOT EXISTS node_debris (
    tick INTEGER NOT NULL, node_id TEXT NOT NULL, orbital_debris_t REAL, collision_risk_pct REAL,
    PRIMARY KEY (tick, node_id));
CREATE TABLE IF NOT EXISTS impacts (
    id TEXT PRIMARY KEY, tick INTEGER, node_id TEXT, kind TEXT, debris_added_t REAL,
    rel_vel_kms REAL, affected_assembly_id TEXT, affected_company_id TEXT, summary TEXT,
    first_seen_tick INTEGER);
CREATE TABLE IF NOT EXISTS presence (          -- our assemblies per poll (from stream.db pulse)
    tick INTEGER NOT NULL, assembly_id TEXT NOT NULL, node_id TEXT, health REAL, has_fault INTEGER,
    in_transit INTEGER, label TEXT, PRIMARY KEY (tick, assembly_id));
CREATE TABLE IF NOT EXISTS alerts (key TEXT PRIMARY KEY, tick INTEGER, line TEXT, at REAL);
CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS event_hits (     -- stream events naming one of OUR assemblies in a collision
    stream_epoch INTEGER, seq INTEGER, tick INTEGER, node_id TEXT, assembly_id TEXT, message TEXT,
    PRIMARY KEY (stream_epoch, seq, assembly_id));
"""


# --------------------------------------------------------------------------- storage
class DebrisDB:
    def __init__(self, path=DEBRIS_DB):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(str(path), isolation_level=None)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript(SCHEMA)

    def meta(self, k, default=None):
        r = self.db.execute("SELECT v FROM meta WHERE k=?", (k,)).fetchone()
        return json.loads(r[0]) if r else default

    def set_meta(self, k, v):
        self.db.execute("INSERT OR REPLACE INTO meta(k, v) VALUES (?, ?)", (k, json.dumps(v)))

    def ingest_catalog(self, cat: dict) -> tuple[int, list[dict]]:
        """Store node levels and impacts. Returns (tick, list of NEW impacts)."""
        tick = int(cat.get("tick") or 0)
        rows = []
        for n in cat.get("nodes", []):
            if "orbital_debris_t" not in n and "collision_risk_pct" not in n:
                continue
            if n.get("kind") != "orbital" and not (n.get("orbital_debris_t") or n.get("collision_risk_pct")):
                continue
            rows.append((tick, n["id"], float(n.get("orbital_debris_t") or 0.0),
                         float(n.get("collision_risk_pct") or 0.0)))
        new = []
        self.db.execute("BEGIN")
        self.db.executemany("INSERT OR REPLACE INTO node_debris VALUES (?, ?, ?, ?)", rows)
        for imp in cat.get("recent_impacts") or []:
            iid = impact_id(imp)
            cur = self.db.execute(
                "INSERT OR IGNORE INTO impacts VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (iid, imp.get("tick"), imp.get("node_id"), imp.get("kind"), imp.get("debris_added_t"),
                 imp.get("rel_vel_kms"), imp.get("affected_assembly_id"), imp.get("affected_company_id"),
                 imp.get("summary"), tick))
            if cur.rowcount == 1:
                new.append(dict(imp, id=iid))
        self.db.execute("COMMIT")
        return tick, new

    def record_presence(self, tick, assemblies):
        for a in assemblies:
            self.db.execute("INSERT OR REPLACE INTO presence VALUES (?, ?, ?, ?, ?, ?, ?)",
                            (tick, a.get("assembly_id"), a.get("node_id"), a.get("health"),
                             int(bool(a.get("has_fault"))), int(bool(a.get("in_transit"))), a.get("label")))

    def latest_tick(self):
        r = self.db.execute("SELECT MAX(tick) FROM node_debris").fetchone()
        return r[0]

    def latest_levels(self) -> dict:
        t = self.latest_tick()
        if t is None:
            return {}
        return {r[0]: (r[1], r[2]) for r in self.db.execute(
            "SELECT node_id, orbital_debris_t, collision_risk_pct FROM node_debris WHERE tick=?", (t,))}

    def node_stats(self, node_id, now_tick=None) -> dict:
        now = now_tick if now_tick is not None else self.latest_tick()
        hist = self.db.execute(
            "SELECT tick, orbital_debris_t, collision_risk_pct FROM node_debris WHERE node_id=? "
            "AND tick > ? AND tick <= ? ORDER BY tick", (node_id, now - TREND_WINDOW, now)).fetchall()
        cur = hist[-1] if hist else None
        slope, delta = None, None
        if len(hist) >= 2:
            ts = [h[0] for h in hist]
            ds = [h[1] for h in hist]
            mt, md = sum(ts) / len(ts), sum(ds) / len(ds)
            den = sum((t - mt) ** 2 for t in ts)
            slope = sum((t - mt) * (d - md) for t, d in zip(ts, ds)) / den if den else 0.0
            delta = ds[-1] - ds[0]
        first = self.db.execute("SELECT MIN(tick) FROM node_debris WHERE node_id=?", (node_id,)).fetchone()[0]
        first_imp = self.db.execute("SELECT MIN(tick) FROM impacts WHERE node_id=?", (node_id,)).fetchone()[0]
        start = min(x for x in (first, first_imp, now) if x is not None)
        span = max(1, now - start)
        n_imp = self.db.execute("SELECT COUNT(*) FROM impacts WHERE node_id=? AND tick >= ?",
                                (node_id, start)).fetchone()[0]
        # empirical hit rate: impacts naming an assembly, over assembly-ticks we can count
        hits_any = self.db.execute("SELECT COUNT(*) FROM impacts WHERE node_id=? AND affected_assembly_id "
                                   "IS NOT NULL", (node_id,)).fetchone()[0]
        ours = [r[0] for r in self.db.execute("SELECT DISTINCT assembly_id FROM presence")]
        # assembly-ticks we have watched at this node: one presence row stands for every_ticks ticks
        our_ticks = (self.db.execute("SELECT COUNT(*) * 1.0 FROM presence WHERE node_id=? AND in_transit=0",
                                     (node_id,)).fetchone()[0] or 0) * float(self.meta("every_ticks", 4))
        our_hits = 0
        if ours:
            q = ",".join("?" * len(ours))
            our_hits = self.db.execute(f"SELECT COUNT(*) FROM impacts WHERE node_id=? AND "
                                       f"affected_assembly_id IN ({q})", (node_id, *ours)).fetchone()[0]
        our_hits += self.db.execute("SELECT COUNT(*) FROM event_hits WHERE node_id=?", (node_id,)).fetchone()[0]
        return dict(node_id=node_id, tick=cur[0] if cur else None,
                    debris_t=cur[1] if cur else None, risk_pct=cur[2] if cur else None,
                    trend_t_per_tick=slope, delta_t=delta, samples=len(hist),
                    impacts=n_imp, impacts_per_100=100.0 * n_imp / span, span_ticks=span,
                    hits_any_assembly=hits_any,
                    hit_rate_any_per_100=(100.0 * hits_any / span) if hits_any else None,
                    our_hits=our_hits, our_assembly_ticks=our_ticks,
                    our_hit_rate=(our_hits / our_ticks) if (our_hits and our_ticks) else None)

    def alert_once(self, key, tick, line) -> bool:
        cur = self.db.execute("INSERT OR IGNORE INTO alerts VALUES (?, ?, ?, ?)", (key, tick, line, time.time()))
        return cur.rowcount == 1

    def rearm(self, key):
        self.db.execute("DELETE FROM alerts WHERE key=?", (key,))


def impact_id(imp: dict) -> str:
    if imp.get("id"):
        return str(imp["id"])
    return "{}:{}:{}:{:.4f}:{:.3f}".format(imp.get("kind"), imp.get("node_id"), imp.get("tick"),
                                          float(imp.get("debris_added_t") or 0), float(imp.get("rel_vel_kms") or 0))


# --------------------------------------------------------------------------- stream.db (read-only)
def stream_connect(path=STREAM_DB):
    if not Path(path).exists():
        return None
    return sqlite3.connect(f"file:{path}?mode=ro", uri=True)


def our_assemblies(sdb) -> tuple[int | None, list[dict]]:
    if sdb is None:
        return None, []
    r = sdb.execute("SELECT tick, data FROM packets WHERE kind='telemetry_pulse' "
                    "ORDER BY stream_epoch DESC, seq DESC LIMIT 1").fetchone()
    if not r:
        return None, []
    d = json.loads(r[1])
    return r[0], d.get("assemblies") or []


def known_assembly_ids(sdb, limit=3000) -> set:
    """Every assembly id seen in our recent telemetry pulses (including ones since destroyed)."""
    if sdb is None:
        return set()
    ids = set()
    for (data,) in sdb.execute("SELECT data FROM packets WHERE kind='telemetry_pulse' "
                               "ORDER BY stream_epoch DESC, seq DESC LIMIT ?", (limit,)):
        for a in json.loads(data).get("assemblies") or []:
            ids.add(a.get("assembly_id"))
    ids.discard(None)
    return ids


def debris_events(sdb, after_key) -> tuple[list[tuple], list]:
    """Event packets after (epoch, seq) whose message/category mention debris words."""
    if sdb is None:
        return [], after_key
    ep, sq = after_key or (-1, -1)
    rows = sdb.execute("SELECT stream_epoch, seq, tick, data FROM packets WHERE kind='event' AND "
                       "(stream_epoch > ? OR (stream_epoch = ? AND seq > ?)) ORDER BY stream_epoch, seq",
                       (ep, ep, sq)).fetchall()
    hits = []
    for e, s, t, data in rows:
        d = json.loads(data)
        text = f"{d.get('category', '')} {d.get('message', '')}"
        if WORDS.search(text):
            hits.append((e, s, t, d.get("severity"), d.get("category"), d.get("message")))
        after_key = [e, s]
    return hits, after_key


# --------------------------------------------------------------------------- alerts
class Alerter:
    def __init__(self, ddb: DebrisDB, log_path=ALERT_LOG, out=sys.stderr):
        self.ddb, self.log_path, self.out = ddb, Path(log_path), out
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        self.emitted: list[str] = []

    def __call__(self, key, tick, msg):
        line = f"DEBRIS ALERT tick {tick}: {msg}"
        if not self.ddb.alert_once(key, tick, line):
            return False
        print(line, file=self.out, flush=True)
        with open(self.log_path, "a") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + line + "\n")
        self.emitted.append(line)
        return True


def evaluate(ddb: DebrisDB, alert: Alerter, tick, assemblies, new_impacts, event_hits,
             risk_alert=30.0, rise_t=1.0, known_ids=()):
    """Raise alerts for nodes holding our assemblies; health drops; debris events."""
    prev = ddb.meta("last_health", {})
    nodes = {}
    for a in assemblies:
        if a.get("in_transit") or not a.get("node_id"):
            continue
        nodes.setdefault(a["node_id"], []).append(a)
    for node, asms in nodes.items():
        names = ", ".join(f"{a.get('label') or ''} ({a.get('assembly_id')})" for a in asms)
        st = ddb.node_stats(node, tick)
        if st["risk_pct"] is None:
            continue
        key = f"risk:{node}"
        if st["risk_pct"] >= risk_alert:
            alert(key, tick, f"{node} collision risk {st['risk_pct']:.1f}% >= {risk_alert:g}% "
                             f"(debris {st['debris_t']:.2f} t); ours there: {names}")
        elif st["risk_pct"] < 0.8 * risk_alert:
            ddb.rearm(key)
        if st["delta_t"] is not None and st["delta_t"] >= rise_t and (st["trend_t_per_tick"] or 0) > 0:
            alert(f"rise:{node}:{tick // TREND_WINDOW}", tick,
                  f"{node} debris rising +{st['delta_t']:.2f} t over last {TREND_WINDOW} ticks "
                  f"(slope {st['trend_t_per_tick']:+.3f} t/tick, now {st['debris_t']:.2f} t); ours: {names}")
        for imp in new_impacts:
            if imp.get("node_id") == node:
                alert(f"impact:{imp['id']}", tick,
                      f"NEW IMPACT at {node} tick {imp.get('tick')}: +{imp.get('debris_added_t')} t at "
                      f"{imp.get('rel_vel_kms')} km/s, affected {imp.get('affected_assembly_id')}; ours: {names}")
    ours = {a.get("assembly_id") for a in assemblies}
    for imp in new_impacts:
        if imp.get("affected_assembly_id") in ours:
            alert(f"hit:{imp['id']}", tick, f"OUR ASSEMBLY HIT {imp['affected_assembly_id']} at "
                                            f"{imp.get('node_id')}: {imp.get('summary')}")
    health = {}
    for a in assemblies:
        aid, h = a.get("assembly_id"), a.get("health")
        if h is None:
            continue
        health[aid] = h
        p = prev.get(aid)
        if p is not None and h < p - 1e-6:
            alert(f"health:{aid}:{tick}", tick, f"{a.get('label')} ({aid}) at {a.get('node_id')} health "
                                                f"{p:.3f} -> {h:.3f} (fault={a.get('has_fault')})")
    ddb.set_meta("last_health", {**prev, **health})
    known = {r[0] for r in ddb.db.execute("SELECT DISTINCT assembly_id FROM presence")} | ours | set(known_ids)
    for e, s, t, sev, cat, msg in event_hits:
        alert(f"event:{e}:{s}", t, f"stream event [{sev}/{cat}] {msg}")
        if not re.search(r"collision|shatter|struck|impact", msg or "", re.I):
            continue
        for aid in known:
            if aid and aid in (msg or ""):
                m = re.search(r" at ([a-z0-9_]+)", msg)
                ddb.db.execute("INSERT OR IGNORE INTO event_hits VALUES (?, ?, ?, ?, ?, ?)",
                               (e, s, t, m.group(1) if m else None, aid, msg))
                alert(f"ourhit:{e}:{s}:{aid}", t, f"OUR ASSEMBLY {aid} named in a collision event: {msg}")


# --------------------------------------------------------------------------- table
def table(ddb: DebrisDB, assemblies, tick=None) -> str:
    levels = ddb.latest_levels()
    at = {}
    for a in assemblies:
        if not a.get("in_transit") and a.get("node_id"):
            at.setdefault(a["node_id"], []).append(a.get("label") or a.get("assembly_id"))
    rows = [ddb.node_stats(n, tick) for n in levels]
    rows.sort(key=lambda r: (-(r["risk_pct"] or 0), -(r["debris_t"] or 0)))
    out = [f"debris table at tick {ddb.latest_tick()} (trend = least-squares slope over last "
           f"{TREND_WINDOW} ticks; impacts counted since first observation)",
           f"{'#':>2} {'node':<16} {'debris t':>9} {'risk %':>7} {'trend t/tick':>13} {'d50 t':>7} "
           f"{'impacts':>7} {'/100 ticks':>10}  our assemblies"]
    for i, r in enumerate(rows, 1):
        tr = "n/a" if r["trend_t_per_tick"] is None else f"{r['trend_t_per_tick']:+.4f}"
        d = "n/a" if r["delta_t"] is None else f"{r['delta_t']:+.2f}"
        mark = ("<== " + ", ".join(at[r["node_id"]])) if r["node_id"] in at else ""
        out.append(f"{i:>2} {r['node_id']:<16} {r['debris_t']:>9.2f} {r['risk_pct']:>7.1f} {tr:>13} {d:>7} "
                   f"{r['impacts']:>7} {r['impacts_per_100']:>10.2f}  {mark}")
    for n in at:
        if n not in levels:
            out.append(f"   {n:<16} (not an orbital node; no debris field)  <== " + ", ".join(at[n]))
    return "\n".join(out)


# --------------------------------------------------------------------------- network
def fetch_catalog(client, max_wait=120.0):
    """GET /v1/catalog with outer backoff on 429 (the client already retries 3x and honours Retry-After)."""
    from client.api import ApiError
    wait = 2.0
    while True:
        try:
            return client.get("/v1/catalog")
        except ApiError as e:
            if e.status != 429:
                raise
            ra = None
            if isinstance(e.body, dict):
                ra = e.body.get("retry_after_ticks")
            w = max(wait, float(ra) * 2.5 if ra else 0.0)
            print(f"[monitor] 429 on /v1/catalog, backing off {w:.1f} s", file=sys.stderr)
            time.sleep(min(w, max_wait))
            wait = min(wait * 2, max_wait)


def poll_once(ddb, alert, cat, sdb, args):
    tick, new = ddb.ingest_catalog(cat)
    ptick, asms = our_assemblies(sdb)
    ddb.record_presence(ptick if ptick is not None else tick, asms)
    hits, key = debris_events(sdb, ddb.meta("event_cursor"))
    ddb.set_meta("event_cursor", key)
    for imp in new:
        print(f"[monitor] new impact recorded: {imp.get('summary') or imp['id']}", file=sys.stderr)
    evaluate(ddb, alert, tick, asms, new, hits, risk_alert=args.risk_alert, rise_t=args.rise_t,
             known_ids=known_assembly_ids(sdb) if hits else ())
    return tick, asms, new


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--once", action="store_true", help="one pull, print ranked table, exit")
    ap.add_argument("--every-ticks", type=int, default=4)
    ap.add_argument("--risk-alert", type=float, default=30.0, help="alert when risk %% >= this at our node")
    ap.add_argument("--rise-t", type=float, default=1.0, help="alert when debris rose >= this over 50 ticks")
    ap.add_argument("--catalog-file", help="ingest a saved catalog JSON instead of the network")
    ap.add_argument("--db", default=str(DEBRIS_DB))
    ap.add_argument("--stream-db", default=str(STREAM_DB))
    args = ap.parse_args(argv)
    ddb = DebrisDB(args.db)
    ddb.set_meta("every_ticks", args.every_ticks)
    alert = Alerter(ddb)
    sdb = stream_connect(args.stream_db)
    if args.catalog_file:
        cat = json.loads(Path(args.catalog_file).read_text())
        _, asms, _ = poll_once(ddb, alert, cat, sdb, args)
        print(table(ddb, asms))
        return
    from client.api import SpaceRaceClient
    client = SpaceRaceClient.from_env(source="debris-monitor")
    if args.once:
        cat = fetch_catalog(client)
        _, asms, _ = poll_once(ddb, alert, cat, sdb, args)
        print(table(ddb, asms))
        return
    try:
        tick_ms = float(client.health().get("tick_ms") or 2500)
    except Exception:
        tick_ms = 2500.0
    period = max(1.0, args.every_ticks * tick_ms / 1000.0)
    print(f"[monitor] polling /v1/catalog every {args.every_ticks} ticks ({period:.1f} s); Ctrl-C to stop",
          file=sys.stderr)
    try:
        while True:
            t0 = time.time()
            try:
                cat = fetch_catalog(client)
                tick, asms, new = poll_once(ddb, alert, cat, sdb, args)
                print(f"[monitor] tick {tick}: {len(new)} new impacts, {len(asms)} assemblies", file=sys.stderr)
            except Exception as e:  # keep running through transient errors
                print(f"[monitor] poll failed: {type(e).__name__}: {e}", file=sys.stderr)
            time.sleep(max(0.5, period - (time.time() - t0)))
    except KeyboardInterrupt:
        print("[monitor] stopped", file=sys.stderr)


if __name__ == "__main__":
    sys.path.insert(0, str(ROOT))
    main()
