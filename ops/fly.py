#!/usr/bin/env python3
"""Lead-operated hand flight of one mission batch.

Usage: python3 ops/fly.py payload/mission1.json b03 [--drop 3,4] [--wait 12]
Sends one batch with its idempotency key, then prints every packet that is not a
telemetry pulse until --wait ticks have passed. One batch per call; the lead reads
the receipts before sending the next.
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


def db():
    return sqlite3.connect(f"file:{cfg['db']}?mode=ro", uri=True)


def head():
    return db().execute("select coalesce(max(seq),0), coalesce(max(tick),0) from packets").fetchone()


def main():
    mission = json.loads(Path(sys.argv[1]).read_text())
    prefix = sys.argv[2]
    drop = set(int(x) for x in sys.argv[sys.argv.index("--drop") + 1].split(",")) if "--drop" in sys.argv else set()
    wait = int(sys.argv[sys.argv.index("--wait") + 1]) if "--wait" in sys.argv else 10
    batch = next(b for b in mission["batches"] if b["id"].startswith(prefix))
    req = dict(batch["request"])
    req["actions"] = [a for i, a in enumerate(req["actions"]) if i not in drop]
    if drop:
        req["idempotency_key"] += "-drop" + "_".join(str(i) for i in sorted(drop))
    seq0, tick0 = head()
    r = urllib.request.Request(cfg["api"] + "/v1/company/actions", data=json.dumps(req).encode(), method="POST",
                               headers={"Authorization": "Bearer " + cfg["token"], "Content-Type": "application/json",
                                        "X-Spacerace-Source": "custom"})
    try:
        resp = urllib.request.urlopen(r, timeout=30)
        print("HTTP", resp.status, resp.read().decode()[:400])
    except urllib.error.HTTPError as e:
        print("HTTP", e.code, e.read().decode()[:1500])
        return
    print(f"sent {batch['id']} key={req['idempotency_key']} actions={[a['kind'] for a in req['actions']]} at tick {tick0}")
    seen = seq0
    while True:
        rows = db().execute("select seq,tick,kind,data from packets where seq>? and kind!='telemetry_pulse' order by seq", (seen,)).fetchall()
        for seq, tick, kind, data in rows:
            d = json.loads(data)
            if kind == "flight_playback":
                d = {k: v for k, v in d.items() if k not in ("telemetry", "booster_telemetry")}
            print(f"  tick {tick} {kind}: {json.dumps(d)[:700]}")
            seen = seq
        if head()[1] >= tick0 + wait:
            break
        time.sleep(1.5)
    p = db().execute("select tick,data from packets where kind='telemetry_pulse' order by seq desc limit 1").fetchone()
    d = json.loads(p[1])
    print(f"tick {p[0]} cash {d['cash']:,.0f} weather {d.get('home_weather', {}).get('clearance')} shear {d.get('home_weather', {}).get('wind_shear_ms')} "
          f"transit {d.get('in_transit_count')} queue {d.get('command_queue_len')}")
    for a in d.get("assemblies", []):
        print("   ", {k: a.get(k) for k in ("assembly_id", "label", "node_id", "in_transit", "link_tier", "fuel_t", "power_ratio", "bus_temp_k", "health") if k in a})


if __name__ == "__main__":
    main()
