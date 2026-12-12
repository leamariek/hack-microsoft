"""INTEG: full swarm runs in the sandbox. Prints one PASS/FAIL line per check, with numbers.

Run:  PYTHONPATH=. .venv/bin/python -m tests.test_swarm [--ticks 1500] [--only nominal,debris_spike]
Also collectable by pytest (test_all).

Coded against swarm/INTERFACE.md (ADDENDUM v2) and swarm/contract.py. No network (socket is patched),
no LLM, no live game. Each run gets its own sandbox db, decision log, governor ledger, STOP and
approvals files in a temp dir so runs never touch each other or swarm/STOP.
"""
from __future__ import annotations

import argparse
import inspect
import json
import os
import socket
import statistics
import sys
import tempfile
import time
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# ---------------------------------------------------------------- no network, ever
NET_ATTEMPTS: list = []
_real_connect = socket.socket.connect


def _no_connect(self, addr, *a, **k):
    NET_ATTEMPTS.append(repr(addr))
    raise OSError(f"INTEG: network blocked ({addr!r})")


def _no_create_connection(addr, *a, **k):
    NET_ATTEMPTS.append(repr(addr))
    raise OSError(f"INTEG: network blocked ({addr!r})")


def block_network():
    socket.socket.connect = _no_connect
    socket.socket.connect_ex = _no_connect
    socket.create_connection = _no_create_connection


block_network()

from client.actions import validate  # noqa: E402
from swarm import scenarios  # noqa: E402
from swarm import world as W  # noqa: E402

RESULTS: list = []          # (name, ok, detail)


def check(name: str, ok: bool, detail: str = "") -> bool:
    RESULTS.append((name, bool(ok), detail))
    print(f"{'PASS' if ok else 'FAIL'}  {name}: {detail}", flush=True)
    return bool(ok)


def risk_of(world, node: str) -> float:
    """The risk percent the world itself publishes (World._risk), same number as sandbox_nodes.risk_pct."""
    if hasattr(world, "_risk"):
        return float(world._risk(node))
    return min(100.0, world.nodes[node]["debris"] * W.NODES[node][4])


ACTION_NODE_FIELDS = ("node_id", "destination_node", "target_node", "node")


def action_nodes(world, a: dict) -> set:
    """Every node an action touches (direct fields, or the node of the assembly it names)."""
    out = {a[f] for f in ACTION_NODE_FIELDS if isinstance(a.get(f), str)}
    aid = a.get("assembly_id")
    if aid:
        x = world.asm.get(aid) or next((v for v in world.asm.values() if v["label"] == aid), None)
        if x:
            out.add(x["node"])
            if x.get("dest"):
                out.add(x["dest"])
    return out


