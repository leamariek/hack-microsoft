"""Tiny stand-in for the match server's stream plane, for testing the ingestor offline.

Serves POST /v1/company/ws-ticket, GET /v1/company/stream, GET /v1/company/telemetry over HTTP
and WS /ws/company/stream over a second port. A script of misbehaviours (gaps, lag, drops,
epoch reset) is driven from the test.
"""
import asyncio
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from websockets.asyncio.server import serve

KINDS = ["telemetry_pulse", "action_receipt", "event", "flight_playback", "order_fill",
         "recon_geoscan", "assay_discovery", "command_queued", "dm_received"]


class World:
    def __init__(self):
        self.epoch = 0
        self.ring: list[dict] = []
        self.tick = 100
        self.lock = threading.Lock()
        self.snapshots = 0
        self.tickets = 0
        self.connect_after: list[int] = []

    def make(self, n=1):
        out = []
        with self.lock:
            for _ in range(n):
                seq = (self.ring[-1]["seq"] + 1) if self.ring else 1
                self.tick += 1
                kind = KINDS[seq % len(KINDS)]
                pkt = {"seq": seq, "tick": self.tick, "kind": kind, "data": {"n": seq, "tick": self.tick}}
                if kind == "telemetry_pulse":
                    pkt["data"].update({"cash": 4e6 - seq, "credit_debt": 0.0,
                                        "home_weather": {"clearance": "clear", "wind_shear_ms": 7.0}})
                self.ring.append(pkt)
                self.ring = self.ring[-200:]
                out.append(pkt)
        return out

    def reset_epoch(self):
        with self.lock:
            self.epoch += 1
            self.ring = []


