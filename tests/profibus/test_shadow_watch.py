"""Dienstaufsicht mit kontrollierter Prüfuhr und genau einem Speicherbusarbeiter."""

import os
from pathlib import Path
import signal
from threading import Event, current_thread
import unittest
from unittest.mock import patch

import dp_shadow as cli
from sentinel.profibus import shadow_service as service
import shadow_status as status
from tests.profibus import test_shadow_service as tests


class Windows(unittest.TestCase):
    def setUp(self):
        self.progress = service.Progress()
        self.watch = service._Watch(self.progress)

    def test_wait_uses_remainder_and_exclusive_deadline(self):
        self.assertEqual(self.watch.wait_ms(), 50)
        self.progress.window = (0, 300_000_000)
        with patch.object(service, "monotonic_ns", side_effect=[0, 260_000_000, 298_999_999,
                                                               299_000_000, 299_999_999, 300_000_000]):
            self.assertEqual([self.watch.wait_ms() for _ in range(5)], [50, 40, 2, 1, 1])
            self.assertFalse(self.progress.stopping)
            with self.assertRaisesRegex(cli.WireError, "Zeitgrenze"):
                self.watch.wait_ms()
            self.assertTrue(self.progress.stopping)
            self.assertIs(self.progress.expired, self.progress.window)
            self.assertEqual(self.watch.wait_ms(), 50)

    def test_replaced_window_during_clock_not_charged_to_successor(self):
        self.progress.window = (0, 100)

        def advance():
            self.progress.window = (99, 300_000_099)
            return 101

        with patch.object(service, "monotonic_ns", advance):
            self.assertEqual(self.watch.wait_ms(), 1)
        self.assertFalse(self.progress.stopping)
        with patch.object(service, "monotonic_ns", return_value=300_000_098):
            self.assertEqual(self.watch.wait_ms(), 1)
        self.progress.window = None
        self.assertEqual(self.watch.wait_ms(), 50)

    def test_invalid_backward_and_failed_clocks(self):
        for value in (True, 1.0, -1, 8, 10, OSError("nicht weiterreichen")):
            progress = service.Progress()
            watch = service._Watch(progress)
            progress.window = (9, 20)
            with self.subTest(value=value), patch.object(service, "monotonic_ns", side_effect=[11, value]):
                self.assertEqual(watch.wait_ms(), 1)
                with self.assertRaisesRegex(cli.WireError, "Prüfuhr") as failure:
                    watch.wait_ms()
                self.assertNotIn("weiterreichen", str(failure.exception))
                self.assertTrue(progress.stopping)