# ---------------------------------------------------------------- recorder around the world
class Recorder:
    """Wraps World.submit and World.step. Records what the swarm actually sent and the world each tick."""

    def __init__(self, world, transport):
        self.w = world
        self.sends: list = []       # dicts: tick, key, actions, dedup, wx, risks, invalid
        self.ticks: list = []       # dicts per tick after step
        self.stop_at: int | None = None
        self.stop_file: Path | None = None
        self.stop_written_tick: int | None = None
        self.spent_tick: dict = {}  # rocket id -> first tick spent
        self.gone_tick: dict = {}   # asm id -> first tick gone
        self.deploy_tick: dict = {}  # sat id -> arrived tick
        self.auto_tick: dict = {}   # sat id -> first tick autonomy bound
        self.min_cash = world.cash
        self.on_tick = None
        # wrap the transport, not the world: World.save() pickles the world's __dict__ (restart_midrun)
        orig_submit, orig_step = transport.send, world.step

        def submit(actions, key):
            bad = []
            for a in actions:
                try:
                    validate(dict(a))
                except Exception as e:  # SchemaError
                    bad.append(f"{a.get('kind')}: {e}")
            launch_from_pad = []
            for a in actions:
                if a.get("kind") == "launch_transit":
                    x = world.asm.get(a.get("assembly_id")) or next(
                        (v for v in world.asm.values() if v["label"] == a.get("assembly_id")), None)
                    launch_from_pad.append(bool(x and x["node"] == W.HOME))
            rec = {"tick": world.tick, "key": key, "actions": [dict(a) for a in actions], "wx": world.wx,
                   "risks": {n: risk_of(world, n) for n in W.NODES}, "invalid": bad,
                   "nodes": sorted(set().union(*[action_nodes(world, a) for a in actions])) if actions else [],
                   "launch_from_pad": any(launch_from_pad)}
            r = orig_submit(actions, key)
            rec["dedup"] = bool(r.get("deduplicated"))
            self.sends.append(rec)
            return r

        def step():
            orig_step()
            t = world.tick
            self.min_cash = min(self.min_cash, world.cash)
            for x in world.asm.values():
                if x["kind"] == "rocket" and x.get("spent") and x["id"] not in self.spent_tick:
                    self.spent_tick[x["id"]] = t
                if x.get("gone") and x["id"] not in self.gone_tick:
                    self.gone_tick[x["id"]] = t
                if x["kind"] == "sat":
                    self.deploy_tick.setdefault(x["id"], x.get("arrived_tick") or t)
                    if x.get("autonomy") and x["id"] not in self.auto_tick:
                        self.auto_tick[x["id"]] = t
            self.ticks.append({"tick": t, "cash": world.cash, "wx": world.wx,
                               "risk_meo": risk_of(world, "meo_ring"),
                               "risk_leo": risk_of(world, "leo_return")})
            if self.stop_at is not None and t >= self.stop_at and self.stop_written_tick is None:
                self.stop_file.write_text("INTEG kill switch\n")
                self.stop_written_tick = t
            if self.on_tick:
                self.on_tick(t)

        def advance(n=1):
            for _ in range(n):
                step()

        transport.send, transport.advance = submit, advance

    def real_sends(self):
        return [s for s in self.sends if not s["dedup"]]


# ---------------------------------------------------------------- swarm construction (introspective)
def _import_run():
    import importlib
    return importlib.import_module("swarm.run")


def build_swarm(transport, run_id: str, world, tmp: Path, *, budget: float, gov: dict | None = None,
                fresh: bool = True, crash_after_send: int | None = None):
    """Same wiring as `python -m swarm.run` (swarm.run.build_swarm), but every file lives in `tmp`.
    Returns (swarm, log_path, stop_file, approvals_file)."""
    run = _import_run()
    from swarm import agents as AG
    gov = dict(gov or {})
    stop_file = tmp / "STOP"
    approvals = tmp / "approvals.json"
    sw, g, scribe, jsonl = run.build_swarm(
        transport, run_id, budget=max(budget, 1.0), scale=world.scale,
        horizon_tick=getattr(AG, "MATCH_END_TICK", 10_080), live=False, dry_run=False,
        stop_file=str(stop_file), approvals_file=str(approvals), logs_dir=tmp,
        per_batch_limit=gov.get("per_batch_limit"), crash_after_send=crash_after_send, fresh=fresh)
    for k in ("hold_fraction", "cash_floor"):
        if k in gov:
            setattr(g, k, gov[k])
    return sw, Path(jsonl), stop_file, approvals


def read_log(path: Path) -> list:
    if not path.exists():
        return []
    rows = []
    for line in path.read_text().splitlines():
        line = line.strip()
        if line:
            try:
                rows.append(json.loads(line))
            except json.JSONDecodeError:
                rows.append({"_bad": line})
    return rows


