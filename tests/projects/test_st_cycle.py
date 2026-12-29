"""Direkter ST-Speicherlauf: künstliche Termine, lokale Pipes, keine Geräte."""

from hashlib import sha256
from io import StringIO
import json
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import st_cycle as st
from runtime import Runtime, ScanError
from sentinel.native.rust_scan import LIBRARY, RustScan
from sentinel.projects import profile_memory as memory


EXAMPLES = Path(__file__).resolve().parents[2] / "examples"
V1 = EXAMPLES / "zeitfreigabe.json"
V2 = EXAMPLES / "einschaltzeit.json"
ON = "bild S5:0100\n"
OFF = "bild S5:0000\n"
RESET = "bild S5:0200\n"
END = "Speicherlauf beendet · Kern-STOP · alle Sollwörter 0\n"


def start(path, period=20, count=4):
    return f"takt-start {sha256(path.read_bytes()).hexdigest()} {period} {count}\n"


class Feed:
    def __init__(self, path, changes=(), *, period=20, count=4, first=ON):
        self.lines = iter((start(path, period, count), first))
        self.changes = iter(changes)
        self.now = 0

    def readline(self, limit, *, deadline=None, until_ns=None):
        if until_ns is None:
            return next(self.lines)
        self.now, line = next(self.changes, (until_ns, None))
        if isinstance(line, BaseException):
            raise line
        return line


