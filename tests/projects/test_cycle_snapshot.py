"""Vorläufige Speicherbilder über lokale Pipes, keine Geräte."""

from contextlib import redirect_stderr
from io import StringIO
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import st_cycle as st
from runtime import ScanError
from sentinel.monitoring import cycle_snapshot
from sentinel.native.rust_scan import LIBRARY, RustScan
from sentinel.projects import profile_memory as memory
from tests.projects.test_cycle_transfer import CASES
from tests.projects.test_graph_cycle import command, line
from tests.projects import test_profile_transfer as pipes
from tests.projects.test_st_cycle import END, Feed, OFF, ON, V1, start


QUERY = "stand\n"
FLAG = "--taktbild"
LABEL = "Taktbild vorläufig"


class Snapshot(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.directory = Path(tmp.name)
        for name in ("dp_runner.open_bus", "dp_shadow._run", "sentinel.profibus.live_wire.Wire.__enter__",
                     "sentinel.projects.retain_store.lease_project"):
            guard = patch(name, side_effect=AssertionError(name))
            mock = guard.start()
            self.addCleanup(guard.stop)
            self.addCleanup(mock.assert_not_called)

    def drive(self, changes, *, path=V1, graph=None, station="S5", first=ON, native=False, trace=False,
              hook=None):
        self.feed = Feed(path, changes, first=first)
        if graph:
            self.feed.lines = iter([command(graph, path, 4), first])
        receive = self.feed.readline
        self.core = st.decode_project(path.read_bytes())
        self.report = ""

        def read(*args, **kwargs):
            result = receive(*args, **kwargs)
            if hook:
                hook(result)
            return result

        self.feed.readline = read
        r, w = os.pipe()
        try:
            with (os.fdopen(w, "w", encoding="utf-8") as writer,
                  patch.object(memory, "monotonic_ns", lambda: self.feed.now),
                  patch.object(st, "decode_project", return_value=self.core)):
                self.fd = w
                st.session(path, self.feed, writer, RustScan(force=True) if native else None, graph=graph,
                           trace=self.directory if trace else None, station=station, rust_clock=native)
                self.assertTrue(os.get_blocking(w))
        finally:
            with os.fdopen(r, "rb") as reader:
                self.report = reader.read().decode()
        return [s for s in self.report.splitlines() if s.startswith(LABEL)]

    def originals(self, native):
        for language, path, word, expected in CASES:
            with self.subTest(path=path):
                times = [(1, QUERY), (20_000_123, None), (21_000_000, QUERY),
                         (40_000_000, None), (41_000_000, QUERY)]
                lines = self.drive(times, path=path, graph=None if language == "ST" else language,
                                   first=line(word), native=native)
                self.assertEqual(len(lines), 3)
                for i, stamp in enumerate((0, 20_000_123, 40_000_000)):
                    self.assertIn(f"Bild {i+1} · +{stamp} ns · S5 IW={word} Soll-QW={expected[i]}", lines[i])
                self.assertEqual(list(map(int, re.findall(r"berechnet=(\d+)", self.report))), expected)
                self.assertTrue(self.report.endswith(END))
                if language == "SFC":
                    self.assertIn("SFC 1 → 2", lines[0])
                    self.assertIn("SFC 2 → 4", lines[1])
                    self.assertIn("SFC 4 → 4", lines[2])
                self.assertTrue(self.core.confirms_stop((5,), 0, inputs={5:word}, scans=4))

    def test_originals(self):
        self.originals(False)

    @unittest.skipUnless(LIBRARY.is_file(), "Rust-Bibliothek fehlt")
    def test_native_scan_and_clock(self):
        self.originals(True)

    def test_only_selected_station_and_last_confirmed_not_pending(self):
        path = self.directory / "stationen.json"
        path.write_text(json.dumps(dict(version=1, addresses=[0, 125], program="S125.Q15 := S0.I0;")))
        on = "bild S125:FFFF S0:0100\n"
        off = "bild S0:0000 S125:0000\n"
        lines = self.drive([(1, off), (2, QUERY), (20_000_000, None), (20_000_001, QUERY),
                            (20_000_002, on), (20_000_003, "stop\n")],
                           path=path, first=on, station="S125", trace=True)
        self.assertEqual(len(lines), 2)
        self.assertIn("S125 IW=65535 Soll-QW=32768", lines[0])
        self.assertIn("S125 IW=0 Soll-QW=0", lines[1])
        self.assertNotIn("S0 ", "".join(lines))
        self.assertIn("Bediener-STOP", self.report)
        self.assertTrue(self.core.confirms_stop((0, 125), 0, inputs={0:0, 125:0}, scans=2))
        trace = json.loads((self.directory / "speicher.taktspur").read_bytes())
        self.assertEqual([r["qw"] for r in trace["samples"]], [[0, 32768], [0, 0]])

    def test_invalid_request_never_adds_a_scan(self):
        for station, first, changes, scans, shown in (
                (None, ON, [(1, QUERY)], 1, 0), ("S5", QUERY, [], 0, 0),
                ("S5", ON, [(1, "stand S5\n")], 1, 0), ("S5", ON, [(1, QUERY), (2, QUERY)], 1, 1),
                ("S5", ON, [(1, OFF), (2, QUERY), (3, OFF)], 1, 1)):
            with self.assertRaises(ValueError):
                self.drive(changes, station=station, first=first)
            self.assertTrue(self.core.confirms_stop((5,), 0, scans=scans))
            self.assertEqual(self.report.count(LABEL), shown)
            self.assertNotIn(END, self.report)

    def test_station_output_and_mode_checked_before_approval(self):
        for station in ("S05", "S2", "S6", "5", "s5", "S5 ", True):
            with self.assertRaisesRegex(ValueError, "Projektstation"):
                self.drive([], station=station)
            self.assertEqual(self.report, "")
        for options in ([FLAG, "S5"], ["--retain", "warm"]):
            with (redirect_stderr(StringIO()), patch.object(st, "MemoryInput", side_effect=AssertionError),
                  self.assertRaises(SystemExit) as exc):
                st.main([str(V1), FLAG, "S5", *options])
            self.assertEqual(exc.exception.code, 2)
        with self.assertRaisesRegex(ValueError, "ohne RETAIN"):
            st.session(V1, None, None, retain="kalt", station="S5")
        target = self.directory / "ausgabe"
        with target.open("w", encoding="utf-8") as file, self.assertRaisesRegex(ValueError, "Pipe"):
            st.session(V1, None, file, station="S5")
        self.assertEqual(target.read_bytes(), b"")

    def test_no_publication_at_deadline_or_after_stop(self):
        for event in ("late", "stopped", "changed", "iw", "qw", "stamp"):
            def change(command):
                if command == QUERY:
                    if event == "stopped":
                        self.core.set_mode("STOP")
                    elif event == "changed":
                        # Der öffentliche Setter sperrt Änderungen im RUN.
                        # Hier den Verlust der internen Bindung injizieren.
                        self.core._program = "S5.Q15 := S5.I0;"
                    elif event == "iw":
                        self.core._inputs[5] = 0
                    elif event == "qw":
                        self.core._outputs[5] = 0
                    elif event == "stamp":
                        self.core._last_scan_ns = 1

            with (self.subTest(event=event), self.assertRaises(ScanError)):
                self.drive([(20_000_000 if event == "late" else 1, QUERY)], hook=change, trace=True)
            self.assertEqual(self.core.mode, "STOP")
            self.assertNotIn(LABEL, self.report)
            self.assertNotIn(END, self.report)
            self.assertFalse((self.directory / "speicher.taktspur").exists())

    def test_output_failure_stop_or_late_return_never_confirms_run(self):
        write = os.write
        for issue in ("short", "broken", "late", "stop", "interrupt"):
            def send(fd, data):
                self.assertNotEqual(fd, self.fd)
                self.assertTrue(os.get_blocking(self.fd))
                self.assertFalse(os.get_blocking(fd))
                self.assertLessEqual(len(data), 512)
                if issue == "short":
                    return len(data) - 1
                if issue == "broken":
                    raise BrokenPipeError()
                if issue == "interrupt":
                    raise KeyboardInterrupt()
                if issue == "late":
                    self.feed.now = 20_000_000
                else:
                    self.core.set_mode("STOP")
                return write(fd, data)

            error = {"short":OSError, "broken":OSError, "interrupt":KeyboardInterrupt}.get(issue, ScanError)
            with (self.subTest(issue=issue), patch.object(os, "write", send), self.assertRaises(error)):
                self.drive([(1, QUERY)], trace=True)
            self.assertTrue(self.core.confirms_stop((5,), 0, inputs={5:1}, scans=1))
            self.assertNotIn(END, self.report)
            self.assertFalse((self.directory / "speicher.taktspur").exists())

    def test_full_pipe_does_not_change_stdout_or_block(self):
        r, w = os.pipe()
        try:
            with os.fdopen(w, "w", encoding="utf-8") as writer, cycle_snapshot.bind(writer, "S5", (5,)) as send:
                os.set_blocking(w, False)
                with self.assertRaises(BlockingIOError):
                    while True:
                        os.write(w, b"X" * 4096)
                os.set_blocking(w, True)

                def verify():
                    self.assertTrue(os.get_blocking(w))

                with self.assertRaises(BlockingIOError):
                    send(1, 0, {5:1}, {5:1}, None, verify)
                self.assertTrue(os.get_blocking(w))
        finally:
            os.close(r)

    def test_real_command_pipe_before_stop(self):
        args = [sys.executable, "-B", "st_cycle.py", str(V1), FLAG, "S5"]
        with subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as proc:
            try:
                proc.stdin.write((start(V1, 1000, 4) + ON + QUERY).encode())
                proc.stdin.flush()
                row = pipes.Native().read_until(proc, rb"(Taktbild .*?IW=1 Soll-QW=1 .*?Speicher\n)")
                self.assertIn(LABEL, row)
                proc.stdin.write(b"stop\n")
                proc.stdin.flush()
                self.assertEqual(proc.wait(timeout=5), 0, proc.stderr.read())
                report = proc.stdout.read().decode()
                self.assertIn("Bediener-STOP", report)
                self.assertTrue(report.endswith(END))
            finally:
                if proc.poll() is None:
                    proc.kill()
