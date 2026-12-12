"""Governor rule tests. Run: PYTHONPATH=. .venv/bin/python tests/test_governor.py (also works under pytest)."""
import json
import os
import sys
import tempfile
from types import SimpleNamespace

from swarm.governor import Governor
from swarm.contract import Proposal

RESULTS = []


def check(name, cond):
    RESULTS.append((name, bool(cond)))
    print(("PASS " if cond else "FAIL ") + name)
    return cond


def act(intent, cost, agent="strategist", **extra):
    a = {"type": "build", "n": 1}
    a.update(extra)
    return Proposal(agent=agent, kind="actions", reason="test", actions=[a], est_cost_usd=cost, intent=intent)


def veto(intent, reason="debris spike"):
    return Proposal(agent="risk", kind="veto", reason=reason, intent=intent)


def make(tmp, **kw):
    args = dict(budget=100000, cash_floor=5000, run_id="r1", state_db=os.path.join(tmp, "gov.db"),
                stop_file=os.path.join(tmp, "STOP"), approvals_file=os.path.join(tmp, "approvals.json"))
    args.update(kw)
    return Governor(**args)


VIEW = SimpleNamespace(cash=100000)


def run_all():
    RESULTS.clear()
    with tempfile.TemporaryDirectory() as tmp:
        g = make(tmp)
        r = g.review([act("build_sat_1", 1000)], VIEW)
        check("approves a normal batch", len(r.approved) == 1)
        key = r.approved[0][1]
        check("key format run-agent-intent-n", key == "r1-strategist-build_sat_1-1")
        g.record_send(key, 1000)
        r2 = g.review([act("build_sat_1", 1000)], VIEW)
        check("in-flight intent is deduped", not r2.approved and "already sent" in r2.blocked[0][1])
        g.record_receipt(key, True, 900)
        check("spend counted on ok receipt with actual cost", abs(g.spent - 900) < 1e-6)
        g.record_receipt(key, True, 900)
        check("repeat receipt never double counts", abs(g.spent - 900) < 1e-6)
        r3 = g.review([act("build_sat_1", 1000)], VIEW)
        check("next run of same intent gets n+1", r3.approved and r3.approved[0][1].endswith("-2"))

    with tempfile.TemporaryDirectory() as tmp:
        g = make(tmp, budget=10000, cash_floor=0, hold_fraction=0.9)
        a = g.review([act("a", 6000)], VIEW).approved
        g.record_send(a[0][1], 6000)
        r = g.review([act("b", 5000)], VIEW)
        check("budget cap counts in-flight reserve", not r.approved and "budget cap" in r.blocked[0][1])
        g.record_receipt(a[0][1], True, 6000)
        r = g.review([act("c", 3000), act("d", 3000)], VIEW)
        check("budget cap across one review", len(r.approved) == 1 and len(r.blocked) == 1)
        check("cumulative spend never above budget", g.spent <= g.budget)

    with tempfile.TemporaryDirectory() as tmp:
        g = make(tmp, cash_floor=5000)
        r = g.review([act("x", 4000)], SimpleNamespace(cash=8000))
        check("cash floor blocks", not r.approved and "cash floor" in r.blocked[0][1])
        g = make(tmp, per_batch_limit=2000, run_id="r2")
        r = g.review([act("x", 2500)], VIEW)
        check("per-batch limit blocks", not r.approved and "per-batch" in r.blocked[0][1])

    with tempfile.TemporaryDirectory() as tmp:
        g = make(tmp, hold_fraction=0.4)
        r = g.review([act("big_launch", 50000)], VIEW)
        check("spend above hold fraction is held", len(r.held) == 1 and not r.approved)
        with open(os.path.join(tmp, "approvals.json"), "w") as f:
            json.dump({"approve": ["big_launch"]}, f)
        r = g.review([act("big_launch", 50000)], VIEW)
        check("approval by intent releases hold", len(r.approved) == 1)
        g2 = make(tmp, hold_fraction=0.4, run_id="r9")
        with open(os.path.join(tmp, "approvals.json"), "w") as f:
            json.dump(["r9-strategist-other_big-1"], f)
        r = g2.review([act("other_big", 50000)], VIEW)
        check("approval by key releases hold", r.approved and r.approved[0][1] == "r9-strategist-other_big-1")

    with tempfile.TemporaryDirectory() as tmp:
        g = make(tmp)
        r = g.review([act("launch_rocket_1", 100), act("build_sat_1", 100), veto("launch")], VIEW)
        check("veto blocks matching intent with its reason",
              len(r.blocked) == 1 and "debris spike" in r.blocked[0][1] and r.blocked[0][0].intent == "launch_rocket_1")
        check("veto leaves other intents alone", len(r.approved) == 1)
        r = g.review([act("launch_rocket_2", 100), act("build_sat_2", 100), veto("*", "all stop")], VIEW)
        check("veto * blocks everything", not r.approved and len(r.blocked) == 2)
        r = g.review([act("w", 10, weather_override=True)], VIEW)
        check("weather_override always blocked", not r.approved and "weather_override" in r.blocked[0][1])
        p = Proposal(agent="navigator", kind="actions", reason="t", est_cost_usd=1, intent="nested",
                     actions=[{"type": "launch", "params": {"weather_override": True}}])
        check("nested weather_override blocked", not g.review([p], VIEW).approved)
        r = g.review([act("dup", 10), act("dup", 10)], VIEW)
        check("identical pending intents deduped", len(r.approved) == 1 and "duplicate" in r.blocked[0][1])

    with tempfile.TemporaryDirectory() as tmp:
        g = make(tmp)
        open(os.path.join(tmp, "STOP"), "w").close()
        r = g.review([act("a", 10)], VIEW)
        check("STOP file halts all sending", not r.approved and "STOP" in r.blocked[0][1])
        os.remove(os.path.join(tmp, "STOP"))
        check("STOP checked on every review (removed, flows again)", g.review([act("a", 10)], VIEW).approved)

    with tempfile.TemporaryDirectory() as tmp:
        g = make(tmp)
        k = g.review([act("a", 10)], VIEW).approved[0][1]
        g.record_send(k, 10)
        g.record_receipt(k, False, None)
        check("failed receipt halts", g.halted and k in g.halt_reason)
        check("no spend counted on failed receipt", g.spent == 0)
        r = g.review([act("a", 10)], VIEW)
        check("no blind retry after halt", not r.approved and "halted" in r.blocked[0][1])
        g2 = make(tmp)
        check("halt survives restart", g2.halted)

    with tempfile.TemporaryDirectory() as tmp:
        g = make(tmp)
        k1 = g.review([act("build_sat_7", 1000)], VIEW).approved[0][1]
        kb = g.review([act("build_sat_8", 2000)], VIEW).approved[0][1]
        g.record_send(kb, 2000)
        g.record_receipt(kb, True, 2000)
        # crash before send of k1: second governor on the same ledger
        g2 = make(tmp)
        r = g2.review([act("build_sat_7", 1000)], VIEW)
        check("restart re-uses the same key for the same intent", r.approved and r.approved[0][1] == k1)
        check("restart keeps spend without double count", abs(g2.spent - 2000) < 1e-6)
        g2.record_send(k1, 1000)
        g3 = make(tmp)
        check("restart keeps in-flight reserve", abs(g3.reserved - 1000) < 1e-6)
        g3.record_receipt(k1, True, 1000)
        g3.record_receipt(k1, True, 1000)
        g4 = make(tmp)
        check("receipts replayed across restarts count once", abs(g4.spent - 3000) < 1e-6)

    return all(ok for _, ok in RESULTS)


def test_governor():
    assert run_all()


if __name__ == "__main__":
    ok = run_all()
    print(f"{sum(o for _, o in RESULTS)}/{len(RESULTS)} passed")
    sys.exit(0 if ok else 1)
