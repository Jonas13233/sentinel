"""Rust-Zeitreihe: ausschließlich lokale Kopien und Speicher-HTTP."""

import io
import json
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace
from unittest import TestCase, skipUnless
from unittest.mock import patch

import server
from tests.monitoring import test_trace as reference
from sentinel.native.rust_scan import LIBRARY
from sentinel.native.rust_trace import RustTrace
from sentinel.monitoring.trace_store import TraceStore


class TraceOption(TestCase):
    def test_explicit_and_unavailable_before_simulator(self):
        for failure in (OSError("intern"), None):
            with (patch("sentinel.native.rust_trace.ctypes.CDLL", side_effect=failure, return_value=object()) as load,
                  patch("server.Simulator") as simulator, redirect_stdout(io.StringIO()),
                  redirect_stderr(io.StringIO()) as errors, patch("server.signal.signal")):
                server.main([])
                load.assert_not_called()
                self.assertIsNone(simulator.call_args.kwargs["trace_encoder"])
                simulator.reset_mock()
                with self.assertRaises(SystemExit) as failed:
                    server.main(["--rust-trace"])
                self.assertEqual(failed.exception.code, 1)
                self.assertIn("Rust-Trace-Codec nicht verfügbar", errors.getvalue())
                self.assertNotIn("intern", errors.getvalue())
                simulator.assert_not_called()


@skipUnless(LIBRARY.is_file(), "Optionalen Rust-Codec zuerst lokal bauen.")
class NativeTrace(TestCase):
    def setUp(self):
        self.encoder = RustTrace()

    def compare(self, store, address, warning=False):
        expected = store.snapshot(address)
        if warning:
            expected["recorder_error"] = True
        payload = self.encoder(store.capture(address), warning)
        self.assertEqual(payload, json.dumps(expected, allow_nan=False).encode())
        return expected

    def test_full_range_separate_station_images_and_gaps(self):
        addresses = [a for a in range(125, -1, -1) if a != 2]
        store = TraceStore(addresses)
        self.compare(store, 0)
        self.compare(store, 125, True)
        for i in range(520):
            mode = "ERROR" if i in (0, 511, 514) else "RUN" if i % 11 else "STOP"
            rows = tuple((a, i + a, (65535 - i) ^ a) for a in addresses)
            store.record(mode, i // 11, (2**64 + i * 877, rows))
            if i in (0, 1, 510, 511, 512):
                self.compare(store, 1, True)
        for address in addresses:
            self.assertEqual(self.compare(store, address)["discarded"], 8)
        with self.assertRaises(ValueError):
            store.capture(2)

    def test_all_words_and_safe_integer_limits(self):
        store = TraceStore([5])
        for i in range(65536):
            store.record("RUN", 0, (i, ((5, i, 65535 - i),)))
            if i % 512 == 511:
                self.compare(store, 5)
        limit = 2**53 - 1
        store.record("STOP", limit, (limit * 1000, ((5, 0, 0),)))
        store.record("RUN", limit, (limit * 1000 + 1000, ((5, 1, 0),)))
        self.assertEqual(self.compare(store, 5, True)["samples"][-1]["mode"], "ERROR")

    def test_malformed_window_rejected(self):
        store = TraceStore([5])
        store.record_gap(0)
        view = store.capture(5)
        for change in (dict(project_id="a"*33), dict(project_id="A"*32), dict(address=2),
                       dict(discarded=1), dict(entries=view.entries*513),
                       dict(entries=((1, 1, "ERROR", 0, None),)),
                       dict(entries=((1, None, "ERROR", 1 << 53, None),))):
            with self.subTest(change=list(change)), self.assertRaises(ValueError):
                self.encoder(replace(view, **change))

    def test_explicit_option_separate_from_scan(self):
        with patch("server.Simulator") as sim, patch("server.signal.signal"), redirect_stdout(io.StringIO()):
            server.main(["--rust-trace"])
        self.assertIsInstance(sim.call_args.kwargs["trace_encoder"], RustTrace)
        self.assertIsNone(sim.call_args.kwargs["rust_backend"])

    def test_stop_overflow_and_replacement_at_ffi_boundary(self):
        handler = reference.SimulatorTraceTest()
        handler.setUp()
        handler._stop_during_export(self.encoder)

    def test_http_status_guards_and_bad_return_do_not_touch_ring(self):
        handler = reference.SimulatorTraceTest()
        handler.setUp()
        sim = handler.server
        sim.trace_encoder = self.encoder
        empty = self.encoder(sim.trace.capture(5))
        runtime = sim.runtime
        runtime.set_mode("RUN")
        runtime.set_input(5, 15, True)
        reference.drive_ticks(sim, 1)
        with patch.object(self.encoder, "_encode", side_effect=AssertionError) as forbidden:
            handler.api("/api/trace?address=2", status=400)
            handler.api("/api/trace?address=6", status=400)
            handler.api(reference.TRACE, headers={"Host": "foreign.invalid"}, status=403)
            forbidden.assert_not_called()
        for result in (-2, 0, 65536, 100000):
            with patch.object(self.encoder, "_encode", return_value=result) as encode:
                handler.api(reference.TRACE, status=503)
                encode.assert_called_once()
            self.assertEqual((runtime.mode, runtime.stop_generation, sim.trace.sequence), ("RUN", 0, 1))

        def missing_tick(image, length, output, capacity):
            output[:len(empty)] = empty
            return len(empty)

        with patch.object(self.encoder, "_encode", missing_tick):
            handler.api(reference.TRACE, status=503)
        self.assertEqual(handler.api(reference.TRACE), sim.trace.snapshot(5))
        stopped = handler.api("/api/mode", data={"mode": "STOP"})
        self.assertEqual(stopped["stations"][1]["outputs"], 0)
        reference.drive_ticks(sim, 1)
        self.assertEqual(handler.api(reference.TRACE)["samples"][-1]["mode"], "STOP")
        sim.trace.mark_broken()
        with patch.object(self.encoder, "_encode") as encode:
            handler.api(reference.TRACE, status=503)
            encode.assert_not_called()
