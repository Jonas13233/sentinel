"""Offline-Regressionen für die flüchtige Signalaufzeichnung des Simulators."""

import io
import json
import threading
import unittest
from http.server import ThreadingHTTPServer
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

from sentinel.projects.project_store import build_runtime, project_of
from runtime import Runtime
from server import Handler, Simulator
from sentinel.monitoring.trace_store import TraceStore, TraceWindow


TRACE = "/api/trace?address=5"
MAX_SAFE_US = 2**53 - 1


def row(seq, t_us, mode, generation, inputs=None, outputs=None):
    return {"seq": seq, "t_us": t_us, "mode": mode, "stop_generation": generation,
            "inputs": inputs, "outputs": outputs}


def drive_ticks(server, count):
    # Echter cycle(), aber ohne Listener, Thread oder möglicherweise blockierendes wait().
    if not server._ready.is_set():
        raise AssertionError("Der Simulator wurde nicht für Ticks freigegeben.")
    with (patch.object(server._ready, "wait", return_value=True) as ready,
          patch.object(server.done, "wait", side_effect=[False] * count + [True]) as wait):
        Simulator.cycle(server)
    ready.assert_called_once_with()
    wait.assert_has_calls([call(0.05)] * (count + 1))


class MemoryHandler(Handler):
    def setup(self):
        self.rfile = io.BytesIO(self.request)
        self.wfile = io.BytesIO()
        self.connection = Mock()
        self.send_under_lock = []

    def _send_bytes(self, code, body, mime, *, event_project=None):
        self.send_under_lock.append(self.server.lock.locked())
        return super()._send_bytes(code, body, mime, event_project=event_project)

    def finish(self):
        pass

    def log_message(self, format, *args):
        pass


class TraceAssertions(unittest.TestCase):
    def assert_snapshot(self, snapshot, address, samples, *, discarded=0, recorder_error=False):
        self.assertIs(type(snapshot), dict)
        project_id = snapshot["project_id"]
        self.assertIs(type(project_id), str)
        self.assertRegex(project_id, r"\A[0-9a-f]{32}\Z")
        expected = {"version": 1, "project_id": project_id, "address": address,
                    "capacity": 512, "discarded": discarded, "samples": samples}
        if recorder_error:
            self.assertIs(snapshot["recorder_error"], True)
            expected["recorder_error"] = True
        self.assertEqual(snapshot, expected)
        for field in ("version", "address", "capacity", "discarded"):
            self.assertIs(type(snapshot[field]), int, field)
        self.assertIs(type(snapshot["samples"]), list)
        for sample in snapshot["samples"]:
            self.assertIs(type(sample), dict)
            self.assertIs(type(sample["mode"]), str)
            for field in ("seq", "stop_generation", "t_us", "inputs", "outputs"):
                if sample["mode"] != "ERROR" or field in ("seq", "stop_generation"):
                    self.assertIs(type(sample[field]), int, (sample["seq"], field))
        return project_id


