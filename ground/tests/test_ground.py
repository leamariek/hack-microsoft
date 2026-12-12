import json
import os
import sys
import tempfile
import threading
import unittest
import urllib.request
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import daemon as daemon_mod  # noqa: E402
import mission as M  # noqa: E402
import runner as R  # noqa: E402
import status as S  # noqa: E402
from client import ApiError, BlockedCall, Client, idempotency_key  # noqa: E402
from sim import Sim, mission  # noqa: E402


def mk(sim, m, state=None, **kw):
    state = state or Path(tempfile.mkdtemp()) / "t1.run1.json"
    c = Client("http://x", "sr-SECRET", transport=sim.transport, sleep=lambda s: None)
    return R.Runner(m, c, sim.db, state, sleep=sim.sleep, **kw), state


class ClientTests(unittest.TestCase):
    def test_metered_endpoints_blocked(self):
        c = Client("http://x", "sr-SECRET", transport=lambda *a: (200, {}))
        for p in ("/v1/company/telemetry", "/v1/company/state", "/v1/company/test-stand/flight"):
            with self.assertRaises(BlockedCall):
                c._request("GET", p)

    def test_429_retried_with_same_key_then_ok(self):
        calls = []

        def t(method, url, h, body):
            calls.append(json.loads(body)["idempotency_key"])
            return (429, {"retry_after_seconds": 1}) if len(calls) < 3 else (200, {"ok": True, "queued": 1})
        c = Client("http://x", "sr-S", transport=t, sleep=lambda s: None)
        c.send_actions([{"kind": "send_comms", "topic": "a", "body": "b"}], "k1")
        self.assertEqual(calls, ["k1"] * 3)


    def test_key_deterministic_and_token_hidden(self):
        self.assertEqual(idempotency_key("m", 1, "s", "a0"), idempotency_key("m", 1, "s", "a0"))
        self.assertNotEqual(idempotency_key("m", 1, "s", "a0"), idempotency_key("m", 2, "s", "a0"))
        self.assertNotIn("sr-SECRET", repr(Client("http://x", "sr-SECRET")))


if __name__ == "__main__":
    unittest.main()