def start_http(world: World, port: int):
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _json(self, obj, code=200):
            body = json.dumps(obj).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):
            if self.path.startswith("/v1/company/ws-ticket"):
                world.tickets += 1
                return self._json({"ok": True, "ticket": f"wst-{world.tickets}", "expires_in_seconds": 60})
            self._json({"error": "not_found"}, 404)

        def do_GET(self):
            u = urlparse(self.path)
            q = parse_qs(u.query)
            if u.path == "/v1/company/stream":
                after = int(q.get("after_seq", ["0"])[0])
                limit = int(q.get("limit", ["200"])[0])
                with world.lock:
                    avail = [p for p in world.ring if p["seq"] > after]
                    page = avail[:limit]
                    return self._json({"stream_epoch": world.epoch, "current_tick": world.tick,
                                       "min_available_seq": world.ring[0]["seq"] if world.ring else 0,
                                       "latest_seq": world.ring[-1]["seq"] if world.ring else 0,
                                       "has_more": len(avail) > limit, "packets": page})
            if u.path == "/v1/company/telemetry":
                world.snapshots += 1
                return self._json({"tick": world.tick, "assemblies": []})
            self._json({"error": "not_found"}, 404)

    srv = ThreadingHTTPServer(("127.0.0.1", port), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


class WsControl:
    """Commands the test pushes to the live socket: ('send', pkt), ('lag', n), ('close',)."""
    def __init__(self):
        self.queue: asyncio.Queue | None = None


async def start_ws(world: World, ctl: WsControl, port: int):
    async def handler(ws):
        q = parse_qs(urlparse(ws.request.path).query)
        after = int(q.get("after_seq", ["0"])[0])
        world.connect_after.append(after)
        with world.lock:
            latest = world.ring[-1]["seq"] if world.ring else 0
            min_avail = world.ring[0]["seq"] if world.ring else 0
            replay = [p for p in world.ring if p["seq"] > after]
        await ws.send(json.dumps({"kind": "hello", "company_id": "co_test", "current_tick": world.tick,
                                  "stream_epoch": world.epoch, "latest_seq": latest,
                                  "min_available_seq": min_avail, "retention_window_ticks": 16,
                                  "buffer_evicted_before_seq": None, "buffer_evicted_before_tick": None}))
        for p in replay:
            await ws.send(json.dumps(p))
        ctl.queue = asyncio.Queue()
        while True:
            cmd = await ctl.queue.get()
            if cmd[0] == "send":
                await ws.send(json.dumps(cmd[1]))
            elif cmd[0] == "lag":
                await ws.send(json.dumps({"kind": "stream_lagged", "skipped": cmd[1],
                                          "latest_seq": world.ring[-1]["seq"], "min_available_seq": world.ring[0]["seq"]}))
            elif cmd[0] == "close":
                await ws.close()
                return

    return await serve(handler, "127.0.0.1", port)


# ---------------------------------------------------------------------------------------------
# Company-plane additions (for tests/test_client.py and tests/test_daemon.py).
# World.make()/reset_epoch() and the endpoints above are unchanged; these are extra endpoints
# served by start_company_http() on its own port.
# ---------------------------------------------------------------------------------------------

class Company:
    """Mock company state machine: actions are queued on POST and executed by run_tick(), which
    appends action_receipt / telemetry_pulse / flight_playback packets to world.ring."""

    SPOT = {"lox": 131.976, "lch4": 310.2, "lh2": 579.04}

    def __init__(self, world: World):
        self.world = world
        self.cash = 3_981_514.84
        self.inventory: dict[str, float] = {}
        self.tanks: dict[str, float] = {}
        self.idem: dict[str, dict] = {}
        self.pending: list[dict] = []
        self.post_script: list = []        # per-POST directives: int status | "reset" | "reset_after_accept"
        self.get_script: list = []         # per-GET directives: int status (429 adds Retry-After: 1)
        self.fail_kinds: set[str] = set()
        self.posts: dict[str, int] = {}
        self.gets: dict[str, int] = {}
        self.executed: list[dict] = []
        self.weather = {"spaceport_id": "earth_spaceport_america", "clearance": "clear",
                        "wind_shear_ms": 6.0, "cloud_cover": 0.1, "lightning_risk": 0.0,
                        "next_clear_eta_ticks": 0}
        self.programs = 0
        self.transits = 0
        self.flights_due: list[dict] = []
        self.flight_outcome = "success"
        self.retry_after = "0"             # Retry-After header value sent with scripted 429s
        self.last_headers: dict = {}

    def emit(self, kind: str, data: dict) -> dict:
        with self.world.lock:
            seq = (self.world.ring[-1]["seq"] + 1) if self.world.ring else 1
            pkt = {"seq": seq, "tick": self.world.tick, "kind": kind, "data": data}
            self.world.ring.append(pkt)
            self.world.ring = self.world.ring[-400:]
        return pkt

    def accept(self, body: dict) -> tuple[int, dict]:
        from client.actions import SchemaError, validate
        if not isinstance(body, dict) or not isinstance(body.get("actions"), list):
            return 400, {"error": "bad_request"}
        unknown = set(body) - {"actions", "idempotency_key"}
        if unknown:
            return 400, {"error": "unknown_field", "fields": sorted(unknown)}
        try:
            for a in body["actions"]:
                validate(dict(a))
        except SchemaError as exc:
            return 400, {"error": "unknown_field", "detail": str(exc)}
        key = body.get("idempotency_key")
        if key and key in self.idem:
            return 200, {"ok": True, "company_id": "co_test", "queued": 0, "deduplicated": True}
        self.pending.extend(body["actions"])
        resp = {"ok": True, "company_id": "co_test", "queued": len(body["actions"]), "deduplicated": False}
        if key:
            self.idem[key] = resp
        return 200, resp

    def _exec(self, a: dict) -> dict:
        k = a["kind"]
        t = self.world.tick
        if k in self.fail_kinds:
            return {"ok": False, "summary": f"{k} rejected: mock failure", "created_id": None, "tick": t}
        if k == "spot_trade":
            c, q = a["commodity"], a["delta_tonnes"]
            cost = self.SPOT.get(c, 1000.0) * 1.07 * q
            self.cash -= cost
            self.inventory[c] = self.inventory.get(c, 0.0) + q
            return {"ok": True, "summary": f"Spot bought {q:.2f} t {c} at {a['node_id']} for ${cost:,.0f}",
                    "created_id": None, "tick": t}
        if k == "refuel_assembly":
            for f, v in a.items():
                if f.endswith("_tonnes"):
                    c = f[:-7]
                    if self.inventory.get(c, 0.0) + 1e-6 < v:
                        return {"ok": False, "summary": f"Refuel failed: insufficient {c} at hub",
                                "created_id": None, "tick": t}
            for f, v in a.items():
                if f.endswith("_tonnes"):
                    self.inventory[f[:-7]] -= v
                    self.tanks[f[:-7]] = self.tanks.get(f[:-7], 0.0) + v
            return {"ok": True, "summary": f"Refueled {a['assembly_id']} ({sum(self.tanks.values()):.1f} t aboard)",
                    "created_id": None, "tick": t}
        if k == "upload_flight_software":
            self.programs += 1
            pid = f"gnc-{self.programs:04d}"
            return {"ok": True, "summary": f"Compiled flight software '{a['name']}' ({a['phase']}) as {pid}",
                    "created_id": pid, "tick": t}
        if k == "bind_flight_software":
            return {"ok": True, "summary": f"Bound {a['program_id']} to {a['assembly_id']} for {a['phase']}",
                    "created_id": None, "tick": t}
        if k == "launch_transit":
            self.transits += 1
            tr = f"tr-{self.transits:04d}"
            self.flights_due.append({"assembly_id": a["assembly_id"], "to_node": a.get("destination_node")})
            return {"ok": True, "summary": (f"Launched {a['assembly_id']} -> {a.get('destination_node')} "
                                            f"(azimuth {a.get('launch_azimuth_deg')} deg, transit {tr})"),
                    "created_id": tr, "tick": t}
        return {"ok": True, "summary": f"{k} executed", "created_id": None, "tick": t}

    def run_tick(self) -> None:
        with self.world.lock:
            self.world.tick += 1
        for f in self.flights_due:
            self.emit("flight_playback", {"id": "flt-0001", "tick": self.world.tick, "company_id": "co_test",
                                          "assembly_id": f["assembly_id"], "from_node": "earth_spaceport_america",
                                          "to_node": f["to_node"], "phase": "ascent", "outcome": self.flight_outcome,
                                          "diagnostic": "mock orbit 180 x 230 km", "achieved_apoapsis_m": 230000.0,
                                          "achieved_periapsis_m": 180000.0, "propellant_remaining_t": 20.0})
        self.flights_due = []
        acts, self.pending = self.pending, []
        for a in acts:
            r = self._exec(a)
            self.executed.append(a)
            self.emit("action_receipt", dict(r, company_id="co_test"))
        self.emit("telemetry_pulse", {"tick": self.world.tick, "cash": self.cash, "credit_debt": 0.0,
                                      "home_spaceport_id": "earth_spaceport_america",
                                      "home_weather": dict(self.weather), "in_transit_count": 0,
                                      "command_queue_len": 0,
                                      "assemblies": [{"assembly_id": "asm_starter_lifter_1",
                                                      "node_id": "earth_spaceport_america", "in_transit": False,
                                                      "fuel_t": sum(self.tanks.values()), "health": 1.0}]})


PUBLIC_GETS = {
    "/v1/health": lambda w: {"status": "ok", "tick": w.tick, "tick_ms": 2500},
    "/v1/company/whoami": lambda w: {"company_id": "co_test", "tick": w.tick, "home_spaceport_id": "earth_spaceport_america"},
    "/v1/market/macro": lambda w: {"tick": w.tick, "beamed_energy": {"price": 480.0}},
    "/v1/market/orderbook": lambda w: {"orders": [], "recent_trades": []},
    "/v1/rfps": lambda w: {"rfps": [], "consortiums": []},
    "/v1/p2p/listings": lambda w: {"listings": []},
    "/v1/leaderboard": lambda w: {"tick": w.tick, "leaderboard": []},
    "/v1/comms": lambda w: {"messages": []},
    "/v1/company/events": lambda w: {"events": []},
    "/v1/p2p/contracts": lambda w: {"contracts": []},
}


def start_company_http(world: World, company: Company, port: int):
    class H(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *a):
            pass

        def _json(self, obj, code=200, headers=None):
            body = json.dumps(obj).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            for k, v in (headers or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def _drop(self):
            self.close_connection = True
            try:
                self.connection.shutdown(2)
            except OSError:
                pass

        def do_POST(self):
            path = urlparse(self.path).path
            n = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(n) if n else b"{}"
            company.last_headers = dict(self.headers)
            company.posts[path] = company.posts.get(path, 0) + 1
            if path == "/v1/company/ws-ticket":
                return self._json({"ok": True, "ticket": "wst-x", "expires_in_seconds": 60})
            d = company.post_script.pop(0) if company.post_script else None
            if d == "reset":
                return self._drop()
            if isinstance(d, int):
                return self._json({"error": "scripted"}, d, {"Retry-After": company.retry_after} if d == 429 else None)
            body = json.loads(raw or b"{}")
            if path == "/v1/company/actions":
                code, resp = company.accept(body)
                if d == "reset_after_accept":
                    return self._drop()
                return self._json(resp, code)
            if path in ("/v1/company/test-stand/flight", "/v1/company/test-stand/autonomy"):
                company.cash -= 2000.0
                return self._json({"ok": True, "outcome": "success", "charged_usd": 2000.0})
            self._json({"error": "not_found"}, 404)

        def do_GET(self):
            path = urlparse(self.path).path
            company.gets[path] = company.gets.get(path, 0) + 1
            company.last_headers = dict(self.headers)
            d = company.get_script.pop(0) if company.get_script else None
            if d == "reset":
                return self._drop()
            if isinstance(d, int):
                return self._json({"error": "rate_limited", "retry_after_seconds": 0}, d,
                                  {"Retry-After": company.retry_after} if d == 429 else None)
            if path in PUBLIC_GETS:
                return self._json(PUBLIC_GETS[path](world))
            self._json({"error": "not_found", "path": path}, 404)

    srv = ThreadingHTTPServer(("127.0.0.1", port), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv
