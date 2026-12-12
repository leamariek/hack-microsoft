"""Builds survive_actions.json: exact POST /v1/company/actions bodies, validated against schema.json. Nothing is sent from here.
Run: python3 build_survive.py"""
import json, math
from pathlib import Path
ROOT = Path('/home/lea/hack_microsoft'); H = ROOT / 'payload/survive'
SPEC = {a['kind']: a for a in json.load(open(ROOT / 'spacerace-docs/schema.json'))['actions']}
PAD = 'earth_spaceport_america'
AZ = round(math.degrees(math.asin(math.cos(math.radians(51.64)) / math.cos(math.radians(32.99)))), 2)
SATS = ['asm-37471', 'asm-37548']
TENDER_MODS = ['fabricator', 'solar_array', 'solar_array', 'radiator']
src5 = (H / 'step_site_v5.py').read_text()
def b(i, title, actions, gate, expect):
    return {'id': i, 'title': title, 'gate_before_send': gate, 'expect_receipts': expect,
            'request': {'actions': actions, 'idempotency_key': 'surv-' + i}}
B = [
 b('s1-upload-bind-v5', 'Upload autonomy v5 and rebind both satellites ($0)', [
    {'kind': 'upload_site_autonomy', 'name': 'compute_sat_autonomy_v5', 'source': src5}] +
    [{'kind': 'bind_site_autonomy', 'assembly_id': a, 'program_id': 'compute_sat_autonomy_v5'} for a in SATS],
    ['stream epoch still 7 (or re-check both asm ids and node leo_return)'],
    ['upload ok, created_id edge-*', 'bind ok x2']),
 b('s2-register-and-build-tender', 'Register the repair tender and pack it as a kit (about $110,000)', [
    {'kind': 'register_blueprint', 'name': 'repair_tender_mk1', 'frame': 'frame_orbital', 'modules': TENDER_MODS},
    {'kind': 'build_assembly', 'blueprint_id': 'repair_tender_mk1', 'node_id': PAD, 'packed': True, 'label': 'repair_tender_1'},
    {'kind': 'spot_trade', 'node_id': PAD, 'commodity': 'structural_parts', 'delta_tonnes': 4.0}],
    ['cash >= 600000', 'register_blueprint accepted (a refusal names the missing BOM; then swap fabricator for shipyard_core is NOT possible, stop and report)'],
    ['register ok bp-*', 'build_assembly ok kit-* label repair_tender_1', 'spot_trade ok 4 t structural_parts']),
 b('s3-launch-tender', 'Launch tender kit plus 4 t parts on a fresh fuelled lifter (lifter id from the build receipt; same fuel recipe as mission 1)', [
    {'kind': 'launch_transit', 'assembly_id': '<LIFTER_ID>', 'destination_node': 'leo_return', 'launch_azimuth_deg': AZ,
     'kits': ['repair_tender_1'], 'cargo': {'structural_parts': 4.0}}],
    ['lifter built, bound to ascent_v1, refuelled to about 520 t', 'weather clear', 'payload 9.2 t kit + 4 t cargo = 13.2 t <= 13.5 t'],
    ['launch ok, orbit achieved at leo_return', 'lifter arrives next tick']),
 b('s4-arrival-deploy-scrap-repair', 'Same tick window as arrival (within 10 ticks): deploy tender, scrap the spent stage, bind v5, repair both sats', [
    {'kind': 'deploy_kit', 'kit_id': 'repair_tender_1', 'label': 'repair_tender_1_leo'},
    {'kind': 'scrap_assembly', 'assembly_id': '<LIFTER_ID>'},
    {'kind': 'bind_site_autonomy', 'assembly_id': 'repair_tender_1_leo', 'program_id': 'compute_sat_autonomy_v5'},
    {'kind': 'set_policy', 'assembly_id': 'repair_tender_1_leo', 'enabled': True, 'duty_cycle': 1.0}],
    ['lifter node_id == leo_return and in_transit false', 'deploy_kit receipt first, then resend bind/repair by asm-* id if label resolution fails'],
    ['deploy ok asm-*', 'scrap ok (parts and metals appear at leo_return)', 'bind ok', 'set_policy ok']),
 b('s5-repair-sats', 'Repair both satellites (run after s4 receipts; resend until health stops rising)', [
    {'kind': 'repair_assembly', 'assembly_id': a} for a in SATS],
    ['tender bound and enabled, structural_parts present at leo_return'],
    ['repair_assembly ok x2, health up in telemetry_pulse; error text names the missing item otherwise']),
]
errs = []
for x in B:
    for a in x['request']['actions']:
        sp = SPEC[a['kind']]
        for k in a:
            if k != 'kind' and k not in sp['fields']: errs.append(f"{a['kind']}: unknown field {k}")
        for k in sp['required']:
            if k not in a: errs.append(f"{a['kind']}: missing {k}")
json.dump({'note': 'Lead sends; replace <LIFTER_ID>. Disposal rule for every future launch: scrap_assembly the spent stage in the same window as deploy_kit.', 'batches': B},
          open(H / 'survive_actions.json', 'w'), indent=1)
print('errors', errs or 'none', 'az', AZ)
