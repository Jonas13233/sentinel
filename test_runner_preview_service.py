"""HTTP contract for the simulator's offline runner preview, entirely in memory."""

import builtins
from contextlib import ExitStack
from http.client import parse_headers
import io
import json
import os
from pathlib import Path
import socket
import subprocess
import unittest
from unittest.mock import patch

import dp_runner
from live_service import LiveHandler
from project_store import build_runtime
import runner_preview
from test_engineering import MemoryHandler


ROUTE = "/api/runner-preview"
HOST = "192.0.2.1:8080"
MAX_BYTES = 1024 * 1024
EXAMPLE = Path(__file__).with_name("examples") / "et200l-runner.map.json"
EXPECTED = {
    "target": {"version": 1, "addresses": [5, 9], "program": "S9.Q5 := S9.I3;\n"},
    "channels": [
        {"symbol": "Start", "source": "S5.I0", "target": "S9.I3"},
        {"symbol": "Lampe", "source": "S5.Q0", "target": "S9.Q5"},
    ],
    "starts_on": [],
    "multi_station": True,
}


def encoded(document):
    return json.dumps(document, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


class MemoryLiveHandler(LiveHandler):
    # Use the same memory transport, but dispatch through the real live service.
    setup = MemoryHandler.setup
    finish = MemoryHandler.finish
    log_message = MemoryHandler.log_message


class GuardedServer:
    def __init__(self, address, **state):
        self.__dict__.update(server_address=(address, 8080), server_port=8080, **state)

    def __getattribute__(self, name):
        if name not in {"server_address", "server_port", "__dict__"}:
            raise AssertionError(f"Unexpected server access: {name}")
        return object.__getattribute__(self, name)

    def __setattr__(self, name, value):
        raise AssertionError(f"Unexpected server mutation: {name}")

    def __delattr__(self, name):
        raise AssertionError(f"Unexpected server mutation: {name}")


class RunnerPreviewServiceTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Read only the checked-in fixture, before any request is dispatched.
        cls.raw = EXAMPLE.read_bytes()

    def request(self, *, status, raw=None, path=ROUTE, method="POST", headers=None,
                extra_headers=(), address="192.0.2.1", server_state=None,
                handler_type=MemoryHandler, consumed=None, diagnostic=False):
        body = self.raw if raw is None else raw
        fields = {"Host": HOST, "Connection": "close", "Content-Type": "application/json",
                  "Content-Length": str(len(body)), **(headers or {})}
        head = (f"{method} {path} HTTP/1.1\r\n"
                + "".join(f"{key}: {value}\r\n" for key, value in (*fields.items(), *extra_headers)
                          if value is not None) + "\r\n").encode("utf-8")
        server = GuardedServer(address, **(server_state or {}))
        before = vars(server).copy()
        with ExitStack() as stack:
            for module, names in (
                (builtins, ("open",)), (io, ("open",)),
                (os, ("open", "stat", "unlink", "replace")),
                (socket, ("socket",)), (subprocess, ("Popen",)),
                (dp_runner, ("DPBus", "run")),
            ):
                for name in names:
                    stack.enter_context(patch.object(module, name, side_effect=AssertionError(
                        f"Unexpected I/O: {module.__name__}.{name}")))
            handler = handler_type(head + body, ("192.0.2.2", 10000), server)
        self.assertEqual(vars(server), before)
        if consumed is not None:
            self.assertEqual(handler.rfile.tell() - len(head), consumed)
        with handler.wfile as stream:
            stream.seek(0)
            line = stream.readline()
            self.assertTrue(line.startswith(b"HTTP/"), line)
            code = int(line.split()[1])
            self.assertIn(code, status if isinstance(status, tuple) else (status,), line)
            response_headers = parse_headers(stream)
            self.assertEqual(response_headers["Content-Type"], "application/json; charset=utf-8")
            self.assertEqual(response_headers["Cache-Control"], "no-store")
            response_body = stream.read()
            self.assertEqual(int(response_headers["Content-Length"]), len(response_body))
        value = json.loads(response_body)
        if code != 200:
            self.assertIsInstance(value, dict)
            self.assertIn(set(value), ({"error"}, {"error", "diagnostic"}) if diagnostic else ({"error"},))
            self.assertIsInstance(value["error"], str)
            self.assertTrue(value["error"].strip())
        return value

    def test_example_and_exact_utf8_document(self):
        self.assertEqual(self.request(status=200, consumed=len(self.raw)), EXPECTED)
        document = json.loads(self.raw)
        document["plan"]["stations"].pop(0)
        document["project"]["program"] = "(* Prüfung *)\r\nLampe := TRUE;"
        del document["links"][0]
        raw = b" \r\n" + encoded(document) + b"\t\n"
        expected = runner_preview.preview(raw)
        with patch.object(runner_preview, "parse_project_json", wraps=runner_preview.parse_project_json) as parse:
            self.assertEqual(self.request(status=200, raw=raw, consumed=len(raw)), expected)
        parse.assert_called_once_with(raw.decode("utf-8"))
        self.assertEqual(expected["starts_on"], ["S9.Q5"])
        self.assertIs(expected["multi_station"], False)

    def test_only_exact_post_on_simulator(self):
        self.request(status=404, method="GET", raw=b"", consumed=0)
        for path in (ROUTE + "?", ROUTE + "?format=json"):
            with self.subTest(path=path):
                self.request(status=400, path=path, consumed=0)
        for path in (ROUTE + "/", ROUTE + "-extra", "/api/Runner-Preview",
                     "/api/runner%2Dpreview", "/" + ROUTE,
                     "http://" + HOST + ROUTE):
            with self.subTest(path=path):
                self.request(status=(400, 404), path=path, consumed=0)
        for method in ("GET", "POST"):
            with self.subTest(service="live", method=method):
                self.request(status=404, method=method, handler_type=MemoryLiveHandler,
                             headers={"Origin": "https://" + HOST}, consumed=0)

    def test_host_and_origin_follow_simulator_local_policy(self):
        self.assertEqual(self.request(status=200, headers={"Origin": "http://" + HOST}), EXPECTED)
        self.assertEqual(self.request(status=200, address="127.0.0.1",
                                      headers={"Host": "localhost:8080", "Origin": "http://localhost:8080"}),
                         EXPECTED)
        for headers in ({"Host": None}, {"Host": "localhost:8080"}, {"Host": "192.0.2.1"},
                        {"Host": "192.0.2.1:8081"}, {"Origin": "null"},
                        {"Origin": "https://" + HOST}, {"Origin": "http://192.0.2.2:8080"}):
            with self.subTest(headers=headers):
                self.request(status=403, headers=headers, consumed=0)

    def test_size_limits_and_incomplete_body(self):
        self.assertEqual(self.request(status=200, headers={"Content-Length": str(len(self.raw)).zfill(8)}), EXPECTED)
        padded = self.raw.ljust(MAX_BYTES, b" ")
        self.assertEqual(self.request(status=200, raw=padded, consumed=MAX_BYTES), EXPECTED)
        self.request(status=400, raw=padded + b" ", consumed=0)
        self.request(status=400, raw=b"", consumed=0)
        self.request(status=400, raw=b"{", consumed=1)
        self.request(status=400, headers={"Content-Length": str(len(self.raw) + 1)}, consumed=len(self.raw))

    def test_invalid_framing_is_rejected_before_body_read(self):
        length = str(len(self.raw))
        for value in (None, "", "+" + length, "-1", length + ", " + length, length + ".0", "１"):
            with self.subTest(length=value):
                self.request(status=400, headers={"Content-Length": value}, consumed=0)
        for second in (length, str(len(self.raw) + 1)):
            with self.subTest(duplicate_length=second):
                self.request(status=400, extra_headers=(("content-length", second),), consumed=0)
        for value in ("chunked", "identity", ""):
            with self.subTest(transfer_encoding=value):
                self.request(status=400, headers={"Transfer-Encoding": value}, consumed=0)
        for value in (None, "text/plain", "application/json; charset=utf-16", "multipart/form-data"):
            with self.subTest(content_type=value):
                self.request(status=400, headers={"Content-Type": value}, consumed=0)

    def test_requires_an_unwrapped_utf8_json_document(self):
        for raw in (b"{", b"[]", b"{}", b"\xff", self.raw.decode("utf-8").encode("utf-16"),
                    self.raw + b"{}", encoded(self.raw.decode("utf-8")),
                    encoded({"document": json.loads(self.raw)}),
                    self.raw.replace(b'"version": 1,', b'"version": 1, "version": 1,', 1)):
            with self.subTest(prefix=raw[:48]):
                self.request(status=400, raw=raw)

    def test_invalid_mapping_and_combined_errors_never_return_partial_target(self):
        links = json.loads(self.raw)["links"]
        for path, value, diagnostic in (
            (("plan", "stations", 1, "address"), 5, False),
            (("links", 0, "stationId"), 99, False),
            (("links", 0, "port"), "Q", False),
            (("links",), links[:1], False),
            (("links",), [*links, links[0]], False),
            (("project", "program"), "Lampe := ;", True),
        ):
            with self.subTest(path=path):
                doc = json.loads(self.raw)
                parent = doc
                for key in path[:-1]:
                    parent = parent[key]
                parent[path[-1]] = value
                error = self.request(status=400, raw=encoded(doc), diagnostic=diagnostic)
                if "diagnostic" in error:
                    self.assertEqual(error["diagnostic"]["field"], "program")
                    self.assertEqual(error["diagnostic"]["line"], 1)
                    self.assertGreater(error["diagnostic"]["column"], 0)
        doc = json.loads(self.raw)
        doc["links"][1]["stationId"] = 999
        doc["project"]["program"] = "Lampe := ;"
        self.request(status=400, raw=encoded(doc), diagnostic=True)
        doc["plan"]["master"] = 99
        self.request(status=400, raw=encoded(doc))

    def test_running_simulator_is_not_read_locked_or_changed(self):
        runtime = build_runtime({"addresses": [42], "program": "S42.Q7 := S42.I1;"})
        runtime.set_mode("RUN")
        runtime.set_input(42, 1, True)
        runtime.tick()
        before = runtime.state()
        self.assertEqual(before["mode"], "RUN")
        self.assertEqual(before["stations"][0]["outputs"], 1 << 7)
        state = {"runtime": runtime, "lock": object(), "project": object(),
                 "hardware_status": object(), "run_epoch": "memory-only"}
        self.assertEqual(self.request(status=200, server_state=state), EXPECTED)
        self.assertEqual(runtime.state(), before)
        self.request(status=400, raw=b"{}", server_state=state)
        self.assertEqual(runtime.state(), before)


if __name__ == "__main__":
    unittest.main()
