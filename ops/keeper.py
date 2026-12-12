#!/usr/bin/env python3
"""Fleet keeper daemon: repairs any satellite whose health drops below a threshold.

Reads only ground/match.db (free). Sends `repair_assembly` for assemblies at a node where
our repair tender sits, at most once per assembly per COOLDOWN ticks, with deterministic
idempotency keys. Stops sending while the file ops/STOP exists.
Run: python3 ops/keeper.py  (logs to logs/keeper.log)
"""
import json
import sqlite3
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "ground"))
import env  # noqa: E402

cfg = env.load()
# Debris at leo_return rose tenfold (collision risk 100% at tick 1670): health now falls about 1.5% per tick and one
# repair restores at most 25%, so the cooldown must stay well under 16 ticks. Below about 0.6 health a repair also
# needs avionics, which we do not hold in orbit and which the hub does not sell (the NPC spot market is Earth only):
# never let a satellite sink that far.
import os  # noqa: E402
THRESHOLD = float(os.environ.get("KEEPER_THRESHOLD", "0.90"))
COOLDOWN = int(os.environ.get("KEEPER_COOLDOWN", "5"))
KEY_PREFIX = os.environ.get("KEEPER_KEY_PREFIX", "keeper")
TENDER_PREFIX = os.environ.get("KEEPER_TENDER_PREFIX", "repair_tender")  # any assembly with a fabricator or shipyard core can repair
LOG = ROOT / "logs" / "keeper.log"


def log(msg):
    line = json.dumps({"t": time.strftime("%H:%M:%S"), **msg})
    with LOG.open("a") as f:
        f.write(line + "\n")
    print(line, flush=True)


def latest_pulse():
    db = sqlite3.connect(f"file:{cfg['db']}?mode=ro", uri=True)
    row = db.execute("select stream_epoch, tick, data from packets where kind='telemetry_pulse' "
                     "order by stream_epoch desc, seq desc limit 1").fetchone()
    db.close()
    return (row[0], row[1], json.loads(row[2])) if row else None


def send(actions, key):
    req = urllib.request.Request(cfg["api"] + "/v1/company/actions", method="POST",
                                 data=json.dumps({"actions": actions, "idempotency_key": key}).encode(),
                                 headers={"Authorization": "Bearer " + cfg["token"], "Content-Type": "application/json",
                                          "X-Spacerace-Source": "daemon"})
    try:
        return urllib.request.urlopen(req, timeout=20).status
    except urllib.error.HTTPError as e:
        return e.code
    except OSError as e:
        return str(e)


def main():
    last_sent = {}
    log({"msg": "keeper started", "threshold": THRESHOLD, "cooldown": COOLDOWN, "key_prefix": KEY_PREFIX})
    while True:
        try:
            p = latest_pulse()
            if p and not (ROOT / "ops" / "STOP").exists():
                epoch, tick, d = p
                sats = d.get("assemblies", [])
                tender_nodes = {a["node_id"] for a in sats if a.get("label", "").startswith(TENDER_PREFIX) and a.get("health", 0) > 0.3}
                due = [a for a in sats if a.get("node_id") in tender_nodes and not a.get("in_transit")
                       and a.get("health") is not None and a["health"] < THRESHOLD
                       and tick - last_sent.get(a["assembly_id"], -10**9) >= COOLDOWN]
                if due:
                    actions = [{"kind": "repair_assembly", "assembly_id": a["assembly_id"]} for a in due]
                    status = send(actions, f"{KEY_PREFIX}-e{epoch}-t{tick}")
                    for a in due:
                        last_sent[a["assembly_id"]] = tick
                    log({"msg": "repair sent", "tick": tick, "http": status,
                         "targets": {a["label"]: a["health"] for a in due}})
        except Exception as e:  # keep the daemon alive, report the error
            log({"msg": "error", "error": repr(e)})
        time.sleep(5)


if __name__ == "__main__":
    main()
