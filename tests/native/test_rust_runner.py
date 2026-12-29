"""Fester Runner: lokale V1-Datei, kontrollierte Uhr und ausschließlich Speicherdoppel."""

from contextlib import contextmanager, nullcontext, redirect_stdout, redirect_stderr
from io import StringIO
import json
from pathlib import Path
import signal
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

import dp_runner as dp
from sentinel.native import rust_scan
from tests.profibus.test_dp_runner import FakeBus, PROJECT, WriteBoundaryBus


PROGRAM = "\n".join(f"S5.Q{i} := S6.I{i} AND NOT S5.I{i};" for i in range(16)) + "\nS6.Q0 := S5.I0;"
LARGE = dict(PROJECT, program=PROGRAM)
SHADOW = ("--shadow", "--rust-scan")


class Harness(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "V1.json"
        self.path.write_text(json.dumps(LARGE))
        self.handlers = {}
        self.openings = 0

    def stop(self):
        self.handlers[signal.SIGTERM](signal.SIGTERM, None)

    def cli(self, flags=SHADOW, *, driver=False):
        bus = self.bus = FakeBus()
        out, err = StringIO(), StringIO()
        run = dp.run

        def install(sig, handler):
            previous = self.handlers.get(sig)
            self.handlers[sig] = handler
            return previous

        @contextmanager
        def opening(port, addresses, *, stop_requested):
            self.assertFalse(stop_requested())
            self.openings += 1
            yield bus
            self.assertEqual(out.getvalue(), "")

        def drive(*args, **kwargs):
            return run(*args, clock=bus.clock, pause=bus.pause, **kwargs)

        with (TemporaryDirectory() as root, patch.object(dp, "_LOCK_ROOT", Path(root)),
              patch.object(signal, "signal", install), patch.object(dp, "_pinned_port", nullcontext),
              patch.object(dp, "open_bus", dp.open_bus if driver else opening), patch.object(dp, "run", drive),
              redirect_stdout(out), redirect_stderr(err)):
            try:
                code = dp.main([str(self.path), "--port", "/synthetisch", "--duration", "1", *flags])
            except SystemExit as exc:
                code = exc.code
        self.assertFalse(any(self.handlers.values()))
        return code, out.getvalue(), err.getvalue()


class Selection(Harness):
    def test_explicit_shadow_only_and_no_silent_library_fallback(self):
        with patch.object(rust_scan.ctypes, "CDLL", side_effect=OSError) as library:
            for flags in (("--rust-scan",), ("--enable-outputs", "--rust-scan"),
                          (*SHADOW, "--enable-outputs"), ("--shadow", "--rust")):
                self.assertEqual(self.cli(flags)[0], 2)
            library.assert_not_called()
            self.assertEqual(self.openings, 0)
            code, out, err = self.cli()
            self.assertEqual((code, out, self.openings), (1, "", 0))
            self.assertIn("Rust-Scankern nicht verfügbar", err)
            library.assert_called_once_with(str(rust_scan.LIBRARY))
            self.assertEqual(self.cli(("--shadow",))[0], 0)
            self.assertEqual(library.call_count, 1)

    def test_bad_probe_or_stop_during_binding_no_open(self):
        def bind(*args):
            def evaluate(words):
                if case == "stop":
                    self.stop()
                if case == "zero":
                    return {5: 1, 6: 0}
                return {5: words[6] & ~words[5], 6: words[5] & 1}
            return evaluate
        for case in ("stop", "zero"):
            with self.subTest(case=case), patch.object(rust_scan, "RustScan", return_value=SimpleNamespace(compile=bind)):
                code, out, err = self.cli()
                self.assertEqual((code, self.openings), (1, 0))
                self.assertIn("Abbruchsignal" if case == "stop" else "Nullbild", err)
                self.assertNotIn("berechnet", out)

    def test_stop_during_driver_import_and_before_reopening(self):
        self._driver_interlock(False)

    def test_changed_input_during_driver_import_and_before_reopening(self):
        self._driver_interlock(True)

    def _driver_interlock(self, change_input):
        events = []
        decode = dp.decode_project

        def load(raw):
            addresses, self.core = decode(raw)
            return addresses, self.core

        def stop():
            if change_input:
                self.core.set_input(5, 0, True)
            else:
                self.stop()

        class Late:
            @property
            def SerialBase(self):
                if case == "import":
                    stop()
                return object

        class Serial:
            def __init__(self, port):
                events.append("open")
                self._CpPhySerial__serial = SimpleNamespace()
                if case == "constructor":
                    stop()

            @property
            def setConfig(self):
                if case == "lookup":
                    stop()
                return self.configure

            def configure(self, **kw):
                events.append("configure")
                stop()

            def close(self):
                events.append("close")

        master = MagicMock()
        modules = {"pyprofibus.dp": MagicMock(DpTransceiver=object), "pyprofibus.dp_master": master,
                   "pyprofibus.fdl": MagicMock(), "pyprofibus.phy": MagicMock(PhyError=Exception),
                   "pyprofibus.phy_serial": SimpleNamespace(CpPhySerial=Serial),
                   "pyprofibus.version": SimpleNamespace(VERSION_STRING="1.13"), "serial.serialutil": Late()}
        for case in ("import", "constructor", "lookup", "configure"):
            events.clear()
            with (self.subTest(case=case), patch.dict(sys.modules, modules),
                  patch.object(dp, "decode_project", load),
                  patch.object(rust_scan, "RustScan", return_value=SimpleNamespace(compile=lambda *_: None))):
                code, _, err = self.cli(driver=True)
                self.assertEqual(code, 1)
                self.assertIn("Nullabbild" if change_input else "Abbruchsignal", err)
                expected = ["open", "configure", "close"] if case == "configure" else ["open", "close"]
                self.assertEqual(events, [] if case == "import" else expected)
                master.DPM1.assert_not_called()


@unittest.skipUnless(rust_scan.LIBRARY.is_file(), "Optionalen Rust-Kern zuerst lokal bauen.")
class Native(Harness):
    def test_cli_selected_and_small_python_same_shadow_report(self):
        for project, selection in ((PROJECT, "Python"), (LARGE, "Rust")):
            with self.subTest(selection=selection):
                self.path.write_text(json.dumps(project))
                baseline, expected, _ = self.cli(("--shadow",))
                self.assertEqual(baseline, 0)
                code, out, err = self.cli()
                self.assertEqual((code, err), (0, ""))
                self.assertIn("Scankern für den Prüfbetrieb: " + selection, out)
                self.assertEqual(out.splitlines()[2:], expected.splitlines()[1:])
                self.assertIn("S5 IW=1 berechnet=32768", out)
                self.assertIn("S6 IW=32768 berechnet=1", out)
                self.assertTrue(all(not any(q.values()) for _, q in self.bus.calls))

    def test_station_permutation_even_at_high_bit_before_open(self):
        self.path.write_text(json.dumps(dict(PROJECT, program="S5.Q0 := S6.I15;\n" * 19)))
        backend = rust_scan.RustScan()
        compile_plan = backend.compile

        def swapped(*args):
            evaluate = compile_plan(*args)
            self.assertIsNotNone(evaluate)
            return lambda image: evaluate({5: image[6], 6: image[5]})

        with patch.object(backend, "compile", swapped), patch.object(rust_scan, "RustScan", return_value=backend):
            code, _, err = self.cli()
        self.assertEqual((code, self.openings), (1, 0))
        self.assertIn("DP-Prüfmuster", err)

    def test_prebound_core_never_authorizes_outputs_or_default_mode(self):
        for enable in (True, False):
            addresses, core = dp.decode_project(json.dumps(LARGE).encode())
            self.assertTrue(core.enable_rust_scan(rust_scan.RustScan()))
            bus = FakeBus()
            with patch.object(core, "scan", side_effect=AssertionError):
                code, msg = dp.run(bus, core, addresses, 1, enable_outputs=enable,
                                   clock=bus.clock, pause=bus.pause)
            self.assertEqual((code, bus.null_start, core.mode), (1, 0, "STOP"))
            self.assertIn("Rust-Scankern nur", msg)
            self.assertTrue(bus.calls)
            self.assertTrue(all(not any(q.values()) for _, q in bus.calls))

    def test_ffi_interruption_bad_word_signal_and_expiry_discard_round(self):
        for case in ("stop", "restart", "expiry", "signal", "error", "overflow"):
            with self.subTest(case=case):
                addresses, core = dp.decode_project(json.dumps(LARGE).encode())
                bus, trace, status = FakeBus(), dp.ShadowTrace(), []
                backend = rust_scan.RustScan()
                execute = backend._execute
                calls = []

                def ffi(program, size, inputs, outputs, count):
                    result = execute(program, size, inputs, outputs, count)
                    if core.mode == "RUN":
                        calls.append(1)
                        if case in ("stop", "restart"):
                            core.set_mode("STOP")
                            if case == "restart":
                                core.set_mode("RUN")
                        elif case == "expiry":
                            bus.now = dp.INPUT_TIMEOUT
                        elif case == "error":
                            return -1
                        elif case == "overflow":
                            outputs[0] = 65536
                    return result

                backend._execute = ffi
                self.assertTrue(core.enable_rust_scan(backend, verify_dp_words=True))
                code, msg = dp.run(bus, core, addresses, 1, shadow=trace, clock=bus.clock, pause=bus.pause,
                                   publish=status.append, stop_requested=lambda: case == "signal" and bool(calls))
                self.assertEqual((code, trace.count, core.mode, len(calls)), (1, 0, "STOP", 1), msg)
                if case == "overflow":
                    self.assertEqual(core._scan_seq, 0)
                    self.assertIn("Rust-Ausgangsabbild", core.scan_error)
                self.assertEqual(bus.null_start, 2)
                self.assertTrue(len(bus.calls) > 2)
                self.assertTrue(all(not any(words.values()) for _, words in bus.calls))
                self.assertTrue(all(not row["active"] and not any(s["outputs"] for s in row["stations"])
                                    for row in status))
                self.assertTrue(all(not q for _, _, q in core.station_words()))

    def test_wrong_native_return_or_changed_held_image_cannot_enter_shadow_trace(self):
        for fault in ("return", "time", "clock", "next", "deadline"):
            with self.subTest(fault=fault):
                addresses, core = dp.decode_project(json.dumps(LARGE).encode())
                self.assertTrue(core.enable_rust_scan(rust_scan.RustScan(), verify_dp_words=True))
                bus, trace = FakeBus(), dp.ShadowTrace()
                original = core.scan

                def scan(words, *, now_ns):
                    result = original(words, now_ns=now_ns)
                    if fault == "return":
                        result[6] ^= 1
                    if fault == "time":
                        core._last_scan_ns += 1
                    return result

                def clock():
                    if core.mode == "RUN" and core._scan_seq and fault == "clock":
                        core._outputs[6] ^= 1
                    return bus.clock()

                def pause(step):
                    bus.pause(step)
                    if fault in ("next", "deadline") and trace.count and bus.null_start is None:
                        core._outputs[6] = 7
                        if fault == "deadline":
                            bus.now = 1

                core.scan = scan
                code, msg = dp.run(bus, core, addresses, 1, shadow=trace, clock=clock, pause=pause)
                self.assertEqual((code, core.mode, core._scan_seq), (1, "STOP", 1), msg)
                self.assertEqual(trace.count, int(fault in ("next", "deadline")))
                self.assertTrue(all(not any(q.values()) for _, q in bus.calls))
                self.assertTrue(bus.calls[bus.null_start:])

    def test_program_replaced_in_initial_status_no_silent_fallback(self):
        for rebind in (False, True):
            with self.subTest(rebind=rebind):
                addresses, core = dp.decode_project(json.dumps(LARGE).encode())
                backend = rust_scan.RustScan()
                self.assertTrue(core.enable_rust_scan(backend, verify_dp_words=True))
                bus, trace = FakeBus(), dp.ShadowTrace()

                def replace(_):
                    if not bus.calls:
                        core.set_program("S5.Q0 := TRUE;\n" * 20)
                        if rebind:
                            core.enable_rust_scan(backend, verify_dp_words=True)

                code, msg = dp.run(bus, core, addresses, 1, shadow=trace, clock=bus.clock,
                                   pause=bus.pause, publish=replace)
                self.assertEqual((code, trace.count, bus.null_start, core.mode), (1, 0, 0, "STOP"))
                self.assertIn("Kernwahl", msg)

    def test_native_time_range_and_missing_final_station(self):
        for late in (True, False):
            with self.subTest(late=late):
                addresses, core = dp.decode_project(json.dumps(LARGE).encode())
                self.assertTrue(core.enable_rust_scan(rust_scan.RustScan(), verify_dp_words=True))
                bus, trace = FakeBus(), dp.ShadowTrace()
                if late:
                    bus.now = (1 << 64) / 1e9
                else:
                    bus.missing = lambda a: a == 6 and bus.null_start is not None
                code, msg = dp.run(bus, core, addresses, 1, shadow=trace, clock=bus.clock, pause=bus.pause)
                self.assertEqual((code, core.mode), (1, "STOP"))
                self.assertIn("Rust-Zeitbereich" if late else "Nulltransfer nicht bestätigt", msg)
                self.assertEqual(trace.count == 0, late)
                self.assertTrue(all(not any(q.values()) for _, q in bus.calls))

    def test_125_stations_disjoint_probes_and_stop_during_binding(self):
        addresses = [a for a in range(125, -1, -1) if a != dp.MASTER]
        program = "".join(f"S{a}.Q15 := NOT S{a}.I15;" for a in addresses)
        _, core = dp.decode_project(json.dumps(dict(PROJECT, addresses=addresses, program=program)).encode())
        backend = rust_scan.RustScan(force=True)
        compile_plan = backend.compile
        probes = []

        def observe(*args):
            native = compile_plan(*args)

            def call(words):
                probes.append(words.copy())
                if abort and len(probes) == 3:
                    core.set_mode("STOP")
                return native(words)
            return call

        backend.compile = observe
        abort = True
        with self.assertRaisesRegex(ValueError, "STOP-Zustand"):
            core.enable_rust_scan(backend, verify_dp_words=True)
        self.assertFalse(core.native_scan_bound)
        self.assertEqual(len(probes), 3)
        abort = False
        probes.clear()
        self.assertTrue(core.enable_rust_scan(backend, verify_dp_words=True))
        self.assertEqual(len(probes), 9)
        for bit in (0, 7, 15):
            patterns = {tuple((p[a] >> bit) & 1 for p in probes) for a in addresses}
            self.assertEqual(len(patterns), 125)
        self.assertEqual(core.mode, "STOP")
        self.assertTrue(all(i == q == 0 for _, i, q in core.station_words()))

    def test_write_guard_with_real_native_scan_and_queued_payload(self):
        project = dict(version=1, addresses=[5], program="S5.Q0 := S5.I0;\n" * 18)
        addresses, core = dp.decode_project(json.dumps(project).encode())
        self.assertTrue(core.enable_rust_scan(rust_scan.RustScan(), verify_dp_words=True))
        bus, trace, timer = WriteBoundaryBus(), dp.ShadowTrace(), FakeBus()
        exchange = bus.exchange

        def send():
            if trace.count and not bus.closing:
                bus.queued = b"\x01\x00"
            return exchange()

        bus.master.run = send
        code, msg = dp.run(bus, core, addresses, 1, shadow=trace, clock=timer.clock, pause=timer.pause)
        self.assertEqual(code, 1)
        self.assertIn("Keine Sollausgänge freigegeben", msg)
        self.assertEqual(trace.samples[0][1], ((5, 1, 1),))
        self.assertTrue(all(data == dp.ZERO for _, data in bus.sent))
        self.assertTrue(any(closing for closing, data in bus.sent))
