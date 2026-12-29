"""Offline-Regressionen für die Simulator-Fehlerhistorie, ohne Socket oder Projektdatei."""

import io
import json
import unittest
from http.client import parse_headers
from http.server import ThreadingHTTPServer
from itertools import count
from unittest.mock import Mock, PropertyMock, call, patch

from sentinel.monitoring.event_store import EventStore, EventWindow
from sentinel.projects.project_store import project_of
from runtime import Runtime
from server import Handler, Simulator


EVENTS = "/api/events"
TRACE = "/api/trace?address=5"
EVENT_PROJECT_HEADER = "X-Sentinel-Event-Project"
START_UTC = 1798000000123
MAX_UTC_MS = 253402300799999
RUN = ("RUN", "RUN")
STOP = ("STOP", "STOP")
FAULT = ("SCAN_ERROR", "STOP")
RECOVERED = ("RECOVERED", "RUN")


class MemoryHandler(Handler):
    def setup(self):
        self.rfile = io.BytesIO(self.request)
        self.wfile = io.BytesIO()
        self.connection = Mock()
        self.send_under_lock = []

    def send(self, *args, **kwargs):
        self.send_under_lock.append(self.server.lock.locked())
        return super().send(*args, **kwargs)

    def finish(self):
        pass

    def log_message(self, format, *args):
        pass


class EventAssertions(unittest.TestCase):
    def assert_events(self, snapshot, expected, *, discarded=0):
        self.assertIs(type(snapshot), dict)
        self.assertEqual(set(snapshot), {"version", "project_id", "capacity", "discarded", "events"})
        for field, value in (("version", 1), ("capacity", 128), ("discarded", discarded)):
            self.assertIs(type(snapshot[field]), int, field)
            self.assertEqual(snapshot[field], value, field)
        project_id = snapshot["project_id"]
        self.assertIs(type(project_id), str)
        self.assertRegex(project_id, r"\A[0-9a-f]{32}\Z")
        events = snapshot["events"]
        self.assertIs(type(events), list)
        self.assertEqual(len(events), len(expected))
        for seq, (event, (kind, mode)) in enumerate(zip(events, expected), discarded + 1):
            with self.subTest(seq=seq):
                self.assertIs(type(event), dict)
                self.assertEqual(set(event), {"seq", "utc_ms", "kind", "mode", "message"})
                self.assertIs(type(event["seq"]), int)
                self.assertEqual((event["seq"], event["kind"], event["mode"]), (seq, kind, mode))
                utc_ms = event["utc_ms"]
                if utc_ms is not None:
                    self.assertIs(type(utc_ms), int)
                    self.assertGreaterEqual(utc_ms, 0)
                    self.assertLessEqual(utc_ms, MAX_UTC_MS)
                self.assertIs(type(event["message"]), str)
                self.assertTrue(event["message"].strip())
                self.assertLessEqual(len(event["message"]), 240)
        return project_id


class EventStoreTest(EventAssertions):
    def test_ring_overflow_sequence_and_detached_snapshot(self):
        clock = Mock(side_effect=count(START_UTC))
        store = EventStore(clock_ms=clock)
        project_id = self.assert_events(store.snapshot(), [])
        clock.assert_not_called()
        expected = []
        before = "STOP"
        for number in range(1, 134):
            after = "RUN" if before == "STOP" else "STOP"
            store.mode_change(before, after)
            expected.append((after, after))
            before = after
            if number in (128, 129, 133):
                discarded = number - 128
                snapshot = store.snapshot()
                self.assertEqual(self.assert_events(snapshot, expected[discarded:], discarded=discarded),
                                 project_id)
                self.assertEqual([row["utc_ms"] for row in snapshot["events"]],
                                 list(range(START_UTC + discarded, START_UTC + number)))

        original = store.snapshot()
        edited = store.snapshot()
        edited["events"][0].update(seq=0, message="Fremder Text")
        edited["events"].clear()
        edited["project_id"] = "foreign"
        edited["discarded"] = 0
        self.assertEqual(store.snapshot(), original)
        self.assertEqual(clock.call_args_list, [call()] * 133)

    def test_invalid_utc_is_null_and_equal_or_reversed_utc_never_reorders_events(self):
        values = [OSError("synthetischer UTC-Uhrfehler"), True, -1, MAX_UTC_MS + 1,
                  1.5, "123", None, 0, MAX_UTC_MS, MAX_UTC_MS, START_UTC, 1]
        clock = Mock(side_effect=values)
        store = EventStore(clock_ms=clock)
        mode = "STOP"
        expected = []
        for _ in values:
            store.mode_change(mode, mode)
            store.tick(mode, mode, False)
            after = "RUN" if mode == "STOP" else "STOP"
            store.mode_change(mode, after)
            expected.append((after, after))
            mode = after
        snapshot = store.snapshot()
        self.assert_events(snapshot, expected)
        self.assertEqual([row["utc_ms"] for row in snapshot["events"]], [None] * 7 + values[7:])
        self.assertEqual(clock.call_args_list, [call()] * len(values))


