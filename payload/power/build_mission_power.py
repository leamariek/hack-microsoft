"""Builds mission_power1.json (exact POST /v1/company/actions bodies, same form as payload/mission1.json) and validates every
action against spacerace-docs/schema.json. Run: python3 -I build_mission_power.py"""
import json, hashlib, math
from pathlib import Path
ROOT = Path('/home/lea/hack_microsoft'); P = ROOT / 'payload' / 'power'
schema = json.load(open(ROOT / 'spacerace-docs/schema.json'))
SPEC = {a['kind']: a for a in schema['actions']}
PAD = 'earth_spaceport_america'
BP, KIT, SAT = 'beam_sat_mk1', 'beam_sat_1', 'beam_sat_1_leo'
LIFT_BP, LIFT = 'bp_starter_lifter_mk1', 'starter_lifter_2'
AUTO, ASCENT, BOOSTER = 'beam_sat_autonomy_v1', 'ascent_v1', 'booster_v1'
AZ = round(math.degrees(math.asin(math.cos(math.radians(51.64)) / math.cos(math.radians(32.99)))), 2)   # 47.72
MODS = ['solar_power_transmitter', 'solar_power_transmitter', 'radiator']
LOX, LCH4, LH2 = round(0.78 * 410.0 + 0.857 * 110.0, 2), round(0.22 * 410.0, 2), round(0.143 * 110.0, 2)
site_src = (P / 'step_site_power_v1.py').read_text()
def batch(bid, title, actions, gate, expect):
    return {'id': bid, 'title': title, 'gate_before_send': gate, 'expect_receipts': expect, 'request': {'actions': actions, 'idempotency_key': f'm2-{bid}'}}
B = [
 batch('b01-register-and-upload', 'Register the beam satellite blueprint and upload its step_site ($0)', [
   {'kind': 'register_blueprint', 'name': BP, 'frame': 'frame_orbital', 'modules': MODS},
   {'kind': 'upload_site_autonomy', 'name': AUTO, 'source': site_src}],
   ['whoami ok', 'Mission 1 b01 already uploaded ascent_v1 and booster_v1 (names exist); both qualified by their jobs'],
   ['register_blueprint ok, created_id bp-*', 'upload_site_autonomy ok, created_id edge-*']),
 batch('b02-build-kit-and-lifter', 'Build the satellite as a packed kit (about $166,470) and a second Starter Lifter (about $185,153, or less with a stored recovered booster core)', [
   {'kind': 'build_assembly', 'blueprint_id': BP, 'node_id': PAD, 'packed': True, 'label': KIT},
   {'kind': 'build_assembly', 'blueprint_id': LIFT_BP, 'node_id': PAD, 'label': LIFT}],
   ['b01 receipts ok', 'cash >= 500000 (kit + lifter + fuel about 450,000)', 'Mission 1 launch receipt seen (its lifter is spent or recovered; a stored RecoveredBoosterCore cuts the lifter by 62 percent of the Stage 1 share)'],
   ['build_assembly ok, created_id kit-* (label beam_sat_1)', 'build_assembly ok, created_id asm-* (label starter_lifter_2)']),
 batch('b03-bind-flight-and-buy-propellant', 'Bind ascent and booster programs to the new lifter and buy propellant (about $98,700)', [
   {'kind': 'bind_flight_software', 'assembly_id': LIFT, 'phase': 'ascent', 'program_id': ASCENT},
   {'kind': 'bind_flight_software', 'assembly_id': LIFT, 'phase': 'booster_landing', 'program_id': BOOSTER},
   {'kind': 'spot_trade', 'node_id': PAD, 'commodity': 'lox', 'delta_tonnes': 415.0},
   {'kind': 'spot_trade', 'node_id': PAD, 'commodity': 'lch4', 'delta_tonnes': 91.0},
   {'kind': 'spot_trade', 'node_id': PAD, 'commodity': 'lh2', 'delta_tonnes': 16.0}],
   ['b02 receipts ok', 'home_weather.clearance is clear or caution', 'if the label does not resolve for bind_flight_software, resend the two binds with the asm-* from b02 and idempotency suffix -r1'],
   ['bind_flight_software ok x2', 'spot_trade ok x3 (inventory lox 415, lch4 91, lh2 16 at the pad)']),
 batch('b04-refuel-lifter', 'Load both stages from pad inventory', [
   {'kind': 'refuel_assembly', 'assembly_id': LIFT, 'lox_tonnes': LOX, 'lch4_tonnes': LCH4, 'lh2_tonnes': LH2}],
   ['b03 receipts ok'], [f'refuel_assembly ok; telemetry fuel_t for {LIFT} about 520']),
 batch('b05-launch', 'Launch the second lifter with the beam satellite kit to leo_return', [
   {'kind': 'launch_transit', 'assembly_id': LIFT, 'destination_node': 'leo_return', 'launch_azimuth_deg': AZ, 'kits': [KIT]}],
   ['b04 receipt ok and fuel_t about 520', 'home_weather.clearance == clear (never weather_override)', 'wind_shear_ms low (ascent stand passed at <= this shear)', 'flight stand evidence for ascent_v1 at payload_mass_t 11.6 (see REPORT.md)'],
   ['launch_transit ok, created_id tr-*', 'flight_playback outcome success, booster_recovered noted', 'lifter in_transit false at leo_return (match.db telemetry)']),
 batch('b06-deploy-kit', 'Unpack the kit in orbit', [{'kind': 'deploy_kit', 'kit_id': KIT, 'label': SAT}],
   ['flight_playback outcome success', 'lifter node_id == leo_return and in_transit false'],
   ['deploy_kit ok, created_id asm-* (label beam_sat_1_leo); may arrive as command_queued first if not in high_gain_pass']),
 batch('b07-bind-autonomy-and-beam-policy', 'Bind step_site and aim the beam at Earth demand', [
   {'kind': 'bind_site_autonomy', 'assembly_id': SAT, 'program_id': AUTO},
   {'kind': 'set_policy', 'assembly_id': SAT, 'enabled': True, 'duty_cycle': 1.0, 'power_beam_target_node': 'earth'}],
   ['b06 receipt ok; if label resolution fails, resend with the asm-* from the b06 created_id and idempotency suffix -r1'],
   ['bind_site_autonomy ok', 'set_policy ok', 'then telemetry: power_ratio 1.0, bus_temp_k < 335, beamed_power_revenue_usd rising by about 1,300 per tick (2.97 MWh at 454 USD)']),
]
FALLBACK = [
 {'id': 'f1-policy-without-target', 'when': 'b07 set_policy rejected on power_beam_target_node, or beamed_power_revenue_usd still 0 after 3 ticks with power_ratio 1.0',
  'request': {'actions': [{'kind': 'set_policy', 'assembly_id': SAT, 'enabled': True, 'duty_cycle': 1.0}], 'idempotency_key': 'm2-f1-policy-without-target'}},
 {'id': 'f2-policy-target-leo', 'when': 'f1 sent and revenue still 0 after 3 ticks: aim at the satellite\'s own node',
  'request': {'actions': [{'kind': 'set_policy', 'assembly_id': SAT, 'enabled': True, 'duty_cycle': 1.0, 'power_beam_target_node': 'leo_return'}], 'idempotency_key': 'm2-f2-policy-target-leo'}},
 {'id': 'f3-dish', 'when': 'f1 and f2 sent, revenue still 0, health 1.0, power_ratio 1.0: test dish gating (home pad dish upgrade, $250,000)',
  'request': {'actions': [{'kind': 'build_earth_pad', 'spaceport_id': PAD, 'with_ground_dish': True}], 'idempotency_key': 'm2-f3-dish'}},
]
def validate(act):
    spec = SPEC[act['kind']]; e = []
    for k in act:
        if k not in set(spec['fields']) | {'kind'}: e.append(f"{act['kind']}: unknown field {k}")
    for k in spec['required']:
        if k not in act: e.append(f"{act['kind']}: missing {k}")
    return e
