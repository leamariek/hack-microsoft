"""Offline checks of the swarm log page. Run: PYTHONPATH=. .venv/bin/python -m tests.test_logpage"""
import json
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from swarm.logpage import render  # noqa: E402

FAILS = []


def check(name, cond, detail=""):
    print(("PASS " if cond else "FAIL ") + name + (f" ({detail})" if detail else ""))
    if not cond:
        FAILS.append(name)


def write(path, rows):
    with open(path, "w") as f:
        for r in rows:
            f.write((r if isinstance(r, str) else json.dumps(r)) + "\n")


def main():
    tmp = Path(tempfile.mkdtemp())

    out = tmp / "sample.html"
    render(str(ROOT / "swarm" / "sample_log.jsonl"), str(out))
    page = out.read_text()
    check("renders the sample", "Star Fleet swarm: live decision log" in page and "VETO" in page and "HELD" in page
          and "HALT" in page and "<svg" in page, f"{len(page)} bytes")
    check("sample has no external assets", "http://" not in page and "https://" not in page and "<link" not in page)
    check("sample footer says sandbox", "No real game money was used." in page)
    check("no em or en dashes in page", chr(0x2014) not in page and chr(0x2013) not in page)

    log = tmp / "xss.jsonl"
    write(log, [{"tick": 1, "agent": "risk", "event": "veto", "reason": "<script>alert(1)</script> & co",
                 "evidence": {"<b>k</b>": "<img src=x>"}, "result": "blocked"}])
    render(str(log), str(tmp / "xss.html"))
    p = (tmp / "xss.html").read_text()
    check("escapes HTML in reasons", "<script>alert(1)" not in p and "&lt;script&gt;alert(1)" in p and "<img src=x>" not in p)

    log = tmp / "empty.jsonl"
    log.write_text("")
    render(str(log), str(tmp / "empty.html"))
    p = (tmp / "empty.html").read_text()
    check("handles an empty log", "no decisions yet" in p)
    render(str(tmp / "does_not_exist.jsonl"), str(tmp / "missing.html"))
    check("handles a missing log file", (tmp / "missing.html").exists())

    log = tmp / "partial.jsonl"
    write(log, [{"event": "send"}, {"tick": "x", "agent": None, "evidence": [1, 2], "keys": "k"},
                {"event": "state", "state": {"cash": None}}, {"event": "receipt", "result": "fail"},
                "not json at all", '{"tick": 3, "event": "veto", "reas'])
    try:
        render(str(log), str(tmp / "partial.html"))
        ok = "Star Fleet" in (tmp / "partial.html").read_text()
    except Exception as e:  # noqa: BLE001
        ok = False
        print("   error:", repr(e))
    check("handles a log with missing fields and bad lines", ok)

    log = tmp / "big.jsonl"
    rows, cash = [], 100000.0
    agents = ["strategist", "navigator", "risk", "market", "scribe"]
    events = ["proposal", "send", "receipt", "veto", "held", "note", "state"]
    for i in range(5000):
        ev = events[i % len(events)]
        r = {"ts": 1.0 + i, "tick": i // 5, "run": "big", "agent": agents[i % 5], "event": ev,
             "reason": f"row {i} reason text for the decision", "evidence": {"a": i, "b": i * 0.5},
             "cost_usd": 10.0 if ev == "send" else 0, "result": "ok", "keys": [f"k{i // 7}"]}
        if ev == "state":
            cash -= 5
            r["state"] = {"cash": cash, "budget_left": cash, "spent": 100000 - cash, "alive": i // 1000,
                          "revenue_per_tick": 3.0}
        rows.append(r)
    write(log, rows)
    t0 = time.perf_counter()
    render(str(log), str(tmp / "big.html"))
    dt = time.perf_counter() - t0
    check("5,000 rows renders in under 2 s", dt < 2.0, f"{dt:.2f} s, {(tmp / 'big.html').stat().st_size // 1024} KB")

    render(str(ROOT / "swarm" / "sample_log.jsonl"), str(tmp / "r.html"), refresh_s=10)
    with_r = (tmp / "r.html").read_text()
    check("refresh meta present only when asked", 'http-equiv="refresh" content="10"' in with_r
          and "http-equiv" not in page)

    print(f"\n{'ALL PASS' if not FAILS else str(len(FAILS)) + ' FAILED'}")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