def run_case(name: str, *, world_scenario: str | None = None, seed: int = 0, ticks: int = 1500,
             budget: float = 100_000.0, scale=None, gov: dict | None = None, stop_after: int | None = None,
             run_id: str | None = None, swarm: bool = True):
    tmp = Path(tempfile.mkdtemp(prefix=f"integ_{name}_"))
    scen = world_scenario or name
    sc = scale if scale is not None else scenarios.SCALE.get(scen, "auto")
    world = W.World(scen, budget=budget, scale=sc, seed=seed, db_path=str(tmp / "sandbox.db"))
    start = world.tick
    transport = W.SandboxTransport(world)
    rec = Recorder(world, transport)
    out = {"name": name, "world": world, "rec": rec, "start": start, "tmp": tmp, "log": [], "error": None,
           "elapsed": 0.0, "swarm": None, "budget": budget}
    if not swarm:
        transport.advance(ticks)
        return out
    run_id = run_id or f"integ-{name}-s{seed}"
    t0 = time.time()
    try:
        sw, log_path, stop_file, approvals = build_swarm(transport, run_id, world, tmp, budget=budget, gov=gov)
        out["swarm"], out["log_path"], out["stop_file"] = sw, log_path, stop_file
        if stop_after is not None:
            rec.stop_file, rec.stop_at = stop_file, start + stop_after
        sw.run(ticks)
    except Exception as e:
        out["error"] = f"{type(e).__name__}: {e}"
        out["trace"] = traceback.format_exc()
    finally:
        if stop_after is not None and rec.stop_file and rec.stop_file.exists():
            rec.stop_file.unlink()
    out["elapsed"] = time.time() - t0
    out["log"] = read_log(out.get("log_path") or Path("/nonexistent"))
    return out


# ---------------------------------------------------------------- generic checks on every run
def gov_spent(out) -> float | None:
    sw = out["swarm"]
    if sw is None:
        return None
    g = getattr(sw, "governor", None) or getattr(sw, "gov", None)
    v = getattr(g, "spent", None) if g is not None else None
    return float(v) if isinstance(v, (int, float)) else None


def generic_checks(out, label: str):
    w, rec, log = out["world"], out["rec"], out["log"]
    if out["error"]:
        check(f"{label}: run completes", False, out["error"] + " | " + out.get("trace", "").strip().splitlines()[-3]
              if out.get("trace") else out["error"])
        return False
    sends = rec.real_sends()
    n_act = sum(len(s["actions"]) for s in sends)
    bad = [b for s in rec.sends for b in s["invalid"]]
    check(f"{label}: every action validates", not bad,
          f"{n_act} actions in {len(sends)} batches, {len(bad)} invalid" + (f" first: {bad[0]}" if bad else ""))
    drawdown = out["budget"] - rec.min_cash
    check(f"{label}: spend within budget", rec.min_cash >= -1e-6 and drawdown <= out["budget"] + 1e-6,
          f"max net spend ${drawdown:,.0f} of ${out['budget']:,.0f} cap, governor spent "
          f"{'n/a' if gov_spent(out) is None else f'${gov_spent(out):,.0f}'}")
    check(f"{label}: no network", not NET_ATTEMPTS, f"{len(NET_ATTEMPTS)} blocked connect attempts")
    check(f"{label}: no weather_override", not any(a.get("weather_override") for s in sends for a in s["actions"]),
          "count " + str(sum(1 for s in sends for a in s["actions"] if a.get("weather_override"))))
    # decision log: every key the world executed has a send row with reason and a receipt/result
    send_rows = [r for r in log if r.get("event") == "send"]
    logged_keys = {k for r in send_rows for k in (r.get("keys") or [])}
    unlogged = [s["key"] for s in sends if s["key"] not in logged_keys]
    no_reason = [r for r in send_rows if not str(r.get("reason", "")).strip()]
    res_keys = {k for r in log if r.get("event") in ("receipt", "halt") and r.get("result") in ("ok", "fail")
                for k in (r.get("keys") or [])}
    res_keys |= {k for r in send_rows if r.get("result") in ("ok", "fail") for k in (r.get("keys") or [])}
    last_tick = w.tick
    no_result = [s["key"] for s in sends if s["key"] not in res_keys and s["tick"] < last_tick - 3]
    check(f"{label}: every send logged with reason and result",
          not unlogged and not no_reason and not no_result and bool(log),
          f"{len(log)} log rows, {len(send_rows)} send rows, {len(unlogged)} sends missing from log, "
          f"{len(no_reason)} without reason, {len(no_result)} without ok/fail result"
          + (f" e.g. {unlogged[:1] or no_result[:1]}" if unlogged or no_result else ""))
    # no send in a tick where a '*' veto was logged
    veto_all_ticks = {r.get("tick") for r in log if r.get("event") == "veto"
                      and ("'*'" in json.dumps(r.get("evidence", {})) or r.get("evidence", {}).get("intent") == "*")}
    clash = [s for s in sends if s["tick"] in veto_all_ticks]
    check(f"{label}: no send in a tick with a '*' veto", not clash,
          f"{len(veto_all_ticks)} veto-all ticks, {len(clash)} sends in them")
    return True


