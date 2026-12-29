"""Vollständige manuelle Eingangsfolgen, nur RAM-Ziele und Speicherbilder."""

from dataclasses import replace
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from dp_profile import ProfileScan
from runtime import Runtime
from sentinel.native import rust_scan
from sentinel.projects import profile_console as cli
from tests.profibus.test_dp_profile import encode
from tests.projects import test_revision_run as revisions


OFF = "S1:0000 S2:0000 S3:00000000"
ON = "S3:01000080 S1:3412 S2:0080"


class Simulation(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "profil.json"
        self.station = cli.ProfileStation()
        self.install(encode())
        for name in ("dp_shadow._run", "dp_runner.open_bus", "sentinel.profibus.live_wire._pinned_port"):
            guard = patch(name, side_effect=AssertionError(name))
            mock = guard.start()
            self.addCleanup(guard.stop)
            self.addCleanup(mock.assert_not_called)

    def install(self, raw):
        self.path.write_bytes(raw)
        key = self.station.prepare(self.path)["confirmation"]
        self.job = self.station.install(key)
        self.path.unlink()

    def line(self, frames, step=40):
        return f"simuliere {self.job.installation} {step} " + " | ".join(frames)

    def simulate(self, *frames, step=40, backend=None):
        return cli._command(self.station, self.line(frames, step), backend)

    def test_exact_images_one_core_and_stop_before_return(self):
        seen = []
        scan = Runtime.scan

        def observe(core, image, *, now_ns):
            seen.append((core, now_ns))
            return scan(core, image, now_ns=now_ns)

        with patch.object(Runtime, "scan", observe):
            report = self.simulate(OFF, ON, ON)
        core = seen[0][0]
        self.assertEqual(seen, [(core, ms * 1_000_000) for ms in (0, 40, 80)])
        self.assertTrue(core.confirms_stop((1, 2, 3), 0, inputs={1: 4660, 2: 32768, 3: 2147483649}, scans=3))
        self.assertIn("Runde 1 · +0 ms\nS1 IW=0 berechnet=0\nS2 IW=0 berechnet=0", report)
        self.assertEqual(report.count("S1 IW=4660 berechnet=32768\nS2 IW=32768 berechnet=1\n"
                                      "S3 IW=2147483649 keine Ausgänge"), 2)
        self.assertIn("Runde 3 · +80 ms", report)
        self.assertTrue(report.endswith("Simulation beendet · Kern-STOP · alle Sollwörter 0"))
        self.assertEqual(self.simulate(OFF, ON, ON), report)
        self.assertIs(self.station.installed, self.job)

    def test_all_frames_and_period_checked_before_first_scan(self):
        with patch.object(Runtime, "scan", side_effect=AssertionError) as scan:
            for tail in ("", " ", "S1:0000", OFF + " S4:0000", "S1:0000 S1:0000 S3:00000000",
                         "S1:0000 S2:0000 S3:0000", OFF[:-1] + "G", ON + "|", "|" + ON):
                with self.subTest(tail=tail), self.assertRaises(ValueError):
                    self.simulate(OFF, tail)
            for period in ("", 0, -1, "1.5", "+4", "03", "５", 300, 1000):
                with self.subTest(period=period), self.assertRaises(ValueError):
                    self.simulate(OFF, ON, step=period)
            for frames, period in (([], 1), ([ON], 40), ([ON] * 51, 200)):
                with self.assertRaises(ValueError):
                    self.simulate(*frames, step=period)
            scan.assert_not_called()
        self.assertIn("+299 ms", self.simulate(ON, OFF, step=299))
        self.assertIn("+9999 ms", self.simulate(*([ON] * 102), step=99))

    def test_256_scans_and_high_at_zero(self):
        self.install(encode(stations=[dict(address=1, ident=23)], program="S1.Q0 := NOT S1.I0;"))
        images = ["S1:0000", "S1:0100"] * 128
        writer = StringIO()
        with patch.object(cli, "ProfileStation", return_value=self.station):
            cli.select_profile(StringIO(self.line(images, step=1) + "\nende\n"), writer)
        report = writer.getvalue()
        self.assertIn("Runde 256 · +255 ms", report)
        self.assertEqual(report.count("S1 IW=0 berechnet=1"), 128)
        self.assertEqual(report.count("S1 IW=1 berechnet=0"), 128)
        with self.assertRaises(ValueError):
            self.simulate(*images, "S1:0000", step=1)

    def test_valid_prefix_at_terminal_limit_is_not_a_complete_sequence(self):
        line = self.line([OFF, ON])
        with patch.object(cli, "ProfileStation", return_value=self.station):
            writer = StringIO()
            cli.select_profile(StringIO(line.ljust(4094) + "\n"), writer)
            self.assertIn("Simulation beendet", writer.getvalue())
            with patch.object(Runtime, "scan", side_effect=AssertionError):
                for ending in (" \n", "\r\n", "\u00a0\n"):
                    reader = StringIO(line.ljust(4094) + ending + "stand\n")
                    with self.assertRaises(ValueError):
                        cli.select_profile(reader, StringIO())
                    self.assertEqual(reader.read(), "stand\n")
                with self.assertRaises(ValueError):
                    cli.select_profile(StringIO(line + "\u00a0\n"), StringIO())

    def test_pending_consumed_wrong_id_or_target_and_swap_rejected(self):
        self.path.write_bytes(encode())
        code = self.station.prepare(self.path)["confirmation"]
        with self.assertRaisesRegex(ValueError, "Offene"):
            self.simulate(OFF, ON)
        with self.assertRaises(ValueError):
            self.station.install(code)
        with self.assertRaises(ValueError):
            cli._command(self.station, "simuliere fremd 40 " + OFF + "|" + ON)
        self.station._installed = self.job._replace(source=encode(master=9))
        with self.assertRaisesRegex(ValueError, "RAM-Ziel"):
            self.simulate(OFF, ON)
        self.station._installed = self.job
        stop = ProfileScan.stop

        def swap(scan):
            stop(scan)
            self.station._installed = self.job._replace()

        with patch.object(ProfileScan, "stop", swap), self.assertRaisesRegex(ValueError, "ersetzt"):
            self.simulate(OFF, ON)

    def test_private_stop_and_round_faults_never_return_partial_sequence(self):
        evaluate, stop = ProfileScan.evaluate, ProfileScan.stop
        for fault in ("time", "missing", "extra", "return", "iw", "qw", "stop", "bool",
                      "early", "noop", "late", "late-q", "late-time", "twice", "stop-tick", "interrupt"):
            calls, stops = [], []

            def run(scan, replies, *, now_ns, with_inputs):
                calls.append(now_ns)
                if len(calls) == 2:
                    if fault == "missing":
                        return {1: 0, 2: 0, 3: 0}, {1: 0, 2: 0}
                    if fault == "extra":
                        evaluate(scan, replies, now_ns=now_ns)
                    if fault == "time":
                        now_ns += 1
                pair = evaluate(scan, replies, now_ns=now_ns, with_inputs=with_inputs)
                if len(calls) == 2:
                    if fault == "return":
                        pair[1][1] = 7
                    if fault == "bool":
                        pair[0][1] = False
                    if fault == "iw":
                        scan._core._inputs[1] = 1
                    if fault == "qw":
                        scan._core._outputs[3] = 1
                    if fault == "stop":
                        stop(scan)
                return pair

            def finish(scan):
                stops.append(scan)
                if fault == "interrupt" and len(stops) == 1:
                    raise KeyboardInterrupt
                if fault != "noop":
                    stop(scan)
                if fault == "twice":
                    stop(scan)
                if fault == "late":
                    scan._core._inputs[1] ^= 1
                if fault == "late-q":
                    scan._core._outputs[1] = 32768
                if fault == "late-time":
                    scan._core._last_scan_ns = 80_000_000
                if fault == "stop-tick":
                    scan._core.scan(scan._core._inputs.copy(), now_ns=200_000_000)

            with (self.subTest(fault=fault), patch.object(ProfileScan, "evaluate", run),
                  patch.object(ProfileScan, "stop", finish), patch.object(cli, "ProfileStation", return_value=self.station)):
                if fault == "early":
                    with patch.object(ProfileScan, "ready_at_zero", return_value=1), self.assertRaises(ValueError):
                        self.simulate(OFF, ON)
                    self.assertFalse(calls)
                elif fault == "interrupt":
                    with self.assertRaises(KeyboardInterrupt):
                        self.simulate(OFF, ON)
                    self.assertEqual(len(stops), 2)
                else:
                    writer = StringIO()
                    cli.select_profile(StringIO(self.line([OFF, OFF, ON]) + "\nende\n"), writer)
                    self.assertIn("Abgelehnt:", writer.getvalue())
                    self.assertNotIn("Runde 1 ·", writer.getvalue())
                self.assertTrue(stops)
                if fault == "noop":
                    stop(stops[-1])
                self.assertEqual(stops[-1].mode, "STOP")

    def test_console_no_implicit_start_and_no_continuation_after_short_write(self):
        class Short(StringIO):
            def write(self, text):
                if "Runde 1 ·" in text:
                    return super().write(text[:8])
                return super().write(text)

        line = self.line([OFF, ON]) + "\n"
        with patch.object(cli, "ProfileStation", return_value=self.station):
            for options in ({}, {"allow_shadow": True}, {"receive": lambda *args: self.fail()}):
                writer = StringIO()
                self.assertIsNone(cli.select_profile(StringIO(line + "ende\n"), writer, **options))
                self.assertIn("Simulation beendet", writer.getvalue())
                self.assertNotIn("SENTINEL-MISCH", writer.getvalue())
            remaining = f"nulllauf {self.job.installation}\n"
            reader = StringIO(line + remaining)
            with self.assertRaises(OSError):
                cli.select_profile(reader, Short(), allow_shadow=True)
            self.assertEqual(reader.read(), remaining)
            with self.assertRaises(ValueError):
                cli.select_profile(StringIO(line.rstrip()), StringIO())

    def test_original_revision_not_needed_target_not_graph_or_source(self):
        for language in ("V2", "KOP", "FUP"):
            case = revisions.RevisionRun()
            self.addCleanup(case.doCleanups)
            case.prepare(language)
            offer = self.station.prepare_revision(case.path, language)
            self.job = self.station.install(offer.confirmation)
            case.path.unlink()
            with patch.object(Runtime, "scan", side_effect=AssertionError) as scan:
                with self.assertRaisesRegex(ValueError, "Bild 2"):
                    self.simulate(OFF, "S1:0100")
                scan.assert_not_called()
            with patch.object(type(self.job), "verify", autospec=True, side_effect=type(self.job).verify) as verify:
                result = self.simulate(OFF, "S1:0100 S2:0000 S3:00000080", OFF)
                verify.assert_called_once_with(self.job)
            self.assertIn("Revision 0001", result)
            self.assertIn("Ziel-ST", result)
            self.assertEqual(result.count("S2 IW=0 berechnet=32768"), 1)
            self.station._installed = replace(self.job, package=replace(self.job.package, review="0" * 64))
            with self.assertRaises(ValueError):
                self.simulate(OFF, ON)

    @unittest.skipUnless(rust_scan.LIBRARY.is_file(), "Rust-Bibliothek fehlt")
    def test_forced_native_and_fault_in_second_run_scan_no_fallback(self):
        native = rust_scan.RustScan(force=True)
        reference = self.simulate(OFF, ON, OFF)
        result = self.simulate(OFF, ON, OFF, backend=native)
        self.assertIn("Kern Rust · Eingangsdekodierung Rust", result)
        self.assertEqual(result.replace("Rust", "Python"), reference)
        decode = rust_scan._ProfileProgram.decode_scan
        calls = []

        def injected(program, data):
            if calls and calls[-1] == "fail":
                self.fail("Wiederholung nach Fehler")
            calls.append(data)
            if data == bytes.fromhex("3412008001000080"):
                calls.append("fail")
                raise ValueError("FFI gestört")
            return decode(program, data)

        with patch.object(rust_scan._ProfileProgram, "decode_scan", injected), self.assertRaises(ValueError):
            self.simulate(OFF, ON, OFF, backend=native)
        self.assertEqual(calls[-1], "fail")
