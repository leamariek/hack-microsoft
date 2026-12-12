#!/usr/bin/env python3
"""Supply-flight daemon: one Starter Lifter carries cargo, and optionally one packed kit, from the home pad to leo_return.

  python3 ground/tanker.py --name y1 --azimuth 90 --cargo '{"avionics": 2.1}' --kit-blueprint yard_mk1 --kit-t 11.05 --autonomy yard_autonomy_v5 [--live]
  Without --live it prints the plan and sends nothing. A kit is deployed and activated at leo_return, then the stage is scrapped.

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

DEST = "leo_return"
FUEL_BUY = {"lox": 415.0, "lch4": 91.0, "lh2": 16.0}                      # proven Starter recipe (five flights)
REFUEL = {"lox_tonnes": 414.07, "lch4_tonnes": 90.2, "lh2_tonnes": 15.73}
TIMEOUT_TICKS, ARRIVE_TICKS, CASH_FLOOR = 30, 40, 1_500_000.0
PROGRAM = "ascent_v1b"
PROGRAM_FILES = {"ascent_g4": HERE.parent / "martin" / "design" / "ascent_g4.py"}  # passed the paid stand on the current server (agents/swarm/evidence/stand-bp_starter_lifter_mk1-*.json)


def log(event, **kw):
    print(json.dumps({"t": time.strftime("%H:%M:%S"), "event": event, **kw}), flush=True)


def steps(name, cargo, st, PAD, AZ, kit_bp=None, autonomy=None, bp="bp_starter_lifter_mk1", program=None, fuel=None, refuel=None, stop_after=None):
    program, fuel, refuel = program or PROGRAM, fuel or FUEL_BUY, refuel or REFUEL
    asm, kit, sat = st.get("asm", "<asm>"), st.get("kit", "<kit>"), st.get("sat", "<sat>")
    klabel = name + "_kit"
    return [
        ("build", [{"kind": "build_assembly", "blueprint_id": bp, "node_id": PAD, "label": name}]
         + ([{"kind": "build_assembly", "blueprint_id": kit_bp, "node_id": PAD, "packed": True, "label": klabel}] if kit_bp else []),
         [rf"built '{re.escape(name)}' \((asm[\w-]+)\)"] + ([rf"packed payload kit '{re.escape(klabel)}' \((kit[\w-]+)"] if kit_bp else [])),
        ("upload", [{"kind": "upload_flight_software", "name": program, "phase": "ascent",
                     "source": PROGRAM_FILES.get(program, HERE.parent / "flight" / "ascent" / f"{program}.py").read_text()}],
         [rf"uploaded Ascent flight software '{program}' \(gnc-"]),
        ("bind", [{"kind": "bind_flight_software", "assembly_id": asm, "phase": "ascent", "program_id": program}],
         [rf"bound .*'{program}'.* to {re.escape(asm)}\b"]),
        ("buy", [{"kind": "spot_trade", "node_id": PAD, "commodity": c, "delta_tonnes": t}
                 for c, t in buys(fuel, cargo)], [rf"bought [\d.]+t {c} at {PAD}" for c in sorted({c for c, _ in buys(fuel, cargo)})]),
        ("refuel", [{"kind": "refuel_assembly", "assembly_id": asm, **refuel}],
         [rf"refueled {re.escape(asm)} at {PAD}: onboard now [\d.]+t total"]),
        ("launch", [{"kind": "launch_transit", "assembly_id": asm, "destination_node": DEST, "launch_azimuth_deg": AZ,
                     **({"cargo": cargo} if cargo else {}), **({"kits": [kit]} if kit_bp else {})}], [r"ORBIT ACHIEVED"]),
    ] + ([] if stop_after == "launch" else ([("deploy", [{"kind": "deploy_kit", "kit_id": kit, "label": name + "_yard"}],
           [rf"deployed kit \S+ as '{re.escape(name)}_yard' \((asm[\w-]+)\)"]),
          ("activate", [{"kind": "bind_site_autonomy", "assembly_id": sat, "program_id": autonomy},
                        {"kind": "set_policy", "assembly_id": sat, "enabled": True, "duty_cycle": 1.0}],
           [r"bound Edge Site Autonomy", r"updated policy on"])] if kit_bp else []) + [
        ("scrap", [{"kind": "scrap_assembly", "assembly_id": asm}], [rf"scrapped '{re.escape(name)}' \({re.escape(asm)}\)"]),
    ])


def buys(fuel, cargo):
    """spot_trade is capped at 500 t per action: equal chunks per commodity."""
    out = []
    for c in sorted(set(fuel) | set(cargo)):
        total = fuel.get(c, 0.0) + cargo.get(c, 0.0)
        n = int(total // 500.0) + 1
        out += [(c, round(total / n, 2))] * n
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--name", required=True)
    ap.add_argument("--cargo", default="{}", help='JSON of commodity tonnes carried to leo_return, e.g. {"lox": 11.3, "lh2": 1.9}')
    ap.add_argument("--azimuth", type=float, required=True)
    ap.add_argument("--kit-blueprint", help="also build this blueprint as a packed kit, carry, deploy and activate it")
    ap.add_argument("--autonomy", help="site autonomy program bound to the deployed kit")
    ap.add_argument("--kit-t", type=float, default=0.0)
    ap.add_argument("--blueprint", default="bp_starter_lifter_mk1")
    ap.add_argument("--program", default=None)
    ap.add_argument("--fuel", default=None, help="JSON tonnes to buy for the vehicle's own tanks")
    ap.add_argument("--refuel", default=None, help="JSON refuel_assembly tonnes")
    ap.add_argument("--max-payload-t", type=float, default=13.2)
    ap.add_argument("--stop-after", choices=["launch"], help="stop once the vehicle and its kit are at leo_return (transfer.py takes over)")
    ap.add_argument("--live", action="store_true")
    a = ap.parse_args(argv)
    cargo = json.loads(a.cargo)
    if sum(cargo.values()) + a.kit_t > a.max_payload_t or bool(a.kit_blueprint) != bool(a.autonomy):
        print("payload above the stand-tested 13.2 t, or a kit without an autonomy program"); return 2
    cfg = _env.load()
    db, client = matchdb.connect(cfg["db"]), Client(cfg["api"], cfg["token"])
    path = HERE / "state" / f"tanker-{a.name}.json"
    st = json.loads(path.read_text()) if path.exists() else {"done": [], "epoch": matchdb.head(db)[0]}
    PAD = matchdb.pulse_in_epoch(db, matchdb.head(db)[0])["data"]["home_spaceport_id"]
    plan = lambda: steps(a.name, cargo, st, PAD, a.azimuth, a.kit_blueprint, a.autonomy, a.blueprint, a.program,
                         json.loads(a.fuel) if a.fuel else None, json.loads(a.refuel) if a.refuel else None, a.stop_after)  # noqa: E731
    if not a.live:
        print(json.dumps([{"step": n, "actions": acts} for n, acts, _ in plan()], indent=1)); return 0

    def save():
        path.parent.mkdir(exist_ok=True)
        path.write_text(json.dumps(st, indent=1))

    def halt(why):
        st["stopped"] = why; save(); log("STOPPED", reason=why); return 1

    if st.get("stopped"):
        return halt("already stopped: " + st["stopped"] + " (edit the state file only after checking the game state)")
    for name, _, _ in plan():
        if name in st["done"]:
            continue
        epoch, seq = matchdb.head(db)
        if epoch != st["epoch"]:
            return halt(f"stream epoch changed {st['epoch']} to {epoch}: the server may have rolled back")
        pulse = matchdb.pulse_in_epoch(db, epoch)["data"]
        if name in ("build", "buy") and pulse["cash"] - {"build": 650_000, "buy": 250_000}[name] < CASH_FLOOR:  # cost still ahead
            return halt(f"cash {pulse['cash']:,.0f} too close to the floor")
        if name == "launch":
            while True:  # weather gate: hold on the pad, never override
                w = matchdb.pulse_in_epoch(db, epoch)["data"]["home_weather"]
                if w["clearance"] == "clear" and w["wind_shear_ms"] < 32.0:
                    break
                log("HOLD_WEATHER", clearance=w["clearance"], shear=round(w["wind_shear_ms"], 1)); time.sleep(5)
            epoch, seq = matchdb.head(db)
        _, acts, expect = next(s for s in plan() if s[0] == name)
        pend = st.get("pending")
        if not pend or pend["step"] != name:  # first time: record before sending
            pend = {"step": name, "key": idempotency_key("tanker", a.name, name, epoch), "seq": seq, "tick": pulse["tick"]}
            st["pending"] = pend; save()
            r = client.send_actions(acts, pend["key"])
            log("SENT", step=name, queued=r.get("queued"), dedup=r.get("deduplicated"))
        while True:  # wait for exactly our receipts; never send again
            time.sleep(2)
            got = matchdb.receipts_in_epoch(db, epoch, pend["seq"])
            # other daemons share the stream: a refused transfer or repair elsewhere is not ours
            bad = [g for g in got if not g["data"].get("ok")
                   and not re.match(r"(insufficient \w+ at|off-Earth robotic repair)", str(g["data"].get("summary")))]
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
            if a.kit_blueprint:
                st["kit"] = re.search(expect[1], str(hits[1]["data"]["summary"])).group(1)
        if name == "deploy":
            st["sat"] = re.search(expect[0], str(hits[0]["data"]["summary"])).group(1)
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