class RuntimeTraceTest(TraceAssertions):
    def test_tick_records_the_committed_scan_not_later_inputs_and_scan_has_no_hook(self):
        clock = Mock(side_effect=[61, 647_092])
        runtime = Runtime((6, 5), clock_ns=clock)
        runtime.set_program("S6.Q15 := S5.I0; S5.Q0 := S6.I15;")
        runtime.set_input(6, 15, True)
        runtime.set_input(5, 0, True)
        record = Mock()
        scan = runtime.scan

        def scan_then_change_inputs(*args, **kwargs):
            outputs = scan(*args, **kwargs)
            runtime.set_input(5, 0, False)
            return outputs

        with patch.object(runtime, "state") as state:
            self.assertIsNone(runtime.tick(record=record))
            runtime.set_mode("RUN")
            with patch.object(runtime, "scan", side_effect=scan_then_change_inputs):
                self.assertIsNone(runtime.tick(record=record))
            state.assert_not_called()
        self.assertEqual(clock.call_args_list, [call(), call()])
        self.assertEqual(record.call_count, 2)
        for args, mode, stamp, words in (
            (record.call_args_list[0].args, "STOP", 61, [(6, 32768, 0), (5, 1, 0)]),
            (record.call_args_list[1].args, "RUN", 647_092, [(6, 32768, 32768), (5, 1, 1)]),
        ):
            recorded_mode, generation, sample = args
            self.assertEqual((recorded_mode, generation), (mode, 0))
            self.assertIs(type(sample), tuple)
            self.assertEqual(sample[0], stamp)
            self.assertIs(type(sample[1]), tuple)
            self.assertTrue(all(type(station) is tuple for station in sample[1]))
            self.assertCountEqual(sample[1], words)
        self.assertEqual(runtime.state()["stations"][1], {"address": 5, "inputs": 0, "outputs": 1})
        self.assertEqual(runtime.scan({6: 0, 5: 0}, now_ns=800_000), {6: 0, 5: 0})
        self.assertEqual(record.call_count, 2)
        self.assertEqual(clock.call_count, 2)

    def test_real_ticks_keep_scan_impulse_error_gaps_and_stop_segments(self):
        origin = 8_500_000_123
        offsets = (0, 50_123_456, 60_001_999, 121_544_800, 121_545_001,
                   254_000_000, 300_002_000, 300_002_500)
        clock = Mock(side_effect=[OSError("synthetischer Uhrfehler"), *(origin + n for n in offsets)])
        runtime = Runtime((5,), clock_ns=clock)
        runtime.set_program("S5.Q0 := S5.I0; S5.Q15 := S5.I15;")
        store = TraceStore((5,))
        record = Mock(wraps=store.record)

        self.assertIsNone(runtime.tick(record=record))
        record.assert_called_once_with("ERROR", 1, None)
        self.assertIn("Uhrfehler", runtime.state()["scan_error"])
        runtime.tick(record=record)  # Erste gültige Zeit in STOP, mit weiter sichtbarem Fehler.
        runtime.set_mode("RUN")
        runtime.tick(record=record)
        for value in (True, False):
            runtime.set_input(5, 0, value)
            runtime.set_input(5, 15, value)
            runtime.tick(record=record)
        runtime.set_mode("STOP")
        runtime.set_mode("RUN")  # Zwischen zwei RUN-Proben, ohne STOP-Probe dazwischen.
        runtime.set_input(5, 0, True)
        runtime.tick(record=record)

        with patch("runtime._evaluate", side_effect=[True, LookupError("zweite Zuweisung")]):
            runtime.tick(record=record)
        record.assert_called_with("ERROR", 3, None)
        fault = runtime.state()["scan_error"]
        self.assertIn("zweite Zuweisung", fault)
        runtime.set_input(5, 15, True)
        with patch("runtime._evaluate") as evaluator:
            runtime.tick(record=record)
            runtime.tick(record=record)
            evaluator.assert_not_called()
        self.assertEqual(runtime.state()["scan_error"], fault)
        self.assertEqual(clock.call_args_list, [call()] * 9)
        self.assert_snapshot(store.snapshot(5), 5, [
            row(1, None, "ERROR", 1), row(2, 0, "STOP", 1, 0, 0),
            row(3, 50_123, "RUN", 1, 0, 0), row(4, 60_001, "RUN", 1, 32769, 32769),
            row(5, 121_544, "RUN", 1, 0, 0), row(6, 121_545, "RUN", 2, 1, 1),
            row(7, None, "ERROR", 3), row(8, 300_002, "STOP", 3, 32769, 0),
            row(9, 300_002, "STOP", 3, 32769, 0),
        ])

    def test_raw_clock_reversal_across_stop_is_only_a_trace_error_even_in_same_microsecond(self):
        clock = Mock(side_effect=[5000, 6001, 6000, 6500])
        runtime = Runtime((5,), clock_ns=clock)
        store = TraceStore((5,))
        runtime.set_mode("RUN")
        runtime.tick(record=store.record)
        runtime.tick(record=store.record)
        runtime.set_mode("STOP")
        runtime.set_mode("RUN")
        runtime.set_input(5, 0, True)
        runtime.tick(record=store.record)
        self.assertEqual((runtime.mode, runtime.stop_generation), ("RUN", 1))
        self.assertEqual(runtime.state()["stations"][0]["outputs"], 1)
        self.assertNotIn("scan_error", runtime.state())
        runtime.set_input(5, 0, False)
        runtime.tick(record=store.record)
        self.assert_snapshot(store.snapshot(5), 5, [
            row(1, 0, "RUN", 0, 0, 0), row(2, 1, "RUN", 0, 0, 0),
            row(3, None, "ERROR", 1), row(4, 1, "RUN", 1, 0, 0),
        ])

    def test_only_relative_microseconds_have_the_safe_integer_limit(self):
        origin = 2**64
        clock = Mock(side_effect=[origin, origin + MAX_SAFE_US * 1000 + 999,
                                  origin + (MAX_SAFE_US + 1) * 1000])
        runtime = Runtime((5,), clock_ns=clock)
        store = TraceStore((5,))
        runtime.set_mode("RUN")
        runtime.tick(record=store.record)
        runtime.tick(record=store.record)
        runtime.set_input(5, 0, True)
        runtime.tick(record=store.record)
        self.assertEqual((runtime.mode, runtime.stop_generation), ("RUN", 0))
        self.assertEqual(runtime.state()["stations"][0]["outputs"], 1)
        self.assertNotIn("scan_error", runtime.state())
        self.assert_snapshot(store.snapshot(5), 5, [
            row(1, 0, "RUN", 0, 0, 0), row(2, MAX_SAFE_US, "RUN", 0, 0, 0),
            row(3, None, "ERROR", 0),
        ])

    def test_recorder_exception_does_not_change_runtime_or_escape_tick(self):
        runtime = Runtime((5,), clock_ns=Mock(side_effect=[8000, 9000]))
        runtime.set_mode("RUN")
        runtime.set_input(5, 0, True)
        broken = Mock(side_effect=RuntimeError("synthetischer Recorderfehler"))
        self.assertIsNone(runtime.tick(record=broken))
        broken.assert_called_once_with("RUN", 0, (8000, ((5, 1, 1),)))
        self.assertTrue(runtime.trace_error)
        self.assertEqual((runtime.mode, runtime.stop_generation), ("RUN", 0))
        self.assertEqual(runtime.state()["stations"][0]["outputs"], 1)
        self.assertNotIn("scan_error", runtime.state())
        runtime.set_input(5, 0, False)
        record = Mock()
        self.assertIsNone(runtime.tick(record=record))
        record.assert_called_once_with("RUN", 0, (9000, ((5, 0, 0),)))


