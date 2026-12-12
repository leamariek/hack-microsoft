"""Turn the swarm's JSONL decision log into one self-contained HTML page.

Usage: PYTHONPATH=. .venv/bin/python -m swarm.logpage swarm/logs/<run>.jsonl handoff/swarm_log_demo.html [--refresh 10]
No network, no external assets. Schema: see swarm/contract.py.
"""
from __future__ import annotations

import argparse
import html
import json
import time
from pathlib import Path

AGENTS = {
    # name: (colour, label). Colours checked for contrast on white with white text.
    "strategist": ("#1d4ed8", "Strategist"),
    "navigator": ("#0f766e", "Navigator"),
    "risk": ("#7e22ce", "Risk"),
    "market": ("#b45309", "Market"),
    "scribe": ("#475569", "Scribe"),
}
OTHER_AGENT = ("#334155", None)

EVENT_LABEL = {
    "proposal": "Proposal", "veto": "VETO", "held": "HELD", "send": "Sent", "receipt": "Receipt",
    "halt": "HALT", "note": "Note", "stop": "Stopped", "start": "Started", "state": "State",
}
STRONG = {"veto", "held", "halt"}
VERB = {
    "proposal": "proposed", "veto": "vetoed a plan", "held": "held a spend", "send": "sent an approved plan",
    "halt": "halted the swarm", "note": "noted", "stop": "stopped the run", "start": "started the run",
}


def esc(x) -> str:
    return html.escape("" if x is None else str(x), quote=True)


def _num(x, default=0.0) -> float:
    try:
        v = float(x)
        return v if v == v else default
    except (TypeError, ValueError):
        return default


def money(x) -> str:
    v = _num(x)
    sign = "-" if v < 0 else ""
    v = abs(v)
    if v >= 1_000_000:
        return f"{sign}${v / 1_000_000:.2f}M"
    if v >= 10_000:
        return f"{sign}${v / 1000:.1f}".rstrip("0").rstrip(".") + "k"
    if v >= 100:
        return f"{sign}${v:,.0f}"
    return f"{sign}${v:,.2f}"


def fmt_ev(v) -> str:
    if isinstance(v, bool):
        return "yes" if v else "no"
    if isinstance(v, float):
        if abs(v) >= 1000:
            return f"{v:,.0f}"
        return f"{v:.3g}" if abs(v) < 1 else f"{v:,.2f}".rstrip("0").rstrip(".")
    if isinstance(v, (list, dict)):
        s = json.dumps(v, separators=(",", ":"))
        return s if len(s) <= 40 else s[:37] + "..."
    s = str(v)
    return s if len(s) <= 40 else s[:37] + "..."


def load(path: str) -> list[dict]:
    rows = []
    p = Path(path)
    if not p.exists():
        return rows
    with p.open("r", encoding="utf-8", errors="replace") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                r = json.loads(line)
            except json.JSONDecodeError:
                continue  # a live log can have a half-written last line
            if isinstance(r, dict):
                rows.append(r)
    return rows


def _row(r: dict) -> dict:
    ev = r.get("evidence")
    keys = r.get("keys")
    st = r.get("state")
    return {
        "ts": _num(r.get("ts")), "tick": int(_num(r.get("tick"))), "run": str(r.get("run") or ""),
        "agent": str(r.get("agent") or "").lower(), "event": str(r.get("event") or "note").lower(),
        "reason": str(r.get("reason") or ""), "evidence": ev if isinstance(ev, dict) else {},
        "cost": _num(r.get("cost_usd")), "result": str(r.get("result") or "").lower(),
        "keys": [str(k) for k in keys] if isinstance(keys, list) else [],
        "state": st if isinstance(st, dict) else None,
        "extra": {k: v for k, v in r.items() if k in ("scenario", "budget", "scale", "sandbox", "live", "mode")},
    }


def agent_chip(agent: str) -> str:
    colour, label = AGENTS.get(agent, OTHER_AGENT)
    label = label or (agent.capitalize() if agent else "System")
    return f'<span class="chip agent" style="background:{colour}">{esc(label)}</span>'


