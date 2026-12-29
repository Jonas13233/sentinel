"""Manuell getakteter Speicherbetrieb: synthetische Uhr, Pipe, kein Adapter."""

from contextlib import redirect_stderr
from io import StringIO
import os
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

import dp_shadow
from dp_profile import ProfileScan
from runtime import Runtime, ScanError
from sentinel.native.rust_scan import LIBRARY, RustScan
from sentinel.projects import profile_console as cli, profile_memory as memory
from tests.projects import test_profile_transfer as transfer


FILE = Path(__file__).resolve().parents[2] / "examples/mischprofil.shadow.json"
OFF = "bild S5:0000 S6:0000 S7:00000000\n"
ON = "bild S7:01000080 S6:0100 S5:0000\n"
END = "Speicherlauf beendet · Kern-STOP · alle Sollwörter 0\n"


class Reader:
    def __init__(self, case, rows):
        self.case, self.rows = case, iter(rows)

    def readline(self, limit, *, deadline):
        self.case.assertNotIn("berechnet=", self.case.out.getvalue())
        t, line = next(self.rows, (self.case.now, ""))
        self.case.now = t
        return line


class MemoryFixture(unittest.TestCase):
    def setUp(self):
        for name in ("dp_runner.open_bus", "dp_shadow._run", "dp_shadow._pinned_port",
                     "dp_shadow.shadow_lock.check_available"):
            guard = patch(name, side_effect=AssertionError(name))
            mock = guard.start()
            self.addCleanup(guard.stop)
            self.addCleanup(mock.assert_not_called)
        self.station = cli.ProfileStation()
        self.job = self.station.install(self.station.prepare(FILE)["confirmation"])
        self.identity = self.job.installation
        self.out = StringIO()
        self.now = 0
        self.stops = []
        self.original_stop = ProfileScan.stop

        def observe(scan):
            self.stops.append(scan)
            self.original_stop(scan)

        for guard in (patch.object(memory, "monotonic_ns", lambda: self.now),
                      patch.object(ProfileScan, "stop", observe)):
            guard.start()
            self.addCleanup(guard.stop)

    def execute(self, rows, backend=None):
        self.now = 0
        self.out = StringIO()
        self.stops.clear()
        memory.run(self.station, self.identity, Reader(self, rows), self.out, backend)
        return self.out.getvalue()

    def aborted(self):
        self.assertNotIn("berechnet=", self.out.getvalue())
        self.assertNotIn(END, self.out.getvalue())
        self.assertEqual(len(self.stops), 1)
        self.assertEqual(self.stops[0].mode, "STOP")

    def pipe(self, raw, *, close=True):
        r, w = os.pipe()
        stream = os.fdopen(r, "rb")
        self.addCleanup(stream.close)
        os.write(w, raw)
        if close:
            os.close(w)
        else:
            self.addCleanup(os.close, w)
        return memory.MemoryInput(stream)


