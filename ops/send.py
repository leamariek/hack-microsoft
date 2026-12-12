#!/usr/bin/env python3
"""Lead-operated raw sender. Usage: python3 ops/send.py KEY WAIT_TICKS '<json list of actions>'
Sends one batch, then prints non-pulse packets of the current stream epoch for WAIT_TICKS ticks."""
import json, sqlite3, sys, time, urllib.error, urllib.request
from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "ground"))
import env
cfg = env.load()
def db(): return sqlite3.connect(f"file:{cfg['db']}?mode=ro", uri=True)
def head():
    e = db().execute("select max(stream_epoch) from packets").fetchone()[0]
    s, t = db().execute("select coalesce(max(seq),0), coalesce(max(tick),0) from packets where stream_epoch=?", (e,)).fetchone()
    return e, s, t
key, wait, actions = sys.argv[1], int(sys.argv[2]), json.loads(sys.argv[3])
e0, seen, tick0 = head()
req = urllib.request.Request(cfg["api"] + "/v1/company/actions", data=json.dumps({"actions": actions, "idempotency_key": key}).encode(), method="POST",
    headers={"Authorization": "Bearer " + cfg["token"], "Content-Type": "application/json", "X-Spacerace-Source": "custom"})
try:
    r = urllib.request.urlopen(req, timeout=30); print("HTTP", r.status, r.read().decode()[:300])
except urllib.error.HTTPError as ex:
    print("HTTP", ex.code, ex.read().decode()[:1500]); sys.exit(1)
print(f"sent key={key} epoch={e0} tick={tick0}")
while True:
    e, s, t = head()
    if e != e0:
        print(f"!! STREAM EPOCH CHANGED {e0} -> {e}: world may have rolled back, stop and re-check state"); break
    for seq, tick, kind, data in db().execute("select seq,tick,kind,data from packets where stream_epoch=? and seq>? and kind not in ('telemetry_pulse','assay_discovery') order by seq", (e0, seen)):
        d = json.loads(data)
        if kind == "flight_playback": d = {k: v for k, v in d.items() if k not in ("telemetry", "booster_telemetry")}
        print(f"  tick {tick} {kind}: {json.dumps(d)[:600]}"); seen = seq
    if t >= tick0 + wait: break
    time.sleep(1.5)
p = db().execute("select tick,data from packets where kind='telemetry_pulse' order by stream_epoch desc, seq desc limit 1").fetchone()
d = json.loads(p[1]); w = d.get("home_weather", {})
print(f"tick {p[0]} cash {d['cash']:,.0f} weather {w.get('clearance')} shear {w.get('wind_shear_ms'):.1f} compute_rev {d.get('orbital_compute_revenue_usd')}")
for a in d.get("assemblies", []):
    print("   ", {k: a.get(k) for k in ("assembly_id", "label", "node_id", "in_transit", "link_tier", "fuel_t", "power_ratio", "bus_temp_k", "health") if k in a})