def agent_name(agent: str) -> str:
    return AGENTS.get(agent, (None, None))[1] or (agent.capitalize() if agent else "The system")


def result_badge(res: str) -> str:
    if not res:
        return ""
    cls = {"ok": "ok", "fail": "bad", "blocked": "bad", "held": "warn"}.get(res, "neutral")
    return f'<span class="res {cls}">{esc(res.upper())}</span>'


def ev_chips(ev: dict, limit: int = 6) -> str:
    out = []
    for i, (k, v) in enumerate(ev.items()):
        if i >= limit:
            out.append(f'<span class="ev more">+{len(ev) - limit} more</span>')
            break
        out.append(f'<span class="ev"><b>{esc(k.replace("_", " "))}</b> {esc(fmt_ev(v))}</span>')
    return "".join(out)


def card(r: dict, receipts: list[dict]) -> str:
    e = r["event"]
    cls = f"card ev-{esc(e)}" + (" strong" if e in STRONG else "") + (" err" if r["result"] in ("fail", "blocked") else "")
    label = EVENT_LABEL.get(e, e.capitalize())
    cost = f'<span class="cost">{money(r["cost"])}</span>' if r["cost"] else ""
    has_err = r["result"] in ("fail", "blocked") or any(x["result"] in ("fail", "blocked") for x in receipts)
    rec_html = ""
    if receipts:
        items = "".join(
            f'<li>{result_badge(x["result"])} <span>{esc(x["reason"] or "receipt")}</span> '
            f'<span class="tickmini">tick {x["tick"]}</span>{ev_chips(x["evidence"], 4)}</li>'
            for x in receipts)
        bad = sum(1 for x in receipts if x["result"] in ("fail", "blocked"))
        summ = f"{len(receipts)} receipt{'s' if len(receipts) != 1 else ''}" + (f", {bad} failed" if bad else ", all ok")
        rec_html = f'<details class="rcpts"{" open" if bad else ""}><summary>{summ}</summary><ul>{items}</ul></details>'
    return (
        f'<article class="{cls}" data-ev="{esc(e)}" data-agent="{esc(r["agent"])}" data-err="{1 if has_err else 0}">'
        f'<div class="row1">{agent_chip(r["agent"])}<span class="evlabel">{esc(label)}</span>{result_badge(r["result"])}{cost}</div>'
        f'<p class="reason">{esc(r["reason"]) or "<i>no reason given</i>"}</p>'
        f'<div class="evs">{ev_chips(r["evidence"])}</div>{rec_html}</article>')


def now_sentence(decisions: list[dict]) -> str:
    if not decisions:
        return "No decisions logged yet."
    decided = {k for r in decisions if r["event"] in ("send", "veto", "held") for k in r["keys"]}
    pick = [r for r in decisions if not (r["event"] == "proposal" and set(r["keys"]) & decided)][-3:]
    parts = []
    for i, r in enumerate(reversed(pick)):
        who = agent_name(r["agent"])
        verb = VERB.get(r["event"], r["event"])
        reason = r["reason"].rstrip(".") or "no reason given"
        for pre in ("Governor approved: ", "Held: ", "Halt: "):
            if reason.startswith(pre):
                reason = reason[len(pre):]
        reason = reason[:1].lower() + reason[1:]
        lead = "Latest, at tick" if i == 0 else "Before that, at tick"
        parts.append(f"{lead} {r['tick']}, {who} {verb}: {reason}.")
    return " ".join(parts)


