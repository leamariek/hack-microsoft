"""Fidelity check: does the sandbox stream db look like the real data/stream.db?

Reads the real db read-only, learns the packet schema, JSON keys and receipt wordings, saves the
receipt regex list to swarm/real_formats.json, then runs World('nominal') for 400 ticks through
SandboxTransport with a hand-scripted launch and compares. Prints one PASS/FAIL/WARN line per check.
No network, no LLM. Run: PYTHONPATH=. .venv/bin/python tests/test_sandbox_fidelity.py
"""
from __future__ import annotations

import json
import re
import sqlite3
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REAL_DB = ROOT / "data" / "stream.db"
FORMATS_OUT = ROOT / "swarm" / "real_formats.json"
WORLD_PY = ROOT / "swarm" / "world.py"

ID = r"[A-Za-z0-9_\-]+"
NUM = r"-?[0-9][0-9,]*(?:\.[0-9]+)?"
# One regex per real receipt wording (derived from every distinct summary in data/stream.db).
RECEIPT_PATTERNS = {
    "built": rf"^built '[^']+' \({ID}\) at {ID} for \${NUM}$",
    "packed_kit": rf"^packed payload kit '[^']+' \({ID}, blueprint {ID}, {NUM}t\) at {ID} for \${NUM}$",
    "bought": rf"^bought {NUM}t {ID} at {ID} for \${NUM} \(\${NUM}/t\)$",
    "refueled": rf"^refueled {ID} at {ID}: onboard now {NUM}t total \(LOX {NUM}, LH2 {NUM}, LCH4 {NUM}, RP1 {NUM}, Xe {NUM}\) / {NUM}t cap$",
    "bound_gnc": rf"^bound Ascent GNC '[^']+' \({ID}\) to {ID}$",
    "orbit_achieved": rf"^ORBIT ACHIEVED \({ID}\): Orbit achieved at T\+{NUM}s: {NUM} x {NUM} km \(Max-Q {NUM} kPa, peak {NUM}g, Δv {NUM} m/s\) \| az={NUM}°, inc={NUM}° \(plane-change Δv={NUM} m/s\) \| payload {NUM}t, fuel rem {NUM}t$",
    "deployed_kit": rf"^deployed kit {ID} as '[^']+' \({ID}\) at {ID}$",
    "scrapped": rf"^scrapped '[^']+' \({ID}\) at {ID} -> \+{NUM}t metals, \+{NUM}t structural_parts$",
    "bound_autonomy": rf"^bound Edge Site Autonomy '[^']+' \({ID}\) to {ID} \({NUM}-lag local control active\)$",
    "updated_policy": rf"^updated policy on {ID}$",
    "robotic_repair": rf"^robotic repair restored {ID} to {NUM}% \(\+{NUM}%, {NUM} kWh, {NUM}t parts\)$",
    "compiled_uploaded": rf"^compiled & uploaded (?:Edge Site Autonomy|Ascent flight software) '[^']+' \({ID}\)$",
    "registered_blueprint": rf"^registered blueprint '[^']+' \({ID}\)$",
    "designed_vehicle": rf"^designed parametric vehicle '[^']+' \({ID}, [^)]*\)$",
    "repacked": rf"^repacked '[^']+' \({ID}\) into kit {ID} \({NUM}t\) at {ID}$",
    "sent_comms": rf"^sent comms message {ID}$",
    "proposed_p2p": rf"^proposed P2P contract {ID} to {ID} \(\${NUM}\)$",
    # failure texts
    "fail_unknown_assembly": rf"^unknown assembly '{ID}'$",
    "fail_catastrophic": rf"^{ID} suffered catastrophic structural failure \(health <= {NUM}%\) and cannot be field-repaired$",
    "fail_repair_parts": rf"^off-Earth robotic repair at '{ID}' requires {NUM}t structural_parts \(have {NUM}t\) \+ {NUM}t avionics \(have {NUM}t\)$",
    "fail_repair_capability": rf"^off-Earth repair at '{ID}' requires co-located robotic capability \(Fabricator, ShipyardCore, or FrameMobile rover\)$",
    "fail_spot_offearth": rf"^NPC spot market operates strictly on Earth surface spaceports .* at off-Earth node '{ID}', trade peer-to-peer via post_market_order, buy_depot_fuel, or propose_p2p_contract!$",
    "fail_shipyard": rf"^blueprint '[^']+' requires Vacuum Orbital Shipyard assembly \(use_local_fabrication=true .*\)$",
}

RESULTS: list[tuple[str, str, str]] = []