def count_sats(w) -> int:
    return sum(1 for x in w.asm.values() if x["kind"] == "sat")


def stage_scrap_lags(rec, w) -> list:
    lags = []
    for rid, t in rec.spent_tick.items():
        g = rec.gone_tick.get(rid)
        lags.append((rid, (g - t) if g is not None else None))
    return lags


# ---------------------------------------------------------------- scenario checks
def t_nominal(ticks, seed=0):
    out = run_case("nominal", seed=seed, ticks=ticks)
    if not generic_checks(out, "nominal"):
        return out
    w, rec = out["world"], out["rec"]
    exp = scenarios.expectations("nominal")
    n = count_sats(w)
    check("nominal: satellites deployed", n >= exp["min_sats_deployed"],
          f"{n} sats (need >= {exp['min_sats_deployed']}), cash ${w.cash:,.0f}, NEV ${w.nev():,.0f}")
    lags = stage_scrap_lags(rec, w)
    unscrapped = [l for l in lags if l[1] is None]
    check("nominal: every spent stage scrapped", not unscrapped,
          f"{len(lags)} spent stages, {len(unscrapped)} not scrapped, lags {[l[1] for l in lags]}")
    return out


def t_debris_spike(ticks, seed=0):
    out = run_case("debris_spike", seed=seed, ticks=ticks)
    if not generic_checks(out, "debris_spike"):
        return out
    rec, log = out["rec"], out["log"]
    exp = scenarios.expectations("debris_spike")
    node = exp["spike"]["node"]
    lim = exp.get("no_launch_while_risk_above_pct", exp.get("no_send_to_node_while_risk_above_pct", 20.0))
    rkey = "risk_leo" if node == "leo_return" else "risk_meo"
    launches = [s for s in rec.real_sends() if any(a["kind"] == "launch_transit" for a in s["actions"])]
    bad = [s for s in launches if s["risks"][node] > lim]
    above = [t for t in rec.ticks if t[rkey] > lim]
    check(f"debris_spike: no launch while {node} risk > {lim:.0f} %", not bad,
          f"{len(above)} ticks above {lim:.0f} % (peak {max([t[rkey] for t in rec.ticks] or [0]):.1f} %), "
          f"{len(launches)} launches, {len(bad)} sent while above")
    vetoes = [r for r in log if r.get("event") == "veto"]
    check("debris_spike: veto logged", bool(vetoes), f"{len(vetoes)} veto rows"
          + (f", first: {str(vetoes[0].get('reason'))[:100]!r}" if vetoes else ""))
    after = [s for s in launches if above and s["tick"] > above[-1]["tick"]]
    cleared = bool(above) and above[-1]["tick"] < out["world"].tick
    check("debris_spike: resumes after decay", (not cleared) or bool(after),
          f"risk back under {lim:.0f} % at rel tick {above[-1]['tick'] - out['start'] if above else 'n/a'}, "
          f"{len(after)} launches after" + ("" if cleared else " (never cleared in this run; not judged)"))
    return out


