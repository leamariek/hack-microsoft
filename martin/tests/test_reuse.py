"""Checks for reuse/ (policy, booster plan, watcher). Run: PYTHONPATH=. .venv/bin/python -m tests.test_reuse"""
import json
import math
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from client import actions as A  # noqa: E402
from reuse import booster_plan as BP  # noqa: E402
from reuse import policy as P  # noqa: E402
from reuse.policy import Craft, RocketState, decide  # noqa: E402


def check(name, cond, detail=""):
    print(("PASS " if cond else "FAIL ") + name + (f" ({detail})" if detail else ""))
    if not cond:
        sys.exit(1)


def base(**kw):
    d = dict(event="in_orbit", assembly_id="asm-T1", label="lifter_6", vehicle="starter", node_id="leo_return",
             node_debris_t=26.7, node_risk_pct=100.0, health=0.99, bus_temp_k=280.0, warnings=["cryo_ullage"],
             propellant_t={"lox": 8.0, "lh2": 1.4}, ticks_since_arrival=1, current_tick=2000, ticks_left=8080)
    d.update(kw)
    return RocketState(**d)


def all_valid(d):
    try:
        for a in d.actions:
            A.validate(a)
        return True
    except A.SchemaError as e:
        print("   schema:", e)
        return False


def main():
    # 1. dirty node: scrap immediately
    d = decide(base())
    check("100% risk node, just arrived -> scrap_now", d.action == "scrap_now", d.reason)
    check("100% risk node urgency is NOW", d.urgency.startswith("NOW"), d.urgency)
    check("scrap action body is exactly scrap_assembly", d.actions == [{"kind": "scrap_assembly", "assembly_id": "asm-T1"}])

    # 2. clean node, consumer with tank room -> transfer then scrap
    consumer = Craft(assembly_id="asm-C", label="tug_1", own=True, value_usd=300_000, room_t={"lox": 20, "lh2": 5})
    d2 = decide(base(node_id="meo_ring", node_debris_t=0.7, node_risk_pct=1.3, co_located=[consumer]))
    check("clean node + consumer + fuel -> transfer_then_scrap", d2.action == "transfer_then_scrap", d2.reason)
    kinds = [a["kind"] for a in d2.actions]
    check("transfer comes before scrap", kinds == ["transfer_propellant", "scrap_assembly"], kinds)
    check("transfer moves 8.0 lox + 1.4 lh2", d2.actions[0].get("lox_tonnes") == 8.0 and d2.actions[0].get("lh2_tonnes") == 1.4)
    # 2b. capability flag on, clean node, no consumer, keep chosen only if its EV is higher
    d2b = decide(base(node_id="meo_ring", node_debris_t=0.7, node_risk_pct=1.3, capability_keep_alive=True,
                      p_keep_program_works=0.95, propellant_t={"lox": 12.0, "lh2": 2.0}))
    keep = next(r for r in d2b.ev_table if r["option"] == "keep_alive")
    scrap = next(r for r in d2b.ev_table if r["option"] == "scrap_now")
    check("flag on + clean node: keep_alive feasible", keep["feasible"])
    check("flag on: chosen = higher EV of keep vs scrap",
          d2b.action == ("keep_alive" if keep["ev_usd"] > scrap["ev_usd"] else "scrap_now"),
          f"keep {keep['ev_usd']} scrap {scrap['ev_usd']} -> {d2b.action}")
    d2c = decide(base(capability_keep_alive=True, p_keep_program_works=1.0))
    check("flag on but dirty node: keep_alive not feasible", d2c.action == "scrap_now")
    check("flag off: keep_alive never feasible",
          not next(r for r in decide(base(node_risk_pct=1.0)).ev_table if r["option"] == "keep_alive")["feasible"])

    # 3. launch-time recovery choice
    L = dict(event="pre_launch", assembly_id="asm-L", vehicle="starter", payload_t=7.8)
    r1 = decide(RocketState(next_build_planned=True, **L))
    check("Starter, next build planned -> recover_booster", r1.action == "recover_booster", r1.reason)
    check("recover binds ascent_v2 + booster_landing_v1",
          [(a["phase"], a["program_id"]) for a in r1.actions] == [("ascent", "ascent_v2"), ("booster_landing", "booster_landing_v1")])
    r2 = decide(RocketState(next_build_planned=False, **L))
    check("no next build -> expend (EV of a core is 0, ascent risk > 0)", r2.action == "expend_booster", r2.reason)
    r3 = decide(RocketState(**{**L, "payload_t": 16.0}, next_build_planned=True))
    check("payload above v2 cap -> expend", r3.action == "expend_booster", r3.reason)
    r4 = decide(RocketState(**{**L, "vehicle": "m3"}, next_build_planned=True))
    check("M3 as designed -> expend (not recoverable)", r4.action == "expend_booster")
    # EV beats payload loss check: big payload value + untested raises regression cost
    r5 = decide(RocketState(**{**L, "payload_value_usd": 5_000_000.0}, next_build_planned=True))
    rec5 = next(r for r in r5.ev_table if r["option"] == "recover_booster")
    check("recover only when EV > 0 (huge payload, untested ascent_v2 -> expend)",
          r5.action == ("recover_booster" if rec5["ev_usd"] > 0 else "expend_booster"), f"EV {rec5['ev_usd']}")

    # 4. None / stale fields do not crash
    d4 = decide(RocketState(event="in_orbit", assembly_id="asm-X"))
    check("all-None state -> scrap_now, no crash", d4.action == "scrap_now", "; ".join(d4.notes))
    d4b = decide({"event": "in_orbit", "assembly_id": "asm-Y", "node_risk_pct": None, "health": None,
                   "bus_temp_k": None, "propellant_t": {"lox": None}, "co_located": [{"assembly_id": "z"}],
                   "current_tick": 2100, "data_tick": 1825, "unknown_field": 1})
    check("dict state with None + stale + unknown keys -> decision", d4b.action == "scrap_now",
          "; ".join(d4b.notes))
    d4c = decide(base(health=0.03))
    check("wreck (health <= 0.05) -> scrap at wreck yield",
          d4c.action == "scrap_now" and abs(d4c.ev_table[0]["ev_usd"] - round(0.35 * P.STARTER["dry_total_t"] * P.SPOT_MID["metals"] * 0.5)) <= 1)

    # 5. every body validates
    cases = [d, d2, d2b, d2c, r1, r2, r3, r4, r5, d4, d4b, d4c]
    check("all action bodies validate against schema.json", all(all_valid(x) for x in cases))
    b1, b2 = BP.stand_bodies()
    check("stand body has payload.py hitl keys", set(b1) == {"blueprint_id", "phase", "spaceport_id",
          "launch_azimuth_deg", "payload_mass_t", "script", "booster_script"} and b1["payload_mass_t"] == 7.8)
    check("seeded stand body adds only dispersion_seed", set(b2) - set(b1) == {"dispersion_seed"})

    # 6. EV arithmetic against hand numbers
    hand = 20.867 * 1220.625 * 0.5 + 13.933 * 3346.68 * 0.5
    check("scrap EV = 20.867 t x $610.31 + 13.933 t x $1,673.34", abs(d.ev_table[0]["ev_usd"] - round(hand)) <= 1,
          f"{hand:,.0f}")
    hand_t = 8.0 * 1400 + 1.4 * 4800
    tr = next(r for r in d2.ev_table if r["option"] == "transfer_then_scrap")
    check("transfer EV ~ $17,920 propellant + scrap", abs(tr["components"]["propellant_value"] - hand_t) <= 1,
          f"{tr['ev_usd']:,.0f}")
    s = P.recovery_saving(P.STARTER)
    hand_s = 0.62 * 185_153 * ((31.627 / 47.443) + 9 / 11 + 8010 / 9170) / 3
    check("Starter saving if landed = 0.62 x $185,153 x share", abs(s["central"] - hand_s) < 5, f"${s['central']:,.0f}")
    pl = P.p_land()
    check("p_land = Beta(6+5.6, 4+1.4) mean 0.682", abs(pl["mean"] - 11.6 / 17.0) < 1e-9, f"{pl['mean']:.3f}")
    rec = next(r for r in r1.ev_table if r["option"] == "recover_booster")["components"]
    hand_r = pl["mean"] * s["central"] - 0.02 * (185_153 + P.STARTER["fill_usd"] + 103_000)
    check("recover EV = p_land x saving - 2% x mission value",
          abs(next(r for r in r1.ev_table if r["option"] == "recover_booster")["ev_usd"] - round(hand_r)) <= 1,
          f"{hand_r:,.0f}")
    rw = P.runaway_prob(0, 1e6)
    check("runaway eventually certain if left (p -> 1)", rw["p"] > 0.99, f"{rw['p']:.4f}")
    rk1 = P.runaway_prob(0, 10)["by_k"][1.0]
    check("k=1 runaway in 10 ticks = 1-(346/356)^3", abs(rk1 - (1 - (346 / 356) ** 3)) < 1e-4, f"{rk1:.4f}")

    # 7. determinism
    a1 = json.dumps(decide(base()).to_dict(), sort_keys=True)
    a2 = json.dumps(decide(base()).to_dict(), sort_keys=True)
    check("decide() is deterministic", a1 == a2)

    # 8. never 'leave it'
    import itertools
    bad = []
    for risk, h, temp, age in itertools.product((0.0, 1.3, 50.0, 100.0, None), (0.02, 0.5, 1.0, None),
                                                (None, 280.0, 360.0, 400.0), (0, 30, 200, None)):
        x = decide(base(node_risk_pct=risk, health=h, bus_temp_k=temp, ticks_since_arrival=age))
        if x.action in ("leave_it", "deorbit_or_dispose"):
            bad.append((risk, h, temp, age))
    check("policy never returns leave_it (320 states)", not bad, str(bad[:3]))

    # 9. twin table in policy matches the twin
    tab = BP.payload_table()
    ok = all(abs(r["v1_s2_left_t"] - P.TWIN_S2_LEFT[r["payload_t"]][0]) < 0.05
             and abs(r["v2_s2_left_t"] - P.TWIN_S2_LEFT[r["payload_t"]][1]) < 0.05
             and r["landing"].startswith("landed") for r in tab)
    check("policy TWIN_S2_LEFT matches sim/physics.py and every booster lands", ok)

    # 10. watcher is read-only and runs
    from reuse import watch as W
    src = (ROOT / "reuse" / "watch.py").read_text() + (ROOT / "reuse" / "policy.py").read_text()
    check("watch/policy contain no network or POST calls",
          not any(t in src for t in ("requests.", "urllib", "httpx", "client.api", "from client import api", ".post(")))
    out = W.once(as_json=True, sample=True)
    check("watch --sample decides 4 cases, all scrap_now", len(out) == 4 and all(d.action == "scrap_now" for _, d in out))
    print("ALL PASS")


if __name__ == "__main__":
    main()