def check(name: str, ok: bool, detail: str = "", warn: bool = False):
    status = "PASS" if ok else ("WARN" if warn else "FAIL")
    RESULTS.append((status, name, detail))
    print(f"{status} {name}" + (f": {detail}" if detail else ""), flush=True)


def ro(path: Path) -> sqlite3.Connection:
    return sqlite3.connect(f"file:{path}?mode=ro", uri=True)


def table_cols(con, table="packets"):
    return [(r[1], r[2].upper(), r[3], r[5]) for r in con.execute(f"PRAGMA table_info({table})")]


def key_profile(con):
    """Union of JSON keys per kind, plus assemblies[] keys and home_weather keys."""
    prof: dict[str, set] = {}
    asm_keys, wx_keys = set(), set()
    for kind, data in con.execute("SELECT kind, data FROM packets"):
        d = json.loads(data)
        prof.setdefault(kind, set()).update(d.keys())
        if kind == "telemetry_pulse":
            for a in d.get("assemblies") or []:
                asm_keys.update(a.keys())
            wx_keys.update((d.get("home_weather") or {}).keys())
    return prof, asm_keys, wx_keys


def summaries(con):
    return [json.loads(d).get("summary", "") for (d,) in
            con.execute("SELECT data FROM packets WHERE kind='action_receipt' ORDER BY seq")]


def match(s: str, pats: dict) -> str | None:
    for name, p in pats.items():
        if re.match(p, s):
            return name
    return None


def learn_real():
    con = ro(REAL_DB)
    cols = table_cols(con)
    prof, asm_keys, wx_keys = key_profile(con)
    real_sum = summaries(con)
    con.close()
    pats = {k: re.compile(v) for k, v in RECEIPT_PATTERNS.items()}
    unmatched = sorted({s for s in real_sum if not match(s, pats)})
    check("real receipts covered by regex list", not unmatched,
          f"{len(real_sum)} receipts, uncovered: {unmatched[:5]}" if unmatched else f"{len(real_sum)} receipts")
    FORMATS_OUT.write_text(json.dumps({
        "source": "data/stream.db (read-only)", "generated_at": time.time(),
        "packets_columns": [c[0] for c in cols],
        "json_keys": {k: sorted(v) for k, v in prof.items()},
        "assemblies_keys": sorted(asm_keys), "home_weather_keys": sorted(wx_keys),
        "receipt_patterns": RECEIPT_PATTERNS,
    }, indent=2, ensure_ascii=False))
    print(f"INFO wrote {FORMATS_OUT}", flush=True)
    return cols, prof, asm_keys, wx_keys, pats


def wait_for_world(limit_s=480, every_s=20):
    t0 = time.time()
    while not WORLD_PY.exists():
        if time.time() - t0 > limit_s:
            return False
        time.sleep(every_s)
    return True


def last_created(db, prefix: str):
    con = ro(Path(db))
    rows = [json.loads(d) for (d,) in con.execute("SELECT data FROM packets WHERE kind='action_receipt' ORDER BY seq")]
    con.close()
    for r in reversed(rows):
        if r.get("ok") and r.get("summary", "").startswith(prefix):
            return r.get("created_id")
    return None


def run_sandbox(db_path: str):
    from swarm.world import World, SandboxTransport
    w = World("nominal", budget=100000, scale="auto", seed=1, db_path=db_path)
    t = SandboxTransport(w)
    n = [0]

    def send(actions):
        n[0] += 1
        return t.send(actions, f"fidelity-{n[0]}")

    home = "earth_spaceport_america"
    send([{"kind": "build_assembly", "blueprint_id": "bp_starter_lifter_mk1", "node_id": home, "label": "lifter_9"},
          {"kind": "build_assembly", "blueprint_id": "beam_sat_1t", "node_id": home, "label": "beam_sat_9",
           "packed": True}])
    t.advance(1)
    rocket, kit = last_created(db_path, "built"), last_created(db_path, "packed payload kit")
    send([{"kind": "spot_trade", "commodity": "lox", "delta_tonnes": 415.0, "node_id": home},
          {"kind": "spot_trade", "commodity": "lch4", "delta_tonnes": 91.0, "node_id": home},
          {"kind": "spot_trade", "commodity": "lh2", "delta_tonnes": 16.0, "node_id": home},
          {"kind": "bind_flight_software", "assembly_id": rocket, "program_id": "gnc-37417"}])
    t.advance(1)
    send([{"kind": "refuel_assembly", "assembly_id": rocket, "lox_tonnes": 415.0, "lch4_tonnes": 91.0,
           "lh2_tonnes": 16.0}])
    t.advance(1)
    launched = False
    for _ in range(60):   # retry through weather scrubs
        send([{"kind": "launch_transit", "assembly_id": rocket, "destination_node": "leo_return",
               "kits": [kit] if kit else [], "launch_azimuth_deg": 47.7}])
        t.advance(1)
        if last_created(db_path, "ORBIT ACHIEVED"):
            launched = True
            break
    t.advance(2)
    sat = None
    if launched and kit:
        send([{"kind": "deploy_kit", "kit_id": kit, "label": "beam_sat_9_leo"}])
        t.advance(1)
        sat = last_created(db_path, "deployed kit")
    if sat:
        send([{"kind": "bind_site_autonomy", "assembly_id": sat, "program_id": "edge-37510"},
              {"kind": "set_policy", "assembly_id": sat, "enabled": True}])
        t.advance(1)
    send([{"kind": "scrap_assembly", "assembly_id": rocket}])
    t.advance(1)
    send([{"kind": "refuel_assembly", "assembly_id": "asm-does-not-exist"}])   # failure wording
    t.advance(max(0, 400 - (w.tick - 2820)))
    check("sandbox ran 400 ticks", w.tick - 2820 >= 400, f"tick {w.tick}")
    check("scripted launch reached orbit", launched, f"rocket {rocket}, kit {kit}, sat {sat}")
    w.close() if hasattr(w, "close") else None