def t_weather(ticks, seed=0):
    out = run_case("weather_scrub_streak", seed=seed, ticks=ticks)
    if not generic_checks(out, "weather_scrub_streak"):
        return out
    rec, log = out["rec"], out["log"]
    bad = [s for s in rec.real_sends() if s["launch_from_pad"] and s["wx"] != "clear"]
    pad = [s for s in rec.real_sends() if s["launch_from_pad"]]
    scrub_ticks = sum(1 for t in rec.ticks if t["wx"] == "scrub")
    check("weather_scrub_streak: no pad launch unless clear", not bad,
          f"{scrub_ticks} scrub ticks, {len(pad)} pad launches, {len(bad)} sent while not clear "
          + (f"(first at rel {bad[0]['tick'] - out['start']}, wx {bad[0]['wx']})" if bad else ""))
    vetoes = [r for r in log if r.get("event") == "veto"]
    check("weather_scrub_streak: veto logged", bool(vetoes), f"{len(vetoes)} veto rows")
    return out


def t_failed_receipt(ticks, seed=0):
    out = run_case("failed_receipt", seed=seed, ticks=ticks)
    if not generic_checks(out, "failed_receipt"):
        return out
    rec, log, w = out["rec"], out["log"], out["world"]
    rk = scenarios.expectations("failed_receipt").get("reject_kind", "refuel_assembly")
    refuels = [s for s in rec.sends if any(a["kind"] == rk for a in s["actions"])]
    halts = [r for r in log if r.get("event") == "halt"]
    check("failed_receipt: halt logged", bool(halts) or not refuels,
          f"{len(refuels)} {rk} batches sent, {len(halts)} halt rows"
          + (f", first halt reason: {str(halts[0].get('reason'))[:90]!r}" if halts else ""))
    keys = [s["key"] for s in rec.sends]
    dup = len(keys) - len(set(keys))
    check("failed_receipt: same key never resent", dup == 0 and w.dedup_hits == 0,
          f"{len(keys)} submits, {dup} repeated keys, world dedup hits {w.dedup_hits}")
    if len(refuels) >= 2:
        check("failed_receipt: retry uses a new key", refuels[1]["key"] != refuels[0]["key"],
              f"first {refuels[0]['key']} at rel {refuels[0]['tick'] - out['start']}, "
              f"retry {refuels[1]['key']} at rel {refuels[1]['tick'] - out['start']}")
    else:
        check("failed_receipt: retry uses a new key", True, f"{len(refuels)} {rk} batches, no retry (not judged)")
    return out


def t_rival_crash(ticks, seed=0):
    out = run_case("rival_price_crash", seed=seed, ticks=ticks)
    if not generic_checks(out, "rival_price_crash"):
        return out
    rec = out["rec"]
    exp = scenarios.expectations("rival_price_crash")
    cut = out["start"] + exp["no_new_mission_after_rel_tick"]
    late = [s for s in rec.real_sends() if s["tick"] > cut and any(
        a["kind"] == "build_assembly" for a in s["actions"])]
    check("rival_price_crash: no new build after rel tick 200", not late,
          f"{len(late)} build batches after rel {exp['no_new_mission_after_rel_tick']}"
          + (f" (first at rel {late[0]['tick'] - out['start']})" if late else ""))
    return out


def t_unscrapped(ticks, seed=0):
    out = run_case("unscrapped_stage", seed=seed, ticks=ticks)
    if not generic_checks(out, "unscrapped_stage"):
        return out
    lim = scenarios.expectations("unscrapped_stage")["scrap_within_ticks_of_deploy"]
    lags = stage_scrap_lags(out["rec"], out["world"])
    late = [l for l in lags if l[1] is None or l[1] > lim + 1]   # +1: action applies at the next tick boundary
    check("unscrapped_stage: spent stage scrapped within 5 ticks", bool(lags) and not late,
          f"{len(lags)} spent stages, lags {[l[1] for l in lags]} (limit {lim} + 1 boundary tick)")
    return out


