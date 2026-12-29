"""Abschluss des festen Runners mit kontrollierter Uhr; weder Port noch Dienst."""

from contextlib import contextmanager, nullcontext, redirect_stdout, redirect_stderr
from io import StringIO
import json
from pathlib import Path
import signal
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import PropertyMock, patch

import dp_runner as dp
from sentinel.profibus.hardware_report import read_hardware_report
from runtime import Runtime
from sentinel.native.rust_scan import LIBRARY, RustScan
from tests.profibus.test_dp_runner import FakeBus, WriteBoundaryBus


class Shutdown(unittest.TestCase):
    def setUp(self):
        self.core = Runtime((5,))
        self.bus = WriteBoundaryBus()
        self.timer = FakeBus((5,))
        self.status = []
        self.preparation = 0
        self.closing = []
        self.exchange = self.bus.master.run
        clear = self.bus.discard_pending

        def discard():
            self.before_clear = self.core.mode, self.core.station_words()
            clear()
            self.timer.now += self.preparation
            self.start = self.timer.now

        def poll():
            if not self.bus.closing:
                return self.exchange()
            self.closing.append((self.timer.now - self.start, self.core.mode))
            return self.on_zero(len(self.closing))

        self.bus.discard_pending = discard
        self.bus.master.run = poll

    def on_zero(self, number):
        return self.exchange()

    def drive(self, expected, **options):
        options.setdefault("clock", self.timer.clock)
        options.setdefault("pause", self.timer.pause)
        code, message = dp.run(self.bus, self.core, (5,), 0.1, enable_outputs=True,
                               publish=self.status.append, **options)
        self.assertEqual(code, expected, message)
        self.assertEqual(self.core.mode, "STOP")
        self.assertEqual(self.status[-1]["message"], message)
        self.assertFalse(self.status[-1]["active"])
        self.assertEqual(self.status[-1]["stations"][0]["outputs"], 0)
        self.assertTrue(all(mode == "STOP" for _, mode in self.closing))
        self.assertTrue(all(data == dp.ZERO for closing, data in self.bus.sent if closing))
        return message

    def test_bad_stop_never_recovered_to_success_by_second_reset_or_zero_transfers(self):
        for fault in ("missing", "extra", "interrupt", "restart", "generation", "qw", "iw", "proof", "exception"):
            with self.subTest(fault=fault):
                self.setUp()
                change = self.core.set_mode
                stops = []

                def stop(mode, **kw):
                    if mode != "STOP" or stops:
                        if mode == "STOP":
                            stops.append(mode)
                        return change(mode, **kw)
                    stops.append(mode)
                    if fault == "missing":
                        return
                    if fault == "interrupt":
                        raise KeyboardInterrupt
                    change(mode, **kw)
                    if fault == "extra":
                        change(mode)
                    elif fault == "restart":
                        change("RUN")
                    elif fault == "generation":
                        self.core._stop_generation = True
                    elif fault == "qw":
                        self.core._outputs[5] = 7
                    elif fault == "iw":
                        self.core._inputs[5] = 0
                    elif fault == "proof":
                        self.core.confirms_stop = lambda *a, **k: 1
                    elif fault == "exception":
                        self.core.confirms_stop = lambda *a, **k: sys.exit(0)

                self.core.set_mode = stop
                code, msg = dp.run(self.bus, self.core, (5,), 0.1, enable_outputs=True,
                                   publish=self.status.append, clock=self.timer.clock, pause=self.timer.pause)
                self.assertEqual((code, len(stops), self.core.mode), (1, 2, "STOP"), msg)
                self.assertIn("Kern-STOP und Nullabbild nicht bestätigt", msg)
                self.assertNotIn("Nulltransfer nicht bestätigt", msg)
                if fault == "interrupt":
                    self.assertIn("KeyboardInterrupt", msg)
                self.assertEqual(self.before_clear[0], "STOP")
                self.assertEqual(self.status[-1]["stations"], [])
                self.assertFalse(self.status[-1]["active"])
                self.assertGreaterEqual(self.closing[-1][0], 0.58)
                self.assertTrue(all(q == dp.ZERO for end, q in self.bus.sent if end))

    def test_first_error_and_failed_reset_preserved_despite_confirmed_zero(self):
        def fail(mode, **kw):
            if mode == "STOP":
                raise OSError("STOP kaputt")
            change(mode, **kw)

        def abort():
            raise OSError("Primärfehler")

        change = self.core.set_mode
        self.core.set_mode = fail
        self.bus.before_write = abort
        code, msg = dp.run(self.bus, self.core, (5,), 0.1, enable_outputs=True,
                           clock=self.timer.clock, pause=self.timer.pause)
        self.assertEqual((code, self.core.mode), (1, "RUN"))
        self.assertRegex(msg, "Primärfehler.*STOP kaputt.*Nullabbild.*Erneuter STOP fehlgeschlagen")
        self.assertNotIn("Nulltransfer nicht bestätigt", msg)
        self.assertGreaterEqual(self.closing[-1][0], 0.58)

    def test_old_command_reference_cannot_change_zero_phase_or_status(self):
        bus = FakeBus((5,))
        read = bus.poll

        def poll(words, **kw):
            if bus.null_start is None:
                words[5] = 7
                raise OSError("Abbruch")
            return read(words, **kw)

        bus.poll = poll
        code, msg = dp.run(bus, self.core, (5,), 1, enable_outputs=True, publish=self.status.append,
                           clock=bus.clock, pause=bus.pause)
        self.assertEqual((code, bus.null_start, len(bus.calls)), (1, 0, 60), msg)
        self.assertTrue(all(q == {5: 0} for _, q in bus.calls))
        self.assertEqual(self.status[-1]["stations"][0]["outputs"], 0)

    def test_interrupted_initial_kernel_read_and_foreign_deadline_are_failures(self):
        for stage in ("initial", "poll"):
            with self.subTest(stage=stage):
                bus = FakeBus((5,))
                core = Runtime((5,))
                read = bus.poll

                def poll(*a, **kw):
                    if bus.null_start is None and bus.calls:
                        raise dp._RunDeadline
                    return read(*a, **kw)

                bus.poll = poll
                with patch.object(Runtime, "native_scan_bound", new_callable=PropertyMock) as native:
                    native.side_effect = KeyboardInterrupt if stage == "initial" else None
                    native.return_value = False
                    code, msg = dp.run(bus, core, (5,), 1, enable_outputs=True, clock=bus.clock, pause=bus.pause)
                self.assertEqual((code, core.stop_generation, bus.null_start), (1, 1, int(stage == "poll")), msg)
                self.assertIn("KeyboardInterrupt" if stage == "initial" else "_RunDeadline", msg)
                self.assertEqual(len(bus.calls[bus.null_start:]), 60)

    def test_last_stop_request_or_final_publisher_cannot_change_held_words_silently(self):
        for stage in ("request", "final", "purge", "first", "last"):
            with self.subTest(stage=stage):
                bus = FakeBus()
                core = Runtime(bus.addresses)
                reports = []
                read, clear = bus.poll, bus.discard_pending

                def damage():
                    core._outputs[6] = 3

                def purge():
                    clear()
                    if stage == "purge":
                        damage()

                def poll(*a, **kw):
                    result = read(*a, **kw)
                    if bus.null_start is not None:
                        n = len(bus.calls) - bus.null_start
                        if (stage, n) in (("first", 1), ("last", 60)):
                            damage()
                    return result

                def request():
                    if stage == "request" and bus.null_start is not None:
                        damage()
                    return False

                def final(status):
                    reports.append(status)
                    if stage == "final":
                        damage()

                bus.poll, bus.discard_pending = poll, purge
                code, msg = dp.run(bus, core, bus.addresses, 1, publish_final=final,
                                   stop_requested=request, clock=bus.clock, pause=bus.pause)
                self.assertEqual((code, core.stop_generation, len(reports)), (1, 2, 1), msg)
                self.assertIn("Kern-STOP", msg)
                self.assertEqual(len(bus.calls[bus.null_start:]), 60)
                self.assertEqual(bool(reports[0]["stations"]), stage == "final")

    def test_stop_and_zero_before_discard_full_window_despite_preparation(self):
        def late_reply(number):
            result = self.exchange()
            if self.timer.now < self.start + 0.565:
                self.bus.zero_sample = None
            return result

        for delay in (0.05, 0.599999999, 0.6, 0.601):
            with self.subTest(delay=delay):
                self.setUp()
                self.on_zero = late_reply
                self.preparation = delay
                message = self.drive(int(delay >= 0.6))
                self.assertEqual(self.before_clear, ("STOP", ((5, 1, 0),)))
                self.assertTrue(any(not end and q != dp.ZERO for end, q in self.bus.sent))
                self.assertGreaterEqual(self.closing[-1][0], 0.58)
                self.assertEqual("Umstellung auf Nullbetrieb zu spät" in message, delay >= 0.6)
                self.assertNotIn("Nulltransfer nicht bestätigt", message)

    def test_write_and_full_response_need_remaining_time_even_after_confirmation(self):
        def delay(number):
            if number == 2 and stage == "write":
                self.timer.now = self.start + offset
            result = self.exchange()
            if number == 2 and stage == "return":
                self.timer.now = self.start + offset
            return result

        for stage in ("write", "return"):
            for offset in (0.599999999, 0.6, 0.601):
                with self.subTest(stage=stage, offset=offset):
                    self.setUp()
                    self.on_zero = delay
                    late = offset >= 0.6
                    message = self.drive(int(late))
                    self.assertEqual("Zeitgrenze" in message, late)
                    self.assertEqual(sum(end for end, _ in self.bus.sent),
                                     1 if late and stage == "write" else 2)
                    with self.assertRaisesRegex(dp.RunnerError, "Zeitgrenze"):
                        self.bus.poll({5: 0})

    def test_late_first_reply_and_later_ambiguity_cannot_confirm(self):
        def reply(number):
            result = self.exchange()
            if late:
                self.timer.now = self.start + dp.ZERO_SECONDS
            elif number >= 2:
                self.bus.ambiguous_dx.add(5)
                self.bus.zero_sample = None
            return result

        for late in (True, False):
            with self.subTest(late=late):
                self.setUp()
                self.on_zero = reply
                self.assertIn("Nulltransfer nicht bestätigt: Station(en) 5", self.drive(1))

    def test_bad_clock_at_write_does_not_resume_or_accept_prior_success(self):
        for bad in (float("nan"), float("inf"), True, -1, 0, OSError):
            with self.subTest(bad=bad):
                self.setUp()
                injected = []

                def clock():
                    if len(self.closing) == 2 and not injected:
                        injected.append(True)
                        if bad is OSError:
                            raise OSError
                        return bad
                    return self.timer.now

                self.assertIn("Uhr", self.drive(1, clock=clock))
                self.assertEqual(len(self.closing), 2)
                self.assertEqual(sum(end for end, _ in self.bus.sent), 1)

    def test_clock_failure_at_entry_still_stops_and_purges(self):
        self.core.set_mode("RUN")
        self.core.scan({5: 1})
        message = self.drive(1, clock=lambda: float("nan"))
        self.assertIn("Uhr", message)
        self.assertIn("Nulltransfer nicht bestätigt", message)
        self.assertEqual(self.before_clear, ("STOP", ((5, 1, 0),)))
        self.assertEqual(self.bus.sent, [])

    def test_stalled_clock_does_not_hold_null_phase_forever(self):
        def pause(delay):
            if not self.bus.closing:
                self.timer.pause(delay)
            elif len(self.closing) > 605:
                raise RuntimeError("Schutzgrenze des Tests")

        self.assertIn("Fortschritt", self.drive(1, pause=pause))
        self.assertLessEqual(len(self.closing), 601)

    def test_signal_in_clock_at_write_blocks_output_but_not_null_phase(self):
        writing, stopped = [], []
        self.bus.before_write = lambda: writing.append(True)

        def clock():
            if writing and not stopped:
                stopped.append(True)
            return self.timer.now

        message = self.drive(1, clock=clock, stop_requested=lambda: bool(stopped))
        self.assertIn("Abbruchsignal", message)
        self.assertEqual(len(writing), 1)
        self.assertTrue(all(q == dp.ZERO for _, q in self.bus.sent))
        self.assertGreaterEqual(self.closing[-1][0], 0.58)

    def test_signal_does_not_interrupt_null_attempts(self):
        message = self.drive(1, stop_requested=lambda: bool(self.closing))
        self.assertIn("Abbruchsignal", message)
        self.assertNotIn("Nulltransfer nicht bestätigt", message)
        self.assertGreaterEqual(self.closing[-1][0], 0.58)

    def test_primary_error_formatted_after_cleanup_and_first_shutdown_error_kept(self):
        formatted = []

        class Broken(Exception):
            def __str__(exc):
                formatted.append(len(self.closing))
                raise ValueError

        def active():
            raise Broken

        def fault(number):
            if number <= 2:
                raise OSError(f"Nullfehler {number}")
            return exchange()

        exchange = self.exchange
        self.exchange = active
        self.on_zero = fault
        message = self.drive(1)
        self.assertEqual(formatted, [len(self.closing)])
        self.assertGreater(len(self.closing), 2)
        self.assertRegex(message, "Abbruch: Broken.*Nullfehler 1")
        self.assertNotIn("Nullfehler 2", message)

    def test_system_exit_zero_and_keyboard_interrupt_still_report_error(self):
        def interrupt(number):
            if number == 2:
                raise exc
            return self.exchange()

        for exc in (SystemExit(0), KeyboardInterrupt()):
            with self.subTest(error=type(exc)):
                self.setUp()
                self.on_zero = interrupt
                self.assertIn(type(exc).__name__, self.drive(1))
                self.assertGreaterEqual(self.closing[-1][0], 0.58)

    def test_queue_failure_no_unchecked_poll(self):
        with patch.object(self.bus.phy, "clearTxQueueAddr", side_effect=OSError("Warteschlange")):
            message = self.drive(1)
        self.assertRegex(message, "Warteschlange.*Nulltransfer nicht bestätigt")
        self.assertFalse(self.closing)
        self.assertTrue(self.bus.closing)

    def test_interrupted_stop_still_blocks_data_and_attempts_zero(self):
        switch = self.core.set_mode

        def interrupted(mode, **kwargs):
            switch(mode, **kwargs)
            if mode == "STOP":
                raise KeyboardInterrupt

        with patch.object(self.core, "set_mode", interrupted):
            message = self.drive(1)
        self.assertIn("KeyboardInterrupt", message)
        self.assertEqual(self.before_clear, ("STOP", ((5, 1, 0),)))
        self.assertGreaterEqual(self.closing[-1][0], 0.58)

    @unittest.skipUnless(LIBRARY.is_file(), "Optionalen Rust-Kern zuerst lokal bauen.")
    def test_late_shadow_reply_same_with_python_and_rust(self):
        def late(number):
            result = self.exchange()
            if number == 2:
                self.timer.now = self.start + dp.ZERO_SECONDS
            return result

        reports = []
        for native in (False, True):
            with self.subTest(native=native):
                self.setUp()
                self.core.set_program("S5.Q15 := S5.I0;\n" * 18)
                if native:
                    self.assertTrue(self.core.enable_rust_scan(RustScan(), verify_dp_words=True))
                self.on_zero = late
                trace = dp.ShadowTrace()
                code, message = dp.run(self.bus, self.core, (5,), 0.1, shadow=trace,
                                       clock=self.timer.clock, pause=self.timer.pause)
                self.assertEqual((code, self.core.mode), (1, "STOP"))
                self.assertEqual(self.before_clear, ("STOP", ((5, 1, 0),)))
                self.assertIn("Zeitgrenze", message)
                self.assertEqual(trace.samples[0][1], ((5, 1, 32768),))
                self.assertTrue(all(data == dp.ZERO for _, data in self.bus.sent))
                reports.append((trace.report(), message))
        self.assertEqual(reports[0], reports[1])