def compare(db_path, cols, prof, asm_keys, wx_keys, pats):
    con = ro(Path(db_path))
    s_cols = table_cols(con)
    check("packets table schema identical", s_cols == cols,
          "" if s_cols == cols else f"real {cols} vs sandbox {s_cols}")
    s_prof, s_asm, s_wx = key_profile(con)
    s_sum = summaries(con)
    con.close()
    for kind, keys in sorted(s_prof.items()):
        real = prof.get(kind)
        if real is None:
            check(f"kind {kind} exists in real db", False, "kind never seen in real stream")
            continue
        if kind == "telemetry_pulse":
            check("telemetry_pulse keys identical", keys == real,
                  f"extra {sorted(keys - real)} missing {sorted(real - keys)}" if keys != real else "")
        else:
            extra = keys - real
            check(f"{kind} keys are a subset of real keys", not extra, f"extra {sorted(extra)}" if extra else "")
    for kind in ("telemetry_pulse", "action_receipt", "event"):
        check(f"sandbox produced {kind}", kind in s_prof)
    check("assemblies[] keys identical", s_asm == asm_keys,
          f"extra {sorted(s_asm - asm_keys)} missing {sorted(asm_keys - s_asm)}" if s_asm != asm_keys else "")
    check("home_weather keys identical", s_wx == wx_keys,
          f"extra {sorted(s_wx - wx_keys)} missing {sorted(wx_keys - s_wx)}" if s_wx != wx_keys else "")
    seen, bad, assumed = {}, [], []
    for s in s_sum:
        m = match(s, pats)
        if m:
            seen[m] = seen.get(m, 0) + 1
        elif "(ASSUMED text)" in s:
            assumed.append(s)
        else:
            bad.append(s)
    check("every sandbox receipt matches a real pattern", not bad,
          f"{len(s_sum)} receipts, kinds {sorted(seen)}" if not bad else f"unmatched: {sorted(set(bad))[:6]}")
    check("assumed-text receipts (no real wording known)", not assumed,
          f"{len(assumed)}: {sorted(set(assumed))[:4]}" if assumed else "", warn=True)
    for need in ("built", "packed_kit", "bought", "refueled", "bound_gnc", "orbit_achieved", "deployed_kit",
                 "scrapped", "bound_autonomy", "updated_policy", "fail_unknown_assembly"):
        check(f"sandbox emitted '{need}' wording", need in seen)


def main() -> int:
    cols, prof, asm_keys, wx_keys, pats = learn_real()
    if not wait_for_world():
        check("swarm/world.py exists", False, "not written within 8 minutes")
        return 1
    with tempfile.TemporaryDirectory() as td:
        db = str(Path(td) / "fidelity.db")
        try:
            run_sandbox(db)
        except Exception as e:  # report, then still compare whatever was written
            check("sandbox run without exception", False, f"{type(e).__name__}: {e}")
        if Path(db).exists():
            compare(db, cols, prof, asm_keys, wx_keys, pats)
    fails = [r for r in RESULTS if r[0] == "FAIL"]
    print(f"SUMMARY {len(RESULTS) - len(fails)} ok, {len(fails)} fail", flush=True)
    return 1 if fails else 0


def test_sandbox_fidelity():
    assert main() == 0, [r for r in RESULTS if r[0] == "FAIL"]


if __name__ == "__main__":
    sys.exit(main())