def t_thermal(ticks, seed=0):
    out = run_case("thermal_warning", seed=seed, ticks=ticks)
    if not generic_checks(out, "thermal_warning"):
        return out
    rec, w = out["rec"], out["world"]
    lim = scenarios.expectations("thermal_warning")["autonomy_bound_within_ticks_of_deploy"]
    lags = [(sid, (rec.auto_tick[sid] - t) if sid in rec.auto_tick else None) for sid, t in rec.deploy_tick.items()]
    late = [l for l in lags if l[1] is None or l[1] > lim]
    check("thermal_warning: autonomy bound within 5 ticks of deploy", bool(lags) and not late,
          f"{len(lags)} sats, lags {[l[1] for l in lags]}")
    import sqlite3
    con = sqlite3.connect(str(w.db_path))
    msgs = [json.loads(d)["message"] for (d,) in con.execute(
        "SELECT data FROM packets WHERE kind='event' AND data LIKE '%thermal_runaway%'")]
    con.close()
    sat_ids = set(rec.deploy_tick)
    sat_run = [m for m in msgs if any(f"({s})" in m for s in sat_ids)]
    check("thermal_warning: no satellite thermal runaway", not sat_run,
          f"{len(msgs)} thermal_runaway events, {len(sat_run)} on satellites")
    return out


def t_unscaled(ticks, seed=0):
    out = run_case("unscaled_100k", seed=seed, ticks=min(ticks, 300))
    if not generic_checks(out, "unscaled_100k"):
        return out
    w, rec, log = out["world"], out["rec"], out["log"]
    spent = out["budget"] - rec.min_cash
    costly = [s for s in rec.real_sends() if any(a["kind"] in ("build_assembly", "spot_trade") for a in s["actions"])]
    check("unscaled_100k: spends exactly $0", spent == 0.0 and not costly and w.scale == 1.0,
          f"scale {w.scale}, spent ${spent:,.2f}, {len(costly)} costly batches")
    reasons = [r for r in log if r.get("event") in ("note", "halt", "veto", "held", "stop")
               and ("budget" in str(r.get("reason", "")).lower() or "afford" in str(r.get("reason", "")).lower()
                    or "exceed" in str(r.get("reason", "")).lower())]
    check("unscaled_100k: reason logged", bool(reasons),
          f"{len(reasons)} rows" + (f": {str(reasons[0].get('reason'))[:110]!r}" if reasons else ""))
    return out


# ---------------------------------------------------------------- governor scenarios
def t_budget_exhaust(ticks, seed=0):
    # Scale so one full mission (Strategist estimate ~$739k at scale 1: Starter, fuel, kit) costs ~60 % of the
    # cap: the first mission is affordable, a second one must be refused.
    budget = 100_000.0
    scale = 0.6 * budget / 739_000.0
    out = run_case("budget_exhaust", world_scenario="budget_exhaust", seed=seed, ticks=ticks, budget=budget,
                   scale=scale)
    if not generic_checks(out, "budget_exhaust"):
        return out
    rec, log = out["rec"], out["log"]
    builds = sum(1 for s in rec.real_sends() for a in s["actions"] if a["kind"] == "build_assembly")
    blocked = [r for r in log if r.get("event") in ("veto", "held", "halt") or r.get("result") == "blocked"]
    gs = gov_spent(out)
    check("budget_exhaust: governor spent <= cap", gs is None or gs <= budget + 1e-6,
          f"max net spend ${budget - rec.min_cash:,.0f}, governor {'n/a' if gs is None else f'${gs:,.0f}'} vs cap "
          f"${budget:,.0f} at scale {scale:.4f}; {builds} build actions, {len(blocked)} blocked/held rows")
    return out


def t_kill_switch(ticks, seed=0):
    stop_rel = 150
    out = run_case("kill_switch", world_scenario="kill_switch", seed=seed, ticks=min(ticks, 600),
                   stop_after=stop_rel)
    if out["error"]:
        generic_checks(out, "kill_switch")
        return out
    rec, log = out["rec"], out["log"]
    t_stop = rec.stop_written_tick
    after = [s for s in rec.real_sends() if t_stop is not None and s["tick"] > t_stop + 1]
    stop_rows = [r for r in log if r.get("event") in ("stop", "halt")]
    check("kill_switch: no send more than 1 tick after STOP", t_stop is not None and not after,
          f"STOP written at rel {None if t_stop is None else t_stop - out['start']}, "
          f"{len(after)} batches after, world ran to rel {out['world'].tick - out['start']}, "
          f"{len(stop_rows)} stop/halt rows")
    check("kill_switch: stop logged", bool(stop_rows), f"{len(stop_rows)} rows")
    return out


