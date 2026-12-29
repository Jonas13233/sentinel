"""Absolute Taktfenster: kontrollierte Uhr, lokaler Rust-Kern und anonyme Pipe."""

from contextlib import redirect_stderr
from io import StringIO
import subprocess
import sys
import unittest
from unittest.mock import Mock, patch

import dp_shadow
from dp_profile import ProfileScan
from runtime import ScanError
from sentinel.native import rust_clock
from sentinel.native.rust_scan import LIBRARY, RustScan
from sentinel.projects import profile_console, profile_memory
from tests.projects import test_profile_memory as fixture
from tests.projects.test_profile_memory import END, FILE, OFF, ON


P = 40_000_000
MAX = (1 << 64) - 1
SUFFIX = " · Taktprüfung Rust"
native = unittest.skipUnless(LIBRARY.is_file(), "Rust-Bibliothek lokal bauen")


class Window(unittest.TestCase):
    def test_no_truncation_or_bool_before_ffi(self):
        with patch.object(rust_clock.ctypes, "CDLL") as dll:
            verify = dll.return_value.sentinel_scan_window_v1
            for index in range(7):
                for invalid in (-1, MAX + 1, True, 0.0, None):
                    args = [0, 0, P, 2, 1, 0, 0]
                    args[index] = invalid
                    with self.assertRaisesRegex(ScanError, "Ungültige Daten"):
                        rust_clock.bind_window(*args[2:4])(*args[:2], *args[4:])
            verify.assert_not_called()

    @native
    def test_slot_edges_and_maximum_absolute_time(self):
        window = rust_clock.bind_window(P, 256)
        first = MAX - 255 * P
        for n in range(1, 257):
            lo = first + (n - 1) * P
            high = min(lo + P - 1, MAX)
            self.assertEqual(window(first - 1, first, n, lo, high), lo + P)
            for start, finish in ((lo - 1, lo), (lo, lo + P), (lo + P, lo + P), (lo, lo - 1)):
                with self.assertRaises(ScanError):
                    window(first - 1, first, n, start, finish)
        with self.assertRaises(ScanError):
            window(MAX, MAX, 2, 0, 0)

    @native
    def test_schedule_and_session_are_separate(self):
        for period, count in ((P + 1, 2), (9_000_000, 2), (1_001_000_000, 2), (P, 1),
                              (P, 257), (1_000_000_000, 61), (MAX, MAX)):
            with self.assertRaises(ScanError):
                rust_clock.bind_window(period, count)(0, 0, 1, 0, 0)
        check = rust_clock.bind_window(1_000_000_000, 60)
        last = 59_999_999_999
        self.assertEqual(check(0, 999_999_999, 60, last, last), 60_999_999_999)
        with self.assertRaises(ScanError):
            check(0, 999_999_999, 60, last, last + 1)


