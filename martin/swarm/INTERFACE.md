# Swarm build: who owns what (3 parallel agents, disjoint files)

| Part | Files | Public API other parts rely on |
|---|---|---|
| WORLD | swarm/world.py, swarm/scenarios.py | `World(scenario:str, budget:float=100000, scale:float|str='auto', seed:int=0, db_path:str|None=None)`; `world.step()` (one tick: apply queued actions at the boundary, write packets); `world.tick`; `world.cash`; `world.inject(kind, **kw)`; `world.submit(actions, key)->dict`; class `SandboxTransport(world)` implementing swarm.contract.Transport; `scenarios.SCENARIOS: dict[name]->callable(world)` that schedule fault injections; `scenarios.expectations(name)` returns a dict describing what must hold |
| SWARM | swarm/agents.py, swarm/governor.py, swarm/executor.py, swarm/run.py, tests/test_swarm.py | `StateView(db_path)`, agents with `wake(view)->list[Proposal]`, `Governor`, `Swarm(transport, run_id, ...).run(max_ticks)`, CLI `python -m swarm.run --scenario nominal --budget 100000 --scale auto --ticks 3000` |
| LOGPAGE | swarm/logpage.py, handoff/swarm_log_demo.html | `render(jsonl_path:str, out_html:str, refresh_s:int|None=None)->None` plus CLI `python -m swarm.logpage <jsonl> <out.html> [--refresh 10]` |

Shared, already written by the coordinator: `swarm/contract.py` (Proposal, decision-log schema, Transport). Do not edit it except to add fields.
Rules for everyone: no live game calls, no LLM calls, no git, no em or en dashes in text, plain language, run with PYTHONPATH=. .venv/bin/python.
Integration order: WORLD first delivers a working `World` + `SandboxTransport` with the nominal scenario in 12 minutes; SWARM can code against the contract meanwhile and integrates as soon as `swarm/world.py` exists (poll for it); LOGPAGE works from a hand-made sample JSONL, then from a real log.

---
# ADDENDUM v2 (11 agents in parallel). Each file has ONE owner. Read this whole file. Signatures are binding.

| Owner | Files |
|---|---|
| WORLD-CORE (agent a7bb...) | swarm/world.py (imports env_models and orbit_models; writes the stream db; receipts; builds/launch/deploy/scrap flow; revenue) |
| ENV | swarm/env_models.py |
| ORBIT | swarm/orbit_models.py |
| SCEN | swarm/scenarios.py |
| SWARM-CORE (agent a76a...) | swarm/agents.py (StateView, Strategist, Navigator, LLMAgent stub), swarm/executor.py, swarm/run.py |
| GOV | swarm/governor.py, tests/test_governor.py |
| RISK | swarm/agents_risk.py (class Risk) |
| MKT | swarm/agents_market.py (class Market), swarm/scribe.py (class Scribe) |
| LOGPAGE (agent ad95...) | swarm/logpage.py, handoff/swarm_log_demo.html |
| FIDELITY | tests/test_sandbox_fidelity.py (checks a sandbox db against the real data/stream.db packet formats) |
| INTEG | tests/test_swarm.py (all scenario and governor-scenario tests; runs the full swarm in the sandbox) |