class SimulatorEventsTest(EventAssertions):
    def setUp(self):
        self.scan_clock = Mock(side_effect=count(1_000_000, 50_000_000))
        self.event_clock = Mock(side_effect=count(START_UTC))
        self.runtime = Runtime((5, 6), clock_ns=self.scan_clock)
        self.runtime.set_program("S5.Q15 := S5.I15; S6.Q0 := S5.I15;")

        def no_listener(server, address, handler):
            self.assertIs(handler, Handler)
            server.server_address = address
            server.server_port = address[1]

        close = patch.object(ThreadingHTTPServer, "server_close", autospec=True)
        close.start()
        self.addCleanup(close.stop)
        with (patch.object(ThreadingHTTPServer, "__init__", autospec=True, side_effect=no_listener),
              patch("server.load_project", return_value=self.runtime),
              patch("server.threading.Thread") as thread):
            thread.return_value.ident = None
            self.server = Simulator()
            self.addCleanup(self.server.server_close)
            thread.return_value.start.assert_called_once_with()
        self.assertIsInstance(self.server.events, EventStore)
        self.assert_events(self.api(EVENTS), [])
        with self.server.lock:
            self.server.events = EventStore(clock_ms=self.event_clock)

    def drive_ticks(self, count=1):
        self.assertTrue(self.server._ready.is_set())
        with (patch.object(self.server._ready, "wait", return_value=True) as ready,
              patch.object(self.server.done, "wait", side_effect=[False] * count + [True]) as wait,
              patch.object(self.server.runtime, "state") as state):
            self.server.cycle()
        ready.assert_called_once_with()
        self.assertEqual(wait.call_args_list, [call(0.05)] * (count + 1))
        state.assert_not_called()

    @staticmethod
    def request_bytes(path, *, data=None, headers=None):
        method = "GET" if data is None else "POST"
        body = b"" if data is None else json.dumps(data).encode()
        fields = {"Host": "127.0.0.1:8080", "Content-Type": "application/json",
                  "Content-Length": str(len(body)), **(headers or {})}
        return (f"{method} {path} HTTP/1.1\r\n" + "".join(f"{k}: {v}\r\n" for k, v in fields.items())
                + "\r\n").encode() + body

    def read_response(self, stream):
        status = stream.readline().split()[1]
        headers = parse_headers(stream)
        self.assertEqual(headers["Content-Type"], "application/json; charset=utf-8")
        self.assertEqual(headers["Cache-Control"], "no-store")
        return int(status), json.loads(stream.read(int(headers["Content-Length"]))), headers

    def request_response(self, path, *, data=None, headers=None):
        handler = MemoryHandler(self.request_bytes(path, data=data, headers=headers),
                                ("127.0.0.1", 10000), self.server)
        self.assertEqual(handler.send_under_lock, [False])
        handler.wfile.seek(0)
        response = self.read_response(handler.wfile)
        self.assertEqual(handler.wfile.read(), b"")
        return response

    def request(self, path, *, data=None, headers=None):
        status, response, _ = self.request_response(path, data=data, headers=headers)
        return status, response

    def api(self, path, *, data=None, headers=None, status=200):
        actual, response = self.request(path, data=data, headers=headers)
        self.assertEqual(actual, status, response)
        return response

    def mode(self, mode):
        state = self.api("/api/mode", data={"mode": mode})
        self.assertEqual(state["mode"], mode)
        return state

    def set_input(self, value):
        return self.api("/api/input", data={"address": 5, "bit": 15, "value": value})

    def assert_io(self, mode, *, input_on=True, output_on=False):
        state = self.api("/api/state")
        self.assertEqual(state["mode"], mode)
        self.assertEqual(state["stations"], [
            {"address": 5, "inputs": 32768 if input_on else 0, "outputs": 32768 if output_on else 0},
            {"address": 6, "inputs": 0, "outputs": 1 if output_on else 0},
        ])
        return state

    def test_get_is_guarded_read_only_and_serializes_outside_lock(self):
        empty = self.api(EVENTS)
        project_id = self.assert_events(empty, [])
        for headers in ({"Host": "foreign.invalid"}, {"Origin": "http://foreign.invalid"}):
            self.api(EVENTS, headers=headers, status=403)
        for query in ("?", "?limit=1", "?address=5", "?project_id=" + project_id):
            with self.subTest(query=query):
                self.assertIn(self.request(EVENTS + query)[0], (400, 404))
        self.assertIn(self.request(EVENTS, data={})[0], (404, 405))

        encode = json.dumps
        capture = EventStore.capture
        render = EventWindow.snapshot

        def encode_unlocked(*args, **kwargs):
            self.assertFalse(self.server.lock.locked(), "JSON-Konvertierung im Simulator-Lock")
            return encode(*args, **kwargs)

        def capture_locked(store):
            self.assertTrue(self.server.lock.locked(), "Historienaufnahme ohne Simulator-Lock")
            return capture(store)

        def render_unlocked(window):
            self.assertFalse(self.server.lock.locked(), "Zeilenprüfung im Simulator-Lock")
            return render(window)

        with (patch("server.json.dumps", side_effect=encode_unlocked),
              patch.object(EventStore, "capture", autospec=True, side_effect=capture_locked) as snapshot,
              patch.object(EventWindow, "snapshot", autospec=True, side_effect=render_unlocked) as projection,
              patch.object(self.runtime, "tick") as tick, patch.object(self.runtime, "state") as state):
            self.assertEqual(self.api(EVENTS), empty)
            snapshot.assert_called_once_with(self.server.events)
            projection.assert_called_once()
            tick.assert_not_called()
            state.assert_not_called()
        self.assertEqual(set(self.api("/api/state")), set(self.runtime.state()) | {"run_epoch"})
        self.set_input(True)
        self.scan_clock.assert_not_called()
        self.event_clock.assert_not_called()
        self.assertEqual(self.api(EVENTS), empty)

    def test_state_responses_bind_event_project_without_polling_the_ring(self):
        project_id = self.assert_events(self.api(EVENTS), [])
        baseline = project_of(self.runtime)
        get_attribute = EventStore.__getattribute__
        reads = []

        def check_project_id_access(store, name):
            if name == "project_id" and store is self.server.events:
                self.assertTrue(self.server.lock.locked(), "Projektkennung ohne Simulator-Lock")
                reads.append(store)
            return get_attribute(store, name)

        def assert_state_response(path, data=None):
            reads.clear()
            status, state, headers = self.request_response(path, data=data)
            self.assertEqual(status, 200, state)
            self.assertIn(self.server.events, reads)
            self.assertEqual(state, {**self.server.runtime.state(), "run_epoch": state["run_epoch"]})
            values = headers.get_all(EVENT_PROJECT_HEADER, [])
            self.assertEqual(len(values), 1)
            self.assertRegex(values[0], r"\A[0-9a-f]{32}\Z")
            return values[0]

        with (patch.object(EventStore, "__getattribute__", check_project_id_access),
              patch.object(EventStore, "capture") as snapshot, patch("server.save_project")):
            self.assertEqual(assert_state_response("/api/state"), project_id)
            self.assertEqual(assert_state_response("/api/input", {"address": 5, "bit": 15, "value": True}),
                             project_id)
            self.assertEqual(assert_state_response("/api/mode", {"mode": "RUN"}), project_id)
            self.assertEqual(assert_state_response("/api/mode", {"mode": "STOP"}), project_id)
            fresh_id = assert_state_response("/api/project", {**baseline, "expected": baseline})
            self.assertNotEqual(fresh_id, project_id)
            self.assertEqual(project_of(self.server.runtime), baseline)
            self.assertEqual(assert_state_response("/api/state"), fresh_id)
            program_id = assert_state_response("/api/program", {"program": "", "expected": baseline["program"]})
            self.assertNotIn(program_id, (project_id, fresh_id))
            snapshot.assert_not_called()
        self.assertEqual(self.assert_events(self.api(EVENTS), []), program_id)

    def test_event_project_header_does_not_leak_between_responses_on_one_handler(self):
        baseline = project_of(self.runtime)
        requests = [
            self.request_bytes("/api/state"),
            self.request_bytes(EVENTS),
            self.request_bytes("/api/mode", data={"mode": "STOP"}),
            self.request_bytes("/api/mode", data={"mode": "PAUSE"}),
            self.request_bytes("/api/validate", data=baseline),
            self.request_bytes("/api/project", data={**baseline, "expected": baseline}),
            self.request_bytes("/api/hardware", headers={"Connection": "close"}),
        ]
        with (patch.object(MemoryHandler, "protocol_version", "HTTP/1.1"),
              patch("server.save_project", side_effect=OSError("synthetischer Speicherfehler"))):
            handler = MemoryHandler(b"".join(requests), ("127.0.0.1", 10000), self.server)
        self.assertEqual(handler.send_under_lock, [False] * len(requests))
        handler.wfile.seek(0)
        responses = [self.read_response(handler.wfile) for _ in requests]
        self.assertEqual(handler.wfile.read(), b"")
        self.assertEqual([status for status, _, _ in responses], [200, 200, 200, 400, 200, 503, 200])
        project_id = responses[1][1]["project_id"]
        self.assertEqual([headers.get_all(EVENT_PROJECT_HEADER, []) for _, _, headers in responses],
                         [[project_id], [], [project_id], [], [], [], []])
        self.assertNotEqual(responses[0][1]["run_epoch"], responses[2][1]["run_epoch"])

    def test_successful_mode_transitions_only_including_stale_run_conflicts(self):
        initial = self.assert_io("STOP", input_on=False)
        self.mode("STOP")  # Invalidates the old RUN epoch, not a mode change.
        self.api("/api/mode", data={"mode": "RUN", "run_epoch": initial["run_epoch"]}, status=409)
        self.api("/api/mode", data={"mode": "RUN", "expected": {"addresses": [7], "program": ""}}, status=409)
        self.api("/api/mode", data={"mode": "PAUSE"}, status=400)
        self.assert_events(self.api(EVENTS), [])
        self.event_clock.assert_not_called()
        self.mode("RUN")
        self.mode("RUN")
        self.mode("STOP")
        self.mode("STOP")
        history = self.api(EVENTS)
        self.assert_events(history, [RUN, STOP])
        self.assertEqual([row["utc_ms"] for row in history["events"]], [START_UTC, START_UTC + 1])
        self.assertEqual(self.event_clock.call_args_list, [call()] * 2)
        self.scan_clock.assert_not_called()

    def test_real_fault_then_stop_then_run_requires_a_successful_run_tick(self):
        raw = "ProbeKennung_5d /synthetisch/draft.st <ProbeMarkup> " + "x" * 250
        self.set_input(True)
        self.drive_ticks()
        self.mode("RUN")
        self.drive_ticks()
        self.assert_io("RUN", output_on=True)

        def fault_tick():
            with patch("runtime._evaluate", side_effect=[True, LookupError(raw)]) as evaluate:
                self.drive_ticks()
                self.assertEqual(evaluate.call_count, 2)
            return self.assert_io("STOP")["scan_error"]

        diagnostic = fault_tick()
        self.assertIn("ProbeKennung_5d", diagnostic)  # Runtime-Diagnose und Historie sind getrennt.
        first = self.api(EVENTS)
        self.assert_events(first, [RUN, FAULT, STOP])
        self.assertIn("durch scanfehler", first["events"][2]["message"].casefold())
        generation = self.runtime.stop_generation
        self.drive_ticks(2)
        self.assertEqual(self.runtime.stop_generation, generation)
        self.assertEqual(self.assert_io("STOP")["scan_error"], diagnostic)
        self.assertEqual(self.api(EVENTS), first)

        self.assertNotIn("scan_error", self.mode("RUN"))
        self.assert_events(self.api(EVENTS), [RUN, FAULT, STOP, RUN])
        self.assertEqual(fault_tick(), diagnostic)
        expected = [RUN, FAULT, STOP, RUN, FAULT, STOP]
        self.assert_events(self.api(EVENTS), expected)

        self.mode("RUN")
        self.mode("STOP")
        self.drive_ticks()
        expected += [RUN, STOP]
        self.assert_events(self.api(EVENTS), expected)
        self.mode("RUN")
        self.assert_events(self.api(EVENTS), expected + [RUN])
        self.drive_ticks()
        self.assert_io("RUN", output_on=True)
        self.set_input(False)
        self.drive_ticks(2)
        self.assert_io("RUN", input_on=False)
        history = self.api(EVENTS)
        self.assert_events(history, expected + [RUN, RECOVERED])
        for token in ("ProbeKennung_5d", "/synthetisch/draft.st", "<ProbeMarkup>", "LookupError", "Traceback"):
            self.assertNotIn(token, json.dumps(history))
        self.assertEqual(self.event_clock.call_args_list, [call()] * 10)
        self.assertEqual(self.scan_clock.call_args_list, [call()] * 10)

    def test_genuine_stop_tick_failures_and_safe_categories(self):
        self.scan_clock.side_effect = [-1, -1, 1, 2, 3]
        self.drive_ticks()
        first = self.api(EVENTS)
        self.assert_events(first, [FAULT])
        self.assertRegex(first["events"][0]["message"].casefold(), r"scanzeit|uhr")
        first_generation = self.runtime.stop_generation
        self.drive_ticks()  # Ein identischer, unmittelbar folgender STOP-Fehler darf entfallen.
        self.assertEqual(self.runtime.stop_generation, first_generation + 1)
        repeated = self.api(EVENTS)
        self.assertIn(len(repeated["events"]), (1, 2))
        n = len(repeated["events"])
        self.assert_events(repeated, [FAULT] * n)
        self.assertEqual(repeated["events"][0], first["events"][0])
        self.drive_ticks()
        self.assertEqual(self.api(EVENTS), repeated)
        with patch.object(self.runtime, "_inputs", {5: 65536, 6: 0}):
            self.drive_ticks()
        history = self.api(EVENTS)
        self.assert_events(history, [FAULT] * (n + 1))
        self.assertRegex(history["events"][-1]["message"].casefold(), r"eingang|eingäng")
        self.mode("RUN")
        self.drive_ticks()
        self.assert_events(self.api(EVENTS), [FAULT] * (n + 1) + [RUN, RECOVERED])

    def test_only_own_validation_produces_a_scan_error_code_and_tick_gets_no_raw_text(self):
        self.assertIsNone(self.runtime.scan_error_code)
        with self.assertRaises(AttributeError):
            self.runtime.scan_error_code = "INPUT"
        input_error = "Eingangswort muss int von 0 bis 65535 sein."
        self.scan_clock.side_effect = [-1, 1, ValueError(input_error), 2, 3]
        store = self.server.events
        tick = store.tick
        details = []

        def book(before, after, failed, detail=None):
            details.append((before, after, failed, detail))
            tick(before, after, failed, detail)

        def change_mode(*args):
            self.runtime.set_mode("STOP")
            return True

        with patch.object(store, "tick", side_effect=book):
            self.drive_ticks()
            self.assertEqual(self.runtime.scan_error_code, "TIME")
            with patch.object(self.runtime, "_inputs", {5: 65536, 6: 0}):
                self.drive_ticks()
            self.assertEqual(self.runtime.scan_error_code, "INPUT")
            diagnostic = self.runtime.scan_error
            self.assertEqual(diagnostic, f"Scan fehlgeschlagen: {input_error}")
            self.drive_ticks()
            self.assertIsNone(self.runtime.scan_error_code)
            self.assertEqual(self.runtime.scan_error, diagnostic)
            state = self.api("/api/state")
            self.assertEqual(state["scan_error"], diagnostic)
            self.assertNotIn("scan_error_code", state)
            self.mode("RUN")
            with patch("runtime._evaluate", side_effect=change_mode):
                self.drive_ticks()
            self.assertEqual(self.runtime.scan_error_code, "MODE")
            self.mode("RUN")
            self.drive_ticks()
            self.assertIsNone(self.runtime.scan_error_code)
        self.assertEqual(details, [("STOP", "STOP", True, "TIME"), ("STOP", "STOP", True, "INPUT"),
                                   ("STOP", "STOP", True, None), ("RUN", "STOP", True, "MODE"),
                                   ("RUN", "RUN", False, None)])
        history = self.api(EVENTS)
        self.assert_events(history, [FAULT, FAULT, FAULT, RUN, FAULT, STOP, RUN, RECOVERED])
        messages = [row["message"].casefold() for row in history["events"]]
        self.assertRegex(messages[0], r"scanzeit|uhr")
        self.assertRegex(messages[1], r"eingang|eingäng")
        self.assertNotRegex(messages[2], r"eingang|eingäng")
        self.assertNotIn(input_error, json.dumps(history))

    def test_invalid_event_clock_does_not_change_successful_run_fault_stop_or_io(self):
        self.event_clock.side_effect = [OSError("synthetischer Uhrfehler"), MAX_UTC_MS + 1,
                                        START_UTC, START_UTC, START_UTC - 1]
        self.set_input(True)
        self.mode("RUN")
        self.drive_ticks()
        self.assert_io("RUN", output_on=True)
        with patch("runtime._evaluate", side_effect=LookupError("synthetischer Scanfehler")):
            self.drive_ticks()
        self.assert_io("STOP")
        self.mode("RUN")
        self.drive_ticks()
        self.assert_io("RUN", output_on=True)
        history = self.api(EVENTS)
        self.assert_events(history, [RUN, FAULT, STOP, RUN, RECOVERED])
        self.assertEqual([row["utc_ms"] for row in history["events"]],
                         [None, None, START_UTC, START_UTC, START_UTC - 1])
        self.assertEqual(self.scan_clock.call_args_list, [call()] * 3)
        self.assertEqual(self.event_clock.call_args_list, [call()] * 5)

    def test_broken_recorder_is_not_a_scan_fault_and_does_not_hide_real_fault_or_recovery(self):
        trace = self.server.trace
        self.set_input(True)
        self.mode("RUN")
        with patch.object(trace, "record", side_effect=RuntimeError("ProbeRecorder_5d")) as record:
            self.drive_ticks()
            record.assert_called_once()
        self.assertTrue(self.runtime.trace_error)
        self.assertNotIn("scan_error", self.assert_io("RUN", output_on=True))
        self.assert_events(self.api(EVENTS), [RUN])
        with self.server.lock:
            trace.mark_broken()
        with patch("runtime._evaluate", side_effect=LookupError("synthetischer Scanfehler")):
            self.drive_ticks()
        self.assert_io("STOP")
        self.mode("RUN")
        self.drive_ticks()
        self.assert_io("RUN", output_on=True)
        history = self.api(EVENTS)
        self.assert_events(history, [RUN, FAULT, STOP, RUN, RECOVERED])
        self.assertNotIn("ProbeRecorder_5d", json.dumps(history))

    def test_raising_trace_broken_getter_returns_503_without_a_prior_cycle(self):
        with patch.object(type(self.server.trace), "broken", new_callable=PropertyMock,
                          side_effect=RuntimeError("ProbeTraceGetter")):
            error = self.api(TRACE, status=503)
        self.assertEqual(set(error), {"error"})
        self.assertNotIn("ProbeTraceGetter", error["error"])

    def test_raising_trace_broken_getter_keeps_one_tick_per_cycle_and_history_alive(self):
        self.set_input(True)
        self.mode("RUN")
        with (patch.object(type(self.server.trace), "broken", new_callable=PropertyMock,
                           side_effect=RuntimeError("ProbeTraceGetter")),
              patch.object(self.runtime, "tick", wraps=self.runtime.tick) as tick):
            self.drive_ticks(2)
            self.assertEqual(tick.call_count, 2)
            self.assertNotIn("scan_error", self.assert_io("RUN", output_on=True))
            self.assert_events(self.api(EVENTS), [RUN])
            with patch("runtime._evaluate", side_effect=LookupError("synthetischer Scanfehler")):
                self.drive_ticks()
            self.assertEqual(tick.call_count, 3)
            self.assert_io("STOP")
            self.assert_events(self.api(EVENTS), [RUN, FAULT, STOP])
            self.mode("RUN")
            self.drive_ticks(2)
            self.assertEqual(tick.call_count, 5)
            self.assert_io("RUN", output_on=True)
        self.api(TRACE, status=503)
        self.assert_events(self.api(EVENTS), [RUN, FAULT, STOP, RUN, RECOVERED])

    def test_failed_second_booking_of_fault_stop_is_not_exposed_as_continuous_history(self):
        store = self.server.events
        self.set_input(True)
        self.mode("RUN")
        book = store._append

        def fail_second_booking(kind, mode, message):
            self.assertTrue(self.server.lock.locked(), "Ereignisbuchung ohne Simulator-Lock")
            if kind == "STOP":
                raise OSError("ProbeBuchungsfehler_5d")
            return book(kind, mode, message)

        with (patch.object(store, "_append", side_effect=fail_second_booking) as booking,
              patch("runtime._evaluate", side_effect=LookupError("synthetischer Scanfehler"))):
            self.drive_ticks()
            self.assertEqual([entry.args[:2] for entry in booking.call_args_list], [FAULT, STOP])
        self.assert_io("STOP")
        self.assert_unavailable()
        self.mode("RUN")
        self.drive_ticks()
        self.assert_io("RUN", output_on=True)
        self.assert_unavailable()
        self.mode("STOP")
        self.assert_io("STOP")
        self.assert_unavailable()
        baseline = project_of(self.runtime)
        with patch("server.save_project", side_effect=OSError("synthetischer Speicherfehler")):
            self.api("/api/project", data={**baseline, "expected": baseline}, status=503)
        self.assertIs(self.server.events, store)
        self.assert_unavailable()
        with patch("server.save_project"):
            self.api("/api/project", data={**baseline, "expected": baseline})
        self.assertIsNot(self.server.events, store)
        self.assert_events(self.api(EVENTS), [])

    def test_booking_exception_cannot_prevent_explicit_stop_or_subsequent_run(self):
        self.set_input(True)
        self.mode("RUN")
        self.drive_ticks()
        self.assert_io("RUN", output_on=True)
        modes = []

        def fail_booking(before, after):
            modes.append((before, after, self.server.lock.locked()))
            raise RuntimeError("ProbeBuchungsfehler_5d")

        with patch.object(self.server.events, "mode_change", side_effect=fail_booking):
            self.mode("STOP")
        self.assertEqual(modes, [("RUN", "STOP", True)])
        self.assert_io("STOP")
        self.assert_unavailable()
        self.mode("RUN")
        self.drive_ticks()
        self.assert_io("RUN", output_on=True)
        self.assert_unavailable()

    def assert_unavailable(self):
        error = self.api(EVENTS, status=503)
        self.assertEqual(set(error), {"error"})
        self.assertIs(type(error["error"]), str)
        self.assertTrue(error["error"].strip())
        self.assertNotIn("ProbeBuchungsfehler_5d", error["error"])

    def test_corrupted_ring_returns_503_without_partial_history(self):
        self.mode("RUN")
        self.mode("STOP")
        # Beschädige nur den mittleren Sequenzwert: Anfang, Ende, Länge stimmen weiter.
        self.mode("RUN")
        self.mode("STOP")
        ring = self.server.events._events
        with self.server.lock:
            ring[1] = (99, *ring[1][1:])
        self.assert_unavailable()
        self.assert_io("STOP", input_on=False)
        self.mode("RUN")
        self.drive_ticks()
        self.assert_io("RUN", input_on=False)
        self.assert_unavailable()

    def test_fault_stop_may_lose_its_predecessor_only_at_a_discarded_left_edge(self):
        store = self.server.events
        with self.server.lock:
            store.mode_change("STOP", "RUN")
            store.tick("RUN", "STOP", True, detail="INPUT")
            expected = [STOP]
            for i in range(127):
                before, after = ("STOP", "RUN") if i % 2 == 0 else ("RUN", "STOP")
                store.mode_change(before, after)
                expected.append((after, after))
        history = self.api(EVENTS)
        self.assert_events(history, expected, discarded=2)
        fault_stop_text = history["events"][0]["message"]
        self.assertIn("durch scanfehler", fault_stop_text.casefold())
        with self.server.lock:
            # Ein anderer formgültiger STOP steht innen, direkt nach RUN.
            ring = store._events
            self.assertEqual(ring[2][2:4], STOP)
            ring[2] = (*ring[2][:-1], fault_stop_text)
        self.assert_unavailable()

        # Auch eine erste Zeile ohne Vorgänger ist defekt, wenn nie etwas abgeschnitten wurde.
        with self.server.lock:
            self.server.events = EventStore(clock_ms=self.event_clock)
            store = self.server.events
            store.mode_change("RUN", "STOP")
            store._events[0] = (*store._events[0][:-1], fault_stop_text)
        self.assert_unavailable()

    def test_only_successful_replacements_reset_history_and_change_identity(self):
        self.set_input(True)
        self.mode("RUN")
        with patch("runtime._evaluate", side_effect=LookupError("synthetischer Scanfehler")):
            self.drive_ticks()
        runtime, store = self.runtime, self.server.events
        original = self.api(EVENTS)
        original_id = self.assert_events(original, [RUN, FAULT, STOP])
        baseline = project_of(runtime)
        identical = {**baseline, "expected": baseline}
        with patch("server.save_project") as save:
            self.api("/api/project", data={**identical, "program": "S5.I0 := TRUE;"}, status=400)
            self.api("/api/project", data={**identical, "expected": {**baseline, "program": ""}}, status=409)
            save.assert_not_called()
        with patch("server.save_project", side_effect=OSError("synthetischer Speicherfehler")) as save:
            self.api("/api/project", data=identical, status=503)
            save.assert_called_once()
        self.assertIs(self.server.runtime, runtime)
        self.assertIs(self.server.events, store)
        self.assertEqual(self.api(EVENTS), original)

        with patch("server.save_project") as save:
            self.api("/api/project", data=identical)
            save.assert_called_once_with(self.server.project, self.server.runtime)
        self.assertIsNot(self.server.runtime, runtime)
        self.assertIsNot(self.server.events, store)
        fresh_id = self.assert_events(self.api(EVENTS), [])
        self.assertNotEqual(fresh_id, original_id)
        self.assertEqual(project_of(self.server.runtime), baseline)
        self.assert_io("STOP")
        self.mode("RUN")
        self.drive_ticks()
        self.assert_io("RUN", output_on=True)
        self.assertEqual(self.assert_events(self.api(EVENTS), [RUN]), fresh_id)
        self.mode("STOP")
        with patch("server.save_project"):
            self.api("/api/program", data={"program": "S5.Q0 := S5.I15;", "expected": baseline["program"]})
        program_id = self.assert_events(self.api(EVENTS), [])
        self.assertNotIn(program_id, (fresh_id, original_id))

    def test_legacy_memory_server_without_events_keeps_existing_api_and_cycle(self):
        del self.server.events
        self.set_input(True)
        self.mode("RUN")
        self.drive_ticks()
        self.assert_io("RUN", output_on=True)
        self.mode("STOP")
        self.assert_io("STOP")
        baseline = project_of(self.runtime)
        with patch("server.save_project"):
            self.api("/api/project", data={**baseline, "expected": baseline})
        self.assert_io("STOP")


if __name__ == "__main__":
    unittest.main()