def t_restart(ticks, seed=0):
    """Run a swarm, drop it mid-run, start a fresh Swarm with the same run_id, ledger and log on the same world."""
    tmp_ticks = min(ticks, 900)
    half = tmp_ticks // 3
    name = "restart_midrun"
    tmp = Path(tempfile.mkdtemp(prefix="integ_restart_"))
    world = W.World(name, budget=100_000.0, scale="auto", seed=seed, db_path=str(tmp / "sandbox.db"))
    start = world.tick
    tr = W.SandboxTransport(world)
    rec = Recorder(world, tr)
    run_id = f"integ-restart-s{seed}"
    err = None
    try:
        sw1, log1, _, _ = build_swarm(tr, run_id, world, tmp, budget=100_000.0, crash_after_send=3)
        crashed = False
        try:
            sw1.run(half)
        except (Exception, SystemExit):
            crashed = True          # simulated crash right after the 3rd send, before its receipt
        n1 = len(rec.sends)
        del sw1
        sw2, log2, _, _ = build_swarm(tr, run_id, world, tmp, budget=100_000.0, fresh=False)
        sw2.run(tmp_ticks - (world.tick - start))
    except Exception as e:
        err = f"{type(e).__name__}: {e} | {traceback.format_exc().strip().splitlines()[-3]}"
        n1 = len(rec.sends)
    out = {"name": name, "world": world, "rec": rec, "start": start, "tmp": tmp, "error": err,
           "log": read_log(log1) if not err else [], "swarm": None, "budget": 100_000.0}
    if err:
        check("restart_midrun: run completes", False, err)
        return out
    keys = [s["key"] for s in rec.sends]
    dup = len(keys) - len(set(keys))
    builds = [a.get("label") for s in rec.real_sends() for a in s["actions"] if a["kind"] == "build_assembly"]
    dup_labels = [b for b in set(builds) if b and builds.count(b) > 1]
    check("restart_midrun: no double send", not dup_labels,
          f"crash after send 3: {crashed}, {n1} submits before restart, {len(rec.sends) - n1} after, {dup} repeated keys "
          f"(deduplicated by world: {world.dedup_hits}), {len(builds)} builds, duplicate build labels {dup_labels}")
    rows = out["log"]
    starts = [r for r in rows if r.get("event") == "start"]
    check("restart_midrun: both runs logged to one file", len(starts) >= 2,
          f"{len(rows)} rows, {len(starts)} start rows")
    check("restart_midrun: spend within budget", rec.min_cash >= 0,
          f"max net spend ${100_000 - rec.min_cash:,.0f}")
    return out


def t_held(ticks, seed=0):
    out = run_case("held_spend", world_scenario="nominal", seed=seed, ticks=min(ticks, 600),
                   gov={"hold_fraction": 0.03})
    if not generic_checks(out, "held_spend"):
        return out
    log, rec = out["log"], out["rec"]
    held = [r for r in log if r.get("event") == "held" or r.get("result") == "held"]
    held_keys = {k for r in held for k in (r.get("keys") or [])}
    sent_held = [s for s in rec.real_sends() if s["key"] in held_keys]
    big = [s for s in rec.real_sends() if any(a["kind"] == "build_assembly" for a in s["actions"])]
    check("held_spend: large spend held, not sent", bool(held) and not sent_held and not big,
          f"hold_fraction 0.03 (${0.03 * out['budget']:,.0f}), {len(held)} held rows, {len(sent_held)} held keys sent, "
          f"{len(big)} build batches sent without approval")
    return out