## env_models.py (ENV)
- `class Weather(seed:int)`: `.step()->dict` with keys clearance ('clear'|'caution'|'scrub'), wind_shear_ms, cloud_cover, lightning_risk, next_clear_eta_ticks; `.force(clearance:str, ticks:int)`; transition matrix fit from the real home_weather history in data/stream.db (read-only), fall back to documented constants.
- `class Market(seed:int, scale:float=1.0)`: `.step(our_supply:dict)` (our_supply = {'beamed_energy': MWh, 'orbital_compute': PFLOP}); `.price(sector)->float` (scaled by `scale`); `.supply(sector)`, `.cap(sector)`; price = base/(1+0.65*Q/cap) with rival supply growth and random crashes as in autopilot/model.py Params; `.inject_crash(rival_keep:float)`; `.p2p_bid(commodity:str)->float|None` (a buyer for scrap metals/structural_parts at node leo_return/meo_ring appears with some probability, price per tonne).
- `spot_cost(commodity:str, qty_t:float, scale:float=1.0)->float`: Earth spot price with AMM impact k=0.00026 (chemicals) as in design/README and autopilot/calibrate; lox ~$157/t, lch4 ~$339/t, lh2 ~$622/t, structural_parts ~$3600/t, avionics ~$30000/t at scale 1.
## orbit_models.py (ORBIT)
- `class Orbits(seed:int)`: `.step()`; `.debris(node)->float`; `.risk(node)->float` (percent); `.add_debris(node, tonnes)`; `.inject_spike(node, tonnes)`; `.wear_per_tick(node, health)->float`; `.rival_wreck_events(node)->list[float]` (tonnes added this tick). Nodes: leo_return (debris about 1.6 t, risk 22 percent, decay 0.96 %/tick), meo_ring (0.5 t, 0.8 %, 0.10 %/tick), geo_ring (2.9 t, 5.7 %, 0.05 %/tick); wear = 5.5e-5 + c*debris scaled by orbit as in autopilot/model.py decay_rate.
- `fault_step(craft:dict, node:str, has_autonomy:bool, rng)->list[dict]`: craft dict has id,label,kind('satellite'|'rocket'),health,bus_temp_k,node_id,ticks_since_arrival,scrapped:bool; mutates health/temp; returns events as dicts {severity, category, message} in the real wording (see data/stream.db events: coolant_loop, thermal_bus, cryo_ullage, avionics_seu, thermal_runaway, KESSLER ORBITAL COLLISION, 'Conjunction avoided ...'). Rockets without a bound program run away in 60 to 160 ticks and shatter (+13.3 t via Orbits.add_debris); satellites with autonomy are protected from coolant kills (p 0.001), without autonomy p 0.5.
## world.py (WORLD-CORE) additional public API
`World.inject(kind, **kw)` kinds: 'debris_spike' (node, tonnes), 'weather' (clearance, ticks), 'reject' (action_kind, message), 'market_crash' (rival_keep), 'rocket_runaway' (asm_id). `World.snapshot()->dict` {tick, cash, budget, scale, spent, alive_sats, revenue_per_tick, nev}. `World.nev()` = cash + 1.10*sum(kit_price_scaled*health for active sats) + inventory at 0.5.
## scenarios.py (SCEN)
`SCENARIOS={name: setup(world)}` and `expectations(name)->dict` for: nominal, debris_spike, weather_scrub_streak, failed_receipt, rival_price_crash, unscrapped_stage, thermal_warning. Each expectation dict has plain keys the INTEG tests assert on, for example {'max_spend_le_budget':True,'launch_blocked_during_spike':True,'no_send_during_veto':True,'halt_on_failed_receipt':True,'stage_scrapped_within_ticks':5}.
## agents (SWARM-CORE, RISK, MKT)
Every agent: `wake(view: StateView) -> list[Proposal]`. `StateView` API (SWARM-CORE owns; others code to it): `.tick`, `.cash`, `.assemblies` (list of dict id,label,node_id,health,kind), `.rockets_in_orbit`, `.weather` (dict as Weather.step), `.node_risk(node)->float`, `.node_debris(node)->float`, `.debris_trend(node)->float` (t per 10 ticks), `.last_receipts(n)`, `.recent_events(n)`, `.revenue_per_tick`, `.spent`, `.budget`, `.inventory(node)->dict`, `.warnings(asm_id)->list[str]`, `.has_autonomy(asm_id)->bool`. Risk and Market must tolerate any missing value (treat as unknown and veto when unsafe).
`Risk.wake` returns kind='veto' proposals with `intent` naming the blocked intent ('launch', 'build', or '*'), and kind='actions' scrap proposals (use reuse.policy.decide when it fits, else the documented 5-tick rule).
## governor.py (GOV)
`Governor(budget:float, cash_floor:float, run_id:str, state_db:str, per_batch_limit:float|None=None, hold_fraction:float=0.4, stop_file:str='swarm/STOP', approvals_file:str='swarm/approvals.json')`; `.review(proposals:list[Proposal], view)->GovResult` with `.approved: list[(Proposal, key)]`, `.blocked: list[(Proposal, reason)]`, `.held: list[(Proposal, reason)]`; `.record_send(key, est_cost)`; `.record_receipt(key, ok:bool, actual_cost:float|None)`; `.halted:bool`, `.halt_reason:str`; `.spent`; keys `<run_id>-<agent>-<intent>-<n>`; restart-safe sqlite ledger so a restart re-uses keys and never double counts.
## scribe.py (MKT)
`Scribe(path:str, run_id:str)`: `.log(tick, agent, event, reason, evidence=None, cost_usd=0.0, result='', keys=None, state=None)` appends one JSON line per types.py schema, flushes each line, thread-safe; `.state_row(tick, snapshot_dict)`.
