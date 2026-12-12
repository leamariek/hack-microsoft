"""Builds mission1.json (exact POST /v1/company/actions bodies) and validates every action against spacerace-docs/schema.json.
Run: python3 build_mission.py   (re-run after the ascent or booster program changes)."""
import json, hashlib, math
from pathlib import Path
ROOT = Path('/home/lea/hack_microsoft')
P = ROOT / 'payload'
schema = json.load(open(ROOT / 'spacerace-docs/schema.json'))
SPEC = {a['kind']: a for a in schema['actions']}

PAD = 'earth_spaceport_america'
LIFTER = 'asm_starter_lifter_1'
BP = 'compute_sat_mk1'
KIT = 'compute_sat_1'
SAT_LABEL = 'compute_sat_1_leo'
AUTO = 'compute_sat_autonomy_v4'
ASCENT = 'ascent_v1'
BOOSTER = 'booster_v1'
AZ = round(math.degrees(math.asin(math.cos(math.radians(51.64)) / math.cos(math.radians(32.99)))), 2)  # 47.72
MODS = ['compute_cluster', 'solar_array', 'solar_array', 'solar_array', 'radiator', 'radiator', 'battery_bank']

# Propellant to fill both stages exactly (physics.md: methalox 78% lox / 22% lch4, hydrolox 85.7% lox / 14.3% lh2)
LOX = round(0.78 * 410.0 + 0.857 * 110.0, 2)   # 414.07
LCH4 = round(0.22 * 410.0, 2)                  # 90.2
LH2 = round(0.143 * 110.0, 2)                  # 15.73

def src(path):
    p = ROOT / path
    return p.read_text() if p.exists() else None

site_src = (P / 'step_site_v4.py').read_text()
ascent_src = src('flight/ascent/ascent_v1.py')
booster_src = src('flight/booster/booster_v1.py')

def batch(bid, title, actions, gate, expect):
    key = f'm1-{bid}'
    return {'id': bid, 'title': title, 'gate_before_send': gate, 'expect_receipts': expect,
            'request': {'actions': actions, 'idempotency_key': key}}

B = []
up = [
    {'kind': 'register_blueprint', 'name': BP, 'frame': 'frame_orbital', 'modules': MODS},
    {'kind': 'upload_site_autonomy', 'name': AUTO, 'source': site_src},
]
if ascent_src: up.append({'kind': 'upload_flight_software', 'name': ASCENT, 'phase': 'ascent', 'source': ascent_src})
if booster_src: up.append({'kind': 'upload_flight_software', 'name': BOOSTER, 'phase': 'booster_landing', 'source': booster_src})
B.append(batch('b01-register-and-upload', 'Register blueprint, upload step_site and flight programs ($0)', up,
    ['whoami ok', 'ascent_v1 and booster_v1 qualified on the flight stand by their jobs (REPORT.md in flight/ascent and flight/booster)'],
    ['register_blueprint ok, created_id bp-*', 'upload_site_autonomy ok, created_id edge-*', 'upload_flight_software ok x2, created_id gnc-*']))

bind = [{'kind': 'build_assembly', 'blueprint_id': BP, 'node_id': PAD, 'packed': True, 'label': KIT}]
if ascent_src: bind.append({'kind': 'bind_flight_software', 'assembly_id': LIFTER, 'phase': 'ascent', 'program_id': ASCENT})
if booster_src: bind.append({'kind': 'bind_flight_software', 'assembly_id': LIFTER, 'phase': 'booster_landing', 'program_id': BOOSTER})
B.append(batch('b02-build-kit-bind-flight', 'Build the satellite as a packed kit (about $172,050) and bind flight programs', bind,
    ['b01 receipts all ok', 'cash >= 300000'],
    ['build_assembly ok, created_id kit-* (label compute_sat_1)', 'bind_flight_software ok x2']))

B.append(batch('b03-buy-propellant', 'Buy propellant for both stages at the home pad (about $98,700)', [
    {'kind': 'spot_trade', 'node_id': PAD, 'commodity': 'lox', 'delta_tonnes': 415.0},
    {'kind': 'spot_trade', 'node_id': PAD, 'commodity': 'lch4', 'delta_tonnes': 91.0},
    {'kind': 'spot_trade', 'node_id': PAD, 'commodity': 'lh2', 'delta_tonnes': 16.0}],
    ['b02 receipts ok', 'cash >= 200000 after b02', 'home_weather.clearance is clear or caution'],
    ['spot_trade ok x3 (inventory lox 415, lch4 91, lh2 16 at the pad)']))

