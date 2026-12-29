"""Taktprüfung für Originale: kontrollierte Uhr, lokale Dateien und Rust-Sender."""

from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
import re
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import cycle_transfer as channel
import mapped_cycle as mapped
import profile_transfer
import st_cycle as st
from runtime import ScanError
from sentinel.native import rust_clock
from sentinel.native.rust_scan import LIBRARY, RustScan
from sentinel.projects import profile_memory as memory, retain_store as store
from tests.projects import test_mapped_cycle as ea, test_retain_cycle as retain
from tests.projects.test_cycle_transfer import ACCEPT, CASES, START
from tests.projects.test_graph_cycle import command, line
from tests.projects.test_mapped_transfer import compare, START as PAIR_START
from tests.projects.test_retain_cycle import digest
from tests.projects.test_st_cycle import END, EXAMPLES, Feed, OFF, ON, RESET, V1, start


FLAG = "--rust-takt"
LABEL = " · Taktprüfung Rust"
NATIVE = unittest.skipUnless(LIBRARY.is_file(), "Rust-Bibliothek lokal bauen")
CHANNEL = unittest.skipUnless(LIBRARY.is_file() and profile_transfer._SENDER.is_file(),
                              "Rust-Bibliothek und Sender lokal bauen")


class ProjectClock(unittest.TestCase):
    def setUp(self):
        for name in ("dp_runner.open_bus", "dp_shadow._run", "sentinel.profibus.live_wire.Wire.__enter__"):
            guard = patch(name, side_effect=AssertionError(name))
            mock = guard.start()
            self.addCleanup(guard.stop)
            self.addCleanup(mock.assert_not_called)

    def cli(self, app, args, commands, *, code=0):
        out, err = StringIO(), StringIO()
        self.feed = Feed(V1)
        self.feed.lines = iter(commands)
        windows = []
        bind_window = rust_clock.bind_window

        def bind(period, count):
            verify = bind_window(period, count)
            if not callable(verify):
                return verify

            def window(*stamps):
                windows.append((period, count, *stamps))
                return verify(*stamps)

            return window

        with (patch.object(app, "MemoryInput", return_value=self.feed),
              patch.object(rust_clock, "bind_window", bind),
              patch.object(memory, "monotonic_ns", lambda: self.feed.now),
              patch.object(channel, "token_hex", side_effect=list("ABC")),
              redirect_stdout(out), redirect_stderr(err)):
            result = app.main([str(arg) for arg in args])
        self.assertEqual(result, code, err.getvalue())
        report = out.getvalue()
        if code:
            self.assertNotIn("berechnet=", report)
            self.assertNotIn("RETAIN gespeichert", report)
            self.assertNotIn(END, report)
            self.assertTrue(err.getvalue())
        else:
            self.assertFalse(err.getvalue())
        period = 20_000_000
        expected = [(period, 4, 0, 0, i + 1, i * period, i * period) for i in range(4)]
        self.assertEqual(windows, expected if END in report else [])
        return report, err.getvalue()

    def test_duplicates_before_input_or_transfer(self):
        for app, args in ((st, [V1]), (mapped, ea.pair()), (channel, ["ST", digest(V1), V1])):
            with (patch.object(app, "MemoryInput", side_effect=AssertionError),
                  redirect_stderr(StringIO()), self.assertRaises(SystemExit) as exc):
                app.main([*map(str, args), FLAG, FLAG])
            self.assertEqual(exc.exception.code, 2)

    @CHANNEL
    def test_each_language_and_both_routes(self):
        for lang, path, word, expected in CASES:
            graph = [] if lang == "ST" else ["--grafik", lang]
            approval = start(path) if not graph else command(lang, path, 4)
            for flags in ([], ["--rust-scan"]):
                reference = None
                for app, args, commands in (
                        (st, [path, *graph], [approval, line(word)]),
                        (channel, [lang, digest(path), path],
                         [ACCEPT, f"vergleichen B {path}\n", START, line(word)])):
                    with self.subTest(lang=lang, app=app.__name__, flags=flags):
                        report, _ = self.cli(app, [*args, *flags, FLAG], commands)
                        self.assertIn(LABEL, report)
                        self.assertTrue(report.endswith(END))
                        self.assertEqual(list(map(int, re.findall(r"berechnet=(\d+)", report))), expected)
                        body = report[report.index("Speicher bereit"):]
                        if reference is None:
                            reference = body
                        self.assertEqual(reference, body)
                        if lang == "SFC":
                            self.assertEqual(body.count("SFC · ausgeführt"), 4)

    @CHANNEL
    def test_pair_both_routes_and_projection_choices(self):
        files = path, links = ea.pair("einschaltzeit")
        for flags in ([], ["--rust-ea"], ["--rust-scan"], ["--rust-scan", "--rust-ea"]):
            direct, _ = self.cli(mapped, [*files, FLAG, *flags], [ea.command(files, 20, 4), ea.frame()])
            ram, _ = self.cli(channel, ["ST", digest(path), path, "--kanaele", digest(links), links,
                                        *flags, FLAG], [ACCEPT, compare(files), PAIR_START, ea.frame()])
            self.assertEqual(direct[direct.index("Speicher bereit"):], ram[ram.index("Speicher bereit"):])
            self.assertEqual("Zuordnung Rust" in direct, "--rust-ea" in flags)
            self.assertIn(LABEL, direct)
            self.assertTrue(direct.endswith(END))
            self.assertEqual(direct.count("berechnet=32768"), 1)

    @CHANNEL
    def test_ram_clock_only_after_separate_verified_start(self):
        args = ["ST", digest(V1), V1, FLAG]
        with patch.object(rust_clock, "bind_window", side_effect=AssertionError) as bind:
            self.cli(channel, args, [ACCEPT, START], code=1)
            self.cli(channel, args, [ACCEPT, f"vergleichen B {V1}\n", "stop\n"])
            bind.assert_not_called()
        with patch.object(rust_clock, "bind_window", return_value=None):
            out, err = self.cli(channel, args, [ACCEPT, f"vergleichen B {V1}\n", START, ON], code=1)
            self.assertNotIn("Speicher bereit", out)
            self.assertIn("Kein Ersatzlauf", err)
            self.assertEqual(next(self.feed.lines), ON)

    def test_projection_overrun_prevents_scan_and_window(self):
        files = ea.pair()
        project = mapped.prepare_project(*(p.read_bytes() for p in files))
        project_fn = mapped._Route.project

        def slow(route, words):
            result = project_fn(route, words)
            self.feed.now += 20_000_000
            return result

        with (patch.object(mapped, "prepare_project", return_value=project),
              patch.object(mapped._Route, "project", slow),
              patch.object(rust_clock, "bind_window") as bind):
            _, err = self.cli(mapped, [*files, FLAG], [ea.command(files, 20, 4), ea.frame()], code=1)
            self.assertIn("Eingangszuordnung überschritten", err)
            bind.return_value.assert_not_called()
            self.assertTrue(project.core.confirms_stop((5,), 0, scans=0))


