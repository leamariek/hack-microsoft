"""Client retry rules + action schema validation against tests/mock_server.py (no live server).

Run: .venv/bin/python -m tests.test_client
"""
from client import actions as A
from client.api import (AmbiguousSubmit, ApiError, MeteredRefused, SpaceRaceClient, WritesDisabled)
from tests.mock_server import Company, World, start_company_http

PORT = 18751


def expect(exc_type, fn):
    try:
        fn()
    except exc_type as exc:
        return exc
    raise AssertionError(f"expected {exc_type.__name__}")


def main():
    world = World()
    co = Company(world)
    srv = start_company_http(world, co, PORT)
    sleeps: list[float] = []
    c = SpaceRaceClient(f"http://127.0.0.1:{PORT}", "sr-test", allow_writes=True, sleep=sleeps.append, timeout=3)
    checks = []

    def reset():
        sleeps.clear()
        co.posts.clear()
        co.gets.clear()
        co.post_script.clear()
        co.get_script.clear()
        co.retry_after = "0"

    # headers
    c.health()
    h = {k.lower(): v for k, v in co.last_headers.items()}
    assert h["authorization"] == "Bearer sr-test" and "gzip" in h["accept-encoding"] and h["x-spacerace-source"] == "daemon"
    checks.append("headers: Bearer, Accept-Encoding gzip, X-Spacerace-Source daemon")

    # GET retry on 429 then 502 with the exact backoff
    reset()
    co.get_script[:] = [429, 502]
    assert c.whoami()["company_id"] == "co_test"
    assert co.gets["/v1/company/whoami"] == 3 and sleeps == [0.35, 0.8], (co.gets, sleeps)
    checks.append("GET retries 429/502 with 0.35 s, 0.8 s backoff")

    # Retry-After honoured
    reset()
    co.retry_after = "3"
    co.get_script[:] = [429]
    c.macro()
    assert sleeps == [3.0], sleeps
    checks.append("Retry-After: 3 honoured over the 0.35 s step")

    # GET connection reset retried; exhaustion raises after 4 attempts with 3 sleeps
    reset()
    co.get_script[:] = ["reset"]
    c.rfps()
    assert co.gets["/v1/rfps"] == 2 and sleeps == [0.35]
    reset()
    co.get_script[:] = [503, 503, 503, 503]
    e = expect(ApiError, c.leaderboard)
    assert e.status == 503 and co.gets["/v1/leaderboard"] == 4 and sleeps == [0.35, 0.8, 1.6]
    checks.append("GET connection reset retried; 4x 503 gives up after 0.35/0.8/1.6")

    # actions without a key are refused before any network I/O
    reset()
    expect(ValueError, lambda: c.post_actions([A.draw_credit(1000)], ""))
    expect(ValueError, lambda: c.post_actions([A.draw_credit(1000)], None))
    assert co.posts.get("/v1/company/actions", 0) == 0
    checks.append("post_actions refuses to send without idempotency_key (0 POSTs)")

    # keyed batch: 503 then reset then success -> retried; same key again -> deduplicated
    reset()
    co.post_script[:] = [503, "reset"]
    r = c.post_actions([A.spot_trade("earth", "lox", 10)], "t-buy-lox-1")
    assert r.queued == 1 and not r.deduplicated and co.posts["/v1/company/actions"] == 3 and sleeps == [0.35, 0.8]
    r2 = c.post_actions([A.spot_trade("earth", "lox", 10)], "t-buy-lox-1")
    assert r2.deduplicated and r2.queued == 0 and len(co.pending) == 1
    checks.append("keyed actions retried on 503 + reset; re-send with same key -> queued 0, deduplicated")

    # keyed batch accepted but every response lost -> AmbiguousSubmit; resend dedups, no double queue
    reset()
    co.pending.clear()
    co.post_script[:] = ["reset_after_accept", "reset", "reset", "reset"]
    expect(AmbiguousSubmit, lambda: c.post_actions([A.draw_credit(5000)], "t-credit-1"))
    assert co.posts["/v1/company/actions"] == 4 and len(co.pending) == 1
    r3 = c.post_actions([A.draw_credit(5000)], "t-credit-1")
    assert r3.deduplicated and len(co.pending) == 1
    checks.append("keyed batch with all responses lost -> AmbiguousSubmit; same-key resend deduplicated (1 queued)")

    # keyless: never retried
    reset()
    co.post_script[:] = [503]
    e = expect(ApiError, lambda: c.post_actions_unkeyed([A.draw_credit(1)]))
    assert e.status == 503 and co.posts["/v1/company/actions"] == 1 and sleeps == []
    reset()
    co.post_script[:] = ["reset"]
    expect(AmbiguousSubmit, lambda: c.post_actions_unkeyed([A.draw_credit(1)]))
    assert co.posts["/v1/company/actions"] == 1 and sleeps == []
    checks.append("keyless actions: 1 attempt on 503 (ApiError) and on reset (AmbiguousSubmit)")

    # test stand: never retried
    for d, exc in ((503, ApiError), (429, ApiError), ("reset", AmbiguousSubmit), (502, AmbiguousSubmit)):
        reset()
        co.post_script[:] = [d]
        expect(exc, lambda: c.test_stand_flight({"blueprint_id": "bp_starter_lifter_mk1", "phase": "ascent"}))
        assert co.posts["/v1/company/test-stand/flight"] == 1 and sleeps == [], (d, co.posts, sleeps)
    reset()
    co.post_script[:] = ["reset"]
    expect(AmbiguousSubmit, lambda: c.test_stand_autonomy({"code": "def step_site(t, m):\n    return {}"}))
    assert co.posts["/v1/company/test-stand/autonomy"] == 1
    checks.append("test-stand posts: exactly 1 attempt on 503/429/502/reset; reset/502 -> AmbiguousSubmit")

    # safety rails
    ro = SpaceRaceClient(f"http://127.0.0.1:{PORT}", "sr-test", sleep=sleeps.append)
    reset()
    expect(WritesDisabled, lambda: ro.post_actions([A.draw_credit(1)], "k"))
    expect(WritesDisabled, lambda: ro.test_stand_flight({}))
    expect(MeteredRefused, lambda: ro.get("/v1/company/telemetry"))
    expect(MeteredRefused, lambda: ro.get("/v1/company/state"))
    assert not co.posts
    checks.append("read-only client refuses POSTs; metered telemetry/state GETs refused")

    # schema validation
    expect(A.SchemaError, lambda: A.build("spot_trade", node_id="earth", commodity="lox", delta_tonnes=1, price=3))
    expect(A.SchemaError, lambda: A.build("refuel_assembly", assembly_id="a", lox_t=3))
    expect(A.SchemaError, lambda: A.spot_trade("earth", "lox", 500.1))
    expect(A.SchemaError, lambda: A.spot_trade("earth", "unobtainium", 1))
    expect(A.SchemaError, lambda: A.build("no_such_action"))
    expect(A.SchemaError, lambda: A.launch_transit("asm", "leo_return"))
    expect(A.SchemaError, lambda: A.launch_transit("asm", "leo_return", launch_azimuth_deg=90, tof_hours=3))
    expect(A.SchemaError, lambda: A.bind_flight_software("asm", "coast", "gnc-1"))
    assert [t["delta_tonnes"] for t in A.split_spot_buys("earth", "lox", 1100)] == [500.0, 500.0, 100.0]
    assert A.send_comms("hi", "there")["recipient_id"] is None
    assert A.launch_transit("asm", "leo_return", launch_azimuth_deg=90.0) == {
        "kind": "launch_transit", "assembly_id": "asm", "destination_node": "leo_return", "launch_azimuth_deg": 90.0}
    assert "tof_hours" in A.launch_transit("asm", "llo_depot", tof_hours=72.0)
    assert A.idem_key("first_orbit-buy-lox-1", "a1") == "first_orbit-buy-lox-1-a1"
    built = [A.refuel_assembly("asm", lox_tonnes=1, lch4_tonnes=1, lh2_tonnes=1),
             A.upload_flight_software("x", "ascent", "def step(telem, mem):\n    return {}\n"),
             A.draw_credit(1), A.repay_credit(1), A.post_market_order("llo_depot", "lox", "sell", 1200, 5),
             A.cancel_market_order("ord-1"), A.submit_rfp_bid("rfp-1", 1e6), A.set_policy("asm", enabled=True),
             A.build_assembly("bp_starter_lifter_mk1", "earth_spaceport_america"),
             A.design_parametric_vehicle("V", [{"name": "S1", "propellant": "methalox", "propellant_mass_t": 400,
                                                "engine_count": 9, "thrust_per_engine_kn": 1000,
                                                "nozzle_expansion_ratio": 20, "reusable": False}]),
             A.build("scan_surface_swathe", assembly_id="a", body_id="moon", center_lat_deg=0, center_lon_deg=0)]
    reset()
    assert c.post_actions(built, "t-all-builders").queued == len(built)
    reset()
    e = expect(ApiError, lambda: c.post_actions([{"kind": "draw_credit", "amount": 1, "bogus": 1}], "t-bad"))
    assert e.status == 400 and co.posts["/v1/company/actions"] == 1
    checks.append(f"schema: unknown fields/kinds/enums rejected locally; {len(built)} builders accepted by mock; "
                  f"mock 400 on unknown field, not retried")

    srv.shutdown()
    for ch in checks:
        print("PASS", ch)


if __name__ == "__main__":
    main()
