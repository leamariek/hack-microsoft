"""Run one flight stand call. Usage: python3 stand.py program.py out.json [seed]. Never retries ambiguous errors; waits and retries only on 429."""
import sys, json, time, os
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "ground"))
import env as _env
import urllib.request, urllib.error
def run(program, out, seed=None, extra=None):
    cfg = _env.load()
    body = dict(blueprint_id="bp_starter_lifter_mk1", phase="ascent", spaceport_id="earth_spaceport_america",
                launch_azimuth_deg=47.7, payload_mass_t=13.5, script=open(program).read())
    if seed is not None: body["dispersion_seed"] = seed
    if extra: body.update(extra)
    h = {"Authorization": "Bearer " + cfg["token"], "X-Spacerace-Source": "custom"}
    for attempt in range(6):
        req = urllib.request.Request(cfg["api"] + "/v1/company/test-stand/flight", data=json.dumps(body).encode(),
                                     headers=dict(h, **{"Content-Type": "application/json"}), method="POST")
        try:
            resp = urllib.request.urlopen(req, timeout=180); status = resp.status; txt = resp.read().decode()
        except urllib.error.HTTPError as e:
            status = e.code; txt = e.read().decode()
        if status == 429:
            time.sleep(6); continue
        break
    try: data = json.loads(txt)
    except Exception: data = {"raw": txt[:2000]}
    class R: pass
    r = R(); r.status_code = status
    json.dump({"http": r.status_code, "request": {k: v for k, v in body.items() if k != "script"}, "program": program, "response": data}, open(out, "w"), indent=1)
    return r.status_code, data
if __name__ == "__main__":
    seed = int(sys.argv[3]) if len(sys.argv) > 3 else None
    code, d = run(sys.argv[1], sys.argv[2], seed)
    print(code, {k: v for k, v in d.items() if k not in ("telemetry", "booster_telemetry")} if isinstance(d, dict) else d)