class MemoryTests(MemoryFixture):
    def test_intervals_held_images_and_stop_without_next_scan(self):
        report = self.execute([(0, OFF), (40_000_000, ON), (130_000_000, OFF), (130_000_000, "stop\n")])
        self.assertIn("40.000000 / 65.000000 / 90.000000", report)
        self.assertIn("Bild 2 · +40.000000 ms\nS5 IW=0 berechnet=32768\nS6 IW=1 berechnet=1\n"
                      "S7 IW=2147483649 keine Ausgänge", report)
        self.assertTrue(report.endswith(END))
        self.assertEqual(len(self.stops), 1)
        self.assertTrue(self.stops[0].stopped_at_zero(0, inputs={5: 0, 6: 0, 7: 0}, scans=3))
        self.assertIn("0 Bilder", self.execute([(1, "stop\n")]))
        self.assertTrue(self.stops[0].stopped_at_zero(0, scans=0))

    def test_limit_no_wrap_or_implicit_completion(self):
        rows = [(0, ON)] * 256
        report = self.execute(rows + [(1, "stop\n")])
        self.assertEqual(report.count("berechnet=32768"), 256)
        self.assertIn("Bild 256 · +0.000000 ms", report)
        self.assertTrue(self.stops[0].stopped_at_zero(0, inputs={5: 0, 6: 1, 7: 2147483649}, scans=256))
        for suffix in ([], [(1, OFF), (2, "stop\n")]):
            with self.assertRaises(ValueError):
                self.execute(rows + suffix)
            self.aborted()

    def test_time_bounds_and_malformed_commands(self):
        limit = 60_000_000_000
        self.assertTrue(self.execute([(1, ON), (limit-1, "stop\n")]).endswith(END))
        for t in (limit, limit+1, 0, True, 1.5, None, 1 << 64):
            with self.subTest(t=t), self.assertRaises(ValueError):
                self.execute([(1, OFF), (t, "stop\n")])
            self.aborted()
        for bad in ("", "stop", "STOP\n", "bild \n", "bild S5:0000\n", "bild S5:0000 S6:0000 S7:0000\n",
                    ON.replace("S6", "S5"), ON.replace(" ", "\t"), "stand\n", "nulllauf x\n", "ende\n"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.execute([(0, OFF), (1, bad), (2, "stop\n")])
            self.aborted()

    def test_late_check_or_replacement_prevents_next_scan(self):
        original = ProfileScan.confirms_round
        for issue in ("time", "swap"):
            calls = []

            def confirm(scan, *args, **kw):
                result = original(scan, *args, **kw)
                calls.append(kw["scans"])
                if len(calls) == 3:
                    if issue == "time":
                        self.now = 60_000_000_000
                    else:
                        self.station._installed = self.job._replace()
                return result

            with patch.object(ProfileScan, "confirms_round", confirm), self.assertRaises((ValueError, ScanError)):
                self.execute([(0, OFF), (1, ON), (2, "stop\n")])
            self.aborted()
            self.assertTrue(self.stops[0].stopped_at_zero(0, scans=1))

    def test_scan_fault_or_interrupt_keeps_first_error_and_one_stop(self):
        for error in (ScanError("Abbruch"), KeyboardInterrupt()):
            with patch.object(Runtime, "scan", side_effect=error), self.assertRaises(type(error)) as caught:
                self.execute([(1, ON)])
            self.assertIs(caught.exception, error)
            self.aborted()

    def test_timeout_during_scan_and_stop_failure(self):
        evaluate = ProfileScan.evaluate

        def slow(scan, *args, **kw):
            result = evaluate(scan, *args, **kw)
            self.now = 60_000_000_000
            return result

        with patch.object(ProfileScan, "evaluate", slow), self.assertRaisesRegex(ValueError, "Zeitgrenze"):
            self.execute([(0, ON), (1, "stop\n")])
        self.aborted()
        for fault in ("noop", "qw", "iw", "time", "repeat", "late"):
            seen = []

            def broken(scan):
                seen.append(scan)
                if fault != "noop":
                    self.original_stop(scan)
                if fault == "qw":
                    scan._core._outputs[7] = 1
                if fault == "iw":
                    scan._core._inputs[7] = 0
                if fault == "time":
                    scan._core._last_scan_ns = 0
                if fault == "repeat":
                    self.original_stop(scan)
                if fault == "late":
                    self.now = 60_000_000_000

            with (self.subTest(fault=fault), patch.object(ProfileScan, "stop", broken),
                  self.assertRaises((ScanError, ValueError))):
                self.execute([(1, ON), (2, "stop\n")])
            self.assertNotIn("berechnet=", self.out.getvalue())
            self.original_stop(seen[0])

    def test_terminal_double_requires_canonical_complete_line(self):
        reader = self.pipe(b"")
        reader.terminal = True
        flags = [0, 0, 0, memory.termios.ICANON]
        with patch.object(memory.termios, "tcgetattr", return_value=flags), patch.object(memory.os, "read") as read:
            read.return_value = b"stop\n"
            self.assertEqual(reader.readline(4096), "stop\n")
            read.return_value = b"stop"  # VEOF nach einer unvollständigen Zeile
            with self.assertRaisesRegex(ValueError, "Unvollständig"):
                reader.readline(4096)
            for mode in (0, memory.termios.ICANON | memory._EXTPROC):
                flags[3] = mode
                with self.assertRaisesRegex(ValueError, "Zeilenmodus"):
                    reader.readline(4096)
            self.assertEqual(read.call_count, 2)

    def test_time_bound_includes_ready_flush_and_final_stop_check(self):
        def slow():
            self.now = 60_000_000_000

        self.out.flush = slow
        with self.assertRaisesRegex(ValueError, "Zeitgrenze"):
            memory.run(self.station, self.identity, Reader(self, [(1, ON)]), self.out, None)
        self.aborted()
        original = ProfileScan.stopped_at_zero

        def late(scan, *args, **kw):
            result = original(scan, *args, **kw)
            if "scans" in kw:
                slow()
            return result

        with patch.object(ProfileScan, "stopped_at_zero", late), self.assertRaisesRegex(ValueError, "Zeitgrenze"):
            self.execute([(1, OFF), (2, "stop\n")])
        self.aborted()

    def test_memory_console_cannot_dispatch_other_probes(self):
        image = ON[5:-1]
        script = f"simuliere {self.identity} 40 {image}|{image}\nprobe {self.identity} {image}\nende\n"
        with (patch.object(cli, "ProfileStation", return_value=self.station),
              patch.object(Runtime, "scan", side_effect=AssertionError)):
            cli.select_profile(StringIO(script), self.out, memory=True)
        self.assertNotIn("simuliere", self.out.getvalue())
        self.assertEqual(self.out.getvalue().count("Abgelehnt:"), 2)

    def test_partial_lines_and_real_poll_timeout_on_open_pipe(self):
        reader = self.pipe(b"bild ", close=False)
        with patch.object(memory, "_LIMIT_NS", 1_000_000), self.assertRaisesRegex(ValueError, "Zeitgrenze"):
            memory.run(self.station, self.identity, reader, self.out, None)
        self.aborted()
        for bad in (b"stop", b"x" * 4095 + b"\n", b"\xff\n"):
            with self.assertRaises(ValueError):
                self.pipe(bad).readline(4097)
        reader = self.pipe(b"x" * 4094 + b"\nstop\n")
        self.assertEqual(len(reader.readline(4097)), 4095)
        self.assertEqual(reader.readline(4097), "stop\n")

    def test_cli_separation_and_no_implicit_admission(self):
        err = StringIO()
        with patch.object(sys, "stdin", None), redirect_stderr(err):
            self.assertEqual(dp_shadow.main(["--speicher"]), 1)
        self.assertIn("Konsoleneingabe fehlt", err.getvalue())
        for args in (["--console"], ["--service"], ["--port", "/synthetic", "--rounds", "1"],
                     ["--rust-fdl"], ["--stand-fd", "3"], ["--runden-pruefsumme"], [str(FILE)]):
            with redirect_stderr(StringIO()), self.assertRaises(SystemExit) as caught:
                dp_shadow.main(["--speicher", *args])
            self.assertEqual(caught.exception.code, 2)
        line = f"speicher-start {self.identity}\n"
        for options in ({"allow_shadow": True}, {"receive": object()}):
            with self.assertRaises(ValueError):
                cli.select_profile(StringIO(), self.out, memory=True, **options)
            with patch.object(cli, "ProfileStation", return_value=self.station):
                self.assertIsNone(cli.select_profile(StringIO(line + "ende\n"), self.out, **options))
        self.assertNotIn("Speicher bereit", self.out.getvalue())
        code = self.station.prepare(FILE)["confirmation"]
        with self.assertRaisesRegex(ValueError, "Offene"):
            memory.run(self.station, self.identity, None, self.out, None)
        with self.assertRaises(ValueError):
            self.station.install(code)
        with self.assertRaises(ValueError):
            memory.run(self.station, "fremd", None, self.out, None)

    def test_one_attempt_even_on_failure_and_short_output(self):
        line = f"speicher-start {self.identity}\n"

        class Short(StringIO):
            def write(self, text):
                return super().write(text[:8] if END in text else text)

        with patch.object(cli, "ProfileStation", return_value=self.station):
            for last, writer, failure in (("stop\n", StringIO(), None), ("stand\n", StringIO(), ValueError),
                                          ("stop\n", Short(), OSError)):
                reader = self.pipe((line + ON + last + line + OFF + "stop\n").encode())
                if failure:
                    with self.assertRaises(failure):
                        cli.select_profile(reader, writer, memory=True)
                else:
                    cli.select_profile(reader, writer, memory=True)
                    self.assertTrue(writer.getvalue().endswith(END))
                self.assertEqual(writer.getvalue().count("Speicher bereit"), 1)
                self.assertEqual(reader.readline(4097), line)

    @unittest.skipUnless(LIBRARY.is_file(), "Rust-Bibliothek fehlt")
    def test_native_equivalence(self):
        rows = [(0, OFF), (1, ON), (2, "stop\n")]
        expected = self.execute(rows)
        report = self.execute(rows, RustScan(force=True))
        self.assertIn("Kern Rust", report)
        self.assertIn("Eingangsdekodierung Rust", report)
        self.assertEqual(report.replace("Rust", "Python"), expected)

    @unittest.skipUnless(LIBRARY.is_file(), "Rust-Bibliothek fehlt")
    def test_native_error_after_first_round_never_retries(self):
        from sentinel.native.rust_scan import _ProfileProgram

        calls = []
        decode = _ProfileProgram.decode_scan

        def fail(program, data):
            if calls and calls[-1] == "Fehler":
                self.fail("Wiederholung nach Fehler")
            calls.append(data)
            if data == bytes.fromhex("0000010001000080"):
                calls.append("Fehler")
                raise ValueError("Fehler im Speicherbild")
            return decode(program, data)

        with patch.object(_ProfileProgram, "decode_scan", fail), self.assertRaisesRegex(ScanError, "Fehler im Speicherbild"):
            self.execute([(0, OFF), (1, ON), (2, "stop\n")], RustScan(force=True))
        self.assertEqual(calls[-1], "Fehler")
        self.aborted()
        self.assertEqual(self.stops[0].stop_generation, 2)
        self.assertTrue(self.stops[0].stopped_at_zero(1, inputs={5: 0, 6: 0, 7: 0}, scans=1))

    def test_process_session_and_no_auto_resume(self):
        helper = transfer.Native()
        for end, expected in (("stop\n", 0), ("", 1), ("stop", 1), ("bild S5:0000\nstop\n", 1)):
            with subprocess.Popen([sys.executable, "-B", "dp_shadow.py", "--speicher"], stdin=subprocess.PIPE,
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE) as proc:
                try:
                    proc.stdin.write(f"stand\npruefen {FILE}\n".encode())
                    proc.stdin.flush()
                    code = helper.read_until(proc, rb"(?s)STOP .*Kein Mischprofil im RAM.*uebernehmen ([a-f0-9]{16})\n")
                    proc.stdin.write(f"uebernehmen {code}\n".encode())
                    proc.stdin.flush()
                    identity = helper.read_until(proc, rb"RAM-Stand ([a-f0-9]{32})\n")
                    start = f"speicher-start {identity}\n"
                    trailer = "" if end in ("", "stop") else start + ON + "stop\n"
                    out, err = proc.communicate((start + OFF + ON + end + trailer).encode(), timeout=6)
                    self.assertEqual(proc.returncode, expected, err)
                    self.assertEqual(out.count(b"Speicher bereit"), 1)
                    self.assertEqual(out.count(b"berechnet=32768"), int(expected == 0))
                    self.assertEqual(out.decode().endswith(END), expected == 0)
                finally:
                    if proc.poll() is None:
                        proc.kill()


class CyclicTests(MemoryFixture):
    def drive(self, events, cycle="40 4", backend=None):
        self.now = 0
        self.stops.clear()
        self.out = StringIO()
        queue = iter(events)
        case = self

        class ClockInput:
            def readline(self, limit, *, deadline, until_ns=None):
                case.assertNotIn("berechnet=", case.out.getvalue())
                at, line = next(queue, (until_ns, None))
                case.now = at
                return line

        memory.run(self.station, self.identity, ClockInput(), self.out, backend, cycle=cycle)
        return self.out.getvalue()

    def test_fixed_grid_with_late_wakeup_and_held_input(self):
        report = self.drive([(0, OFF), (23_000_000, ON), (42_000_000, None),
                             (80_000_000, None), (90_000_000, OFF)])
        self.assertIn("Solltakt 40 ms · Anzahl erreicht", report)
        self.assertIn("38.000000 / 40.000000 / 42.000000", report)
        self.assertEqual(report.count("berechnet=32768"), 2)
        self.assertIn("Bild 4 · +120.000000 ms\nS5 IW=0 berechnet=0", report)
        self.assertTrue(report.endswith(END))
        self.assertTrue(self.stops[0].stopped_at_zero(0, inputs={5: 0, 6: 0, 7: 0}, scans=4))

    def test_stop_before_first_or_with_pending_change(self):
        self.assertIn("0 Bilder", self.drive([(1, "stop\n")]))
        for at in (20_000_000, 40_000_000, 79_999_999):
            report = self.drive([(0, OFF), (1, ON), (at, "stop\n")])
            self.assertIn("Bediener-STOP", report)
            self.assertNotIn("berechnet=32768", report)
            self.assertTrue(self.stops[0].stopped_at_zero(0, scans=1))

    def test_overrun_never_catches_up_or_reports_success(self):
        for line in (None, "stop\n"):
            with self.assertRaisesRegex(ScanError, "verpasst"):
                self.drive([(0, ON), (80_000_000, line)])
            self.aborted()
            self.assertTrue(self.stops[0].stopped_at_zero(0, scans=1))
        original = ProfileScan.evaluate

        def slow(scan, *args, **kwargs):
            result = original(scan, *args, **kwargs)
            self.now = 80_000_000 if self.now else 39_999_999
            return result

        with patch.object(ProfileScan, "evaluate", slow), self.assertRaisesRegex(ScanError, "überschritten"):
            self.drive([(0, OFF)], "40 2")
        self.aborted()
        self.assertTrue(self.stops[0].stopped_at_zero(0, scans=2))

    def test_period_count_and_absolute_window(self):
        for bad in ("", "40", "40  3", "040 3", "+40 3", "40 03", "9 3", "1001 2",
                    "40 1", "40 257", "1000 61", "10 ２", "40 2 "):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.drive([], bad)
            self.assertFalse(self.stops)
            self.assertFalse(self.out.getvalue())
        self.assertIn("Bild 256 · +2550.000000 ms", self.drive([(0, ON)], "10 256"))
        self.assertIn("Bild 60 · +59000.000000 ms", self.drive([(999_999_999, ON)], "1000 60"))
        with self.assertRaisesRegex(ValueError, "Zeitgrenze"):
            self.drive([(1_000_000_000, ON)], "1000 60")
        self.aborted()

    def test_bad_input_eof_and_double_update(self):
        for commands in ([""], ["bild S5:0000\n"], ["stand\n"], [ON, OFF], [ON, ""]):
            with self.assertRaises(ValueError):
                self.drive([(0, OFF)] + [(1, line) for line in commands])
            self.aborted()
            self.assertTrue(self.stops[0].stopped_at_zero(0, scans=1))

    def test_wait_boundary_and_partial_pipe(self):
        for data, error in ((b"bild ", "Unvollständig"), (b"", "stehen geblieben")):
            reader = self.pipe(data, close=False)
            deadline = memory._Deadline()
            with self.assertRaisesRegex(ValueError, error):
                reader.readline(4096, deadline=deadline, until_ns=self.now + int(not data))
        reader = self.pipe(b"stop\n")
        waits = []

        def poll(timeout):
            waits.append(timeout)
            self.now = 40_000_000
            return [] if timeout else [(reader.fd, memory.select.POLLIN)]

        with patch.object(reader, "poll") as clock:
            clock.poll.side_effect = poll
            self.assertEqual(reader.readline(4096, deadline=memory._Deadline(), until_ns=40_000_000), "stop\n")
        self.assertEqual(waits, [40, 0])

    def test_wait_cannot_hide_replacement_or_lost_stop(self):
        for defect in ("swap", "stop"):
            self.station._installed = self.job
            reader = self.pipe(ON.encode(), close=False)

            def wait(timeout):
                if timeout == 60_000:
                    return [(reader.fd, memory.select.POLLIN)]
                if not timeout:
                    return []
                self.now = 40_000_000
                if defect == "swap":
                    self.station._installed = self.job._replace()
                return []

            def reset(scan):
                self.stops.append(scan)
                if defect != "stop":
                    self.original_stop(scan)

            self.now = 0
            self.stops.clear()
            with (patch.object(reader, "poll") as clock,
                  patch.object(ProfileScan, "stop", reset),
                  self.assertRaisesRegex(ScanError, "ersetzt" if defect == "swap" else "Kern-STOP")):
                clock.poll.side_effect = wait
                memory.run(self.station, self.identity, reader, self.out, None, cycle="40 2")
            self.assertNotIn("berechnet=", self.out.getvalue())
            self.assertEqual(len(self.stops), 1)
            if defect == "stop":
                self.original_stop(self.stops[0])
            self.assertTrue(self.stops[0].stopped_at_zero(0, scans=1 if defect == "swap" else 2))

    def test_buffered_stop_and_single_attempt_only(self):
        start = f"takt-start {self.identity} 40 4\n"
        with patch.object(cli, "ProfileStation", return_value=self.station):
            reader = self.pipe((start + OFF + ON + "stop\n" + start).encode())
            cli.select_profile(reader, self.out, memory=True)
            self.assertIn("Bediener-STOP", self.out.getvalue())
            self.assertNotIn("berechnet=32768", self.out.getvalue())
            self.assertEqual(reader.readline(4096), start)
            for bad in ("takt-start", "takt-start falsch 40 4", f"takt-start {self.identity} 0 2"):
                reader = self.pipe((bad + "\n" + start).encode())
                with self.assertRaises(ValueError):
                    cli.select_profile(reader, StringIO(), memory=True)
                self.assertEqual(reader.readline(4096), start)
            with patch.object(memory, "run", side_effect=AssertionError):
                cli.select_profile(StringIO(start + "ende\n"), StringIO())

    @unittest.skipUnless(LIBRARY.is_file(), "Rust-Bibliothek fehlt")
    def test_rust_repeated_scans_and_forced_failure(self):
        events = [(1, OFF), (3, ON)]
        expected = self.drive(events, "20 256")
        report = self.drive(events, "20 256", RustScan(force=True))
        self.assertIn("Kern Rust", report)
        self.assertEqual(report.replace("Rust", "Python"), expected)
        from sentinel.native.rust_scan import _ProfileProgram

        decode = _ProfileProgram.decode_scan
        calls = []

        def fail(program, data):
            if "Speicher bereit" in self.out.getvalue():
                calls.append(data)
                if len(calls) >= 2:
                    raise ValueError("Taktfehler")
            return decode(program, data)

        with (patch.object(_ProfileProgram, "decode_scan", fail),
              self.assertRaisesRegex(ScanError, "Taktfehler")):
            self.drive([(0, ON)], backend=RustScan(force=True))
        self.assertEqual(calls, [bytes.fromhex("0000010001000080")] * 2)
        self.aborted()

    def test_process_runs_without_further_input(self):
        helper = transfer.Native()
        with subprocess.Popen([sys.executable, "-B", "dp_shadow.py", "--speicher"], stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE) as proc:
            try:
                proc.stdin.write(f"pruefen {FILE}\n".encode())
                proc.stdin.flush()
                code = helper.read_until(proc, rb"uebernehmen ([a-f0-9]{16})\n")
                proc.stdin.write(f"uebernehmen {code}\n".encode())
                proc.stdin.flush()
                identity = helper.read_until(proc, rb"RAM-Stand ([a-f0-9]{32})\n")
                proc.stdin.write((f"takt-start {identity} 100 3\n" + ON).encode())
                proc.stdin.flush()
                # Schreibende absichtlich offen halten: kein EOF und kein zweites Bild.
                self.assertEqual(proc.wait(timeout=6), 0)
                data = proc.stdout.read().decode()
                self.assertIn("Anzahl erreicht", data)
                self.assertEqual(data.count("berechnet=32768"), 3)
                self.assertTrue(data.endswith(END))
            finally:
                if proc.poll() is None:
                    proc.kill()