class ClockRun(fixture.MemoryFixture):
    def drive(self, events, *, cycle="40 4", clock=True, backend=None, origin=0):
        self.now = origin
        self.out = StringIO()
        self.stops.clear()
        queue = iter(events)
        case = self

        class Reader:
            def readline(self, limit, *, deadline, until_ns=None):
                case.assertNotIn("berechnet=", case.out.getvalue())
                case.now, line = next(queue, (until_ns, None))
                return line

        profile_memory.run(self.station, self.identity, Reader(), self.out, backend,
                           cycle=cycle, rust_clock=clock)
        return self.out.getvalue()

    def test_offline_cyclic_only(self):
        with patch.object(rust_clock, "bind_window") as bind:
            for args in (["--console"], [str(FILE)], ["--speicher", "--rust-takt"],
                         ["--speicher", "--port", "/synthetic", "--rounds", "1"],
                         ["--speicher", "--service"], ["--speicher", "--rust-fdl"]):
                with self.assertRaises(SystemExit) as exc, redirect_stderr(StringIO()):
                    dp_shadow.main(["--rust-takt", *args])
                self.assertEqual(exc.exception.code, 2)
            with self.assertRaises(ValueError):
                profile_console.select_profile(StringIO(), self.out, rust_clock=True)
            with patch.object(profile_console, "ProfileStation", return_value=self.station):
                reader = self.pipe(f"speicher-start {self.identity}\n{ON}".encode())
                with self.assertRaisesRegex(ValueError, "takt-start"):
                    profile_console.select_profile(reader, self.out, memory=True, rust_clock=True)
                self.assertEqual(reader.readline(4096), ON)
            self.assertFalse(self.stops)
            self.assertTrue(self.drive([(0, ON)], clock=False).endswith(END))
            bind.assert_not_called()

    def test_missing_or_unbound_checker_never_ready(self):
        for failure in (OSError(), object()):
            with patch.object(rust_clock.ctypes, "CDLL", side_effect=[failure]):
                with self.assertRaisesRegex(ValueError, "nicht verfügbar"):
                    self.drive([(0, ON)])
                self.assertFalse(self.out.getvalue())
                self.aborted()
        with patch.object(rust_clock, "bind_window", return_value=None):
            with self.assertRaisesRegex(ScanError, "Kein Ersatzlauf"):
                self.drive([(0, ON)])
            self.assertFalse(self.out.getvalue())
            self.aborted()

    def test_failed_second_check_no_third_scan(self):
        for result in (False, None, 0, -1, 2 * P + 1, 2.0 * P, OSError(), KeyboardInterrupt()):
            with patch.object(rust_clock.ctypes, "CDLL") as dll:
                verify = dll.return_value.sentinel_scan_window_v1
                verify.side_effect = [P, result]
                with self.assertRaises(KeyboardInterrupt if isinstance(result, KeyboardInterrupt) else ScanError):
                    self.drive([(15, ON)], origin=3)
                self.assertEqual([c.args for c in verify.call_args_list],
                                 [(3, 15, P, 4, 1, 15, 15), (3, 15, P, 4, 2, P + 15, P + 15)])
                self.aborted()
                self.assertTrue(self.stops[0].stopped_at_zero(0, scans=2))

    def test_late_check_and_clock_error_even_on_last_scan(self):
        for late in (2 * P, 60_000_000_000, P - 1):
            def window(ready, first, n, start, finish):
                if n == 2:
                    self.now = late
                return n * P

            with patch.object(rust_clock, "bind_window", return_value=window):
                with self.assertRaisesRegex((ScanError, ValueError), "überschritten|Zeitgrenze|rückläufige"):
                    self.drive([(0, ON)], cycle="40 2")
                self.aborted()
                self.assertTrue(self.stops[0].stopped_at_zero(0, scans=2))

    def test_stop_or_changed_image_inside_native_call(self):
        evaluate = ProfileScan.evaluate
        for action in ("stop", "input", "output", "swap"):
            scans = []
            self.station._installed = self.job

            def execute(scan, *args, **kwargs):
                scans.append(scan)
                return evaluate(scan, *args, **kwargs)

            def window(*args):
                core = scans[-1]._core
                if action == "stop":
                    scans[-1].stop()
                elif action == "swap":
                    self.station._installed = self.job._replace()
                elif action == "input":
                    core._inputs[5] = 77
                else:
                    core._outputs[5] = 77
                return P

            with patch.object(ProfileScan, "evaluate", execute), patch.object(
                    rust_clock, "bind_window", return_value=window):
                with self.assertRaisesRegex(ScanError, "nicht bestätigt|ersetzt"):
                    self.drive([(0, ON)])
                self.assertEqual(len(scans), 1)
                self.aborted()

    def test_operator_stop_never_waits_for_another_check(self):
        for events, count in (([(3, "stop\n")], 0), ([(0, OFF), (1, ON), (2 * P - 1, "stop\n")], 1)):
            check = Mock(return_value=P)
            with patch.object(rust_clock, "bind_window", return_value=check):
                report = self.drive(events)
            self.assertEqual(check.call_count, count)
            self.assertIn("Bediener-STOP", report)
            self.assertNotIn("berechnet=32768", report)
            self.assertTrue(self.stops[0].stopped_at_zero(0, scans=count))

    @native
    def test_same_grid_with_delayed_wakeup_both_kernels(self):
        events = [(0, OFF), (23_000_000, ON), (42_000_000, None), (80_000_000, None), (90_000_000, OFF)]
        for backend in (None, RustScan(force=True)):
            expected = self.drive(events, clock=False, backend=backend)
            report = self.drive(events, backend=backend)
            self.assertIn("38.000000 / 40.000000 / 42.000000", report)
            self.assertIn(SUFFIX, report)
            self.assertEqual(report.replace(SUFFIX, ""), expected)
            self.assertTrue(self.stops[0].stopped_at_zero(0, scans=4))
        for line in (None, "stop\n"):
            with self.assertRaisesRegex(ScanError, "verpasst"):
                self.drive([(0, ON), (2 * P, line)])
            self.aborted()
            self.assertTrue(self.stops[0].stopped_at_zero(0, scans=1))

    @native
    def test_real_pipe(self):
        helper = fixture.transfer.Native()
        with subprocess.Popen([sys.executable, "-B", "dp_shadow.py", "--speicher", "--rust-takt",
                               "--rust-scan"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE) as proc:
            try:
                proc.stdin.write(f"pruefen {FILE}\n".encode())
                proc.stdin.flush()
                code = helper.read_until(proc, rb"uebernehmen ([a-f0-9]{16})\n")
                proc.stdin.write(f"uebernehmen {code}\n".encode())
                proc.stdin.flush()
                identity = helper.read_until(proc, rb"RAM-Stand ([a-f0-9]{32})\n")
                proc.stdin.write((f"takt-start {identity} 100 3\n" + ON).encode())
                proc.stdin.flush()
                self.assertEqual(proc.wait(timeout=6), 0)
                data = proc.stdout.read().decode()
                self.assertIn(SUFFIX, data)
                self.assertEqual(data.count("berechnet=32768"), 3)
                self.assertTrue(data.endswith(END))
            finally:
                if proc.poll() is None:
                    proc.kill()
