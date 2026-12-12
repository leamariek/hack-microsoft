#!/usr/bin/env python3
"""Transfer daemon: moves a stage and its kit from leo_return to geo_ring as soon as the node inventory can fuel it.

  python3 ground/transfer.py --asm asm-40473 --kit kit-40474 --label beam_sat_geo_1 --live

Every EVERY ticks it sends one batch of launch_transit attempts (mode low_energy, several times of flight). The server
refuses each one it cannot fuel, for free, and flies the first it can. After the arrival event at geo_ring it deploys the
kit, binds the stand-tested autonomy program, enables the satellite and scraps the stage. `touch ground/state/TRANSFER_STOP` halts it.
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

DEST, EVERY, TOFS, AUTONOMY = "geo_ring", 4, (16.0, 24.0, 48.0, 96.0), "compute_sat_autonomy_v5"


def log(event, **kw):
    print(json.dumps({"t": time.strftime("%H:%M:%S"), "event": event, **kw}), flush=True)


def main() -> int:
    ap = argparse.ArgumentParser()
    for f in ("--asm", "--kit", "--label"):
        ap.add_argument(f, required=True)
    ap.add_argument("--autonomy", default=AUTONOMY)
    ap.add_argument("--live", action="store_true")
    a = ap.parse_args()
    cfg = _env.load()
    db, client = matchdb.connect(cfg["db"]), Client(cfg["api"], cfg["token"])
    stop = HERE / "state" / "TRANSFER_STOP"
    epoch0 = matchdb.head(db)[0]

    def tick():
        return matchdb.latest_tick(db, matchdb.head(db)[0])

    def send(tag, acts, expect, wait_ticks=60):
        """One batch; returns the receipts once every expected text has an ok receipt, None on failure or timeout."""
        epoch, seq = matchdb.head(db)
        t0 = tick()
        r = client.send_actions(acts, idempotency_key("transfer", a.asm, tag, epoch))
        log("SENT", step=tag, queued=r.get("queued"))
        while tick() - t0 <= wait_ticks:
            time.sleep(2)
            got = matchdb.receipts_in_epoch(db, epoch, seq)
            hits = [next((g for g in got if g["data"].get("ok") and re.search(rx, str(g["data"].get("summary")))), None) for rx in expect]
            if all(hits):
                return hits
            bad = [str(g["data"].get("summary"))[:200] for g in got if not g["data"].get("ok")]
            if bad and len(got) >= len(acts):
                log("REFUSED", step=tag, receipts=bad[:4])
                return None
        log("TIMEOUT", step=tag)
        return None

    if not a.live:
        print("dry: would attempt", [{"tof_hours": t} for t in TOFS], "every", EVERY, "ticks"); return 0
    departed, last = False, -10**9
    while not departed:
        if stop.exists() or matchdb.head(db)[0] != epoch0:
            log("STOPPED", reason="stop file or stream epoch change"); return 1
        if tick() - last < EVERY:
            time.sleep(2); continue
        last = tick()
        acts = [{"kind": "launch_transit", "assembly_id": a.asm, "destination_node": DEST, "tof_hours": t,
                 "transfer_mode": "low_energy", "kits": [a.kit]} for t in TOFS]
        epoch, seq = matchdb.head(db)
        client.send_actions(acts, idempotency_key("transfer", a.asm, "try", last))
        time.sleep(7)
        got = matchdb.receipts_in_epoch(db, epoch, seq)
        ok = [g for g in got if g["data"].get("ok") and a.asm in str(g["data"].get("summary"))]  # only our own departure
        if ok:
            departed = True
            log("DEPARTED", tick=ok[0]["tick"], summary=str(ok[0]["data"].get("summary"))[:300])
        else:
            log("WAIT", tick=last, receipts=sorted({str(g["data"].get("summary"))[:90] for g in got})[:4])
    rx = re.compile(rf"{re.escape(a.asm)} arrived at {DEST}\b")
    t0, seq0 = tick(), matchdb.head(db)[1] - 400
    while not any(rx.search(str(e["data"].get("message"))) for e in matchdb.events_in_epoch(db, epoch0, seq0)):
        if tick() - t0 > 400 or stop.exists():
            log("STOPPED", reason="no arrival event at geo_ring within 400 ticks"); return 1
        time.sleep(3)
    log("ARRIVED", tick=tick())
    dep = send("deploy", [{"kind": "deploy_kit", "kit_id": a.kit, "label": a.label}], [rf"deployed kit \S+ as '{re.escape(a.label)}' \((asm[\w-]+)\)"])
    if not dep:
        return 1
    sat = re.search(r"\((asm[\w-]+)\)", str(dep[0]["data"]["summary"])).group(1)
    log("DEPLOYED", sat=sat)
    send("activate", [{"kind": "bind_site_autonomy", "assembly_id": sat, "program_id": a.autonomy},
                      {"kind": "set_policy", "assembly_id": sat, "enabled": True, "duty_cycle": 1.0}],
         [r"bound Edge Site Autonomy", r"updated policy on"])
    send("scrap", [{"kind": "scrap_assembly", "assembly_id": a.asm}], [r"scrapped "])
    log("FINISHED", sat=sat)
    return 0


if __name__ == "__main__":
    sys.exit(main())