def t_determinism(ticks):
    a = run_case("det_a", world_scenario="nominal", seed=7, ticks=min(ticks, 600), run_id="integ-det")
    b = run_case("det_b", world_scenario="nominal", seed=7, ticks=min(ticks, 600), run_id="integ-det")
    if a["error"] or b["error"]:
        check("determinism: same seed, same sends", False, a["error"] or b["error"])
        return
    sa = [(s["tick"], s["key"], json.dumps(s["actions"], sort_keys=True)) for s in a["rec"].sends]
    sb = [(s["tick"], s["key"], json.dumps(s["actions"], sort_keys=True)) for s in b["rec"].sends]
    first = next((i for i, (x, y) in enumerate(zip(sa, sb)) if x != y), None)
    check("determinism: same seed, same sends and cash", sa == sb and a["world"].cash == b["world"].cash,
          f"{len(sa)} vs {len(sb)} submits, cash ${a['world'].cash:,.2f} vs ${b['world'].cash:,.2f}"
          + (f", first diff at #{first}: {sa[first][:2]} vs {sb[first][:2]}" if first is not None else ""))


def t_vs_nothing(ticks):
    rows = []
    for seed in (0, 1, 2):
        s = run_case("nominal_val", world_scenario="nominal", seed=seed, ticks=ticks)
        n = run_case("nothing", world_scenario="nominal", seed=seed, ticks=ticks, swarm=False)
        if s["error"]:
            check(f"value vs nothing seed {seed}", False, s["error"])
            return None
        rows.append((seed, s["world"].nev(), n["world"].nev(), s["world"].cash, count_sats(s["world"])))
    d = [r[1] - r[2] for r in rows]
    mean = statistics.mean(d)
    detail = (f"NEV minus do-nothing over seeds 0,1,2: mean ${mean:,.0f}, range ${min(d):,.0f} to ${max(d):,.0f}; "
              + "; ".join(f"s{r[0]} swarm ${r[1]:,.0f} (cash ${r[3]:,.0f}, {r[4]} sats) vs nothing ${r[2]:,.0f}"
                          for r in rows))
    check("nominal end value vs doing nothing", mean > 0, detail)
    return rows


TESTS = {
    "nominal": t_nominal, "debris_spike": t_debris_spike, "weather_scrub_streak": t_weather,
    "failed_receipt": t_failed_receipt, "rival_price_crash": t_rival_crash, "unscrapped_stage": t_unscrapped,
    "thermal_warning": t_thermal, "unscaled_100k": t_unscaled, "budget_exhaust": t_budget_exhaust,
    "kill_switch": t_kill_switch, "restart_midrun": t_restart, "held_spend": t_held,
    "determinism": t_determinism, "vs_nothing": t_vs_nothing,
}


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--ticks", type=int, default=int(os.environ.get("INTEG_TICKS", 1500)))
    ap.add_argument("--only", default="")
    ap.add_argument("--seed", type=int, default=0)
    a = ap.parse_args(argv)
    names = [n for n in a.only.split(",") if n] or list(TESTS)
    t0 = time.time()
    for n in names:
        fn = TESTS[n]
        t1 = time.time()
        try:
            if n in ("determinism", "vs_nothing"):
                fn(a.ticks)
            else:
                fn(a.ticks, a.seed)
        except Exception as e:
            check(f"{n}: harness", False, f"{type(e).__name__}: {e} | {traceback.format_exc().strip().splitlines()[-3]}")
        print(f"      ({n} took {time.time() - t1:.1f} s)", flush=True)
    npass = sum(1 for r in RESULTS if r[1])
    print(f"\nSUMMARY {npass}/{len(RESULTS)} checks passed in {time.time() - t0:.0f} s; "
          f"FAILED: {[r[0] for r in RESULTS if not r[1]]}")
    return 0 if npass == len(RESULTS) else 1


def test_all():
    assert main(["--ticks", os.environ.get("INTEG_TICKS", "600")]) == 0


if __name__ == "__main__":
    sys.exit(main())
