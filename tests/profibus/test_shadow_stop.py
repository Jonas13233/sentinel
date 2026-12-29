"""Abschluss des privaten Mischprofilkerns. Nur Speichertransport und Testterminals."""

from contextlib import contextmanager
import unittest
from unittest.mock import patch

import dp_shadow as cli
from tests.profibus import test_dp_shadow as direct
from tests.profibus import test_shadow_service as service


@contextmanager
def attempt(*, terminal=False):
    case = service.ServiceTests() if terminal else direct.ShadowTests()
    case.setUp()
    try:
        folder = case.path.parent if terminal else case.root
        case.lock = folder / cli.shadow_lock._NAME
        bind = case.bus.bind

        def attach(link):
            case.scan = link._scan
            case.core = case.scan._core
            if hasattr(case, "install"):
                case.install()
            return bind(link)

        case.bus.bind = attach
        yield case
    finally:
        case.doCleanups()


class StopProof(unittest.TestCase):
    def rejected(self, case, result, *, dx=18, visible=False, message="Kern-STOP und Nullabbild"):
        code, out, err = result[:3]
        self.assertEqual((code, case.bus.dx, case.bus.closed), (1, dx, True), err)
        self.assertTrue(case.lock.is_file())
        self.assertEqual(" IW=" in out, visible)
        self.assertNotIn(" IW=", err)
        self.assertNotIn("SENTINEL-MISCHLAUF", out + err)
        self.assertNotIn("Versuch beendet", err)
        self.assertIn(message, err)
        self.assertNotIn("intern", err)
        self.assertEqual(len(case.bus.dx_frames), dx)
        return err

    def test_confirmed_zeros_keep_last_inputs_and_historical_calculations(self):
        with attempt() as c:
            code, out, err = c.confirmed()
            self.assertEqual((code, c.bus.dx, c.bus.closed), (0, 18, True), err)
            self.assertIn("SENTINEL-MISCHLAUF 1", out)
            self.assertIn("berechnet=32768", out)
            self.assertTrue(c.scan.stopped_at_zero(0))
            self.assertFalse(c.lock.exists())
            self.assertEqual(c.core.station_words(), ((1, 32768, 0), (2, 32768, 0), (3, 0, 0)))
            self.assertEqual(c.scan.stop_generation, 1)
            for baseline in (False, 0.0, -1, 1):
                self.assertFalse(c.scan.stopped_at_zero(baseline))

    def test_active_calculated_bits_are_cleared_before_every_closing_request(self):
        with attempt(terminal=True) as c:
            c.marker = 6
            before, closing = [], []
            pause = c.bus.before_write

            def install():
                stop = c.scan.stop

                def record():
                    before.append((c.scan.mode, c.core.station_words()))
                    stop()

                c.scan.stop = record

            def inspect(req):
                pause(req)
                if req.kind == "dx" and c.bus.dx >= 9:
                    closing.append((req.da, c.scan.stopped_at_zero(0), c.lock.is_file()))

            c.install = install
            c.bus.before_write = inspect
            code, out, err, _, _ = c.invoke(args=[*service.ARGS[:-1], "1"])
            self.assertEqual((code, c.bus.dx), (0, 15), err)
            self.assertEqual(before, [("RUN", ((1, 32768, 32768), (2, 32768, 1), (3, 2147483649, 0)))])
            self.assertEqual(closing, [(a, True, True) for a in (1, 2, 3)] * 2)
            self.assertIn("S1 IW=32768 berechnet=32768", out)
            self.assertIn("S2 IW=32768 berechnet=1", out)
            self.assertFalse(c.lock.exists())

    def test_missing_and_interrupted_stop_get_one_reset_only_never_a_retry(self):
        for fault in (None, KeyboardInterrupt, SystemExit, OSError):
            with self.subTest(fault=fault), attempt() as c:
                calls = []

                def install():
                    stop = c.scan.stop

                    def broken():
                        calls.append(c.bus.dx)
                        if len(calls) == 1:
                            if fault:
                                raise fault("intern")
                            return
                        stop()

                    c.scan.stop = broken

                c.install = install
                self.rejected(c, c.confirmed())
                self.assertEqual(calls, [12, 12])
                self.assertTrue(c.scan.stopped_at_zero(0))
                self.assertEqual([r.da for r in c.bus.requests[-6:]], [1, 2, 3] * 2)

    def test_persistent_stop_failure_does_not_skip_allowed_final_zeros(self):
        with attempt() as c:
            def install():
                c.scan.stop = failing

            def failing():
                raise OSError("intern")

            c.install = install
            err = self.rejected(c, c.confirmed())
            self.assertIn("Erneuter STOP fehlgeschlagen", err)
            self.assertEqual(c.scan.mode, "RUN")
            self.assertNotIn("zwei Abschlussrunden", err)

    def test_invalid_generation_mode_and_incomplete_held_image(self):
        faults = {
            "mode": lambda c: setattr(c.core, "_mode", "RUN"),
            "ended": lambda c: setattr(c.scan, "_ended", 1),
            "missing": lambda c: setattr(c.core, "_stop_generation", 0),
            "bool": lambda c: setattr(c.core, "_stop_generation", True),
            "float": lambda c: setattr(c.core, "_stop_generation", 1.0),
            "extra": lambda c: c.core.set_mode("STOP"),
            "stale": lambda c: c.core._outputs.update({2: 1}),
            "input only": lambda c: c.core._outputs.update({3: 1}),
            "bool word": lambda c: c.core._outputs.update({1: False}),
            "bool key": lambda c: setattr(c.core, "_outputs", {True: 0, 2: 0, 3: 0}),
            "extra key": lambda c: c.core._outputs.update({4: 0}),
            "missing key": lambda c: c.core._outputs.pop(1),
            "wrong key": lambda c: setattr(c.core, "_outputs", {1: 0, 2: 0, 4: 0}),
            "empty": lambda c: setattr(c.core, "station_words", lambda: ()),
            "order": lambda c: setattr(c.core, "_addresses", (2, 1, 3)),
            "duplicate": lambda c: setattr(c.core, "station_words", lambda: ((1, 0, 0),) * 3),
            "truthy": lambda c: setattr(c.core, "confirms_words", lambda **kwargs: 1),
        }
        for fault, inject in faults.items():
            with self.subTest(fault=fault), attempt() as c:
                def install():
                    stop = c.scan.stop

                    def broken():
                        stop()
                        inject(c)

                    c.scan.stop = broken

                c.install = install
                self.rejected(c, c.confirmed())
                self.assertFalse(c.scan.stopped_at_zero(0))

    def test_corruption_after_first_check_during_final_zeros_or_adapter_close(self):
        for phase in ("first", "last", "close"):
            with self.subTest(phase=phase), attempt() as c:
                close = c.bus.close

                def change():
                    self.assertTrue(c.scan.stopped_at_zero(0))
                    c.core._outputs[1] = 4

                def before(req):
                    if c.bus.dx == {"first": 12, "last": 17}.get(phase) and req.kind == "dx":
                        change()

                def finish():
                    close()
                    if phase == "close":
                        change()

                c.bus.before_reply = before
                c.bus.close = finish
                self.rejected(c, c.confirmed())
                self.assertEqual(c.core.station_words()[0][-1], 0)

    def test_scan_fault_survives_failed_automatic_and_final_stop(self):
        with attempt() as c:
            def failed_scan(*args, **kwargs):
                raise cli.ScanError("Erster Scanfehler")

            def failed_stop():
                raise OSError("intern")

            def install():
                c.core.scan = failed_scan
                c.scan.stop = failed_stop

            c.install = install
            err = self.rejected(c, c.confirmed(), dx=15)
            self.assertLess(err.index("Rechenrunde 1 · Erster Scanfehler"),
                            err.index("Abschlussfehler · Kern-STOP"))
            with self.assertRaisesRegex(ValueError, "Prüflauf beendet"):
                c.scan.evaluate({}, now_ns=0)

    def test_three_separate_failures_primary_then_stop_then_shutdown(self):
        with attempt() as c:
            c.bus.before_reply = lambda req: setattr(c.bus, "lost", c.bus.dx >= 7)
            c.install = lambda: setattr(c.scan, "stop", lambda: None)
            err = self.rejected(c, c.confirmed(), dx=9)
            first = err.index("Rechenrunde 1 · S2: Data_Exchange")
            stop = err.index("Fehler vor den Abschlussrunden · Kern-STOP")
            last = err.index("Abschlussfehler · Abschluss-Nulltransfer nicht bestätigt: S1")
            self.assertLess(first, stop)
            self.assertLess(stop, last)

    def test_unknown_bus_still_suppresses_shutdown_even_if_stop_fails(self):
        with attempt() as c:
            c.bus.foreign = True
            c.install = lambda: setattr(c.scan, "stop", lambda: None)
            err = self.rejected(c, c.confirmed(), dx=1)
            self.assertIn("Vorrunde 1", err)
            self.assertIn("nicht exklusiv", err)

    def test_stop_check_does_not_extend_shutdown_deadline(self):
        for boundary in (599_999_999, 600_000_000):
            with self.subTest(boundary=boundary), attempt() as c:
                clock = 0

                def install():
                    check = c.scan.stopped_at_zero

                    def delay(generation):
                        nonlocal clock
                        if c.bus.dx == 18:
                            clock = boundary
                        return check(generation)

                    c.scan.stopped_at_zero = delay

                c.install = install
                with patch.object(cli, "monotonic_ns", lambda: clock):
                    result = c.confirmed()
                if boundary < 600_000_000:
                    self.assertEqual(result[0], 0, result[2])
                    self.assertFalse(c.lock.exists())
                else:
                    self.rejected(c, result, message="Zeitgrenze")

    def test_invalid_start_counter_cannot_reach_first_request(self):
        for counter in (False, 0.0, None):
            with self.subTest(counter=counter), attempt() as c:
                c.install = lambda: setattr(c.core, "_stop_generation", counter)
                self.rejected(c, c.confirmed(), dx=0, message="Kein frischer Prüflauf")
                self.assertFalse(c.bus.requests)

    def test_service_rechecks_after_report_preparation(self):
        for fault in ("stop", "input", "word"):
            with self.subTest(fault=fault), attempt(terminal=True) as c:
                report = cli.ShadowTrace.report

                def prepare(trace):
                    result = report(trace)
                    self.assertTrue(c.bus.closed and c.lock.is_file())
                    if fault == "stop":
                        c.scan.stop()
                    elif fault == "word":
                        c.core._outputs[2] = 2
                    else:
                        c.terminal.read.side_effect = lambda timeout: b"stop\n"
                    return result

                with patch.object(cli.ShadowTrace, "report", prepare):
                    result = c.invoke()
                reason = "Terminaleingabe vor dem Abschlussbericht" if fault == "input" else "Kern-STOP"
                self.rejected(c, result, message=reason)

    def test_extra_stop_after_write_or_in_final_poll_prevents_unlock(self):
        for phase in ("write", "poll"):
            with self.subTest(phase=phase), attempt(terminal=True) as c:
                write = cli.write_line

                def output(stream, text):
                    write(stream, text)
                    if " IW=" in text:
                        self.assertTrue(c.bus.closed and c.lock.is_file())
                        if phase == "write":
                            c.scan.stop()
                        else:
                            c.terminal.read.side_effect = lambda timeout: c.scan.stop()

                with patch.object(cli, "write_line", output):
                    result = c.invoke(late_report=True)
                self.rejected(c, result, visible=True)

    def test_change_during_final_snapshot_cannot_unlock(self):
        for fault in ("word", "ended", "order"):
            with self.subTest(fault=fault), attempt(terminal=True) as c:
                write = cli.write_line

                def output(stream, text):
                    write(stream, text)
                    if " IW=" not in text:
                        return
                    read = c.core.station_words

                    def stale():
                        rows = read()
                        if fault == "word":
                            c.core._outputs[2] = 1
                        elif fault == "ended":
                            c.scan._ended = False
                        else:
                            c.core._addresses = (2, 1, 3)
                        return rows

                    c.core.station_words = stale

                with patch.object(cli, "write_line", output):
                    result = c.invoke(late_report=True)
                self.rejected(c, result, visible=True)

    @unittest.skipUnless(direct.LIBRARY.is_file(), "Rust-Bibliothek lokal bauen")
    def test_native_service_requires_same_proof(self):
        for extra in (False, True):
            with self.subTest(extra=extra), attempt(terminal=True) as c:
                c.path = service.export_words(c.path.parent)
                close = c.bus.close

                def finish():
                    close()
                    if extra:
                        c.scan.stop()

                c.bus.close = finish
                result = c.invoke(args=["--rust-scan", "--runden-pruefsumme", *service.ARGS], package=True)
                self.assertTrue(c.scan.native_inputs)
                if extra:
                    self.rejected(c, result)
                else:
                    self.assertEqual((result[0], c.bus.dx), (0, 18), result[2])
                    self.assertIn("SENTINEL-MISCHLAUF 2", result[1])
                    self.assertFalse(c.lock.exists())
                    self.assertTrue(c.scan.stopped_at_zero(0))
