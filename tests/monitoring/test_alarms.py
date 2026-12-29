"""Simulator-Alarmvertrag mit echten Scans, ohne Socket, Thread oder Projektdatei."""

import io
import json
import unittest
from contextlib import redirect_stderr
from http.client import parse_headers
from http.server import ThreadingHTTPServer
from itertools import count
from unittest.mock import Mock, call, patch

from sentinel.monitoring.alarm_store import AlarmStore
from sentinel.monitoring.event_store import EventStore
from sentinel.projects.project_store import project_of
from runtime import Runtime
from server import Handler, Simulator, main


STATE = "/api/state"
ACK = "/api/alarms/ack"
EVENTS = "/api/events"
TRACE = "/api/trace?address=5"
LOCAL = "127.0.0.1"
HOST = LOCAL + ":8080"
ORIGIN = "http://" + HOST
UTC = 1798000000123
MAX_SEQ = (1 << 53) - 1
FAULT_DETAIL = "Synthetische Alarmprobe /kein/echter/pfad"


class MemoryHandler(Handler):
    def setup(self):
        self.rfile = io.BytesIO(self.request)
        self.wfile = io.BytesIO()
        self.connection = Mock()
        self.send_locks = []

    def send(self, *args, **kwargs):
        self.send_locks.append(self.server.lock.locked())
        return super().send(*args, **kwargs)

    def finish(self):
        pass

    def log_message(self, format, *args):
        pass


