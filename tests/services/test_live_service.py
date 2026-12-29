"""Offline-Tests der Live-Routen und Bench-Aufträge mit synthetischem Bus."""

import io
import json
import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from sentinel.services.live_access import Principal
from live_service import Bench, LiveHandler
from tests.monitoring.test_program_status import LEAD_ACCESS


class AuthorizedMemoryHandler(LiveHandler):
    def setup(self):
        self.rfile = io.BytesIO(self.request)
        self.wfile = io.BytesIO()
        self.connection = Mock(spec_set=["settimeout"])

    def finish(self):
        pass

    def log_message(self, format, *args):
        pass

    def _principal(self):
        return Principal("Test", "Leitung")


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

    def run_program(self, evaluate, cancel, notify, record, *, record_ack_time=False, ended=None):
        self.results = [evaluate(i) for i in range(4)]
        self.started.set()
        for _ in range(500):
            if cancel():
                break
            time.sleep(.002)
        self.stopped.set()


class LiveTest(unittest.TestCase):
    def test_reset_requires_new_ticket_and_verified_idle_inputs(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        with TemporaryDirectory() as tmp:
            marker = Path(tmp)/"live.lockout"
            marker.write_text("Fehler")
            wire = WireDouble()
            def unready(cancel):
                raise RuntimeError("Schalter EIN")
            wire.verify_reset = unready
            bench = Bench(lambda: wire, lockfile=marker)
            def wait_for(key):
                for _ in range(100):
                    if bench.state()[key]: return
                    time.sleep(.005)
                self.fail(key)
            try:
                wait_for("can_reset")
                ticket = bench.state()["ticket"]
                with self.assertRaises(ValueError):
                    bench.reset(ticket, False)
                bench.reset(ticket, True)
                wait_for("can_reset")
                self.assertTrue(marker.exists())
                self.assertIn("Schalter EIN", bench.state()["message"])
                with self.assertRaises(RuntimeError):
                    bench.reset(ticket, True)
                wire.verify_reset = lambda cancel: None
                bench.reset(bench.state()["ticket"], True)
                wait_for("enabled")
                self.assertFalse(marker.exists())
                self.assertFalse(wire.started.is_set())
            finally:
                bench.close()

    def test_restart_preserves_existing_lockout(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        with TemporaryDirectory() as tmp:
            marker = Path(tmp)/"live.lockout"
            marker.write_text("Wiedereinschalten zu schnell.")
            wire = WireDouble()
            bench = Bench(lambda: wire, lockfile=marker)
            try:
                self.assertIn("Wiedereinschalten", bench.state()["message"])
                with self.assertRaises(RuntimeError):
                    bench.program("S2.Q0 := TRUE;", bench.state()["ticket"], True)
                self.assertFalse(wire.started.is_set())
            finally:
                bench.close()
            self.assertTrue(marker.exists())

    def test_program_mapping_and_job_dispatch(self):
        from runtime import compile_bench_program
        for text in ("", "S2.Q1 := TRUE;", "S3.Q0 := TRUE;", "S2.Q0 := S2.I0;",
                     "S2.Q0 := S3.I2;", "S2.Q0 := TRUE; S2.Q0 := FALSE;"):
            with self.assertRaises(ValueError):
                compile_bench_program(text)
        program = "S2.Q0 := S3.I0 XOR S3.I1;"
        wire = WireDouble()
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

        # Echter Handler und echte Antwort-Header, ausschließlich über Speicherstreams.
        server = SimpleNamespace(bench=bench, server_address=("sentinel.test", 8443))
        host = "%s:%s" % server.server_address
        good = {"Origin": f"https://{host}"}

        def request(path, data=None, **headers):
            fields = {"Host": host, **headers}
            method = "GET" if data is None else "POST"
            body = b"" if data is None else json.dumps(data).encode("utf-8")
            if data is not None:
                fields.update({"Content-Type": "application/json", "Content-Length": str(len(body))})
            head = f"{method} {path} HTTP/1.1\r\n" + "".join(f"{k}: {v}\r\n" for k, v in fields.items())
            handler = AuthorizedMemoryHandler(head.encode("ascii") + b"\r\n" + body,
                                              ("192.0.2.2", 10000), server)
            response_head, _, response_body = handler.wfile.getvalue().partition(b"\r\n\r\n")
            status, *lines = response_head.decode("iso-8859-1").split("\r\n")
            return int(status.split()[1]), dict(line.split(": ", 1) for line in lines), response_body

        def post(endpoint, data, **headers):
            return request("/api/live/" + endpoint, data, **headers)[0]

        def get_ticket():
            status, _, body = request("/api/live")
            self.assertEqual(status, 200)
            return json.loads(body)["ticket"]

        for _ in range(50):
            if bench.state()["enabled"]:
                break
            time.sleep(.01)
        self.assertTrue(bench.state()["enabled"])
        self.assertFalse(wire.started.is_set())
        status, headers, _ = request("/")
        self.assertEqual(status, 200)
        self.assertEqual(headers.get("Referrer-Policy"), "same-origin")
        self.assertEqual(post("program", {"seconds": 1}, Origin="null"), 403)
        self.assertEqual(post("program", {"seconds": 1}), 403)
        self.assertEqual(post("program", {"seconds": 1}, Origin="http://foreign"), 403)
        for data in ({"seconds": 10}, {"seconds": True}, {"address": 3, "seconds": 1}):
            self.assertEqual(post("program", data, **good), 400)
        self.assertEqual(post("pulse", {}, **good), 404)

        source = "S2.Q0 := S3.I0;"
        ticket = get_ticket()
        start = {"source": source, "confirmed": True, "ticket": ticket}
        self.assertEqual(post("program", start, **good), 400)  # Altclient ohne installed_id
        self.assertEqual(post("program", {**start, "installed_id": "0" * 32}, **good), 409)
        self.assertFalse(wire.started.is_set())
        status, _, body = request("/api/live/install", {
            "project": {"version": 1, "addresses": [2, 3], "program": source},
            "expected_id": None, "ticket": ticket, "confirmed": True,
        }, **good)
        self.assertEqual(status, 200)
        installed = json.loads(body)
        self.assertFalse(wire.started.is_set())
        data = {**start, "installed_id": installed["id"], "ticket": get_ticket()}
        self.assertEqual(post("stop", {}), 202)
        self.assertEqual(post("program", data, **good), 409)
        data["ticket"] = get_ticket()
        self.assertEqual(post("program", data, **good), 202)
        self.assertTrue(wire.started.wait(1))
        rev = bench.state()["edge_revision"]
        edge = threading.Timer(.05, bench.record, args=(.12, 42.5, (True, True, False, False), .121, .141))
        edge.start()
        try:
            status, _, body = request(f"/api/live/wait?after={rev}")
            self.assertEqual(status, 200)
            result = json.loads(body)
            self.assertEqual(result["access"], LEAD_ACCESS)
            self.assertEqual(result["installed"], installed)
            self.assertEqual(result["edge_revision"], rev + 1)
            self.assertEqual(result["edges"], [[120, 1, 1, 0, 0, 121, 141]])
            self.assertEqual(result["peak_ms"], 42.5)
            self.assertIn("S3.I1 Rückmeldung=0", result["message"])
        finally:
            edge.join()
        self.assertEqual(post("program", data, **good), 409)
        self.assertEqual(post("program", {**data, "ticket": get_ticket()}, **good), 409)
        self.assertEqual(post("stop", {}), 202)
        self.assertTrue(wire.stopped.wait(1))
