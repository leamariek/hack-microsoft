"""Ablation study: how much does each agent contribute? Runs the sandbox swarm with one part removed.
usage: PYTHONPATH=. .venv/bin/python -m swarm.analysis [--seeds 12] [--ticks 1500]"""
from __future__ import annotations
import argparse, json, tempfile, statistics as st
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

SCEN = ["nominal", "debris_spike", "weather_scrub_streak", "thermal_warning", "unscrapped_stage"]
VARIANTS = {"full swarm": dict(drop=[], hurdle=1.5),
            "no Risk agent": dict(drop=["Risk"], hurdle=1.5),
            "no Market agent": dict(drop=["Market"], hurdle=1.5),
            "no buying stop rule": dict(drop=[], hurdle=0.0),
            "no Risk, no stop rule": dict(drop=["Risk"], hurdle=0.0)}


def one(args):
    scen, vname, seed, ticks = args
    from swarm import world as W, scenarios, run
    cfg = VARIANTS[vname]
    tmp = Path(tempfile.mkdtemp(prefix="abl_"))
    sc = scenarios.SCALE.get(scen, "auto")
    w = W.World(scen, budget=100_000.0, scale=sc, seed=seed, db_path=str(tmp / "s.db"))
    tr = W.SandboxTransport(w)
    sw, g, scribe, jsonl = run.build_swarm(tr, f"abl-{scen}-{seed}", budget=100_000.0, scale=w.scale, live=False, dry_run=False,
                                           stop_file=str(tmp / "STOP"), approvals_file=str(tmp / "ap.json"), logs_dir=tmp,
                                           hurdle=cfg["hurdle"], fresh=True)
    sw.agents = [a for a in sw.agents if type(a).__name__ not in cfg["drop"]]
    try:
        sw.run(ticks)
        err = ""
    except Exception as e:
        err = f"{type(e).__name__}: {e}"
    snap = w.snapshot()
    rows = [json.loads(x) for x in Path(jsonl).read_text().splitlines() if x.strip()] if Path(jsonl).exists() else []
    return dict(scen=scen, variant=vname, seed=seed, delta=snap["nev"] - 100_000.0, alive=snap["alive_sats"], spent=snap["spent"],
                vetoes=sum(1 for r in rows if r.get("event") == "veto"), sends=sum(1 for r in rows if r.get("event") == "send"),
                err=err)


def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--seeds", type=int, default=12); ap.add_argument("--ticks", type=int, default=1500)
    a = ap.parse_args()
    jobs = [(s, v, sd, a.ticks) for s in SCEN for v in VARIANTS for sd in range(a.seeds)]
    with ProcessPoolExecutor(max_workers=6) as ex:
        res = list(ex.map(one, jobs, chunksize=4))
    json.dump(res, open("swarm/analysis.json", "w"), indent=1, default=float)
    for s in SCEN:
        print(f"\n== {s}: end value minus doing nothing, {a.seeds} seeds ({a.ticks} ticks)")
        for v in VARIANTS:
            r = [x for x in res if x["scen"] == s and x["variant"] == v]
            d = [x["delta"] for x in r]
            print(f"  {v:24s} mean {st.mean(d):9,.0f}  worst {min(d):9,.0f}  best {max(d):9,.0f}  lost money {sum(1 for x in d if x < 0):2d}/{len(d)}  vetoes {st.mean(x['vetoes'] for x in r):4.1f}  errors {sum(1 for x in r if x['err'])}")


if __name__ == "__main__":
    main()