class TraceStoreTest(TraceAssertions):
    def test_exact_capacity_all_125_stations_error_slots_and_copy_isolation(self):
        addresses = [a for a in range(125, -1, -1) if a != 2]
        store = TraceStore(addresses)
        configured = tuple(addresses)
        self.assertEqual(len(configured), 125)
        addresses.clear()
        project_id = self.assert_snapshot(store.snapshot(0), 0, [])

        def word(seq, address):
            return (seq * 257 + address) & 0xFFFF

        def expected(seq, address):
            generation = 1 if seq < 513 else 2
            if seq in (1, 513):
                return row(seq, None, "ERROR", generation)
            value = word(seq, address)
            return row(seq, (seq - 2) * 2731 // 1000, "RUN", generation, value, 0xFFFF ^ value)

        for seq in range(1, 521):
            if seq in (1, 513):
                store.record("ERROR", 1 if seq == 1 else 2, None)
            else:
                words = tuple((address, word(seq, address), 0xFFFF ^ word(seq, address))
                              for address in configured)
                store.record("RUN", 1 if seq < 513 else 2, (10_000 + seq * 2731, words))
            if seq in (512, 513, 520):
                discarded = seq - 512
                self.assertEqual(self.assert_snapshot(store.snapshot(125), 125, [
                    expected(tick, 125) for tick in range(discarded + 1, seq + 1)
                ], discarded=discarded), project_id)

        for address in configured:
            with self.subTest(address=address):
                snapshot = store.snapshot(address)
                self.assertEqual((snapshot["project_id"], snapshot["address"], snapshot["discarded"]),
                                 (project_id, address, 8))
                self.assertEqual(len(snapshot["samples"]), 512)
                for tick in (9, 512, 513, 520):
                    self.assertEqual(snapshot["samples"][tick - 9], expected(tick, address))
        edited = store.snapshot(0)
        edited["samples"][0]["inputs"] = -1
        edited["samples"].clear()
        edited["project_id"] = "foreign"
        self.assertEqual(self.assert_snapshot(store.snapshot(0), 0, [
            expected(tick, 0) for tick in range(9, 521)
        ], discarded=8), project_id)

    def test_foreign_or_non_integer_snapshot_addresses_fail(self):
        store = TraceStore((0, 1, 125))
        for address in (2, 3, -1, 126, "1", True, False, 1.0, None):
            with self.subTest(address=address), self.assertRaises(ValueError):
                store.snapshot(address)

    def test_malformed_images_publish_only_error_gaps(self):
        valid = ((5, 7, 9), (6, 65535, 32768))
        for words in (
            valid[:1], (valid[0], valid[0]), (valid[0], (7, 0, 0)),
            ((5.0, 7, 9), valid[1]), ((5, True, 9), valid[1]),
            ((5, 7, -1), valid[1]), ((5, 65536, 9), valid[1]),
            ((5, 7, 1.0), valid[1]),
        ):
            with self.subTest(words=words):
                store = TraceStore((5, 6))
                store.record("RUN", 0, (1000, words))
                store.record("RUN", 0, (2500, valid))
                for address, inputs, outputs in valid:
                    self.assert_snapshot(store.snapshot(address), address, [
                        row(1, None, "ERROR", 0), row(2, 0, "RUN", 0, inputs, outputs),
                    ])

    def test_invalid_mode_or_generation_does_not_mutate_ring(self):
        store = TraceStore((5,))
        store.record("STOP", 1, (1000, ((5, 1, 0),)))
        before = store.snapshot(5)
        for mode, generation in (("stop", 1), ("STOP", 0), ("STOP", True),
                                 ("STOP", 1.0), ("STOP", MAX_SAFE_US + 1)):
            with self.subTest(mode=mode, generation=generation), self.assertRaises(ValueError):
                store.record(mode, generation, (2000, ((5, 1, 0),)))
        self.assertEqual(store.snapshot(5), before)


class SimulatorTraceTest(TraceAssertions):
    def setUp(self):
        self.clock = Mock(side_effect=[77_000, 77_001, 61_077_444])
        runtime = Runtime((0, 5, 125), clock_ns=self.clock)
        runtime.set_program("S5.Q15 := S5.I15;")
        ready = threading.Event()
        ready.set()
        self.server = SimpleNamespace(server_address=("127.0.0.1", 8080), server_port=8080,
                                      lock=threading.Lock(), project=None, runtime=runtime,
                                      trace=TraceStore((0, 5, 125)), done=threading.Event(), _ready=ready)

    def request_bytes(self, path, *, data=None, headers=None):
        method = "GET" if data is None else "POST"
        body = b"" if data is None else json.dumps(data).encode()
        fields = {"Host": "127.0.0.1:8080", "Content-Type": "application/json",
                  "Content-Length": str(len(body)), **(headers or {})}
        request = (f"{method} {path} HTTP/1.1\r\n" + "".join(f"{k}: {v}\r\n" for k, v in fields.items())
                   + "\r\n").encode() + body
        handler = MemoryHandler(request, ("127.0.0.1", 10000), self.server)
        if method == "GET" and path.startswith("/api/trace"):
            self.assertEqual(handler.send_under_lock, [False])
        head, _, response = handler.wfile.getvalue().partition(b"\r\n\r\n")
        status, *fields = head.decode("iso-8859-1").split("\r\n")
        return int(status.split()[1]), dict(line.split(": ", 1) for line in fields), response

    def api(self, path, *, data=None, headers=None, status=200):
        actual, response_headers, response = self.request_bytes(path, data=data, headers=headers)
        self.assertEqual(actual, status, response)
        self.assertEqual(response_headers["Content-Type"], "application/json; charset=utf-8")
        return json.loads(response)

    def test_simulator_start_and_real_bounded_cycle_with_mock_listener_and_clock_thread(self):
        def mock_bind(server, address, handler):
            server.server_address = address
            server.server_port = address[1]
            self.assertIs(handler, Handler)

        runtime = self.server.runtime
        with (patch.object(ThreadingHTTPServer, "__init__", autospec=True, side_effect=mock_bind),
              patch.object(ThreadingHTTPServer, "server_close", autospec=True),
              patch("server.load_project", return_value=runtime),
              patch("server.threading.Thread") as thread):
            thread.return_value.ident = None
            with Simulator() as server:
                self.server = server
                thread.return_value.start.assert_called_once_with()
                first_id = self.assert_snapshot(self.api(TRACE), 5, [])
                self.clock.assert_not_called()
                with patch.object(runtime, "state") as state:
                    drive_ticks(server, 1)
                    runtime.set_mode("RUN")
                    runtime.set_input(5, 15, True)
                    drive_ticks(server, 2)
                    state.assert_not_called()
                samples = [row(1, 0, "STOP", 0, 0, 0), row(2, 0, "RUN", 0, 32768, 32768),
                           row(3, 61_000, "RUN", 0, 32768, 32768)]
                self.assertEqual(self.assert_snapshot(self.api(TRACE), 5, samples), first_id)
                self.assertEqual(self.api("/api/mode", data={"mode": "STOP"})["mode"], "STOP")
                self.assertEqual(self.assert_snapshot(self.api(TRACE), 5, samples), first_id)
                self.assertEqual(self.clock.call_args_list, [call()] * 3)

    def test_get_is_guarded_canonical_station_only_and_does_not_record(self):
        snapshot = self.api(TRACE)
        project_id = self.assert_snapshot(snapshot, 5, [])
        for address in (0, 125):
            self.assertEqual(self.assert_snapshot(self.api(f"/api/trace?address={address}"), address, []),
                             project_id)
        for query in ("", "?", "?address", "?address=", "?address=05", "?address=00",
                      "?address=-0", "?address=%2B5", "?address=5.0", "?address=5%20",
                      "?address=%EF%BC%95", "?address=2", "?address=3", "?address=126",
                      "?address=" + "9" * 100, "?station=5", "?address=5&address=5",
                      "?address=5&extra=1", "?address=5&"):
            with self.subTest(query=query):
                self.api("/api/trace" + query, status=400)
        for headers in ({"Host": "foreign.invalid"}, {"Origin": "http://foreign.invalid"}):
            self.api(TRACE, headers=headers, status=403)
        self.assertIn(self.request_bytes(TRACE, data={})[0], (404, 405))

        runtime = self.server.runtime
        with patch.object(runtime, "scan") as scan, patch.object(runtime, "tick") as tick:
            state = self.api("/api/input", data={"address": 5, "bit": 15, "value": True})
            self.assertEqual(state["stations"][1], {"address": 5, "inputs": 32768, "outputs": 0})
            self.assertEqual(self.api("/api/state"), state)
            self.assertEqual(set(state), set(runtime.state()) | {"run_epoch"})
            encode = json.dumps

            def encode_unlocked(*args, **kwargs):
                self.assertFalse(self.server.lock.locked(), "JSON-Konvertierung im Simulator-Lock")
                return encode(*args, **kwargs)

            original_capture = TraceStore.capture

            def capture_locked(store, address):
                self.assertTrue(self.server.lock.locked(), "Momentaufnahme ohne Simulator-Lock")
                return original_capture(store, address)

            with (patch("server.json.dumps", side_effect=encode_unlocked),
                  patch.object(TraceStore, "capture", autospec=True, side_effect=capture_locked) as take_snapshot):
                self.assertEqual(self.api(TRACE), snapshot)
                take_snapshot.assert_called_once_with(self.server.trace, 5)
            scan.assert_not_called()
            tick.assert_not_called()
            self.clock.assert_not_called()
        drive_ticks(self.server, 1)
        self.assertEqual(self.assert_snapshot(self.api(TRACE), 5, [row(1, 0, "STOP", 0, 32768, 0)]),
                         project_id)

    def test_snapshot_does_not_block_stop_or_mix_projects(self):
        self._stop_during_export(None)

    def _stop_during_export(self, encoder):
        server = self.server
        runtime = server.runtime
        runtime.set_mode("RUN")
        runtime.set_input(5, 15, True)
        runtime.tick(record=server.trace.record)
        self.assertEqual(runtime.state()["stations"][1]["outputs"], 32768)
        for i in range(520):
            server.trace.record("RUN", 0, (78_000 + i*1000, ((5, i, 65535-i), (125, 3, 0), (0, 1, 0))))
        runtime._trace_error = "Recorderwarnung"
        expected = server.trace.snapshot(5)
        expected["recorder_error"] = True
        self.assertEqual((len(expected["samples"]), expected["discarded"]), (512, 9))
        entered, release = threading.Event(), threading.Event()
        server.trace_encoder = encoder
        owner, method = (TraceWindow, "snapshot") if encoder is None else (encoder, "_encode")
        original = getattr(owner, method)

        def paused(*args):
            entered.set()
            if not release.wait(3):
                raise AssertionError("Aufbereitung wartete auf STOP.")
            return original(*args)

        result = []
        with patch.object(owner, method, paused):
            reader = threading.Thread(target=lambda: result.append(self.request_bytes(TRACE)), daemon=True)
            reader.start()
            try:
                self.assertTrue(entered.wait(3))
                self.assertFalse(server.lock.locked())
                stopped = self.api("/api/mode", data={"mode": "STOP"})
                self.assertEqual((stopped["mode"], stopped["stations"][1]["outputs"]), ("STOP", 0))
                self.assertFalse(release.is_set())
                for _ in range(512):
                    server.trace.record_gap(runtime.stop_generation)
                with patch("server.save_project"):
                    self.api("/api/project", data={"addresses": [5], "program": "", "expected": project_of(runtime)})
                self.assertNotEqual(server.trace.capture(5).project_id, expected["project_id"])
            finally:
                release.set()
                reader.join(3)
                self.assertFalse(reader.is_alive())
        (status, headers, body), = result
        self.assertEqual(status, 200)
        self.assertEqual(body, json.dumps(expected, allow_nan=False).encode())
        self.assertEqual(int(headers["Content-Length"]), len(body))
        self.assertEqual(self.api(TRACE), server.trace.snapshot(5))

    def test_frozen_ring_and_render_failure_do_not_disable_stop_or_recording(self):
        trace = self.server.trace
        drive_ticks(self.server, 1)
        window = trace.capture(5)
        with self.assertRaises(TypeError):
            window.entries[0][4][5] = (5, 8, 1)
        with patch.object(TraceWindow, "snapshot", side_effect=RuntimeError("intern")):
            self.assertNotIn("intern", self.api(TRACE, status=503)["error"])
        original = json.dumps

        def fail_trace(body, **options):
            if "samples" in body:
                raise TypeError("intern")
            return original(body, **options)

        with patch("server.json.dumps", fail_trace):
            self.assertNotIn("intern", self.api(TRACE, status=503)["error"])
        self.assertFalse(trace.broken)
        self.assertEqual(self.api("/api/mode", data={"mode": "STOP"})["mode"], "STOP")
        drive_ticks(self.server, 1)
        self.assertEqual(len(window.snapshot()["samples"]), 1)
        self.assertEqual(len(self.api(TRACE)["samples"]), 2)

    def _check_recorder_exception(self, *, booked):
        runtime, trace = self.server.runtime, self.server.trace
        runtime.set_mode("RUN")
        drive_ticks(self.server, 1)
        samples = [row(1, 0, "RUN", 0, 0, 0)]
        project_id = self.assert_snapshot(self.api(TRACE), 5, samples)

        runtime.set_mode("STOP")
        runtime.set_mode("RUN")
        runtime.set_input(5, 15, True)
        record = trace.record

        def fail(mode, generation, sample):
            if booked:
                record(mode, generation, sample)
            raise RuntimeError("synthetischer interner Fehler vor/nach der Buchung")

        with patch.object(trace, "record", side_effect=fail) as fault:
            drive_ticks(self.server, 1)
            fault.assert_called_once()
        self.assertTrue(runtime.trace_error)
        self.assertEqual((runtime.mode, runtime.stop_generation), ("RUN", 1))
        state = self.api("/api/state")
        self.assertNotIn("scan_error", state)
        self.assertEqual(state["stations"][1], {"address": 5, "inputs": 32768, "outputs": 32768})

        samples.append(row(2, 0, "RUN", 1, 32768, 32768) if booked else row(2, None, "ERROR", 1))
        self.assertEqual(self.assert_snapshot(self.api(TRACE), 5, samples, recorder_error=True), project_id)
        other_samples = [row(1, 0, "RUN", 0, 0, 0),
                         row(2, 0, "RUN", 1, 0, 0) if booked else row(2, None, "ERROR", 1)]
        self.assertEqual(self.assert_snapshot(self.api("/api/trace?address=125"), 125, other_samples,
                                              recorder_error=True), project_id)

        runtime.set_input(5, 15, False)
        drive_ticks(self.server, 1)
        samples.append(row(3, 61_000, "RUN", 1, 0, 0))
        self.assertEqual(self.assert_snapshot(self.api(TRACE), 5, samples, recorder_error=True), project_id)
        self.assertEqual(self.api("/api/state")["stations"][1]["outputs"], 0)
        self.assertEqual(self.api("/api/mode", data={"mode": "STOP"})["mode"], "STOP")
        self.assertEqual(self.assert_snapshot(self.api(TRACE), 5, samples, recorder_error=True), project_id)

        baseline = project_of(runtime)
        with patch("server.save_project"):
            self.api("/api/project", data={**baseline, "expected": baseline})
        self.assertIsNot(self.server.trace, trace)
        self.assertIsNone(self.server.runtime.trace_error)
        self.assertNotEqual(self.assert_snapshot(self.api(TRACE), 5, []), project_id)

    def test_cycle_recorder_exception_before_booking_inserts_exactly_one_error_gap(self):
        self._check_recorder_exception(booked=False)

    def test_cycle_recorder_exception_after_booking_keeps_the_tick_without_rebooking(self):
        self._check_recorder_exception(booked=True)

    def test_uncertain_booking_disables_trace_until_successful_project_replacement(self):
        runtime, trace = self.server.runtime, self.server.trace
        project_id = self.assert_snapshot(self.api(TRACE), 5, [])
        runtime.set_mode("RUN")
        runtime.set_input(5, 15, True)
        record = trace.record
        raw_error = "Rohdetail-des-synthetischen-Recorderfehlers"

        def book_twice_then_fail(*args):
            record(*args)
            record(*args)
            raise RuntimeError(raw_error)

        def assert_trace_unavailable():
            response = self.api(TRACE, status=503)
            self.assertIs(type(response["error"]), str)
            self.assertRegex(response["error"].casefold(), r"nicht verfügbar|recorderfehler")
            self.assertNotIn(raw_error, json.dumps(response))

        with patch.object(trace, "record", side_effect=book_twice_then_fail):
            drive_ticks(self.server, 1)
        assert_trace_unavailable()
        self.assertEqual(self.api("/api/state")["stations"][1]["outputs"], 32768)
        runtime.set_input(5, 15, False)
        drive_ticks(self.server, 1)
        self.assertEqual((runtime.mode, runtime.stop_generation), ("RUN", 0))
        self.assertEqual(self.api("/api/state")["stations"][1]["outputs"], 0)
        assert_trace_unavailable()

        runtime.set_input(5, 15, True)
        drive_ticks(self.server, 1)
        self.assertEqual(self.api("/api/state")["stations"][1]["outputs"], 32768)
        stopped = self.api("/api/mode", data={"mode": "STOP"})
        self.assertEqual((stopped["mode"], stopped["stations"][1]["outputs"]), ("STOP", 0))
        baseline = project_of(runtime)
        replacement = {**baseline, "expected": baseline}
        with patch("server.save_project", side_effect=OSError("synthetischer Schreibfehler")):
            self.api("/api/project", data=replacement, status=503)
        self.assertIs(self.server.trace, trace)
        assert_trace_unavailable()
        with patch("server.save_project"):
            self.api("/api/project", data=replacement)
        new_id = self.assert_snapshot(self.api(TRACE), 5, [])
        self.assertNotEqual(new_id, project_id)
        drive_ticks(self.server, 1)
        self.assertEqual(self.assert_snapshot(self.api(TRACE), 5, [row(1, 0, "STOP", 0, 32768, 0)]), new_id)

    def test_cycle_ordinary_error_gaps_do_not_set_recorder_warning(self):
        self.clock.side_effect = [77_000, OSError("synthetischer Scanfehler"), 76_999, 80_999]
        runtime = self.server.runtime
        runtime.set_mode("RUN")
        runtime.set_input(5, 15, True)
        drive_ticks(self.server, 4)
        self.assertIn("Scanfehler", self.api("/api/state")["scan_error"])
        self.assertIsNone(runtime.trace_error)
        self.assert_snapshot(self.api(TRACE), 5, [
            row(1, 0, "RUN", 0, 32768, 32768), row(2, None, "ERROR", 1),
            row(3, None, "ERROR", 1), row(4, 3, "STOP", 1, 32768, 0),
        ])

    def test_simulator_serves_trace_assets(self):
        for path, mime in (("/trace.js", "text/javascript"), ("/trace.css", "text/css")):
            with self.subTest(path=path):
                status, headers, body = self.request_bytes(path)
                self.assertEqual(status, 200)
                self.assertEqual(headers["Content-Type"], f"{mime}; charset=utf-8")
                self.assertTrue(body.strip())

    def test_failed_replacement_preserves_ring_and_success_resets_even_identical_content(self):
        runtime, trace = self.server.runtime, self.server.trace
        runtime.set_input(5, 15, True)
        drive_ticks(self.server, 1)
        baseline = project_of(runtime)
        original = self.api(TRACE)
        original_id = self.assert_snapshot(original, 5, [row(1, 0, "STOP", 0, 32768, 0)])
        identical = {**baseline, "expected": baseline}
        with patch("server.save_project") as save:
            self.api("/api/project", data={**identical, "program": "S5.I0 := TRUE;"}, status=400)
            self.api("/api/project", data={**identical, "expected": {**baseline, "program": ""}}, status=409)
            save.assert_not_called()
        with patch("server.save_project", side_effect=OSError("synthetischer Schreibfehler")) as save:
            self.api("/api/project", data=identical, status=503)
            save.assert_called_once()
        self.assertIs(self.server.runtime, runtime)
        self.assertIs(self.server.trace, trace)
        self.assertEqual(self.api(TRACE), original)
        drive_ticks(self.server, 1)
        self.assertEqual(self.assert_snapshot(self.api(TRACE), 5, [
            row(1, 0, "STOP", 0, 32768, 0), row(2, 0, "STOP", 0, 32768, 0),
        ]), original_id)

        with patch("server.save_project") as save:
            self.api("/api/project", data=identical)
            self.assertIsNot(self.server.runtime, runtime)
            save.assert_called_once_with(self.server.project, self.server.runtime)
            self.assertEqual(project_of(save.call_args.args[1]), baseline)
        self.assertIsNot(self.server.trace, trace)
        identical_id = self.assert_snapshot(self.api(TRACE), 5, [])
        self.assertNotEqual(identical_id, original_id)
        drive_ticks(self.server, 1)
        self.assertEqual(self.assert_snapshot(self.api(TRACE), 5, [row(1, 0, "STOP", 0, 32768, 0)]),
                         identical_id)

        with patch("server.save_project"):
            self.api("/api/program", data={"program": "S5.Q0 := S5.I15;", "expected": baseline["program"]})
            program_id = self.assert_snapshot(self.api(TRACE), 5, [])
            self.assertNotIn(program_id, (identical_id, original_id))
            self.api("/api/project", data={"addresses": [7], "program": "S7.Q0 := TRUE;",
                                           "expected": project_of(self.server.runtime)})
        self.api(TRACE, status=400)
        new_id = self.assert_snapshot(self.api("/api/trace?address=7"), 7, [])
        self.assertNotIn(new_id, (original_id, identical_id, program_id))

    def _replace_with_interleaving(self, path, data, change, *, status=200):
        def prepare(draft):
            # Ein Retry scheitert sofort, bevor er den Zwischenschritt wiederholt.
            self.assertEqual(build.call_count, 1, "Projektvorbereitung wurde wiederholt.")
            self.assertFalse(self.server.lock.locked(), "Projektvorbereitung unter Simulator-Lock")
            replacement = build_runtime(draft)
            with self.server.lock:
                change()
            return replacement

        with (patch("server.build_runtime", side_effect=prepare) as build,
              patch("server.save_project") as save):
            response = self.api(path, data=data, status=status)
        build.assert_called_once()
        return response, save

    def test_prepared_replacement_rejects_an_identical_foreign_project_without_retry(self):
        runtime, trace = self.server.runtime, self.server.trace
        baseline = project_of(runtime)
        program = "S5.Q0 := S5.I15;"
        for path, data in (
            ("/api/project", {**baseline, "program": program, "expected": baseline}),
            ("/api/program", {"program": program, "expected": baseline["program"]}),
        ):
            with self.subTest(path=path):
                self.server.runtime, self.server.trace = runtime, trace
                foreign = build_runtime(baseline)
                foreign.set_input(5, 2, True)
                foreign_trace = TraceStore(baseline["addresses"])
                foreign_trace.record("STOP", 0, (1_000, ((0, 0, 0), (5, 4, 0), (125, 0, 0))))
                snapshot = foreign_trace.snapshot(5)
                self.assert_snapshot(snapshot, 5, [row(1, 0, "STOP", 0, 4, 0)])
                self.assertEqual(project_of(foreign), baseline)

                def install_foreign():
                    self.server.runtime, self.server.trace = foreign, foreign_trace

                _, save = self._replace_with_interleaving(path, data, install_foreign, status=409)
                save.assert_not_called()
                self.assertIs(self.server.runtime, foreign)
                self.assertIs(self.server.trace, foreign_trace)
                self.assertEqual(self.api(TRACE), snapshot)

    def _assert_prepared_replacement_rejects_mode_changes(self, modes, status):
        runtime, trace = self.server.runtime, self.server.trace
        drive_ticks(self.server, 1)
        snapshot = self.api(TRACE)
        baseline = project_of(runtime)
        generation = runtime.stop_generation

        def change_mode():
            for mode in modes:
                runtime.set_mode(mode)

        response, save = self._replace_with_interleaving(
            "/api/project", {**baseline, "expected": baseline}, change_mode, status=status,
        )
        save.assert_not_called()
        self.assertIs(self.server.runtime, runtime)
        self.assertIs(self.server.trace, trace)
        self.assertEqual(self.api(TRACE), snapshot)
        self.assertEqual(runtime.mode, modes[-1])
        self.assertEqual(runtime.stop_generation, generation + modes.count("STOP"))
        return response

    def test_prepared_replacement_rejects_stop_while_already_stopped(self):
        self._assert_prepared_replacement_rejects_mode_changes(("STOP",), 409)

    def test_prepared_replacement_rejects_run_then_stop(self):
        self._assert_prepared_replacement_rejects_mode_changes(("RUN", "STOP"), 409)

    def test_prepared_replacement_keeps_the_existing_run_error(self):
        response = self._assert_prepared_replacement_rejects_mode_changes(("RUN",), 400)
        self.assertEqual(response, {"error": "Projektänderungen sind nur in STOP erlaubt."})

    def test_prepared_replacement_keeps_latest_simulated_inputs_in_stop(self):
        runtime, trace = self.server.runtime, self.server.trace
        runtime.set_input(5, 15, True)
        baseline = project_of(runtime)

        def change_inputs():
            runtime.set_input(5, 15, False)
            runtime.set_input(5, 0, True)

        state, save = self._replace_with_interleaving(
            "/api/project", {**baseline, "expected": baseline}, change_inputs,
        )
        save.assert_called_once_with(self.server.project, self.server.runtime)
        self.assertIsNot(self.server.runtime, runtime)
        self.assertIsNot(self.server.trace, trace)
        self.assertEqual(state["mode"], "STOP")
        self.assertEqual(state["stations"][1], {"address": 5, "inputs": 1, "outputs": 0})
        self.assertEqual(self.api("/api/state"), state)
        self.assert_snapshot(self.api(TRACE), 5, [])


if __name__ == "__main__":
    unittest.main()