class STCycle(unittest.TestCase):
    def setUp(self):
        for name in ("dp_runner.open_bus", "dp_shadow._run", "dp_shadow.shadow_lock.check_available",
                     "sentinel.profibus.live_wire.Wire.__enter__"):
            guard = patch(name, side_effect=AssertionError(name))
            mock = guard.start()
            self.addCleanup(guard.stop)
            self.addCleanup(mock.assert_not_called)
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "projekt.json"
        self.path.write_bytes(V1.read_bytes())

    def drive(self, path, feed=None, backend=None, writer=None):
        self.out = StringIO() if writer is None else writer
        self.core = st.decode_project(path.read_bytes())
        self.initial = self.core._local_initial
        self.values = self.initial.copy() if self.initial is not None else None
        feed = feed or Feed(path)
        with (patch.object(memory, "monotonic_ns", lambda: feed.now),
              patch.object(st, "decode_project", return_value=self.core)):
            st.session(path, feed, self.out, backend)
        return self.out.getvalue()

    def stopped(self, scans, iw, *, failure=False):
        self.assertTrue(self.core.confirms_stop((5,), 0, inputs={5: iw}, scans=scans))
        self.assertIs(self.core._locals, self.initial)
        self.assertEqual(self.core._locals, self.values)
        if failure:
            self.assertNotIn("berechnet=", self.out.getvalue())
            self.assertNotIn(END, self.out.getvalue())
        else:
            self.assertTrue(self.out.getvalue().endswith(END))

    def words(self, path, *args, **kwargs):
        return list(map(int, re.findall(r"berechnet=(\d+)", self.drive(path, *args, **kwargs))))

    def test_function_block_holds_timer_and_single_edge_then_cold_restart(self):
        # Nur ein Setzbild. Der eigene FB hält die Freigabe über I0=0 hinweg.
        feed = Feed(V1, [(1, OFF), (20_000_000, None), (40_000_000, None), (41_000_000, RESET)])
        self.assertEqual(self.words(V1, feed), [1, 7, 3, 0])
        self.stopped(4, 2)
        self.assertEqual(self.words(V1), [1, 7, 3, 3])
        self.stopped(4, 1)
        self.assertEqual(self.words(V1, Feed(V1, first=OFF)), [0] * 4)
        self.stopped(4, 0)

    def test_symbolic_timer_uses_real_start_stamps(self):
        self.assertEqual(self.words(V2), [0, 0, 0, 1])
        self.stopped(4, 1)
        self.assertEqual(self.words(V2, Feed(V2, period=19)), [0] * 4)
        self.assertEqual(self.words(V2, Feed(V2, [(19_000_000, None), (38_000_000, None),
                                                (60_000_000, None)], period=19)), [0, 0, 0, 1])
        self.stopped(4, 1)

    def test_initial_bool_struct_and_counter_reset(self):
        p = EXAMPLES / "zeitzaehler.json"
        self.assertEqual(self.words(p, Feed(p, period=500)), [0, 0, 1, 1])
        self.stopped(4, 1)
        changes = [(1, OFF), (20_000_000, None), (21_000_000, RESET), (40_000_000, None),
                   (41_000_000, OFF), (60_000_000, None), (61_000_000, RESET)]
        self.assertEqual(self.words(p, Feed(p, changes, first=RESET, count=5)), [0, 0, 0, 0, 2])
        self.stopped(5, 2)

    def test_no_graph_retain_or_bus_profile_even_before_native_binding(self):
        with patch.object(Runtime, "enable_rust_scan", side_effect=AssertionError):
            for name in ("remanenz", "kontaktplan", "funktionsplan", "schrittkette", "mischprofil.shadow"):
                with self.subTest(name=name), self.assertRaises(ValueError):
                    st.session(EXAMPLES / (name + ".json"), StringIO(), StringIO(), object())
        target = self.path.with_name("link")
        target.symlink_to(self.path)
        with self.assertRaises(ValueError):
            st.session(target, StringIO(), StringIO())
        self.path.write_bytes(b" " * 65537)
        with self.assertRaises(ValueError):
            st.session(self.path, StringIO(), StringIO())

    def test_wrong_approval_or_unconfirmed_input_never_starts(self):
        for line in (start(V2), start(V1).strip(), "takt-start 20 4\n", "bild S5:0100\n", ""):
            with self.assertRaises(ValueError), patch.object(Runtime, "scan", side_effect=AssertionError):
                st.session(V1, StringIO(line), StringIO())
        for first in ("bild S5:00000000\n", "bild S5:12\n", "bild S4:0000\n", "bild S5:0000 S5:0000\n"):
            with self.assertRaises(ValueError):
                self.drive(V1, Feed(V1, first=first))
            self.stopped(0, 0, failure=True)
        self.assertIn("0 Bilder", self.drive(V1, Feed(V1, first="stop\n")))
        self.stopped(0, 0)

    def test_all_stations_little_endian_and_project_order(self):
        self.path.write_text(json.dumps(dict(version=1, addresses=[125, 0],
                                             program="S0.Q15 := S125.I15; S125.Q0 := S0.I0;")))
        feed = Feed(self.path, first="bild S0:0100 S125:0080\n", count=2)
        self.assertEqual(self.words(self.path, feed), [1, 32768] * 2)
        self.assertTrue(self.core.confirms_stop((125, 0), 0, inputs={125: 32768, 0: 1}, scans=2))
        with self.assertRaises(ValueError):
            self.drive(self.path, Feed(self.path, first="bild S125:0080\n"))

    def test_file_change_at_approval_and_at_first_image(self):
        for point in (1, 2):
            self.path.write_bytes(V1.read_bytes())
            feed = Feed(self.path)
            read = feed.readline
            seen = []

            def change(*args, **kwargs):
                seen.append(1)
                if len(seen) == point:
                    self.path.write_bytes(V1.read_bytes() + b" ")
                return read(*args, **kwargs)

            feed.readline = change
            with self.assertRaisesRegex(ValueError, "Datei geändert"), patch.object(Runtime, "scan", side_effect=AssertionError):
                self.drive(self.path, feed)
            self.assertEqual(self.core.mode, "STOP")
            self.assertNotIn("berechnet=", self.out.getvalue())

    def test_last_reread_counts_towards_deadline_but_run_is_independent(self):
        read = st.read_regular_file
        reads = []
        feed = Feed(self.path)

        def late(*args):
            reads.append(1)
            data = read(*args)
            if len(reads) == 3:
                feed.now = 60_000_000_000
            return data

        with patch.object(st, "read_regular_file", late), self.assertRaisesRegex(ValueError, "Zeitgrenze"):
            self.drive(self.path, feed)
        self.stopped(0, 0, failure=True)
        scan = Runtime.scan

        def remove_after_first(core, *args, **kwargs):
            result = scan(core, *args, **kwargs)
            if core._scan_seq == 1:
                self.path.unlink()
            return result

        with patch.object(Runtime, "scan", remove_after_first):
            self.assertEqual(self.words(self.path), [1, 7, 3, 3])
        self.stopped(4, 1)

    def test_short_output_does_not_confirm_run(self):
        class Short(StringIO):
            def write(self, text):
                return super().write(text[:8] if END in text else text)

        with self.assertRaises(OSError):
            self.drive(V1, writer=Short())
        self.stopped(4, 1, failure=True)

    def test_compiled_plan_change_before_or_during_binding(self):
        for binding in (False, True):
            feed = Feed(V1)
            read = feed.readline

            def change(*args, **kwargs):
                self.core.set_program("S5.Q15 := S5.I0;")
                return None if binding else read(*args, **kwargs)

            if not binding:
                feed.readline = change
            with (patch.object(Runtime, "enable_rust_scan", change),
                  patch.object(Runtime, "scan", side_effect=AssertionError),
                  self.assertRaisesRegex(ValueError, "Kernwahl geändert")):
                self.drive(V1, feed, object())
            self.assertEqual(self.core.mode, "STOP")

    def test_eof_interrupt_late_scan_and_stop_during_wait(self):
        for line, at, failure in (("", 1, ValueError), (KeyboardInterrupt(), 1, KeyboardInterrupt),
                                  (None, 40_000_000, ScanError), ("bild S5:0\n", 1, ValueError)):
            with self.assertRaises(failure):
                self.drive(V1, Feed(V1, [(at, line)]))
            self.stopped(1, 1, failure=True)
        self.assertEqual(self.words(V1, Feed(V1, [(1, OFF), (2, "stop\n")])), [1])
        self.stopped(1, 1)

    def test_no_success_on_scan_count_time_word_or_reset_corruption(self):
        scan = Runtime.scan
        reset = st._ProjectScan.stop
        for issue in ("skip", "double", "time", "output", "bool", "locals", "initial"):
            def compute(core, image, *, now_ns):
                if issue == "skip":
                    return {5: 1}
                if issue == "double":
                    scan(core, image, now_ns=now_ns)
                result = scan(core, image, now_ns=now_ns + int(issue == "time"))
                if issue in ("output", "bool"):
                    result[5] = True if issue == "bool" else 65536
                return result

            def broken(adapter):
                old = adapter.core._locals
                reset(adapter)
                if issue == "locals":
                    adapter.core._locals = old
                if issue == "initial":
                    adapter.core._local_initial.clear()

            with (self.subTest(issue=issue), patch.object(Runtime, "scan", compute),
                  patch.object(st._ProjectScan, "stop", broken), self.assertRaises(ScanError)):
                self.drive(V1)
            self.assertEqual(self.core.mode, "STOP")
            self.assertNotIn("berechnet=", self.out.getvalue())

    @unittest.skipUnless(LIBRARY.is_file(), "Rust-Bibliothek fehlt")
    def test_forced_native_and_no_retry_on_second_scan(self):
        for p in (V1, V2, EXAMPLES / "zeitzaehler.json"):
            reference = self.drive(p)
            report = self.drive(p, backend=RustScan(force=True))
            self.assertIn("Kern Rust", report)
            self.assertEqual(report.replace("Kern Rust", "Kern Python"), reference)
            self.stopped(4, 1)
        native = RustScan(force=True)
        execute = native._execute_pou_blocks
        calls = []

        def injected(*args):
            calls.append(1)
            return execute(*args) if len(calls) == 1 else 1

        native._execute_pou_blocks = injected
        with self.assertRaises(ScanError):
            self.drive(V1, backend=native)
        self.assertEqual(len(calls), 2)
        self.stopped(1, 1, failure=True)

    def test_process_stop_restart_and_no_second_command(self):
        for image, expected in ((ON, "1"), (OFF, "0"), ("", None)):
            cmd = [sys.executable, "-B", "st_cycle.py", str(V1)]
            line = start(V1, 100, 4)
            data = line + image + ("stop\n" + line + ON + "stop\n" if image else "")
            p = subprocess.run(cmd, input=data.encode(), capture_output=True, timeout=6)
            self.assertEqual(p.returncode, 1 if expected is None else 0, p.stderr)
            report = p.stdout.decode()
            self.assertEqual(report.count("Speicher bereit"), 1)
            self.assertEqual(re.findall(r"berechnet=(\d+)", report), [] if expected is None else [expected])
            self.assertEqual(report.endswith(END), bool(image))
