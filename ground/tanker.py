#!/usr/bin/env python3
"""Tanker daemon: one Starter Lifter carries propellant as cargo to leo_return, where transfers draw it from our inventory.

  python3 ground/tanker.py --name tk1 --lox 11.3 --lh2 1.9 [--live]     # without --live it prints the plan and sends nothing

Each step is one batch under a deterministic key, written to the state file before it is sent. A step completes only on
its own ok receipts. A failed receipt, a timeout, a weather scrub or a stream epoch change stops the daemon: nothing is
ever re-sent by itself. Restarting with the same --name continues after the last completed step.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import env as _env  # noqa: E402
import matchdb  # noqa: E402
from client import Client, idempotency_key  # noqa: E402

PAD, DEST, AZ = "earth_spaceport_america", "leo_return", 47.72
FUEL_BUY = {"lox": 415.0, "lch4": 91.0, "lh2": 16.0}                      # proven Starter recipe (five flights)
REFUEL = {"lox_tonnes": 414.07, "lch4_tonnes": 90.2, "lh2_tonnes": 15.73}
TIMEOUT_TICKS, ARRIVE_TICKS, CASH_FLOOR = 30, 40, 1_500_000.0
PROGRAM = "ascent_v1b"  # passed the paid stand on the current server (agents/swarm/evidence/stand-bp_starter_lifter_mk1-*.json)


def log(event, **kw):
    print(json.dumps({"t": time.strftime("%H:%M:%S"), "event": event, **kw}), flush=True)


def steps(name, lox, lh2, st):
    asm = st.get("asm", "<asm>")
    return [
        ("build", [{"kind": "build_assembly", "blueprint_id": "bp_starter_lifter_mk1", "node_id": PAD, "label": name}],
         [rf"built '{re.escape(name)}' \((asm[\w-]+)\)"]),
        ("upload", [{"kind": "upload_flight_software", "name": PROGRAM, "phase": "ascent",
                     "source": (HERE.parent / "flight" / "ascent" / f"{PROGRAM}.py").read_text()}],
         [rf"uploaded Ascent flight software '{PROGRAM}' \(gnc-"]),
        ("bind", [{"kind": "bind_flight_software", "assembly_id": asm, "phase": "ascent", "program_id": PROGRAM}],
         [rf"bound .*'{PROGRAM}'.* to {re.escape(asm)}\b"]),
        ("buy", [{"kind": "spot_trade", "node_id": PAD, "commodity": c, "delta_tonnes": round(t + {"lox": lox, "lh2": lh2}.get(c, 0.0), 2)}
                 for c, t in FUEL_BUY.items()], [rf"bought [\d.]+t {c} at {PAD}" for c in FUEL_BUY]),
        ("refuel", [{"kind": "refuel_assembly", "assembly_id": asm, **REFUEL}],
         [rf"refueled {re.escape(asm)} at {PAD}: onboard now 5(19|20)\.\d+t total"]),
        ("launch", [{"kind": "launch_transit", "assembly_id": asm, "destination_node": DEST, "launch_azimuth_deg": AZ,
                     "cargo": {"lox": lox, "lh2": lh2}}], [r"ORBIT ACHIEVED"]),
        ("scrap", [{"kind": "scrap_assembly", "assembly_id": asm}], [rf"scrapped '{re.escape(name)}' \({re.escape(asm)}\)"]),
    ]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--name", required=True)
    ap.add_argument("--lox", type=float, required=True)
    ap.add_argument("--lh2", type=float, required=True)
    ap.add_argument("--live", action="store_true")
    a = ap.parse_args(argv)
    if a.lox + a.lh2 > 13.5:
        print("cargo above the 13.5 t cap"); return 2
    cfg = _env.load()
    db, client = matchdb.connect(cfg["db"]), Client(cfg["api"], cfg["token"])
    path = HERE / "state" / f"tanker-{a.name}.json"
    st = json.loads(path.read_text()) if path.exists() else {"done": [], "epoch": matchdb.head(db)[0]}
    if not a.live:
        print(json.dumps([{"step": n, "actions": acts} for n, acts, _ in steps(a.name, a.lox, a.lh2, st)], indent=1)); return 0

    def save():
        path.parent.mkdir(exist_ok=True)
        path.write_text(json.dumps(st, indent=1))

    def halt(why):
        st["stopped"] = why; save(); log("STOPPED", reason=why); return 1

    if st.get("stopped"):
        return halt("already stopped: " + st["stopped"] + " (edit the state file only after checking the game state)")
    for name, _, _ in steps(a.name, a.lox, a.lh2, st):
        if name in st["done"]:
            continue
        epoch, seq = matchdb.head(db)
        if epoch != st["epoch"]:
            return halt(f"stream epoch changed {st['epoch']} to {epoch}: the server may have rolled back")
        pulse = matchdb.pulse_in_epoch(db, epoch)["data"]
        if name in ("build", "buy") and pulse["cash"] - {"build": 300_000, "buy": 120_000}[name] < CASH_FLOOR:  # cost still ahead
            return halt(f"cash {pulse['cash']:,.0f} too close to the floor")
        if name == "launch":
            while True:  # weather gate: hold on the pad, never override
                w = matchdb.pulse_in_epoch(db, epoch)["data"]["home_weather"]
                if w["clearance"] == "clear" and w["wind_shear_ms"] < 32.0:
                    break
                log("HOLD_WEATHER", clearance=w["clearance"], shear=round(w["wind_shear_ms"], 1)); time.sleep(5)
            epoch, seq = matchdb.head(db)
        _, acts, expect = next(s for s in steps(a.name, a.lox, a.lh2, st) if s[0] == name)
        pend = st.get("pending")
        if not pend or pend["step"] != name:  # first time: record before sending
            pend = {"step": name, "key": idempotency_key("tanker", a.name, name, epoch), "seq": seq, "tick": pulse["tick"]}
            st["pending"] = pend; save()
            r = client.send_actions(acts, pend["key"])
            log("SENT", step=name, queued=r.get("queued"), dedup=r.get("deduplicated"))
        while True:  # wait for exactly our receipts; never send again
            time.sleep(2)
            got = matchdb.receipts_in_epoch(db, epoch, pend["seq"])
            bad = [g for g in got if not g["data"].get("ok")]
            if bad:
                return halt(f"failed receipt in step {name}: {str(bad[0]['data'].get('summary'))[:300]}")
            hits = [next((g for g in got if re.search(rx, str(g["data"].get("summary")))), None) for rx in expect]
            if all(hits):
                break
            if matchdb.head(db)[0] != epoch:
                return halt("stream epoch changed while waiting for receipts")
            if matchdb.latest_tick(db, epoch) - pend["tick"] > TIMEOUT_TICKS:
                return halt(f"no receipt for step {name} within {TIMEOUT_TICKS} ticks; not re-sent")
        if name == "build":
            st["asm"] = re.search(expect[0], str(hits[0]["data"]["summary"])).group(1)
        if name == "launch":  # the cargo counts only once the stage has arrived
            t0 = matchdb.latest_tick(db, epoch)
            rx = re.compile(rf"^{re.escape(st['asm'])} arrived at {DEST}\b")
            while not any(rx.search(str(e["data"].get("message"))) for e in matchdb.events_in_epoch(db, epoch, pend["seq"])):
                if matchdb.latest_tick(db, epoch) - t0 > ARRIVE_TICKS:
                    return halt("no arrival event within 40 ticks of the launch; scrap not sent")
                time.sleep(2)
        st["done"].append(name); st.pop("pending", None); save()
        log("STEP_DONE", step=name, summary=[str(h["data"].get("summary"))[:160] for h in hits])
    log("FINISHED", asm=st.get("asm"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