class AlarmIntegrationTest(unittest.TestCase):
    def setUp(self):
        self.scan_clock = Mock(side_effect=count(1_000_000, 50_000_000))
        self.alarm_clock = Mock(side_effect=count(UTC))
        self.runtime = Runtime((5,), clock_ns=self.scan_clock)
        self.runtime.set_program("S5.Q15 := S5.I15;")
        for mock in (patch("socket.socket", side_effect=AssertionError("Socket verboten")),
                     patch.object(ThreadingHTTPServer, "server_close"),
                     patch("server.load_project", return_value=self.runtime)):
            mock.start()
            self.addCleanup(mock.stop)
        save = patch("server.save_project")
        self.save = save.start()
        self.addCleanup(save.stop)

    def start(self, enabled=True):
        def memory_only(server, address, handler):
            self.assertIs(handler, Handler)
            server.server_address = address
            server.server_port = address[1]

        with patch.object(ThreadingHTTPServer, "__init__", autospec=True, side_effect=memory_only), \
             patch("server.threading.Thread") as thread:
            thread.return_value.ident = None
            self.server = Simulator(local_alarms=True) if enabled else Simulator()
        self.addCleanup(self.server.server_close)
        self.assertIs(self.server.local_alarms, enabled)
        return self.server

    def start_with_clock(self):
        self.start()
        self.assertIsInstance(self.server.alarms, AlarmStore)
        with self.server.lock:
            self.server.alarms = AlarmStore(clock_ms=self.alarm_clock)

    def api(self, path, *, status=200, method="GET", data=None, body=None, headers=None,
            extra_headers=(), client=LOCAL):
        if data is not None:
            body = json.dumps(data).encode("utf-8")
        if body is not None:
            method = "POST"
        fields = {"Host": HOST, "Connection": "close"}
        if method == "POST":
            body = b"" if body is None else body
            fields.update({"Content-Type": "application/json", "Content-Length": str(len(body))})
        fields.update(headers or {})
        parts = [f"{method} {path} HTTP/1.1"]
        parts.extend(f"{key}: {value}" for key, value in list(fields.items()) + list(extra_headers)
                     if value is not None)
        wire = ("\r\n".join(parts) + "\r\n\r\n").encode("ascii") + (body or b"")
        handler = MemoryHandler(wire, (client, 10000), self.server)
        self.assertEqual(handler.send_locks, [False])
        with handler.wfile as stream:
            stream.seek(0)
            code = int(stream.readline().split()[1])
            response_headers = parse_headers(stream)
            self.assertEqual(response_headers["Content-Type"], "application/json; charset=utf-8")
            self.assertEqual(response_headers["Cache-Control"], "no-store")
            response = json.loads(stream.read(int(response_headers["Content-Length"])))
            self.assertEqual(stream.read(), b"")
        self.assertIn(code, status if isinstance(status, tuple) else (status,), response)
        return response

    def mode(self, mode):
        state = self.api("/api/mode", data={"mode": mode})
        self.assertEqual(state["mode"], mode)
        self.assertNotIn("alarm_status", state)
        return state

    def input_on(self):
        state = self.api("/api/input", data={"address": 5, "bit": 15, "value": True})
        self.assertNotIn("alarm_status", state)

    def cycle(self, ticks=1):
        runtime = self.server.runtime
        with patch.object(self.server._ready, "wait", return_value=True) as ready, \
             patch.object(self.server.done, "wait", side_effect=[False] * ticks + [True]), \
             patch.object(runtime, "tick", wraps=runtime.tick) as tick, \
             patch.object(runtime, "state") as state:
            self.server.cycle()
        ready.assert_called_once_with()
        self.assertEqual(tick.call_count, ticks)
        state.assert_not_called()

    def fault(self):
        runtime = self.server.runtime
        before = runtime.stop_generation
        if runtime.mode == "RUN":
            with patch("runtime._evaluate", side_effect=LookupError(FAULT_DETAIL)):
                self.cycle()
        else:
            with patch.object(runtime, "_clock_ns", return_value=-1) as bad_clock:
                self.cycle()
            bad_clock.assert_called_once_with()
        self.assertEqual(runtime.mode, "STOP")
        self.assertEqual(runtime.stop_generation, before + 1)

    def alarm_state(self):
        return self.api(STATE)["alarm_status"]

    def expect_alarms(self, revision, *rows, discarded=0):
        state = self.alarm_state()
        self.assertRegex(state["project_id"], r"\A[0-9a-f]{32}\Z")
        self.assertEqual(state, {"version": 1, "project_id": state["project_id"], "capacity": 32,
                                 "discarded": discarded, "revision": revision, "alarms": list(rows)})
        for key in ("version", "capacity", "discarded", "revision"):
            self.assertIs(type(state[key]), int)
        for row in state["alarms"]:
            self.assertIs(type(row["seq"]), int)
            self.assertIs(type(row["active"]), bool)
            self.assertIs(type(row["acknowledged"]), bool)
        return state["project_id"]

    @staticmethod
    def row(seq, raised, *, cleared=None, ack=None):
        return {"seq": seq, "kind": "SCAN_ERROR", "active": cleared is None,
                "acknowledged": ack is not None, "raised_ms": raised,
                "cleared_ms": cleared, "ack_ms": ack}

    @staticmethod
    def snapshot(revision, *rows, discarded=0):
        return {"version": 1, "project_id": "a" * 32, "capacity": 32,
                "discarded": discarded, "revision": revision, "alarms": list(rows)}

    def evicted_snapshot(self, revision):
        closed = [self.row(seq, UTC, cleared=UTC) for seq in range(2, 33)]
        return self.snapshot(revision, *closed, self.row(33, UTC), discarded=1)

    def fake_store(self, snapshot, *, after=None, result=True):
        reported = snapshot if after is None else after
        store = Mock(spec=AlarmStore, revision=reported["revision"])
        store.acknowledge.return_value = result
        if after is None:
            store.snapshot.return_value = snapshot
        else:
            store.snapshot.side_effect = (snapshot, after)
        with self.server.lock:
            self.server.alarms = store
        return store

    def ack(self, project_id, seq, *, status=200, revision=None):
        response = self.api(ACK, data={"project_id": project_id, "seq": seq},
                            headers={"Origin": ORIGIN}, status=status)
        if status == 200:
            self.assertEqual(response, {"project_id": project_id, "seq": seq,
                                        "acknowledged": True, "revision": revision})
            self.assertIs(response["acknowledged"], True)
            self.assertIs(type(response["seq"]), int)
            self.assertIs(type(response["revision"]), int)
        else:
            self.assertEqual(set(response), {"error"})
        return response

    def outside_alarm(self):
        state = self.api(STATE)
        state.pop("alarm_status")
        return (state, self.server.runtime.stop_generation, project_of(self.server.runtime),
                self.server.project_read_only, self.server.done.is_set(), self.api(TRACE), self.api(EVENTS))

    def test_real_stop_and_run_faults_ack_before_and_after_recovery(self):
        self.start_with_clock()
        project_id = self.expect_alarms(0)
        self.cycle()  # Ein fehlerfreier STOP-Tick ist kein Vorkommnis.
        self.expect_alarms(0)
        self.fault()
        first = self.row(1, UTC)
        self.expect_alarms(1, first)
        self.fault()
        self.input_on()
        self.mode("STOP")
        self.cycle(2)
        self.expect_alarms(1, first)
        self.assertTrue(self.api(STATE)["scan_error"])
        self.assertEqual(self.api(STATE)["stations"], [{"address": 5, "inputs": 32768, "outputs": 0}])

        self.server.project_read_only = True  # Quittierung ist keine Projektmutation.
        before = self.outside_alarm()
        with patch.object(self.runtime, "state") as state, patch.object(self.runtime, "tick") as tick:
            self.ack(project_id, 1, revision=2)
            self.ack(project_id, 1, revision=2)
        state.assert_not_called()
        tick.assert_not_called()
        self.assertEqual(self.outside_alarm(), before)
        first = self.row(1, UTC, ack=UTC + 1)
        self.expect_alarms(2, first)

        self.mode("RUN")
        self.expect_alarms(2, first)
        self.mode("STOP")
        self.cycle()
        self.expect_alarms(2, first)
        self.mode("RUN")
        self.cycle()
        first = self.row(1, UTC, ack=UTC + 1, cleared=UTC + 2)
        self.expect_alarms(3, first)
        self.assertEqual(self.api(STATE)["stations"], [{"address": 5, "inputs": 32768, "outputs": 32768}])

        self.fault()
        second = self.row(2, UTC + 3)
        self.expect_alarms(4, first, second)
        self.assertIn(FAULT_DETAIL, self.api(STATE)["scan_error"])
        self.assertNotIn(FAULT_DETAIL, json.dumps(self.alarm_state()))
        self.assertEqual(self.api(STATE)["stations"], [{"address": 5, "inputs": 32768, "outputs": 0}])
        self.mode("RUN")
        self.expect_alarms(4, first, second)
        self.cycle(2)
        second = self.row(2, UTC + 3, cleared=UTC + 4)
        self.expect_alarms(5, first, second)
        before = self.outside_alarm()
        self.ack(project_id, 2, revision=6)
        self.assertEqual(self.outside_alarm(), before)
        self.assertEqual(self.expect_alarms(6, first, self.row(2, UTC + 3, cleared=UTC + 4, ack=UTC + 5)),
                         project_id)
        self.assertEqual(self.alarm_clock.call_count, 6)
        self.assertEqual(self.scan_clock.call_count, 8)
        self.save.assert_not_called()

    def test_lock_boundaries_and_read_only_get(self):
        self.start_with_clock()
        store = self.server.alarms
        project_id = self.expect_alarms(0)
        encode = json.dumps

        def check_locked(operation):
            def invoke(*args, **kwargs):
                self.assertTrue(self.server.lock.locked())
                return operation(*args, **kwargs)
            return invoke

        def encode_unlocked(*args, **kwargs):
            self.assertFalse(self.server.lock.locked())
            return encode(*args, **kwargs)

        with patch.object(store, "tick", side_effect=check_locked(store.tick)) as tick, \
             patch.object(store, "snapshot", side_effect=check_locked(store.snapshot)) as snapshot, \
             patch.object(store, "acknowledge", side_effect=check_locked(store.acknowledge)) as acknowledge, \
             patch("server.json.dumps", side_effect=encode_unlocked):
            self.fault()
            self.assertEqual(tick.call_count, 1)
            capture = check_locked(self.runtime.capture_state)
            with patch.object(self.runtime, "capture_state", side_effect=capture) as image, \
                 patch.object(self.runtime, "state") as state:
                initial = self.api(STATE)
            image.assert_called_once_with()
            state.assert_not_called()
            snapshot.assert_called_once_with()
            self.assertEqual(self.api(STATE), initial)
            self.alarm_clock.assert_called_once_with()
            operations = Mock()
            operations.attach_mock(snapshot, "snapshot")
            operations.attach_mock(acknowledge, "acknowledge")
            lock = self.server.lock

            class ObservedLock:
                def locked(self):
                    return lock.locked()

                def __enter__(self):
                    lock.acquire()
                    operations.enter_lock()

                def __exit__(self, *exc):
                    operations.exit_lock()
                    lock.release()

            with patch.object(self.server, "lock", ObservedLock()):
                self.ack(project_id, 1, revision=2)
            self.assertEqual(operations.mock_calls, [call.enter_lock(), call.snapshot(), call.acknowledge(1),
                                                     call.snapshot(), call.exit_lock()])
        self.scan_clock.assert_not_called()

    def test_state_and_ack_require_explicit_local_admission(self):
        self.start_with_clock()
        self.fault()
        local_state = self.api(STATE)
        alarm_status = local_state.pop("alarm_status")
        data = {"project_id": alarm_status["project_id"], "seq": 1}
        self.assertEqual(self.api(STATE, client="127.0.0.2"), local_state)
        self.assertEqual(self.api(STATE, client="192.168.10.2"), local_state)
        self.api(STATE, headers={"Host": "fremd.invalid"}, status=403)
        self.api(STATE, headers={"Origin": "http://fremd.invalid"}, status=403)
        self.api("/api/alarms", status=404)
        self.api(ACK, status=404)
        for headers, client in (({}, LOCAL), ({"Origin": "null"}, LOCAL),
                                ({"Origin": "http://localhost:8080"}, LOCAL),
                                ({"Host": "fremd.invalid", "Origin": "http://fremd.invalid"}, LOCAL),
                                ({"Origin": ORIGIN}, "127.0.0.2"),
                                ({"Origin": ORIGIN}, "192.168.10.2")):
            with self.subTest(headers=headers, client=client):
                self.api(ACK, status=403, data=data, headers=headers, client=client)
        self.api(ACK, status=403, data=data, headers={"Origin": ORIGIN},
                 extra_headers=(("Origin", "http://fremd.invalid"),))
        with patch.object(self.server, "server_address", ("127.0.0.2", 8080)):
            foreign_host = {"Host": "127.0.0.2:8080", "Origin": "http://127.0.0.2:8080"}
            self.assertEqual(self.api(STATE, headers=foreign_host), local_state)
            self.api(ACK, status=403, data=data, headers=foreign_host)
        self.assertEqual(self.alarm_state(), alarm_status)
        self.alarm_clock.assert_called_once_with()

        host = {"Host": "localhost:8080", "Origin": "http://localhost:8080"}
        self.assertEqual(self.api(STATE, headers=host)["alarm_status"], alarm_status)
        response = self.api(ACK, data=data, headers=host)
        self.assertEqual(response, {**data, "acknowledged": True, "revision": 2})
        self.server.done.set()
        self.ack(data["project_id"], 1, status=503)

    def test_strict_ack_json_and_lengths_never_mutate_on_rejection(self):
        self.start_with_clock()
        self.fault()
        original = self.alarm_state()
        project_id = original["project_id"]
        valid = json.dumps({"project_id": project_id, "seq": 1}).encode("ascii")
        authorized = {"Origin": ORIGIN}
        for name, body in {
            "extra field": valid[:-1] + b', "extra": null}',
            "missing seq": json.dumps({"project_id": project_id}).encode("ascii"),
            "missing id": b'{"seq": 1}',
            "duplicate seq": valid[:-1] + b', "seq": 1}',
            "duplicate id": valid[:-1] + f', "project_id": "{project_id}"}}'.encode("ascii"),
            "array": b"[" + valid + b"]",
            "truncated JSON": valid[:-1],
            "invalid UTF-8": valid + b"\xff",
            "UTF-16": valid.decode("ascii").encode("utf-16"),
            "257 bytes": valid.ljust(257),
            "empty": b"",
        }.items():
            with self.subTest(name=name):
                self.api(ACK, body=body, status=400, headers=authorized)
        for value in (True, False, None, 0, -1, 1.0, "1", [], {}, MAX_SEQ + 1, float("nan")):
            with self.subTest(seq=value):
                self.api(ACK, data={"project_id": project_id, "seq": value}, status=400, headers=authorized)
        for value in ("A" * 32, "0" * 31, "0" * 33, "g" * 32, project_id + "\n", 1, None):
            with self.subTest(project_id=value):
                self.api(ACK, data={"project_id": value, "seq": 1}, status=400, headers=authorized)
        for headers in ({"Content-Length": None}, {"Content-Length": "x"},
                        {"Content-Length": str(len(valid) + 1)}, {"Content-Length": "257"},
                        {"Content-Type": None}, {"Content-Type": "text/plain"},
                        {"Content-Type": "application/json; charset=latin-1"}):
            with self.subTest(headers=headers):
                self.api(ACK, body=valid, status=400, headers={**authorized, **headers})
        self.api(ACK, body=valid, status=400, headers=authorized,
                 extra_headers=(("Content-Length", str(len(valid))),))
        for suffix in ("?", "?extra=1"):
            self.api(ACK + suffix, body=valid, status=400, headers=authorized)
        self.ack("0" * 32 if project_id != "0" * 32 else "1" * 32, 1, status=409)
        self.ack(project_id, MAX_SEQ, status=409)  # Gültige Ganzzahl, aber nicht vorhanden.
        self.assertEqual(self.alarm_state(), original)
        self.alarm_clock.assert_called_once_with()
        utf8 = {**authorized, "Content-Type": "application/json; charset=utf-8"}
        reply = self.api(ACK, body=valid.ljust(256), headers=utf8)
        self.assertEqual(reply, {"project_id": project_id, "seq": 1, "acknowledged": True, "revision": 2})

    def test_ack_requires_exact_wire_request_target_without_changing_other_routes(self):
        self.start_with_clock()
        self.fault()
        original = self.alarm_state()
        store = self.server.alarms
        data = {"project_id": original["project_id"], "seq": 1}
        with patch.object(store, "snapshot", wraps=store.snapshot) as snapshot, \
             patch.object(store, "acknowledge", wraps=store.acknowledge) as acknowledge:
            # BaseHTTPRequestHandler kann führende Schrägstriche in self.path normalisieren.
            for path in ("/" + ACK, "//" + ACK, ORIGIN + ACK, ACK + "/", "/api/alarms/%61ck"):
                with self.subTest(path=path):
                    self.api(path, data=data, headers={"Origin": ORIGIN}, status=(400, 404))
            snapshot.assert_not_called()
            acknowledge.assert_not_called()
        self.assertEqual(self.alarm_state(), original)
        self.assertEqual(self.api("//api/mode", data={"mode": "RUN"})["mode"], "RUN")
        self.ack(data["project_id"], 1, revision=2)

    def test_ack_path_only_handler_and_idempotency_with_unknown_timestamp(self):
        self.start_with_clock()
        self.fault()
        original = self.alarm_state()
        project_id = original["project_id"]
        body = json.dumps({"project_id": project_id, "seq": 1}).encode("utf-8")
        handler = Handler.__new__(Handler)
        handler.server, handler.path = self.server, ACK
        handler.client_address = (LOCAL, 10000)
        handler.headers = {"Host": HOST, "Origin": ORIGIN, "Content-Type": "application/json",
                           "Content-Length": str(len(body))}
        handler.rfile, handler.connection, handler.send = io.BytesIO(body), Mock(), Mock()
        self.assertFalse(hasattr(handler, "requestline"))
        with patch.object(self.server.alarms, "_clock_ms", return_value=None) as clock:
            handler.do_POST()
            handler.send.assert_called_once_with(200, {"project_id": project_id, "seq": 1,
                                                       "acknowledged": True, "revision": 2})
            expected = {**original, "revision": 2, "alarms": [{**original["alarms"][0], "acknowledged": True}]}
            self.assertEqual(self.alarm_state(), expected)
            self.ack(project_id, 1, revision=2)
            self.assertEqual(self.alarm_state(), expected)
            clock.assert_called_once_with()

    def test_evicted_occurrence_returns_conflict(self):
        self.start_with_clock()
        for _ in range(32):
            self.fault()
            self.mode("RUN")
            self.cycle()
            self.mode("STOP")
        self.fault()
        before = self.alarm_state()
        self.assertEqual((before["discarded"], before["revision"]), (1, 65))
        self.assertEqual([row["seq"] for row in before["alarms"]], list(range(2, 34)))
        self.ack(before["project_id"], 1, status=409)
        self.assertEqual(self.alarm_state(), before)
        self.ack(before["project_id"], 2, revision=66)

    def test_project_identity_changes_only_after_successful_installation(self):
        self.start_with_clock()
        self.fault()
        original = self.alarm_state()
        old_id = original["project_id"]
        store = self.server.alarms
        baseline = project_of(self.runtime)
        same = {**baseline, "expected": baseline}
        self.api("/api/project", data={**same, "program": "S5.I0 := TRUE;"}, status=400)
        self.api("/api/project", data={**same, "expected": {**baseline, "program": ""}}, status=409)
        self.save.assert_not_called()
        self.save.side_effect = OSError("Synthetischer Speicherfehler")
        self.api("/api/project", data=same, status=503)
        self.assertIs(self.server.runtime, self.runtime)
        self.assertIs(self.server.alarms, store)
        self.assertEqual(self.alarm_state(), original)

        self.save.side_effect = None
        self.assertNotIn("alarm_status", self.api("/api/project", data=same))
        self.assertIsNot(self.server.runtime, self.runtime)
        self.assertIsNot(self.server.alarms, store)
        fresh_id = self.expect_alarms(0)
        self.assertNotEqual(fresh_id, old_id)
        self.assertEqual(project_of(self.server.runtime), baseline)
        self.fault()
        self.assertEqual([row["seq"] for row in self.alarm_state()["alarms"]], [1])
        self.ack(old_id, 1, status=409)
        self.ack(fresh_id, 1, revision=2)
        new_program = {"program": "", "expected": baseline["program"]}
        self.assertNotIn("alarm_status", self.api("/api/program", data=new_program))
        self.assertNotIn(self.expect_alarms(0), (old_id, fresh_id))

    def test_trace_failure_does_not_create_or_hide_an_alarm(self):
        self.start_with_clock()
        self.input_on()
        self.mode("RUN")
        with patch.object(self.server.trace, "record", side_effect=RuntimeError("Recorderprobe")) as record:
            self.cycle()
            self.assertTrue(self.runtime.trace_error)
            self.assertEqual(self.runtime.mode, "RUN")
            self.expect_alarms(0)
            self.fault()
            self.assertEqual(record.call_count, 2)
        self.expect_alarms(1, self.row(1, UTC))
        self.mode("RUN")
        self.cycle()
        self.expect_alarms(2, self.row(1, UTC, cleared=UTC + 1))

    def test_event_failure_does_not_create_or_hide_an_alarm(self):
        self.start_with_clock()
        self.mode("RUN")
        with patch.object(self.server.events, "tick", side_effect=RuntimeError("Historienprobe")) as event:
            self.cycle()
            event.assert_called_once()
        self.api(EVENTS, status=503)
        self.expect_alarms(0)
        with self.server.lock:
            self.server.events = EventStore()
        with patch.object(self.server.events, "tick", side_effect=RuntimeError("Historienprobe")) as event:
            self.fault()
            event.assert_called_once()
        self.api(EVENTS, status=503)
        self.expect_alarms(1, self.row(1, UTC))
        self.mode("RUN")
        self.cycle()
        self.expect_alarms(2, self.row(1, UTC, cleared=UTC + 1))
        self.api(TRACE)

    def test_disabled_default_and_legacy_double_never_access_alarm_store(self):
        with patch.object(AlarmStore, "__init__", side_effect=AssertionError("Alarmgeber ausgeschaltet")) as init:
            self.start(enabled=False)
            self.assertIsNone(self.server.alarms)
            self.mode("RUN")
            self.fault()
            state = self.api(STATE)
            self.assertEqual(state, {**self.runtime.state(), "run_epoch": state["run_epoch"]})
            self.ack("0" * 32, 1, status=403)
            baseline = project_of(self.runtime)
            self.assertNotIn("alarm_status", self.api("/api/project", data={**baseline, "expected": baseline}))
            init.assert_not_called()
        del self.server.local_alarms, self.server.alarms
        self.cycle()
        self.assertNotIn("alarm_status", self.api(STATE))
        self.ack("0" * 32, 1, status=403)

    def test_alarm_constructor_failure_leaves_other_services_and_installation_available(self):
        with patch.object(AlarmStore, "__init__", side_effect=OSError(FAULT_DETAIL)) as init:
            self.start()
            self.assertIsNone(self.alarm_state())
            self.mode("RUN")
            self.cycle()
            self.api(EVENTS)
            self.api(TRACE)
            self.ack("0" * 32, 1, status=503)
            init.assert_called_once()
        baseline = project_of(self.runtime)
        self.mode("STOP")
        with patch.object(AlarmStore, "__init__", side_effect=OSError(FAULT_DETAIL)):
            self.api("/api/project", data={**baseline, "expected": baseline})
            self.assertIsNot(self.server.runtime, self.runtime)
            self.assertIsNone(self.alarm_state())
        self.api("/api/project", data={**baseline, "expected": baseline})
        self.expect_alarms(0)

    def check_detached(self, project_id):
        self.assertIsNone(self.server.alarms)
        self.assertIsNone(self.alarm_state())
        reply = self.ack(project_id, 1, status=503)
        self.assertNotIn(FAULT_DETAIL, json.dumps(reply))
        self.mode("RUN")
        self.cycle()
        self.assertIsNone(self.alarm_state())
        self.api(EVENTS)
        self.api(TRACE)

    def test_alarm_tick_failure_does_not_hide_runtime_fault_or_break_other_services(self):
        self.start_with_clock()
        project_id = self.expect_alarms(0)
        self.mode("RUN")
        with patch.object(self.server.alarms, "tick", side_effect=RuntimeError(FAULT_DETAIL)):
            self.fault()
        self.assertIn(FAULT_DETAIL, self.api(STATE)["scan_error"])
        self.assertIn("SCAN_ERROR", [row["kind"] for row in self.api(EVENTS)["events"]])
        self.api(TRACE)
        self.check_detached(project_id)

    def check_snapshot_failure(self, *, malformed):
        self.start_with_clock()
        original = self.alarm_state()
        failure = ({"return_value": {**original, "revision": float("nan")}} if malformed
                   else {"side_effect": RuntimeError(FAULT_DETAIL)})
        with patch.object(self.server.alarms, "snapshot", **failure):
            state = self.api(STATE)
        self.assertIsNone(state["alarm_status"])
        self.assertNotIn(FAULT_DETAIL, json.dumps(state))
        self.check_detached(original["project_id"])

    def test_alarm_snapshot_failure_detaches_store_without_leaking_error(self):
        self.check_snapshot_failure(malformed=False)

    def test_malformed_alarm_snapshot_does_not_break_state_serialization(self):
        self.check_snapshot_failure(malformed=True)

    def test_semantically_impossible_alarm_snapshots_detach_only_alarm_store(self):
        self.start_with_clock()
        self.mode("RUN")
        self.cycle()
        self.fault()
        baseline = self.outside_alarm()
        events, trace = self.server.events, self.server.trace
        active = self.row(1, UTC)
        closed = self.row(1, UTC, cleared=UTC)
        second = self.row(2, UTC)
        for name, snapshot in {
            "two active": self.snapshot(2, active, second),
            "active not newest": self.snapshot(3, active, self.row(2, UTC, cleared=UTC)),
            "active with cleared_ms": self.snapshot(1, {**active, "cleared_ms": UTC}),
            "not acknowledged with ack_ms": self.snapshot(1, {**active, "ack_ms": UTC}),
            "empty with revision": self.snapshot(1),
            "missing raise revision": self.snapshot(0, active),
            "missing clear revision": self.snapshot(1, closed),
            "missing ack revision": self.snapshot(1, self.row(1, UTC, ack=UTC)),
            "extra revision without eviction": self.snapshot(2, active),
            "eviction with partial ring": self.snapshot(3, second, discarded=1),
            "missing revision with eviction": self.evicted_snapshot(64),
            "extra revision with eviction": self.evicted_snapshot(67),
            "over capacity": self.snapshot(65, *(self.row(seq, UTC, cleared=UTC) for seq in range(1, 33)),
                                           self.row(33, UTC)),
        }.items():
            with self.subTest(name=name):
                store = self.fake_store(snapshot)
                self.assertIsNone(self.alarm_state())
                self.assertIsNone(self.server.alarms)
                self.ack(snapshot["project_id"], 1, status=503)
                store.snapshot.assert_called_once_with()
                store.acknowledge.assert_not_called()
                self.assertEqual(self.outside_alarm(), baseline)
                self.assertIs(self.server.runtime, self.runtime)
                self.assertIs(self.server.events, events)
                self.assertIs(self.server.trace, trace)
        self.mode("RUN")
        self.cycle()
        self.assertEqual(self.server.runtime.mode, "RUN")
        self.assertIsNone(self.alarm_state())

    def test_evicted_ack_history_allows_both_plausible_revision_bounds(self):
        self.start_with_clock()
        # 33 Eröffnungen + 32 Abschlüsse; das verdrängte Vorkommnis könnte quittiert sein.
        for revision in (65, 66):
            with self.subTest(revision=revision):
                snapshot = self.evicted_snapshot(revision)
                store = self.fake_store(snapshot)
                self.assertEqual(self.alarm_state(), snapshot)
                self.assertIs(self.server.alarms, store)

    def test_ack_conflicts_do_not_call_store_mutator_or_detach(self):
        self.start_with_clock()
        snapshot = self.evicted_snapshot(65)
        store = self.fake_store(snapshot)
        for project_id, seq in (("b" * 32, 33), (snapshot["project_id"], 1), (snapshot["project_id"], 34)):
            with self.subTest(project_id=project_id, seq=seq):
                self.ack(project_id, seq, status=409)
                self.assertIs(self.server.alarms, store)
        store.acknowledge.assert_not_called()
        self.assertEqual(self.alarm_state(), snapshot)

    def test_ack_untrustworthy_pre_snapshot_returns_503_not_missing_occurrence(self):
        self.start_with_clock()
        snapshot = self.snapshot(1)  # Kein belegbarer Ring, obwohl Revision gesetzt ist.
        store = self.fake_store(snapshot)
        self.ack(snapshot["project_id"], 1, status=503)
        store.acknowledge.assert_not_called()
        self.assertIsNone(self.server.alarms)
        self.assertIsNone(self.alarm_state())

    def test_ack_inconsistent_store_transitions_return_503_and_detach(self):
        self.start_with_clock()
        baseline = self.outside_alarm()
        first = self.row(1, UTC, cleared=UTC + 1)
        second = self.row(2, UTC + 2)
        acked = self.row(2, UTC + 2, ack=UTC + 3)
        before = self.snapshot(3, first, second)
        after = self.snapshot(4, first, acked)
        for name, result, post in (
            ("true without transition", True, before),
            ("false for existing occurrence", False, before),
            ("non-bool despite transition", 1, after),
            ("project switched", True, {**after, "project_id": "b" * 32}),
            ("different occurrence acknowledged", True,
             self.snapshot(4, {**first, "acknowledged": True}, second)),
            ("other row changed", True, self.snapshot(4, {**first, "raised_ms": None}, acked)),
            ("target changed beyond ack", True, self.snapshot(4, first, {**acked, "raised_ms": None})),
            ("individually impossible snapshot", True, {**after, "revision": 5}),
        ):
            with self.subTest(name=name):
                store = self.fake_store(before, after=post, result=result)
                self.ack(before["project_id"], 2, status=503)
                store.acknowledge.assert_called_once_with(2)
                self.assertIsNone(self.server.alarms)
                self.assertIsNone(self.alarm_state())
                self.assertEqual(self.outside_alarm(), baseline)

    def test_ack_rejects_wrong_revision_even_if_both_snapshots_are_plausible(self):
        self.start_with_clock()
        before, after = self.evicted_snapshot(65), self.evicted_snapshot(67)
        after["alarms"][-1].update(acknowledged=True, ack_ms=UTC + 1)
        store = self.fake_store(before, after=after)
        self.ack(before["project_id"], 33, status=503)
        store.acknowledge.assert_called_once_with(33)
        self.assertIsNone(self.server.alarms)
        self.assertIsNone(self.alarm_state())

    def test_ack_detects_changes_to_reused_row_from_pre_snapshot(self):
        self.start_with_clock()
        first = self.row(1, UTC, cleared=UTC + 1)
        before = self.snapshot(3, first, self.row(2, UTC + 2))
        after = self.snapshot(4, first, self.row(2, UTC + 2, ack=UTC + 3))
        store = self.fake_store(before, after=after)

        def acknowledge(seq):
            first["raised_ms"] = None  # Der Store hat eine fremde Zeile des Vorher-Snapshots verändert.
            return True

        store.acknowledge.side_effect = acknowledge
        self.ack(before["project_id"], 2, status=503)
        store.acknowledge.assert_called_once_with(2)
        self.assertIsNone(self.server.alarms)
        self.assertIsNone(self.alarm_state())

    def test_ack_store_failure_detaches_store_without_leaking_error(self):
        self.start_with_clock()
        self.fault()
        project_id = self.alarm_state()["project_id"]
        before = self.outside_alarm()
        with patch.object(self.server.alarms, "acknowledge", side_effect=RuntimeError(FAULT_DETAIL)):
            reply = self.ack(project_id, 1, status=503)
        self.assertNotIn(FAULT_DETAIL, json.dumps(reply))
        self.assertEqual(self.outside_alarm(), before)
        self.check_detached(project_id)