def chart_svg(states: list[dict], budget: float) -> str:
    if len(states) < 2:
        return '<p class="muted">The chart appears once the log has two or more state rows.</p>'
    step = max(1, len(states) // 400)
    pts = states[::step]
    if pts[-1] is not states[-1]:
        pts.append(states[-1])
    W, H, L, R, T, B = 640, 240, 84, 16, 30, 40
    t0, t1 = pts[0]["tick"], pts[-1]["tick"]
    tspan = max(1, t1 - t0)
    cash = [_num(p["state"].get("cash")) for p in pts]
    spent = [_num(p["state"].get("spent")) for p in pts]
    alive = [_num(p["state"].get("alive")) for p in pts]
    top = max(cash + spent + ([budget] if budget else []) + [1.0])
    low = min(cash + spent + [0.0])

    def x(t):
        return L + (t - t0) / tspan * (W - L - R)

    def y(v, lo, hi):
        return T + (1 - (v - lo) / max(1e-9, hi - lo)) * (H - T - B)

    def path(vals, lo, hi, stepwise=False):
        d = []
        for p, v in zip(pts, vals):
            xx, yy = x(p["tick"]), y(v, lo, hi)
            if stepwise and d:
                d.append(f"H{xx:.1f}V{yy:.1f}")
            else:
                d.append(f"{'M' if not d else 'L'}{xx:.1f},{yy:.1f}")
        return "".join(d)

    grid = ""
    for i in range(5):
        v = low + (top - low) * i / 4
        yy = y(v, low, top)
        grid += (f'<line x1="{L}" x2="{W - R}" y1="{yy:.1f}" y2="{yy:.1f}" class="grid"/>'
                 f'<text x="{L - 8}" y="{yy + 5:.1f}" text-anchor="end">{esc(money(v) if v else "$0")}</text>')
    xt = f'<text x="{L}" y="{H - 8}">tick {t0}</text><text x="{W - R}" y="{H - 8}" text-anchor="end">tick {t1}</text>'
    bud = ""
    if budget and low <= budget <= top:
        yy = y(budget, low, top)
        bud = (f'<line x1="{L}" x2="{W - R}" y1="{yy:.1f}" y2="{yy:.1f}" class="budget"/>'
               f'<text x="{W - R - 4}" y="{yy - 6:.1f}" text-anchor="end" class="budtxt">budget {esc(money(budget))}</text>')
    money_svg = (f'<svg viewBox="0 0 {W} {H}" role="img" aria-label="Cash and money spent over ticks">'
                 f'{grid}{bud}{xt}<path d="{path(cash, low, top)}" class="l-cash"/>'
                 f'<path d="{path(spent, low, top)}" class="l-spent"/></svg>')
    amax = max(alive + [1.0])
    W2, H2, L2 = 420, 230, 44

    def x2(t):
        return L2 + (t - t0) / tspan * (W2 - L2 - R)

    def y2(v):
        return T + (1 - v / amax) * (H2 - T - B)

    grid2 = ""
    tick_vals = sorted({0, int(amax)} | ({int(amax) // 2} if amax >= 4 else set()))
    for v in tick_vals:
        yy = y2(v)
        grid2 += (f'<line x1="{L2}" x2="{W2 - R}" y1="{yy:.1f}" y2="{yy:.1f}" class="grid"/>'
                  f'<text x="{L2 - 8}" y="{yy + 5:.1f}" text-anchor="end">{v}</text>')
    d2 = []
    for p, v in zip(pts, alive):
        xx, yy = x2(p["tick"]), y2(v)
        d2.append(f"M{xx:.1f},{yy:.1f}" if not d2 else f"H{xx:.1f}V{yy:.1f}")
    xt2 = f'<text x="{L2}" y="{H2 - 8}">tick {t0}</text><text x="{W2 - R}" y="{H2 - 8}" text-anchor="end">tick {t1}</text>'
    alive_svg = (f'<svg viewBox="0 0 {W2} {H2}" role="img" aria-label="Satellites alive over ticks">'
                 f'{grid2}{xt2}<path d="{"".join(d2)}" class="l-alive"/></svg>')
    bud_key = '<span class="key k-bud"></span>Budget' if bud else ""
    return (f'<div class="charts"><figure><figcaption><span class="key k-cash"></span>Cash '
            f'<span class="key k-spent"></span>Money spent so far'
            f'{bud_key}</figcaption>{money_svg}</figure>'
            f'<figure><figcaption><span class="key k-alive"></span>Satellites alive</figcaption>{alive_svg}</figure></div>')


CSS = """
*{box-sizing:border-box}
html{-webkit-text-size-adjust:100%}
body{margin:0;background:#f6f7f9;color:#111827;font:18px/1.5 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,"Helvetica Neue",Arial,sans-serif}
.wrap{max-width:1180px;margin:0 auto;padding:24px 20px 40px}
h1{font-size:32px;line-height:1.2;margin:0 0 6px;font-weight:800}
.meta{color:#374151;margin:0 0 18px;font-size:17px}
.meta b{color:#111827}
.live{display:inline-block;background:#dcfce7;color:#14532d;border:1px solid #86efac;border-radius:6px;padding:0 8px;font-weight:700;font-size:15px;margin-left:6px}
.stats{display:grid;grid-template-columns:repeat(5,1fr);gap:12px;margin-bottom:16px}
.stat{background:#fff;border:1px solid #d1d5db;border-radius:10px;padding:14px 16px}
.stat .v{font-size:32px;font-weight:800;line-height:1.1;font-variant-numeric:tabular-nums}
.stat .l{font-size:16px;color:#374151;margin-top:4px}
.stat .sub{font-size:15px;color:#4b5563}
.bar{height:10px;background:#e5e7eb;border-radius:5px;margin-top:8px;overflow:hidden}
.bar i{display:block;height:100%;background:#1d4ed8}
.bar i.hot{background:#b91c1c}
.counts{display:flex;gap:6px;flex-wrap:wrap;margin-top:4px}
.counts span{font-size:16px;font-weight:700;border-radius:6px;padding:1px 8px}
.c-veto{background:#fee2e2;color:#7f1d1d}.c-held{background:#fef3c7;color:#713f12}.c-halt{background:#1f2937;color:#fff}
.now{background:#fff;border:2px solid #1d4ed8;border-radius:10px;padding:14px 18px;margin-bottom:16px;font-size:19px}
.now b{color:#1d4ed8}
.panel{background:#fff;border:1px solid #d1d5db;border-radius:10px;padding:14px 16px;margin-bottom:16px}
.charts{display:grid;grid-template-columns:3fr 2fr;gap:16px}
figure{margin:0}
figcaption{font-size:16px;color:#374151;margin-bottom:4px}
.key{display:inline-block;width:18px;height:4px;vertical-align:middle;margin:0 6px 0 10px;border-radius:2px}
.key:first-child{margin-left:0}
.k-cash{background:#0f766e}.k-spent{background:#b91c1c}.k-alive{background:#1d4ed8}.k-bud{background:#6b7280}
svg{width:100%;height:auto;display:block}
svg text{font-size:14px;fill:#374151;font-family:inherit}
svg .grid{stroke:#e5e7eb;stroke-width:1}
svg .budget{stroke:#6b7280;stroke-dasharray:6 5;stroke-width:1.5}
svg .budtxt{fill:#4b5563}
svg path{fill:none;stroke-width:3;stroke-linejoin:round}
.l-cash{stroke:#0f766e}.l-spent{stroke:#b91c1c}.l-alive{stroke:#1d4ed8}
.filters{display:flex;flex-wrap:wrap;gap:8px;align-items:center;margin-bottom:14px}
.filters button{font:inherit;font-size:16px;font-weight:600;padding:8px 14px;min-height:44px;border-radius:8px;border:1.5px solid #9ca3af;background:#fff;color:#111827;cursor:pointer}
.filters button[aria-pressed=true]{background:#111827;color:#fff;border-color:#111827}
.filters .sep{width:1px;height:28px;background:#d1d5db;margin:0 4px}
.shown{color:#374151;font-size:16px;margin-left:auto}
.tick{margin-bottom:14px}
.tick h3{font-size:16px;font-weight:700;color:#374151;margin:0 0 6px;padding-left:2px;text-transform:none}
.card{background:#fff;border:1px solid #d1d5db;border-left:6px solid #d1d5db;border-radius:8px;padding:10px 14px;margin-bottom:8px}
.card.ev-send{border-left-color:#0f766e}
.card.ev-proposal{border-left-color:#93c5fd}
.card.strong{border-left-width:12px}
.card.ev-veto{border-left-color:#b91c1c;background:#fff5f5}
.card.ev-held{border-left-color:#ca8a04;background:#fffbeb}
.card.ev-halt{border-left-color:#111827;background:#f3f4f6;border-width:2px 2px 2px 12px;border-color:#111827}
.row1{display:flex;flex-wrap:wrap;gap:8px;align-items:center}
.chip.agent{color:#fff;font-weight:700;font-size:15px;border-radius:6px;padding:2px 10px}
.evlabel{font-weight:700;font-size:17px}
.strong .evlabel{font-size:19px;font-weight:900;letter-spacing:.02em}
.ev-veto .evlabel{color:#991b1b}.ev-held .evlabel{color:#854d0e}.ev-halt .evlabel{color:#111827}
.res{font-weight:800;font-size:14px;border-radius:5px;padding:1px 8px;border:1.5px solid}
.res.ok{color:#14532d;border-color:#16a34a;background:#f0fdf4}
.res.bad{color:#fff;border-color:#b91c1c;background:#b91c1c}
.res.warn{color:#713f12;border-color:#ca8a04;background:#fef9c3}
.res.neutral{color:#374151;border-color:#9ca3af}
.cost{margin-left:auto;font-weight:700;font-variant-numeric:tabular-nums}
.reason{margin:6px 0 4px;font-size:18px}
.evs{display:flex;flex-wrap:wrap;gap:6px}
.ev{font-size:15px;background:#f3f4f6;border:1px solid #e5e7eb;border-radius:6px;padding:1px 8px;font-variant-numeric:tabular-nums}
.ev b{font-weight:600;color:#4b5563}
details.rcpts{margin-top:8px;font-size:16px}
details.rcpts summary{cursor:pointer;color:#1e3a8a;font-weight:600;min-height:32px}
details.rcpts ul{list-style:none;margin:6px 0 0;padding:0 0 0 12px;border-left:3px solid #e5e7eb}
details.rcpts li{margin:4px 0;display:flex;flex-wrap:wrap;gap:6px;align-items:center}
.tickmini{color:#6b7280;font-size:14px}
.muted{color:#4b5563}
.empty{padding:30px;text-align:center;color:#374151;background:#fff;border:1px dashed #9ca3af;border-radius:10px}
footer{margin-top:24px;color:#374151;font-size:17px;border-top:1px solid #d1d5db;padding-top:14px}
footer p{margin:0 0 6px;max-width:900px}
@media (max-width:900px){.stats{grid-template-columns:repeat(2,1fr)}.charts{grid-template-columns:1fr}}
@media (max-width:520px){
 .wrap{padding:16px 12px 32px}h1{font-size:25px}
 .stat .v{font-size:26px}.stat{padding:10px 12px}
 .stats .stat:last-child{grid-column:1/-1}
 .now{font-size:17px}.shown{margin-left:0;width:100%}
 .cost{margin-left:0}
 svg text{font-size:24px}
}
"""

JS = """
(function(){
 var cur='all', tl=document.getElementById('tl');
 function apply(){
  var n=0;
  tl.querySelectorAll('.tick').forEach(function(g){
   var any=false;
   g.querySelectorAll('.card').forEach(function(c){
    var ev=c.dataset.ev, ok;
    if(cur==='all') ok=true;
    else if(cur==='veto') ok=ev==='veto';
    else if(cur==='held') ok=ev==='held';
    else if(cur==='err') ok=c.dataset.err==='1'||ev==='halt';
    else if(cur.indexOf('agent:')===0) ok=c.dataset.agent===cur.slice(6);
    c.style.display=ok?'':'none'; if(ok){any=true;n++;}
   });
   g.style.display=any?'':'none';
  });
  document.getElementById('shown').textContent=n+' shown';
 }
 document.querySelectorAll('[data-f]').forEach(function(b){
  b.addEventListener('click',function(){
   cur=b.dataset.f;
   document.querySelectorAll('[data-f]').forEach(function(x){x.setAttribute('aria-pressed',x===b?'true':'false');});
   apply();
  });
 });
 var ob=document.getElementById('order');
 ob.addEventListener('click',function(){
  var gs=Array.prototype.slice.call(tl.children).reverse();
  gs.forEach(function(g){tl.appendChild(g);});
  ob.textContent=ob.textContent.indexOf('Newest')===0?'Oldest first':'Newest first';
 });
 apply();
})();
"""


def build_html(rows: list[dict], refresh_s: int | None = None, source: str = "") -> str:
    rs = [_row(r) for r in rows]
    states = [r for r in rs if r["event"] == "state" and r["state"]]
    start = next((r for r in rs if r["event"] == "start"), None)
    sev = {**start["extra"], **start["evidence"]} if start else {}
    run_id = next((r["run"] for r in reversed(rs) if r["run"]), "") or Path(source).stem
    scenario = sev.get("scenario") or next((r["evidence"].get("scenario") for r in rs if r["evidence"].get("scenario")), "")
    budget = _num(sev.get("budget"), 0.0)
    scale = sev.get("scale")
    live_flag = sev.get("live")
    sandbox = sev.get("sandbox") is True or live_flag is False or str(sev.get("mode", "")).lower() == "sandbox"
    is_live = live_flag is True or str(sev.get("mode", "")).lower() == "live"
    last_tick = max((r["tick"] for r in rs), default=0)
    st = states[-1]["state"] if states else {}
    if not budget and st:
        budget = _num(st.get("spent")) + _num(st.get("budget_left"))

    n_veto = sum(1 for r in rs if r["event"] == "veto")
    n_held = sum(1 for r in rs if r["event"] == "held")
    n_halt = sum(1 for r in rs if r["event"] == "halt")

    # Stats strip
    spent = _num(st.get("spent"))
    pct = (spent / budget * 100) if budget else 0.0
    stats = [
        f'<div class="stat"><div class="v">{money(st.get("cash")) if st else "n/a"}</div><div class="l">Cash on hand</div></div>',
        f'<div class="stat"><div class="v">{money(spent) if st else "n/a"}</div>'
        f'<div class="l">Spent of {money(budget) if budget else "unknown"} budget</div>'
        f'<div class="bar" aria-label="{pct:.0f} percent of budget spent"><i class="{"hot" if pct > 80 else ""}" style="width:{min(100, pct):.1f}%"></i></div>'
        f'<div class="sub">{pct:.1f}% used, {money(st.get("budget_left")) if st else "n/a"} left</div></div>',
        f'<div class="stat"><div class="v">{int(_num(st.get("alive"))) if st else "n/a"}</div><div class="l">Satellites alive</div></div>',
        f'<div class="stat"><div class="v">{money(st.get("revenue_per_tick")) if st else "n/a"}</div><div class="l">Revenue per tick</div></div>',
        f'<div class="stat"><div class="counts"><span class="c-veto">{n_veto} veto{"" if n_veto == 1 else "es"}</span>'
        f'<span class="c-held">{n_held} held</span><span class="c-halt">{n_halt} halt{"" if n_halt == 1 else "s"}</span></div>'
        f'<div class="l">Times the swarm stopped itself</div></div>',
    ]

    # Attach receipts to their send: shared key first, else the latest earlier send.
    decisions = [r for r in rs if r["event"] not in ("state", "receipt")]
    key_owner: dict[str, int] = {}
    receipts_of: dict[int, list] = {}
    last_send = None
    orphans = set()
    for r in rs:
        if r["event"] == "send":
            last_send = id(r)
            receipts_of[id(r)] = []
            for k in r["keys"]:
                key_owner[k] = id(r)
        elif r["event"] == "receipt":
            owner = next((key_owner[k] for k in r["keys"] if k in key_owner), None) or last_send
            if owner is not None:
                receipts_of[owner].append(r)
            else:
                orphans.add(id(r))

    groups: dict[int, list] = {}
    for r in rs:
        if r["event"] in ("state",) or (r["event"] == "receipt" and id(r) not in orphans):
            continue
        groups.setdefault(r["tick"], []).append(r)
    tick_html = []
    for t in sorted(groups, reverse=True):
        cards = "".join(card(r, receipts_of.get(id(r), [])) for r in reversed(groups[t]))
        tick_html.append(f'<section class="tick"><h3>Tick {t}</h3>{cards}</section>')

    present_agents = [a for a in AGENTS if any(r["agent"] == a for r in decisions)]
    present_agents += sorted({r["agent"] for r in decisions if r["agent"] and r["agent"] not in AGENTS})
    fbtn = ['<button data-f="all" aria-pressed="true">All</button>',
            f'<button data-f="veto" aria-pressed="false">Vetoes only ({n_veto})</button>',
            f'<button data-f="held" aria-pressed="false">Held only ({n_held})</button>',
            '<button data-f="err" aria-pressed="false">Errors only</button>', '<span class="sep"></span>']
    fbtn += [f'<button data-f="agent:{esc(a)}" aria-pressed="false">{esc(agent_name(a))}</button>' for a in present_agents]
    fbtn += ['<span class="sep"></span><button id="order" type="button">Newest first</button>', '<span class="shown" id="shown"></span>']

    meta = [f"Run <b>{esc(run_id or 'unknown')}</b>"]
    if scenario:
        meta.append(f"scenario <b>{esc(scenario)}</b>")
    meta.append(f"last tick <b>{last_tick}</b>")
    meta.append(f"{len(rs)} log rows")
    live_badge = f'<span class="live">auto refresh every {int(refresh_s)} s</span>' if refresh_s else ""

    scale_txt = ""
    if scale not in (None, ""):
        scale_txt = f" Game prices were scaled by {esc(fmt_ev(scale))} so the run fits that budget."
    budget_txt = money(budget) if budget else "$100,000"
    if is_live:
        where = (f"This run was played in the live game with a budget of {budget_txt}, "
                 f"so the costs shown here are real game money.{scale_txt}")
    elif sandbox:
        where = (f"It ran in a sandbox copy of the game economy, scaled to a {budget_txt} budget.{scale_txt} "
                 "No real game money was used.")
    else:
        where = f"The budget for this run was {budget_txt}.{scale_txt}"
    foot = (f'<p>Star Fleet is a swarm of five small agents (strategist, navigator, risk, market and scribe) that '
            f'propose actions for a space company, and a governor that only sends a plan when the numbers support it.</p>'
            f'<p>{where}</p>'
            f'<p>Every line on this page is one row of the decision log, so a veto or a held spend is the swarm '
            f'checking its own plan before money leaves the account.</p>'
            f'<p class="muted">Generated {time.strftime("%Y-%m-%d %H:%M:%S")} from {esc(Path(source).name or "log")}.</p>')

    timeline = "".join(tick_html) if tick_html else '<div class="empty">The log has no decisions yet.</div>'
    refresh = f'<meta http-equiv="refresh" content="{int(refresh_s)}">' if refresh_s else ""
    return (
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        f'{refresh}<title>Star Fleet swarm: live decision log</title><style>{CSS}</style></head><body><div class="wrap">'
        f'<h1>Star Fleet swarm: live decision log</h1><p class="meta">{", ".join(meta)}{live_badge}</p>'
        f'<div class="stats">{"".join(stats)}</div>'
        f'<div class="now"><b>What is happening now.</b> {esc(now_sentence(decisions))}</div>'
        f'<div class="panel">{chart_svg(states, budget)}</div>'
        f'<div class="filters" role="toolbar" aria-label="Filter the timeline">{"".join(fbtn)}</div>'
        f'<div id="tl">{timeline}</div>'
        f'<footer>{foot}</footer></div><script>{JS}</script></body></html>')


def render(jsonl_path: str, out_html: str, refresh_s: int | None = None) -> None:
    page = build_html(load(jsonl_path), refresh_s=refresh_s, source=jsonl_path)
    out = Path(out_html)
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(out.suffix + ".tmp")
    tmp.write_text(page, encoding="utf-8")
    tmp.replace(out)  # atomic, so a refreshing browser never sees half a page


def main(argv=None):
    ap = argparse.ArgumentParser(description="Render the swarm decision log as one HTML page.")
    ap.add_argument("jsonl")
    ap.add_argument("out_html")
    ap.add_argument("--refresh", type=int, default=None, help="seconds between browser refreshes")
    a = ap.parse_args(argv)
    render(a.jsonl, a.out_html, a.refresh)
    print(f"wrote {a.out_html}")


if __name__ == "__main__":
    main()
