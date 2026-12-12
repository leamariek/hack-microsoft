import sys, json, os, urllib.request, urllib.error
sys.path.insert(0, "/home/lea/hack_microsoft/ground")
import env
cfg = env.load()
body = json.loads(sys.argv[1])
body.setdefault("script", "def step(telem, mem):\n    return {'throttle': 0.0}\n")
h = {"Authorization": "Bearer " + cfg["token"], "X-Spacerace-Source": "custom", "Content-Type": "application/json"}
req = urllib.request.Request(cfg["api"] + "/v1/company/test-stand/flight", data=json.dumps(body).encode(), headers=h, method="POST")
try:
    r = urllib.request.urlopen(req, timeout=60); print(r.status, r.read().decode()[:1500])
except urllib.error.HTTPError as e:
    print(e.code, e.read().decode()[:1500])
