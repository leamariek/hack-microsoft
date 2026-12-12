"""Headless screenshots of the local portal via Chrome DevTools Protocol (true mobile viewport).

    .venv/bin/python portal/shoot.py http://127.0.0.1:8790/ portal/shots
Writes top_<w>x<h>.png (first screen) and full_<w>.png (whole page) for 1280x900 and 390x844.
"""
import asyncio
import base64
import json
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

import websockets

CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"


async def shoot(ws_url, url, out, w, h, mobile):
    async with websockets.connect(ws_url, max_size=200_000_000) as ws:
        n = 0

        async def call(method, **params):
            nonlocal n
            n += 1
            my = n
            await ws.send(json.dumps({"id": my, "method": method, "params": params}))
            while True:
                msg = json.loads(await ws.recv())
                if msg.get("id") == my:
                    return msg.get("result", {})

        await call("Emulation.setDeviceMetricsOverride", width=w, height=h, deviceScaleFactor=1, mobile=mobile)
        await call("Page.enable")
        await call("Page.navigate", url=url)
        await asyncio.sleep(4)
        r = await call("Page.captureScreenshot", format="png")
        (out / f"top_{w}x{h}.png").write_bytes(base64.b64decode(r["data"]))
        m = await call("Runtime.evaluate", expression="JSON.stringify([document.documentElement.scrollHeight, document.documentElement.scrollWidth])", returnByValue=True)
        full_h, full_w = json.loads(m["result"]["value"])
        await call("Emulation.setDeviceMetricsOverride", width=w, height=min(full_h, 16000), deviceScaleFactor=1, mobile=mobile)
        await asyncio.sleep(1)
        r = await call("Page.captureScreenshot", format="png")
        (out / f"full_{w}.png").write_bytes(base64.b64decode(r["data"]))
        return full_w, full_h


def main():
    url, out = sys.argv[1], Path(sys.argv[2])
    out.mkdir(parents=True, exist_ok=True)
    prof = tempfile.mkdtemp()
    p = subprocess.Popen([CHROME, "--headless=new", "--disable-gpu", "--remote-debugging-port=9333", f"--user-data-dir={prof}",
                          "about:blank"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        for _ in range(50):
            try:
                tabs = json.load(urllib.request.urlopen("http://127.0.0.1:9333/json"))
                page = next(t for t in tabs if t["type"] == "page")
                break
            except Exception:
                time.sleep(0.2)
        for w, h, mob in ((1280, 900, False), (390, 844, True)):
            fw, fh = asyncio.run(shoot(page["webSocketDebuggerUrl"], url, out, w, h, mob))
            print(f"{w}x{h}: page {fw} wide x {fh} tall" + ("  HORIZONTAL OVERFLOW" if fw > w else ""))
    finally:
        p.terminate()


if __name__ == "__main__":
    main()
