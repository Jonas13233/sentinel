"""Mischprofil-Standkanal: echte anonyme Linux-Pipes, kontrollierte Uhr, kein Gerät."""

from contextlib import redirect_stderr, redirect_stdout
from hashlib import sha256
from io import StringIO
import os
from pathlib import Path
import signal
from tempfile import TemporaryDirectory
import threading
import unittest
from unittest.mock import patch

import dp_shadow as cli
from sentinel.projects.project_store import canonical_json
from sentinel.profibus import shadow_service as service
import shadow_status as status
from tests.profibus.test_dp_profile import encode
from tests.profibus import test_shadow_service as tests


RAW = encode()
PLAN = canonical_json(cli.ProfileScan(RAW).document())
BINDING = ("a" * 16, tests.STAND, sha256(RAW).hexdigest(), sha256(PLAN).hexdigest())


class StandPipe(unittest.TestCase):
    def setUp(self):
        self.now = 10
        clock = patch.object(status, "monotonic_ns", lambda: self.now)
        clock.start()
        self.addCleanup(clock.stop)
        self.r, self.w = os.pipe2(os.O_NONBLOCK | os.O_CLOEXEC)
        self.addCleanup(os.close, self.r)
        self.writer = status.Publisher(self.w, BINDING, 256)
        self.addCleanup(self.writer.close)
        self.reader = status.Observer(self.r, RAW)
        self.progress = service.Progress()
        self.progress.scan(1, 10)

    def send(self):
        self.writer.publish(self.progress, lambda: True)

    def test_stop_during_final_clock_prevents_first_write(self):
        stopped = False

        def cancel():
            nonlocal stopped
            stopped = True
            return self.now

        times = iter((lambda: self.now, cancel))
        with patch.object(status, "monotonic_ns", lambda: next(times)()):
            self.writer.publish(self.progress, lambda: not stopped)
        self.assertTrue(stopped)
        self.assertIsNone(self.reader.current())

    def test_hangup_during_reader_clock_discards_pending_stand(self):
        self.send()

        def hangup():
            self.writer.close()
            return self.now

        with patch.object(status, "monotonic_ns", hangup):
            self.assertIsNone(self.reader.current())
        self.assertTrue(self.reader.ended)


    def test_exact_record_reversed_time_and_closing(self):
        self.send()
        raw = os.read(self.r, status._LIMIT)
        self.assertEqual(raw, ("SENTINEL-MISCHBLICK 1 " + " ".join(BINDING) + " NULL 1 256 10 10\n").encode())
        self.send()
        with self.assertRaises(BlockingIOError):
            os.read(self.r, 1)
        self.progress.scan(2, 11)
        self.now = 12
        self.send()
        self.assertEqual(self.reader.current().scans, 2)
        self.now = 9
        with self.assertRaises(ValueError):
            self.reader.current()
        self.now = 13
        self.assertIsNone(self.reader.current())

    def test_all_intermediate_rounds_and_no_final_snapshot(self):
        for count in range(1, 256):
            self.now = count * 30_000_000
            self.progress.scan(count, self.now)
            self.send()
            self.assertEqual(self.reader.current().scans, count)
        self.progress.scan(256, self.now)
        self.send()
        self.assertIsNone(self.reader.current())
        self.assertTrue(self.reader.ended)

    def test_queued_only_last_before_300ms_and_no_renewal(self):
        self.send()
        self.now = 20
        self.progress.scan(3, 20)
        self.send()
        self.now += 299_999_999
        item = self.reader.current()
        self.assertEqual((item.scans, item.start), (3, 20))
        self.now += 1
        self.assertIsNone(self.reader.current())
        self.send()
        self.assertIsNone(self.reader.current())
        self.assertTrue(self.reader.ended)

    def test_initial_phase_and_end_never_publish_or_replay(self):
        self.progress.phase("Busruhe und Typabgleich")
        self.send()
        self.assertIsNone(self.reader.current())
        self.progress.scan(1, 10)
        self.send()
        self.progress.phase("Abschluss · Nulltransfer noch nicht bestätigt")
        self.send()
        self.assertIsNone(self.reader.current())
        self.assertTrue(self.reader.ended)

    def test_late_check_or_replaced_snapshot_prevents_publication(self):
        for fault in ("time", "replace"):
            with self.subTest(fault=fault):
                r, w = os.pipe2(os.O_NONBLOCK)
                self.addCleanup(os.close, r)
                writer = status.Publisher(w, BINDING, 2)
                self.addCleanup(writer.close)
                self.progress.scan(1, 10)

                def last():
                    if fault == "replace":
                        self.progress.phase("Abbruch")
                    return 300_000_010 if fault == "time" else 10

                times = iter((lambda: 10, last))
                with patch.object(status, "monotonic_ns", lambda: next(times)()):
                    writer.publish(self.progress, lambda: True)
                self.assertIsNone(writer.fd)
                self.assertEqual(os.read(r, 1024), b"")

    def test_malformed_wrong_binding_and_impossible_sequences_fail_closed(self):
        self.send()
        original = os.read(self.r, status._LIMIT)
        line = original.decode()
        for bad in (line[:-1], "\n", line.replace(" 1 ", " 2 ", 1), line.replace(" NULL", " RUN"),
                    line.replace(BINDING[1], "-"), line.replace(BINDING[0], "A" * 16),
                    line.replace(BINDING[3], "f" * 64), line + "IW=1\n",
                    *(line.replace("1 256 10 10", tail) for tail in (
                        "01 2 0 0", "0 2 10 10", "1 257 10 10", "2 2 10 10", "1 2 1 0",
                        "1 2 -1 0", "1 2 10 11", "1 2 10 300000010", "1 2 0 0 0")),
                    line + line, line + line.replace("1 256 10 10", "2 256 9 10"),
                    line + line.replace("1 256", "2 255"),
                    line + line.replace("1 256", "2 256").replace(BINDING[1], "1" * 32),
                    line + line.replace("1 256", "2 256").replace(BINDING[0], "1" * 16)):
            with self.subTest(bad=bad):
                observer = status.Observer(self.r, RAW)
                os.write(self.w, bad.encode())
                with self.assertRaises(ValueError):
                    observer.current()
                self.assertTrue(observer.ended)
                self.assertIsNone(observer.current())

    def test_intervals_and_total_limit(self):
        for count, gap in ((2, 300_000_000), (255, 10_000_000_000)):
            self.now = 10
            observer = status.Observer(self.r, RAW)
            os.write(self.w, f"{self.writer.prefix} 1 256 10 10\n".encode())
            self.assertTrue(observer.current())
            self.now += gap
            os.write(self.w, f"{self.writer.prefix} {count} 256 {self.now} {self.now}\n".encode())
            with self.assertRaisesRegex(ValueError, "Standfolge"):
                observer.current()

    def test_file_and_target_are_independent(self):
        for n, (raw, file, target) in enumerate(((RAW, "gleich", "gleich"),
                                                 (RAW + b"\n", "abweichend", "gleich"),
                                                 (encode(master=9), "abweichend", "abweichend")), 1):
            reader = status.Observer(self.r, raw)
            self.progress.scan(n, self.now)
            self.send()
            item = reader.current()
            self.assertEqual(item[:4], BINDING)
            text = reader.describe(item)
            self.assertIn(f"Datei {file} · Plan und ST {target}", text)
            self.assertIn("kein Betriebs- oder AUS-Nachweis", text)
            self.assertNotIn("IW=", text)
            self.assertNotIn("berechnet=", text)

    def test_bad_fd_type_direction_and_alias_rejected(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "named"
            os.mkfifo(path)
            fifo = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
            self.addCleanup(os.close, fifo)
            write = os.open(path, os.O_WRONLY | os.O_NONBLOCK)
            self.addCleanup(os.close, write)
            with (Path(tmp) / "regular").open("wb") as file:
                for fd in (0, 1, 2, self.r, write, file.fileno(), False, -1):
                    with self.assertRaises(ValueError):
                        status.Publisher(fd, BINDING, 2)
                for fd in (self.w, fifo, file.fileno()):
                    with self.assertRaises(ValueError):
                        status.Observer(fd, RAW)
        os.set_blocking(self.w, True)
        with self.assertRaises(ValueError):
            status.Publisher(self.w, BINDING, 2)
        os.set_blocking(self.w, False)
        real = os.fstat
        with patch.object(status.os, "fstat", lambda fd: real(self.w if fd == 2 else fd)):
            with self.assertRaisesRegex(ValueError, "Standardleitung"):
                status.Publisher(self.w, BINDING, 2)

    def test_short_write_and_full_pipe_never_retry(self):
        with patch.object(status.os, "write", return_value=2) as write:
            self.send()
            self.send()
        self.assertEqual(write.call_count, 1)
        self.assertIsNone(self.writer.fd)
        r, w = os.pipe2(os.O_NONBLOCK)
        self.addCleanup(os.close, r)
        writer = status.Publisher(w, BINDING, 2)
        self.addCleanup(writer.close)
        for _ in range(1000):
            try:
                os.write(w, bytes(4096))
            except BlockingIOError:
                break
        else:
            self.fail("Kein Rückstau")
        writer.publish(self.progress, lambda: True)
        self.assertIsNone(writer.fd)

    def test_expiry_report_and_mismatch_exit_codes(self):
        for raw, expected in ((RAW, 0), (RAW + b"\n", 3), (encode(master=9), 3)):
            with self.subTest(expected=expected), TemporaryDirectory() as tmp:
                self.now = 10
                path = Path(tmp) / "profil"
                path.write_bytes(raw)
                r, w = os.pipe2(os.O_NONBLOCK)
                writer = status.Publisher(w, BINDING, 2)
                self.addCleanup(writer.close)
                writer.publish(self.progress, lambda: True)

                def show(stream, line):
                    stream.write(line + "\n")
                    if "Momentaufnahme" in line:
                        self.now += 300_000_000
                    if "Kein frischer" in line:
                        writer.close()

                out = StringIO()
                with (os.fdopen(r) as reader, redirect_stdout(out), patch.object(status.sys, "stdin", reader),
                      patch.object(status, "write_line", show)):
                    self.assertEqual(status.main([str(path)]), expected)
                self.assertEqual(out.getvalue().count("Momentaufnahme"), 1)
                self.assertIn("Kein frischer Zwischenstand", out.getvalue())
                self.assertIn("Standkanal beendet", out.getvalue())

    def test_closed_pipe_file_or_output_never_yields_success(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "profil"
            path.write_bytes(RAW)
            self.send()
            with (patch.object(status.sys, "stdin") as stream, redirect_stderr(StringIO()),
                  patch.object(status, "write_line", side_effect=OSError) as write):
                stream.closed = False
                stream.fileno.return_value = self.r
                self.assertEqual(status.main([str(path)]), 1)
                write.assert_called_once()
            with path.open("rb") as file, patch.object(status.sys, "stdin", file), redirect_stderr(StringIO()):
                self.assertEqual(status.main([str(path)]), 1)
            with patch.object(status.sys, "stdin", None), redirect_stderr(StringIO()) as err:
                self.assertEqual(status.main([str(path)]), 1)
                self.assertIn("Kein aktueller Stand.", err.getvalue())

    def test_valid_at_the_last_nanosecond_and_no_report_for_one_round(self):
        self.now += 299_999_999
        self.send()
        self.assertEqual(self.reader.current().scans, 1)
        self.now += 1
        self.assertIsNone(self.reader.current())
        r, w = os.pipe2(os.O_NONBLOCK)
        self.addCleanup(os.close, r)
        writer = status.Publisher(w, BINDING, 1)
        self.addCleanup(writer.close)
        self.progress.scan(1, self.now)
        writer.publish(self.progress, lambda: True)
        self.assertEqual(os.read(r, 1024), b"")

    def test_reader_cli_rechecks_before_output(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "profile.json"
            path.write_bytes(RAW)
            self.send()
            describe = status.Observer.describe

            def late(reader, item):
                line = describe(reader, item)
                self.writer.close()
                return line

            output = StringIO()
            with (patch.object(status.sys, "stdin") as stream, redirect_stdout(output),
                  patch.object(status.Observer, "describe", late)):
                stream.closed = False
                stream.fileno.return_value = self.r
                self.assertEqual(status.main([str(path)]), 1)
            self.assertNotIn("Momentaufnahme", output.getvalue())
            self.assertIn("kein aktueller Stand", output.getvalue())


class ServiceChannel(unittest.TestCase):
    def setUp(self):
        self.case = tests.ServiceTests()
        self.case.setUp()
        self.addCleanup(self.case.doCleanups)

    def channel(self, action, *, native=False):
        case = self.case
        if native:
            case.path = tests.export_words(case.path.parent)
        raw = case.path.read_bytes()
        r, w = os.pipe2(os.O_NONBLOCK | os.O_CLOEXEC)
        if action != "disconnect":
            self.addCleanup(os.close, r)
        sample = []
        polls = []
        calls = []
        write = os.write

        def record(fd, data):
            if fd == w:
                calls.append((threading.current_thread(), data, os.get_blocking(fd)))
            return write(fd, data)

        def command():
            polls.append(1)
            if len(polls) == 1:
                if action == "immediate":
                    return b"stop\n"
                if action == "signal":
                    case.handlers[signal.SIGHUP](signal.SIGHUP, None)
                if action == "late":
                    case.bus.now += .301
                return None
            if action not in ("late", "disconnect"):
                sample.append(reader.current())
            return b"stop\n" if action in ("stop", "late") else b"stand\n"

        with patch.object(status, "monotonic_ns", lambda: round(case.bus.now * 1e9)):
            reader = status.Observer(r, raw)
            if action == "disconnect":
                # Leser vor dem ersten Schreiben verloren, kein Eingriff in die Bedienung.
                os.close(r)
            args = ["--stand-fd", str(w), *(["--rust-scan"] if native else []), *tests.ARGS]
            with patch.object(status.os, "write", record):
                code, out, err, asks, opens = case.invoke(args=args, command=command, package=native)
            self.assertEqual((asks, opens), (1, 1), err)
            if action != "disconnect":
                self.assertIsNone(reader.current())
                self.assertTrue(reader.ended)
        if action in ("signal", "immediate", "late"):
            self.assertEqual(calls, [])
        else:
            self.assertEqual(len(calls), 1)
            thread, data, blocking = calls[0]
            self.assertIs(thread, threading.current_thread())
            self.assertFalse(blocking)
            self.assertNotIn(b"IW=", data)
            self.assertNotIn(b"berechnet=", data)
            if action != "disconnect":
                self.assertEqual(len(sample), 1)
                item, = sample
                self.assertEqual((item.scans, item.rounds, item.installation), (1, 2, tests.STAND))
                self.assertEqual(item.source, sha256(raw).hexdigest())
                self.assertNotEqual(item.source, sha256(case.path.read_bytes()).hexdigest())
                self.assertIn("Datei gleich · Plan und ST gleich", reader.describe(item))
        if action in ("ok", "disconnect"):
            self.assertEqual((code, case.bus.dx), (0, 18), err)
            self.assertIn("SENTINEL-MISCHLAUF 1", out)
            if action == "ok":
                self.assertIn(f"SENTINEL-MISCHLAUF 1 {item.run} {item.installation} 2 {item.source} {item.target}", out)
            if native:
                self.assertIn("Eingangsdekodierung: Rust", out)
        else:
            self.assertEqual((code, case.bus.dx), (1, 15), err)
            self.assertTrue((case.path.parent / cli.shadow_lock._NAME).is_file())
            self.assertNotIn("SENTINEL-MISCHLAUF", out)

    def test_selected_ram_matches_receipt_after_file_change(self):
        self.channel("ok")

    @unittest.skipUnless((Path(__file__).resolve().parents[2] / "libsentinel_scan.so").is_file(), "Optionaler Rust-Kern fehlt")
    def test_native_ram_package_matches_receipt(self):
        self.channel("ok", native=True)

    def test_stop_retires_observed_record_and_preserves_lock(self):
        self.channel("stop")

    def test_no_publication_on_immediate_stop(self):
        self.channel("immediate")

    def test_no_publication_after_signal(self):
        self.channel("signal")

    def test_no_publication_at_301ms(self):
        self.channel("late")

    def test_reader_loss_does_not_break_service(self):
        self.channel("disconnect")

    def test_invalid_switch_or_descriptor_and_old_confirmation(self):
        case = self.case
        for args in (["--stand-fd", "3", str(case.path)],
                     ["--stand-fd", "3", "--stand-fd", "4", *tests.ARGS],
                     ["--stand-fd", "1", *tests.ARGS]):
            code, _, _, asks, opens = case.invoke(args=args)
            self.assertEqual((code, asks, opens), (2, 0, 0))
        with case.path.open("rb") as file:
            args = ["--stand-fd", str(file.fileno()), *tests.ARGS]
            code, _, err, asks, opens = case.invoke(args=args)
            self.assertEqual((code, asks, opens), (1, 1, 0), err)
            self.assertIn("Prüfprotokoll", err)
        case.path.write_bytes(RAW)
        r, w = os.pipe2(os.O_NONBLOCK)
        self.addCleanup(os.close, r)
        self.addCleanup(os.close, w)
        answer = f"NULLRUN M0 S1 S2 S3 2 {BINDING[2][:12]} {tests.STAND} DIENST {tests.NONCE}"
        code, _, err, asks, opens = case.invoke(args=["--stand-fd", str(w), *tests.ARGS], answer=answer)
        self.assertEqual((code, asks, opens), (1, 1, 0), err)
        self.assertIn("Keine Bestätigung", err)
        with self.assertRaises(BlockingIOError):
            os.read(r, 1)
        self.assertFalse((case.path.parent / cli.shadow_lock._NAME).exists())

    def test_worker_withdraws_scan_before_error_log(self):
        case = self.case
        case.release.set()
        original = cli._ShadowLink._mark
        observed = []

        def mark(link, phase, **details):
            if "error" in details:
                observed.append(link._progress.current[2])
            return original(link, phase, **details)

        def fail(req):
            if req.kind == "dx" and case.bus.dx == 9:
                raise cli.WireError("Abbruch am Haltepunkt")

        case.bus.before_write = fail
        with patch.object(cli._ShadowLink, "_mark", mark):
            code, _, err, _, _ = case.invoke()
        self.assertEqual(code, 1, err)
        self.assertTrue(observed)
        self.assertIsNone(observed[0])