class RetainClock(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "projekt.json"
        self.path.write_bytes((EXAMPLES / "remanenz.json").read_bytes())
        self.cp = store.checkpoint_path(self.path)

    def run_file(self, mode, first=OFF, *, changes=(), backend=None):
        self.core = st.decode_project(self.path.read_bytes())
        self.out = StringIO()
        self.feed = Feed(self.path, changes)
        self.feed.lines = iter((retain.command(self.path, mode), first))
        with (patch.object(st, "decode_project", return_value=self.core),
              patch.object(memory, "monotonic_ns", lambda: self.feed.now)):
            st.session(self.path, self.feed, self.out, backend, retain=mode, rust_clock=True)
        return self.out.getvalue()

    def seed(self):
        core = st.decode_project(self.path.read_bytes())
        core.restore_retained({"MERKZUSTAND": True})
        store.save_checkpoint(self.path, core)
        return self.cp.read_bytes()

    def test_binding_and_stop_before_first_preserve_checkpoint(self):
        raw = self.seed()
        with (patch.object(store, "restore_checkpoint", side_effect=AssertionError),
              patch.object(store, "save_checkpoint", side_effect=AssertionError)):
            with patch.object(rust_clock, "bind_window", return_value=None):
                with self.assertRaisesRegex(ScanError, "nicht gebunden"):
                    self.run_file("warm")
                self.assertNotIn("Speicher bereit", self.out.getvalue())
                self.assertEqual(next(self.feed.lines), OFF)
                self.assertEqual(self.cp.read_bytes(), raw)
            with patch.object(rust_clock, "bind_window") as bind:
                self.assertIn("0 Bilder", self.run_file("warm", "stop\n"))
                bind.return_value.assert_not_called()
                self.assertEqual(self.cp.read_bytes(), raw)

    def test_no_checkpoint_after_clock_or_stop_failure(self):
        for mode in ("kalt", "warm"):
            for action in ("late", "stop", "wrong", "lost"):
                if mode == "warm":
                    self.seed()
                seen = []

                def verify(ready, first, n, stamp, finish):
                    self.assertFalse(self.cp.exists())
                    seen.append(n)
                    end = n * 100_000_000
                    if n == 4:
                        if action == "late":
                            self.feed.now = end
                        if action == "stop":
                            self.core.set_mode("STOP")
                        if action == "wrong":
                            return end + 1
                    return end

                stop = st._ProjectScan.stop
                with (self.subTest(mode=mode, action=action),
                      patch.object(store, "save_checkpoint", side_effect=AssertionError),
                      patch.object(rust_clock, "bind_window", return_value=verify),
                      patch.object(st._ProjectScan, "stop", (lambda scan: None) if action == "lost" else stop),
                      self.assertRaises(ScanError)):
                    self.run_file(mode, ON)
                self.assertEqual(seen, [1, 2, 3, 4])
                self.assertFalse(self.cp.exists())
                self.assertNotIn("RETAIN gespeichert", self.out.getvalue())
                self.assertNotIn(END, self.out.getvalue())
                if action == "lost":
                    self.core.set_mode("STOP")
                self.assertTrue(self.core.confirms_stop((5,), 0, scans=4))

    @NATIVE
    def test_real_clock_start_hold_early_stop_and_reset(self):
        for backend in (None, RustScan(force=True)):
            for mode, first, words in (("kalt", ON, [1]*4), ("warm", OFF, [1]*4),
                                       ("warm", RESET, [0]), ("warm", OFF, [0]*4)):
                changes = [(1, "stop\n")] if len(words) == 1 else ()
                report = self.run_file(mode, first, changes=changes, backend=backend)
                self.assertIn(LABEL, report)
                self.assertIn("RETAIN gespeichert · SHA-256 " + digest(self.cp), report)
                self.assertEqual(list(map(int, re.findall(r"berechnet=(\d+)", report))), words)
                self.assertTrue(self.core.confirms_stop((5,), 0, scans=len(words)))
            store.restore_checkpoint(self.path, st.decode_project(self.path.read_bytes()))
            self.assertFalse(self.cp.exists())