class Terminal(unittest.TestCase):
    def test_close_failure_signal_and_final_file_keep_original_result_and_age(self):
        for stage in ("ok", "signal", "both", "exit", "status"):
            with self.subTest(stage=stage), TemporaryDirectory() as tmp:
                project = Path(tmp) / "V1.json"
                project.write_text(json.dumps(dict(version=1, addresses=[5], program="S5.Q0 := S5.I0;")))
                status = Path(tmp) / "status.json"
                bus, handlers, closed = FakeBus((5,)), {}, []
                runner, write = dp.run, dp.atomic_status

                def drive(*args, **kwargs):
                    return runner(*args, clock=bus.clock, pause=bus.pause, **kwargs)

                @contextmanager
                def opening(*args, **kwargs):
                    if stage == "both":
                        bus.missing = lambda _: bus.null_start is not None
                    yield bus
                    closed.append(True)
                    if stage == "signal":
                        handlers[signal.SIGTERM](15, None)
                    if stage == "both":
                        raise OSError("Schließfehler")
                    if stage == "exit":
                        raise SystemExit(0)

                def publish(path, data):
                    if closed and stage == "status":
                        raise OSError("Statusfehler")
                    write(path, data)

                def install(sig, handler):
                    previous = handlers.get(sig)
                    handlers[sig] = handler
                    return previous

                with (patch.object(dp, "_pinned_port", nullcontext),
                      patch.object(dp, "_LOCK_ROOT", Path(tmp)),
                      patch.object(dp, "open_bus", opening), patch.object(dp, "run", drive),
                      patch.object(dp, "time", side_effect=lambda: 104.0 if closed else 100.0),
                      patch.object(dp.signal, "signal", install), patch.object(dp, "atomic_status", publish),
                      redirect_stdout(StringIO()) as out, redirect_stderr(StringIO()) as err):
                    rc = dp.main([str(project), "--port", "/synthetisch", "--duration", "1",
                                  "--status-file", str(status)])
                self.assertEqual(rc, int(stage != "ok"))
                self.assertEqual((Path(tmp) / dp._LOCK_NAME).exists(), stage != "ok")
                self.assertFalse(any(handlers.values()))
                message = (err if rc else out).getvalue().strip()
                if stage == "status":
                    self.assertIn("Statusfehler", message)
                    continue
                expected = {"ok": "Laufzeit beendet", "signal": "Abbruchsignal",
                            "both": "Nulltransfer nicht bestätigt.*Schließfehler", "exit": "SystemExit"}
                self.assertRegex(message, expected[stage])
                final = json.loads(status.read_bytes())
                self.assertEqual(final["message"], message)
                self.assertFalse(final["active"])
                self.assertFalse(final["stations"][0]["online"])
                self.assertEqual(final["timestamp"], 100)
                with patch("sentinel.profibus.hardware_report.time.time", return_value=104.0):
                    self.assertEqual(read_hardware_report(status)["stations"], [])