B.append(batch('b04-refuel-lifter', 'Load both stages from pad inventory', [
    {'kind': 'refuel_assembly', 'assembly_id': LIFTER, 'lox_tonnes': LOX, 'lch4_tonnes': LCH4, 'lh2_tonnes': LH2}],
    ['b03 receipts ok'],
    [f'refuel_assembly ok; telemetry fuel_t for {LIFTER} about 520']))

B.append(batch('b05-launch', 'Launch the lifter with the satellite kit to leo_return', [
    {'kind': 'launch_transit', 'assembly_id': LIFTER, 'destination_node': 'leo_return', 'launch_azimuth_deg': AZ, 'kits': [KIT]}],
    ['b04 receipt ok and fuel_t about 520', 'home_weather.clearance == clear (never weather_override)', 'wind_shear_ms low (ascent stand passed at <= this shear)'],
    ['launch_transit ok, created_id tr-*', 'flight_playback outcome success, booster_recovered noted', 'lifter in_transit false at leo_return (match.db telemetry)']))

B.append(batch('b06-deploy-kit', 'Unpack the kit in orbit', [
    {'kind': 'deploy_kit', 'kit_id': KIT, 'label': SAT_LABEL}],
    ['flight_playback outcome success', 'lifter node_id == leo_return and in_transit false'],
    ['deploy_kit ok, created_id asm-* (new assembly labelled compute_sat_1_leo); may arrive as command_queued first if not in high_gain_pass']))

B.append(batch('b07-bind-autonomy-and-enable', 'Bind step_site and enable the cluster', [
    {'kind': 'bind_site_autonomy', 'assembly_id': SAT_LABEL, 'program_id': AUTO},
    {'kind': 'set_policy', 'assembly_id': SAT_LABEL, 'enabled': True, 'duty_cycle': 1.0}],
    ['b06 receipt ok; if label resolution fails, resend with the asm-* from the b06 created_id and a new idempotency key suffix -r1'],
    ['bind_site_autonomy ok', 'set_policy ok', 'then telemetry: power_ratio 1.0, bus_temp_k < 335, orbital_compute_revenue_usd rising']))

# ---- validation against schema.json
def validate(act):
    spec = SPEC[act['kind']]
    errs = []
    allowed = set(spec['fields']) | {'kind'}
    for k in act:
        if k not in allowed: errs.append(f"{act['kind']}: unknown field {k}")
    for k in spec['required']:
        if k not in act: errs.append(f"{act['kind']}: missing {k}")
    return errs
errs = []
keys = set()
for b in B:
    r = b['request']
    if r['idempotency_key'] in keys: errs.append('duplicate key')
    keys.add(r['idempotency_key'])
    if not (1 <= len(r['actions']) <= 64): errs.append('batch size')
    for a in r['actions']:
        errs += validate(a)
        if a['kind'] in ('upload_site_autonomy', 'upload_flight_software') and len(a['source'].encode()) > 24576: errs.append('source too large')
        if a['kind'] == 'register_blueprint':
            assert all(m in [x for x in schema['enums']['ModuleKind']] if 'ModuleKind' in schema['enums'] else True for m in a['modules'])
mission = {
    'mission': 'Mission 1: compute satellite to leo_return on asm_starter_lifter_1',
    'send_with': 'POST {api}/v1/company/actions body = batches[i].request; lead session or approved daemon only; wait for every expect_receipts item (action_receipt packets in ground/match.db) before the next batch',
    'azimuth_deg': AZ, 'satellite_mass_t': 11.95, 'inputs_missing': [n for n, s in (('ascent_v1', ascent_src), ('booster_v1', booster_src)) if not s],
    'program_sha256': {'step_site': hashlib.sha256(site_src.encode()).hexdigest()[:16],
                       'ascent_v1': hashlib.sha256(ascent_src.encode()).hexdigest()[:16] if ascent_src else None,
                       'booster_v1': hashlib.sha256(booster_src.encode()).hexdigest()[:16] if booster_src else None},
    'batches': B}
json.dump(mission, open(P / 'mission1.json', 'w'), indent=1)
print('errors:', errs or 'none', '| batches', len(B), '| az', AZ, '| fuel', LOX, LCH4, LH2, '| missing', mission['inputs_missing'])