class Watchdog(unittest.TestCase):
    def setUp(self):
        case = self.case = tests.ServiceTests()
        case.setUp()
        self.addCleanup(case.doCleanups)
        self.bus = case.bus
        bind = self.bus.bind
        self.marker = case.path.parent / cli.shadow_lock._NAME
        self.notices = []

        def capture(link):
            self.link = link
            return bind(link)

        def warn(text):
            self.notices.append((text, self.link._cancel(), self.bus.dx, self.bus.closed,
                                 self.marker.exists(), current_thread()))

        self.bus.bind = capture
        case.terminal.show.side_effect = warn

    def expired(self, **kwargs):
        code, out, err, asks, opens = self.case.invoke(**kwargs)
        self.assertEqual((code, asks, opens), (1, 1, 1), err)
        self.assertTrue(self.bus.closed and self.marker.is_file())
        self.assertNotIn(" IW=", out)
        self.assertNotIn("SENTINEL-MISCHLAUF", out)
        self.assertIn("Dienstaufsicht:", err)
        self.assertEqual(self.link._scan.mode, "STOP")
        self.assertIsNone(self.link._progress.window)
        return err

    def assert_warning(self, dx):
        self.assertEqual(len(self.notices), 1)
        message, *state = self.notices[0]
        self.assertEqual(state, [True, dx, False, True, current_thread()])
        self.assertIn("STOP angefordert", message)
        self.assertIn("keine AUS-Bestätigung", message)
        for word in ("IW=", "berechnet=", "Scanstart", "SENTINEL-MISCH"):
            self.assertNotIn(word, message)

    def idle(self, *, native=False, marker=9, complete=15):
        self.case.marker = marker
        if native:
            self.case.path = tests.export_words(self.case.path.parent)
        calls = []

        def expire():
            calls.append(self.link._progress.window)
            self.bus.now = self.link._deadline / 1e9
            # Rückweg auch bei ausgefallener Aufsicht. Nicht unbeschränkt warten.
            return None if len(calls) == 1 else b"stop\n"

        flags = ["--rust-scan"] if native else []
        err = self.expired(args=[*flags, "--runden-pruefsumme", *tests.ARGS], command=expire, package=native)
        self.assertEqual(len(calls), 1)
        self.assertIs(calls[0], self.link._progress.expired)
        self.assert_warning(marker)
        self.assertEqual(self.bus.dx, complete)
        self.assertIn("Zeitgrenze", err)
        if marker < 12:
            self.assertIn("Beide Abschlussrunden beantwortet", err)
        else:
            self.assertIn("Abschluss-Nulltransfer nicht bestätigt", err)

    def test_no_command_before_first_calculation(self):
        self.idle(marker=0, complete=6)

    def test_no_command_between_scans(self):
        self.idle()

    @unittest.skipUnless((Path(__file__).resolve().parents[2] / "libsentinel_scan.so").is_file(), "Rust-Bibliothek lokal bauen")
    def test_rust_package_between_scans(self):
        self.idle(native=True)

    def test_no_command_during_final_zeros(self):
        self.idle(marker=12, complete=12)

    def test_setup_deadline_before_any_parameter(self):
        def pause(req):
            if req.kind == "prm":
                self.case.arrived.set()
                self.assertTrue(self.case.release.wait(2))

        def command():
            self.bus.now = 4
            return None if not self.case.release.is_set() and self.case.terminal.read.call_count <= 3 else b"stop\n"

        self.bus.before_write = pause
        self.expired(command=command)
        self.assert_warning(0)
        self.assertEqual([req.kind for req in self.bus.requests], ["diag"] * 6)
        self.assertEqual(self.link._progress.expired, (0, 4_000_000_000))

    def test_first_readiness_uses_shorter_window_not_setup_budget(self):
        def pause(req):
            if req.kind == "diag" and self.bus.configured:
                self.case.arrived.set()
                self.assertTrue(self.case.release.wait(2))

        def command():
            self.bus.now = self.link._deadline / 1e9
            return b"stand\n"

        self.bus.before_write = pause
        self.expired(command=command)
        self.assert_warning(0)
        start, end = self.link._progress.expired
        self.assertEqual(end - start, 300_000_000)
        self.assertEqual(len(self.bus.diag_frames), 6)
        self.assertEqual(len(self.bus.setup_frames), 2)
        self.assertEqual(self.bus.dx, 0)

    def test_total_budget_shortens_last_round_before_256(self):
        starts = []

        def pause(req):
            if req.kind != "dx":
                return
            start, end = self.link._progress.window
            if not starts:
                starts.append(start)
            if (end == starts[0] + 10_000_000_000 and end - start < 300_000_000
                    and not self.case.arrived.is_set()):
                self.case.marker = self.bus.dx
                self.case.before_write(req)

        def command():
            self.bus.now = (starts[0] + 10_000_000_000) / 1e9
            return b"stand\n"

        self.bus.before_write = pause
        self.expired(args=[*tests.ARGS[:-1], "256"], command=command)
        self.assert_warning(self.case.marker)
        start, end = self.link._progress.expired
        self.assertEqual(end - starts[0], 10_000_000_000)
        self.assertLess(end - start, 300_000_000)
        self.assertLess(9, self.case.marker)
        self.assertLess(self.case.marker, 258 * 3)
        self.assertEqual(self.bus.dx, self.case.marker + 6)

    def test_scan_paused_at_one_ns_remaining_then_expired(self):
        self.case.marker = -1
        evaluate = cli.ProfileScan.evaluate
        entered = []
        polls = []

        def pause(scan, replies, **kwargs):
            if self.bus.dx:
                entered.append(self.bus.dx)
                self.case.arrived.set()
                self.assertTrue(self.case.release.wait(2))
            return evaluate(scan, replies, **kwargs)

        def read(timeout):
            if timeout:
                self.assertTrue(self.case.arrived.wait(2))
                polls.append((timeout, self.link._cancel()))
                self.bus.now = (self.link._deadline - (len(polls) == 1)) / 1e9
                if len(polls) > 2:
                    return b"stop\n"
            return None

        self.case.terminal.read.side_effect = read
        with patch.object(cli.ProfileScan, "evaluate", pause):
            self.expired()
        self.assertEqual(entered, [9])
        self.assertEqual(len(polls), 2)
        self.assertEqual(polls[-1], (1, False))
        self.assert_warning(9)
        self.assertEqual(self.bus.dx, 15)
        self.assertEqual(self.link._progress.current[1], 0)

    def test_warning_failure_cannot_resume_or_hide_reason(self):
        self.case.terminal.show.side_effect = BrokenPipeError("privat")

        def command():
            self.bus.now += .301
            return b"stand\n"

        err = self.expired(command=command)
        self.assertIn("Zeitgrenze", err)
        self.assertIn("Warnung nicht bestätigt", err)
        self.assertNotIn("privat", err)
        self.assertEqual(self.bus.dx, 15)

    def test_pipe_closed_before_warning_and_before_worker_join(self):
        read, write = os.pipe2(os.O_NONBLOCK | os.O_CLOEXEC)
        self.addCleanup(os.close, read)
        seen = []
        show = self.case.terminal.show.side_effect

        def warn(text):
            seen.append((os.read(read, 320), self.case.release.is_set()))
            show(text)

        def command():
            self.bus.now += .300
            return None if self.case.terminal.read.call_count <= 3 else b"stop\n"

        self.case.terminal.show.side_effect = warn
        with patch.object(status, "monotonic_ns", lambda: round(self.bus.now * 1e9)):
            self.expired(args=["--stand-fd", str(write), *tests.ARGS], command=command)
        self.assert_warning(9)
        self.assertEqual(seen, [(b"", False)])
        self.assertEqual(self.bus.dx, 15)

    def test_deadline_in_publish_callback_prevents_pipe_write(self):
        read, write = os.pipe2(os.O_NONBLOCK | os.O_CLOEXEC)
        self.addCleanup(os.close, read)
        issued = []
        publish = status.Publisher.publish

        def delay(writer, progress, running):
            def last_check():
                issued.append(progress.current[1])
                self.bus.now = self.link._deadline / 1e9
                return running()

            publish(writer, progress, last_check)

        def command():
            return b"stop\n" if issued else None

        with (patch.object(status, "monotonic_ns", lambda: round(self.bus.now * 1e9)),
              patch.object(status.Publisher, "publish", delay)):
            self.expired(args=["--stand-fd", str(write), *tests.ARGS], command=command)
        self.assert_warning(9)
        self.assertEqual(issued, [1])
        self.assertEqual(os.read(read, 320), b"")
        self.assertEqual(self.bus.dx, 15)

    def test_stop_still_watches_blocked_shutdown(self):
        alarm = Event()
        early = []
        show = self.case.terminal.show.side_effect

        def pause(req):
            if req.kind == "dx" and self.bus.dx == 9:
                if not self.case.arrived.is_set():
                    self.case.before_write(req)
                else:
                    self.bus.now += .600
                    early.append(alarm.wait(2))

        def warn(text):
            show(text)
            alarm.set()

        self.bus.before_write = pause
        self.case.terminal.show.side_effect = warn
        self.expired(command=b"stop\n")
        self.assertEqual(early, [True])
        self.assert_warning(9)
        self.assertEqual(self.bus.dx, 9)
        start, end = self.link._progress.expired
        self.assertEqual(end - start, 600_000_000)

    def test_worker_timeout_survives_window_retirement_before_blocked_close(self):
        blocked, alarm = Event(), Event()
        early = []
        show, finish = self.case.terminal.show.side_effect, self.bus.close

        def pause(req):
            if req.kind == "dx" and self.bus.dx == 12:
                self.bus.now += .601

        def close():
            blocked.set()
            early.append(alarm.wait(2))
            finish()

        def read(timeout):
            if timeout:
                self.assertTrue(blocked.wait(2))
            return None

        def warn(text):
            show(text)
            alarm.set()

        self.bus.before_write = pause
        self.bus.close = close
        self.case.terminal.read.side_effect = read
        self.case.terminal.show.side_effect = warn
        err = self.expired()
        self.assertIn("Abschlussfehler", err)
        self.assertEqual(early, [True])
        self.assert_warning(12)

    def last_clock(self, event, marker=9):
        self.case.marker = -1
        guard = cli._ShadowLink._write_guard
        stalled = []

        def pause(link, latest):
            if self.bus.dx != marker or stalled:
                return guard(link, latest)
            original = link._now
            calls = []

            def late():
                stamp = original()
                calls.append(stamp)
                # Letzter Uhrwert vor der Übergabe, nach allen Abbruch-Callbacks.
                if len(calls) == 4:
                    stalled.append(stamp)
                    self.case.arrived.set()
                    self.assertTrue(self.case.release.wait(2))
                return stamp

            with patch.object(link, "_now", late):
                guard(link, latest)

        def command():
            if event == "signal":
                self.case.handlers[signal.SIGHUP](signal.SIGHUP, None)
                return None
            if event == "time":
                self.bus.now = self.link._deadline / 1e9
                return b"stand\n"
            return b"stop\n"

        with patch.object(cli._ShadowLink, "_write_guard", pause):
            code, _, err, _, _ = self.case.invoke(command=command)
        self.assertEqual(len(stalled), 1)
        self.assertEqual((code, self.bus.dx), (1, 15 if marker == 9 else 12), err)
        self.assertTrue(self.marker.is_file())
        if event == "time":
            self.assert_warning(marker)
        else:
            self.assertEqual(self.notices, [])

    def test_stop_during_final_time_read(self):
        self.last_clock("stop")

    def test_signal_during_final_time_read(self):
        self.last_clock("signal")

    def test_expiry_during_final_time_read(self):
        self.last_clock("time")

    def test_expiry_during_shutdown_time_read(self):
        self.last_clock("time", marker=12)