class AlarmBindTest(unittest.TestCase):
    def test_other_binds_rejected_before_base_server_initializes(self):
        for address in ("127.0.0.2", "192.168.1.23", "0.0.0.0"):
            with self.subTest(address=address), \
                 patch.object(ThreadingHTTPServer, "__init__", side_effect=AssertionError("Bind verboten")) as bind, \
                 patch("server.signal.signal"), redirect_stderr(io.StringIO()):
                with self.assertRaises(ValueError):
                    Simulator(bind=address, local_alarms=True)
                bind.assert_not_called()
                with self.assertRaises((ValueError, SystemExit)) as cli:
                    main(["--local-alarms", "--bind", address])
                if isinstance(cli.exception, SystemExit):
                    self.assertNotEqual(cli.exception.code, 0)
                bind.assert_not_called()

    def test_cli_default_and_opt_in_reach_simulator_without_starting_it(self):
        class ConstructorReached(Exception):
            pass

        for args, enabled in (([], False), (["--local-alarms"], True)):
            with self.subTest(args=args), patch("server.signal.signal"), \
                 patch("server.Simulator", side_effect=ConstructorReached) as simulator:
                with self.assertRaises(ConstructorReached):
                    main(args)
                simulator.assert_called_once()
                self.assertIs(simulator.call_args.kwargs.get("local_alarms", False), enabled)
                self.assertEqual(simulator.call_args.kwargs["bind"], LOCAL)


if __name__ == "__main__":
    unittest.main()
