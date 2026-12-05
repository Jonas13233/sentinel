import http.client
import json
import threading
import time
import unittest
from http.server import ThreadingHTTPServer

from live_service import Bench, LiveHandler


class WireDouble:
    def __init__(self):
        self.started = threading.Event()
        self.stopped = threading.Event()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        pass

    def discover(self, cancel):
        return {1: 23, 2: 23, 3: 21}

    def confirm_isolated_bench(self):
        pass

    def pulse(self, seconds, cancel, notify):
        self.started.set()
        for _ in range(500):
            if cancel():
                break
            time.sleep(.002)
        self.stopped.set()


class LiveTest(unittest.TestCase):
    def test_program_mapping_and_job_dispatch(self):
        from runtime import compile_bench_program
        for text in ("", "S2.Q1 := TRUE;", "S3.Q0 := TRUE;", "S2.Q0 := S2.I0;",
                     "S2.Q0 := S3.I2;", "S2.Q0 := TRUE; S2.Q0 := FALSE;"):
            with self.assertRaises(ValueError):
                compile_bench_program(text)
        program = "S2.Q0 := S3.I0 XOR S3.I1;"
        wire = WireDouble()
        def execute(evaluate, cancel, notify):
            wire.results = [evaluate(i) for i in range(4)]
            wire.pulse(None, cancel, notify)
        wire.run_program = execute
        bench = Bench(lambda: wire)
        self.addCleanup(bench.close)
        for _ in range(100):
            if bench.state()["enabled"]: break
            time.sleep(.005)
        ticket = bench.state()["ticket"]
        with self.assertRaises(ValueError):
            bench.program(program, ticket, False)
        with self.assertRaises(RuntimeError):
            bench.program(program, "stale", True)
        bench.program(program, ticket, True)
        self.assertTrue(wire.started.wait(1))
        self.assertEqual(wire.results, [False, True, True, False])
        self.assertEqual(bench.state()["busy"], "program")
        bench.stop()
        self.assertTrue(wire.stopped.wait(1))

    def test_api_and_single_owner(self):
        wire = WireDouble()
        bench = Bench(lambda: wire)
        self.addCleanup(bench.close)
        with ThreadingHTTPServer(("127.0.0.1", 0), LiveHandler) as server:
            server.bench = bench
            t = threading.Thread(target=server.serve_forever)
            t.start()
            def post(endpoint, data, **headers):
                conn = http.client.HTTPConnection(*server.server_address, timeout=1)
                try:
                    conn.request("POST", "/api/live/" + endpoint, json.dumps(data),
                                 {"Content-Type": "application/json", **headers})
                    r = conn.getresponse()
                    r.read()
                    return r.status
                finally:
                    conn.close()
            try:
                for _ in range(50):
                    if bench.state()["enabled"]: break
                    time.sleep(.01)
                self.assertTrue(bench.state()["enabled"])
                self.assertFalse(wire.started.is_set())
                good = {"Origin": "https://%s:%s" % server.server_address}
                conn = http.client.HTTPConnection(*server.server_address, timeout=1)
                try:
                    conn.request("GET", "/")
                    page = conn.getresponse()
                    self.assertEqual(page.status, 200)
                    self.assertEqual(page.getheader("Referrer-Policy"), "same-origin")
                    page.read()
                finally:
                    conn.close()
                self.assertEqual(post("pulse", {"seconds": 1}, Origin="null"), 403)
                self.assertEqual(post("pulse", {"seconds": 1}), 403)
                self.assertEqual(post("pulse", {"seconds": 1}, Origin="http://foreign"), 403)
                for data in ({"seconds": 10}, {"seconds": True}, {"address": 3, "seconds": 1}):
                    self.assertEqual(post("pulse", data, **good), 400)
                self.assertFalse(wire.started.is_set())
                data = {"seconds": 1, "confirmed": True, "ticket": bench.state()["ticket"]}
                self.assertEqual(post("stop", {}), 202)
                self.assertEqual(post("pulse", data, **good), 409)
                data["ticket"] = bench.state()["ticket"]
                self.assertEqual(post("pulse", data, **good), 202)
                self.assertTrue(wire.started.wait(1))
                self.assertEqual(post("pulse", data, **good), 409)
                self.assertEqual(post("stop", {}), 202)
                self.assertTrue(wire.stopped.wait(1))
            finally:
                server.shutdown()
                t.join()
