"""Private Taktspur: nur abgeschlossene Speicherläufe mit bestätigtem STOP."""

from contextlib import redirect_stderr, redirect_stdout
from hashlib import sha256
from io import StringIO
import json
import os
from pathlib import Path
import stat
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import st_cycle as st
from runtime import Runtime
from sentinel.monitoring import cycle_trace as trace
from sentinel.native.rust_scan import LIBRARY
from sentinel.projects import profile_memory as memory
from tests.projects.test_cycle_transfer import CASES
from tests.projects.test_graph_cycle import command, line
from tests.projects.test_st_cycle import END, Feed, OFF, V1, start


class CycleTrace(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.directory = Path(tmp.name) / "privat"
        self.directory.mkdir(mode=0o700)
        self.dest = self.directory / "speicher.taktspur"
        self.project = Path(tmp.name) / "original.json"
        self.project.write_bytes(V1.read_bytes())
        for name in ("dp_runner.open_bus", "dp_shadow._run", "sentinel.profibus.live_wire.Wire.__enter__",
                     "sentinel.projects.retain_store.lease_project"):
            guard = patch(name, side_effect=AssertionError(name))
            mock = guard.start()
            self.addCleanup(guard.stop)
            self.addCleanup(mock.assert_not_called)

    def cli(self, path, feed, *options, code=0):
        out, err = StringIO(), StringIO()
        with (redirect_stdout(out), redirect_stderr(err), patch.object(st, "MemoryInput", return_value=feed),
              patch.object(memory, "monotonic_ns", lambda: feed.now)):
            status = st.main([str(path), "--taktspur", str(self.directory), *options])
        self.assertEqual(status, code, err.getvalue())
        if code:
            self.assertNotIn(END, out.getvalue())
            self.assertNotIn("Taktspur gespeichert", out.getvalue())
            self.assertIn("Ziel vor erneutem Versuch prüfen", err.getvalue())
            return err.getvalue()
        self.assertEqual(err.getvalue(), "")
        return out.getvalue()

    def compare(self, *options):
        for language, path, word, expected in CASES:
            with self.subTest(path=path):
                feed = Feed(path)
                graph = [] if language == "ST" else ["--grafik", language]
                feed.lines = iter([command(language, path, 4) if graph else start(path), line(word)])
                report = self.cli(path, feed, *graph, *options)
                self.assertTrue(report.endswith(END))
                data = self.dest.read_bytes()
                self.assertIn("Taktspur gespeichert: speicher.taktspur · SHA-256 " + sha256(data).hexdigest(),
                              report)
                self.assertEqual(stat.S_IMODE(self.dest.stat().st_mode), 0o600)
                self.assertEqual(self.dest.stat().st_nlink, 1)
                rows = [dict(start_ns=i * 20_000_000, iw=[word], qw=[q]) for i, q in enumerate(expected)]
                if language == "SFC":
                    for row, (active, following) in zip(rows, [(1, 2), (2, 4), (4, 4), (4, 4)]):
                        row.update(executed=active, following=following)
                self.assertEqual(json.loads(data), dict(
                    format="sentinel-memory-trace", version=1, language=language, addresses=[5],
                    project_sha256=sha256(path.read_bytes()).hexdigest(), period_ns=20_000_000,
                    planned=4, samples=rows, stop_qw=[0]))
                self.dest.unlink()

    def test_originals(self):
        self.compare()

    @unittest.skipUnless(LIBRARY.is_file(), "Rust-Bibliothek fehlt")
    def test_originals_with_native_clock_and_auto_scan(self):
        self.compare("--rust-takt", "--rust-scan")

    def test_start_jitter_station_order_and_pending_input_discarded(self):
        self.project.write_text(json.dumps(dict(version=1, addresses=[125, 0],
                                                program="S125.Q15 := S0.I0; S0.Q0 := S125.I15;")))
        base = 2 ** 54
        change = "bild S0:0100 S125:0080\n"
        feed = Feed(self.project, [(base + 1, change), (base + 20_000_123, None),
                                   (base + 20_000_124, "bild S125:0000 S0:0000\n"), (base + 20_000_125, "stop\n")],
                    first="bild S125:FFFF S0:0000\n")
        feed.now = base
        self.assertIn("Bediener-STOP", self.cli(self.project, feed))
        data = json.loads(self.dest.read_bytes())
        self.assertEqual(data["addresses"], [125, 0])
        self.assertEqual(data["samples"], [dict(start_ns=0, iw=[65535, 0], qw=[0, 1]),
                                           dict(start_ns=20_000_123, iw=[32768, 1], qw=[32768, 1])])
        self.assertEqual(data["stop_qw"], [0, 0])

    def test_times_are_the_runtime_arguments_not_an_extra_clock_read(self):
        feed = Feed(V1)
        seen = []
        scan = Runtime.scan

        def capture(core, inputs, *, now_ns):
            seen.append(now_ns)
            return scan(core, inputs, now_ns=now_ns)

        calculate = st._ProjectScan.calculate

        def delayed(adapter, *args, **kwargs):
            feed.now += 123 * (len(seen) + 1)
            return calculate(adapter, *args, **kwargs)

        with patch.object(Runtime, "scan", capture), patch.object(st._ProjectScan, "calculate", delayed):
            self.cli(V1, feed)
        rows = json.loads(self.dest.read_bytes())["samples"]
        self.assertEqual(seen, [0, 20_000_000, 40_000_000, 60_000_000])
        self.assertEqual([row["start_ns"] for row in rows], seen)

    def test_minimum_and_maximum(self):
        for feed, count in ((Feed(V1, [(1, OFF), (2, "stop\n")]), 1), (Feed(V1, period=10, count=256), 256)):
            self.cli(V1, feed)
            rows = json.loads(self.dest.read_bytes())["samples"]
            self.assertEqual(len(rows), count)
            self.assertEqual(rows[-1]["start_ns"], (count - 1) * 10_000_000)
            self.assertEqual(rows[-1]["iw"], [1])
            self.dest.unlink()

    def test_no_export_without_successful_scan_and_stop(self):
        for before in (True, False):
            feed = Feed(V1, first="stop\n")
            if before:
                feed.lines = iter(["stop\n"])
            self.assertNotIn("Taktspur gespeichert", self.cli(V1, feed))
        with patch.object(trace, "_export_new", side_effect=AssertionError):
            for event in ((1, ""), (1, KeyboardInterrupt()), (40_000_000, None)):
                self.cli(V1, Feed(V1, [event]), code=1)
            with patch.object(st._ProjectScan, "stop", return_value=None):
                self.assertIn("Kern-STOP", self.cli(V1, Feed(V1), code=1))
            with patch.object(Runtime, "scan", return_value={5: 1}):
                self.cli(V1, Feed(V1), code=1)
        self.assertFalse(self.dest.exists())

    def test_reject_ambiguous_request_before_input(self):
        for flags in (["--retain", "warm"], ["--retain", "kalt"], ["--taktspur", "."]):
            with (patch.object(st, "MemoryInput", side_effect=AssertionError),
                  redirect_stderr(StringIO()), self.assertRaises(SystemExit) as exc):
                st.main([str(V1), "--taktspur", ".", *flags])
            self.assertEqual(exc.exception.code, 2)
        with self.assertRaisesRegex(ValueError, "RETAIN"):
            st.session(V1, None, None, retain="warm", trace=self.directory)

    def test_wrong_mode_existing_file_and_links_before_first_image(self):
        with patch.object(Runtime, "scan", side_effect=AssertionError):
            self.directory.chmod(0o750)
            self.assertIn("0700", self.cli(V1, Feed(V1), code=1))
            self.directory.chmod(0o700)
            self.dest.write_bytes(b"alt")
            self.assertIn("existiert", self.cli(V1, Feed(V1), code=1))
            self.assertEqual(self.dest.read_bytes(), b"alt")
            self.dest.unlink()
            self.dest.symlink_to(self.project)
            self.assertIn("existiert", self.cli(V1, Feed(V1), code=1))
            self.assertTrue(self.dest.is_symlink())
            self.dest.unlink()
            self.directory.rmdir()
            self.directory.symlink_to(self.project.parent)
            self.cli(V1, Feed(V1), code=1)

    def test_recheck_before_link_and_after_publication(self):
        sync = os.fsync
        for issue in ("source", "late", "collision", "stop", "after"):
            feed = Feed(self.project)
            calls = []
            core = st.decode_project(self.project.read_bytes())

            def fsync(fd):
                sync(fd)
                calls.append(fd)
                if len(calls) == 1:
                    self.assertTrue(core.confirms_stop((5,), 0, inputs={5: 1}, scans=4))
                    self.assertFalse(self.dest.exists())
                    if issue == "source":
                        self.project.write_bytes(b"{}")
                    elif issue == "late":
                        feed.now = 60_000_000_000
                    elif issue == "collision":
                        self.dest.write_bytes(b"alt")
                    elif issue == "stop":
                        core.set_mode("STOP")
                elif issue == "after":
                    raise OSError("Ordner nicht synchronisiert")

            with (self.subTest(issue=issue), patch.object(st, "decode_project", return_value=core),
                  patch.object(os, "fsync", fsync)):
                err = self.cli(self.project, feed, code=1)
                self.assertEqual(len(calls), 2 if issue == "after" else 1)
                if issue == "after":
                    self.assertIn("bereits vorliegen", err)
                    self.assertEqual(len(json.loads(self.dest.read_bytes())["samples"]), 4)
                elif issue == "collision":
                    self.assertEqual(self.dest.read_bytes(), b"alt")
                else:
                    self.assertFalse(self.dest.exists())
            self.dest.unlink(missing_ok=True)
            self.project.write_bytes(V1.read_bytes())

    def test_directory_exchange_during_run(self):
        stop = st._ProjectScan.stop
        old = self.directory.with_name("alt")

        def exchange(scan):
            stop(scan)
            self.directory.rename(old)
            self.directory.mkdir(mode=0o700)

        with patch.object(st._ProjectScan, "stop", exchange):
            self.assertIn("ausgetauscht", self.cli(V1, Feed(V1), code=1))
        self.assertFalse(any(old.iterdir()))
        self.assertFalse(self.dest.exists())
