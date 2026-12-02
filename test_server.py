import http.client
import json
import threading
import time
import unittest

from server import Simulator


class SimulatorHTTPTest(unittest.TestCase):
    def setUp(self):
        self.server = Simulator(0)
        thread = threading.Thread(target=self.server.serve_forever,
                                  kwargs={"poll_interval": 0.02})
        thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(self.server.shutdown)

    def req(self, path, data=None, headers=None):
        c = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=2)
        try:
            c.request("POST" if data is not None else "GET", path,
                      json.dumps(data) if data is not None else None,
                      {"Content-Type": "application/json", **(headers or {})})
            r = c.getresponse()
            body = r.read()
            return r.status, (json.loads(body) if path.startswith("/api/") else body)
        finally:
            c.close()

    def test_browser_assets(self):
        for path in ("/", "/app.js", "/style.css"):
            status, body = self.req(path)
            self.assertEqual(status, 200)
            self.assertTrue(body.strip())
        self.assertEqual(self.req("/../server.py")[0], 404)

    def test_cycle_without_browser_and_stop(self):
        original = self.req("/api/state")[1]["program"]
        status, state = self.req("/api/program", {"program": "S6.Q15 := S5.I0;", "expected": original})
        self.assertEqual(status, 200, state)
        self.assertEqual(self.req("/api/program", {"program": "", "expected": original})[0], 409)
        self.assertEqual(self.req("/api/input", {"address": 5, "bit": 0, "value": True})[0], 200)
        self.assertEqual(self.req("/api/mode", {"mode": "RUN"})[0], 200)
        deadline = time.monotonic() + 1
        while True:
            state = self.req("/api/state")[1]
            outs = {s["address"]: s["outputs"] for s in state["stations"]}
            if outs == {5: 0, 6: 32768} or time.monotonic() >= deadline:
                break
            time.sleep(.02)
        self.assertEqual(outs, {5: 0, 6: 32768})
        status, stopped = self.req("/api/mode", {"mode": "STOP"})
        self.assertEqual(status, 200)
        self.assertFalse(any(s["outputs"] for s in stopped["stations"]))

    def test_refuse_foreign_and_invalid_requests(self):
        self.assertEqual(self.req("/api/mode", {"mode": "RUN"},
                                  {"Origin": "http://example.invalid"})[0], 403)
        self.assertEqual(self.req("/api/mode", {"mode": "RUN", "extra": 0})[0], 400)
        self.assertEqual(self.req("/api/state")[1]["mode"], "STOP")