errs, keys = [], set()
for b in B + [{'request': f['request']} for f in FALLBACK]:
    r = b['request']
    if r['idempotency_key'] in keys: errs.append('duplicate key')
    keys.add(r['idempotency_key'])
    if not 1 <= len(r['actions']) <= 64: errs.append('batch size')
    for a in r['actions']:
        errs += validate(a)
        if a['kind'] == 'upload_site_autonomy' and len(a['source'].encode()) > 24576: errs.append('source too large')
        if a['kind'] == 'register_blueprint':
            mk = schema['enums']['modules']
            errs += [f'bad module {m}' for m in a['modules'] if mk and m not in mk]
mass = sum(m['mass_t'] for m in json.load(open(ROOT / 'spacerace-docs/catalog.json'))['modules'] if m['kind'] in ('frame_orbital', 'radiator')) + 2 * 3.8
mission = {'mission': 'Mission 2: beamed-energy satellite (2 solar_power_transmitter + 1 radiator on frame_orbital) to leo_return on a second Starter Lifter',
           'send_with': 'POST {api}/v1/company/actions body = batches[i].request; lead session or approved daemon only; wait for every expect_receipts item (action_receipt packets in ground/match.db) before the next batch. fallbacks[] only on their stated condition.',
           'azimuth_deg': AZ, 'satellite_mass_t': round(mass, 2),
           'inputs_missing': ['flight stand run of ascent_v1 at payload_mass_t 11.6 (only 13.5 t is on file)', 'Mission 1 b01 executed (ascent_v1, booster_v1 uploaded)'],
           'program_sha256': {'step_site_power_v1': hashlib.sha256(site_src.encode()).hexdigest()[:16]},
           'batches': B, 'fallbacks': FALLBACK}
json.dump(mission, open(P / 'mission_power1.json', 'w'), indent=1)
print('errors:', errs or 'none', '| batches', len(B), '| az', AZ, '| mass', mission['satellite_mass_t'], '| fuel', LOX, LCH4, LH2)
