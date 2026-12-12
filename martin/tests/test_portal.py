"""Portal analysis tests. Run: .venv/bin/python -m tests.test_portal  (prints PASS lines)."""
import json
import os
import random
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from portal import analysis as A  # noqa: E402
from portal import publish as P  # noqa: E402


def ok(name, cond, detail=""):
    if not cond:
        raise AssertionError(f"FAIL {name} {detail}")
    print(f"PASS {name} {detail}")


def synth_rows(rate, start, end, h0=1.0, seed=1, onset=None, pre_rate=0.0):
    """Health quantised to 0.01, falling at `rate` per tick (after onset), pre_rate before."""
    rng = random.Random(seed)
    rows, lost = [], 0.0
    for t in range(start, end + 1):
        r = rate if onset is None or t >= onset else pre_rate
        lost += r * (0.6 + 0.8 * rng.random())
        h = round(h0 - int(lost / 0.01) * 0.01, 2)
        rows.append((t, max(0.0, h), 300.0, False, "leo_return", False))
    return rows


def test_decay_fit():
    rows = synth_rows(0.0015, 1000, 1300)
    r = A.rate_with_ci(A.drop_events(rows), 1000, 1300)
    ok("decay fit recovers synthetic rate", abs(r["rate"] - 0.0015) < 0.0003 and r["lo"] <= 0.0015 <= r["hi"],
       f"est {r['rate']:.5f} band {r['lo']:.5f}..{r['hi']:.5f} true 0.00150 n={r['n']}")
    fast = synth_rows(0.016, 0, 40)
    r2 = A.rate_with_ci(A.drop_events(fast), 0, 40)
    ok("decay fit handles multi-step drops", abs(r2["rate"] - 0.016) < 0.004 and r2["hi"] > r2["lo"],
       f"est {r2['rate']:.4f} band {r2['lo']:.4f}..{r2['hi']:.4f}")


def test_changepoint():
    rows = synth_rows(0.0015, 900, 1400, onset=1120, pre_rate=0.0001)
    ticks = [r[0] for r in rows]
    cum, acc = [], 0.0
    d = dict(A.drop_events(rows))
    for t in ticks:
        acc += d.get(t, 0.0)
        cum.append(-acc)
    cp = A.find_changepoint(ticks, cum)
    ok("changepoint finds planted onset", cp["accepted"] and abs(cp["onset_tick"] - 1120) <= 25,
       f"found {cp['onset_tick']} planted 1120")
    flat = synth_rows(0.0015, 900, 1400)
    cp2 = A.find_changepoint([r[0] for r in flat], [r[1] for r in flat])
    ok("changepoint rejects a straight line", not cp2["accepted"], f"candidate {cp2.get('candidate_tick')}")


def test_bands_widen():
    rows = synth_rows(0.0015, 1000, 1600, seed=4)
    drops = A.drop_events(rows)
    wide = A.rate_with_ci(drops, 1500, 1600)
    narrow = A.rate_with_ci(drops, 1000, 1600)
    ok("bands widen with fewer points", (wide["hi"] - wide["lo"]) > (narrow["hi"] - narrow["lo"]),
       f"100 ticks width {wide['hi'] - wide['lo']:.5f} vs 600 ticks {narrow['hi'] - narrow['lo']:.5f}")


def test_gamma():
    g0 = A.gamma_interval(0, 200)
    g5 = A.gamma_interval(5, 200)
    ok("gamma-poisson zero events", g0["lo_per_100"] >= 0 and g0["hi_per_100"] < 1.5 and g0["mean_per_100"] == 0.25,
       f"0/200: mean {g0['mean_per_100']:.2f} 90% {g0['lo_per_100']:.3f}..{g0['hi_per_100']:.2f}")
    ok("gamma-poisson interval brackets the rate", g5["lo_per_100"] < 2.5 < g5["hi_per_100"] and g5["lo_per_100"] > 0.5,
       f"5/200: mean {g5['mean_per_100']:.2f} 90% {g5['lo_per_100']:.2f}..{g5['hi_per_100']:.2f}")
    b = A.beta_summary(4, 4)
    ok("beta-binomial 4 of 4", abs(b["mean"] - 5 / 6) < 1e-9 and abs(b["lower_5pct"] - 0.05 ** 0.2) < 0.02,
       f"mean {b['mean']:.3f} lower5 {b['lower_5pct']:.3f}")


def test_markov():
    stream = {"ticks": list(range(300)), "pulses": {}}
    rng = random.Random(2)
    st = "clear"
    for t in range(300):
        st = rng.choice(["clear"] * 8 + ["caution", "scrub"]) if rng.random() < 0.3 else st
        stream["pulses"][t] = {"home_weather": {"clearance": st, "wind_shear_ms": {"clear": 6, "caution": 28, "scrub": 40}[st],
                                                "next_clear_eta_ticks": 0}}
    w = A.section_weather(stream, {})
    sums = [sum(w["markov"]["matrix"][s].values()) for s in w["markov"]["states"]]
    ok("markov rows sum to 1", all(abs(x - 1) < 1e-9 for x in sums), f"{[round(x, 6) for x in sums]}")


def test_scrubber():
    planted = '{"a": "token sr-3f9a1c2e-77aa-4b1d-9e0f"}'
    try:
        P.scrub_check(planted)
        ok("scrubber catches planted token", False)
    except P.SecretLeak:
        ok("scrubber catches planted token", True)
    os.environ["FAKE_API_TOKEN"] = "abcdefghijklmnop1234"
    try:
        P.scrub_check('{"x": "abcdefghijklmnop1234"}')
        ok("scrubber catches env secret", False)
    except P.SecretLeak:
        ok("scrubber catches env secret", True)
    finally:
        del os.environ["FAKE_API_TOKEN"]
    P.scrub_check('{"session": "sr-portal", "node": "leo_return"}')
    ok("scrubber allows normal text", True)


def test_publish_once():
    out = Path(tempfile.mkdtemp()) / "state.json"
    env = dict(os.environ, PYTHONPATH=str(ROOT))
    r = subprocess.run([sys.executable, "-m", "portal.publish", "--once", "--out", str(out)], cwd=ROOT, env=env,
                       capture_output=True, text=True, timeout=180)
    ok("publish --once exits 0", r.returncode == 0, r.stdout.strip()[-120:] + r.stderr[-300:])
    data = json.loads(out.read_text())
    size = out.stat().st_size
    ok("publish output is valid JSON under 500 KB", size < 500_000 and "verdicts" in data, f"{size // 1024} KB, tick {data['meta']['now_tick']}")
    ok("publish output has every section", all(k in data for k in ("fleet", "degradation", "repair", "replacement",
                                                                   "component_risk", "launch_risk", "weather", "debris",
                                                                   "money", "coolant")))


if __name__ == "__main__":
    test_decay_fit()
    test_changepoint()
    test_bands_widen()
    test_gamma()
    test_markov()
    test_scrubber()
    test_publish_once()
    print("ALL PORTAL TESTS PASSED")
