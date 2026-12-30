"""Zwei ausdrücklich getrennte RAM-Kaltläufe, ohne Netz oder Geräte."""

from contextlib import redirect_stderr
from io import StringIO
import os
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import call, patch

import cycle_transfer as ct
import mapped_cycle
import profile_transfer
from runtime import Runtime, ScanError
from sentinel.monitoring import cycle_snapshot
from sentinel.native.rust_scan import LIBRARY, RustScan
from sentinel.projects import profile_memory as memory
from tests.projects.test_cycle_transfer import ACCEPT, CASES, START
from tests.projects.test_graph_cycle import line
from tests.projects.test_mapped_cycle import frame, pair
from tests.projects.test_mapped_transfer import compare, digest, local, START as PAIR_START
from tests.projects import test_profile_transfer as pipes
from tests.projects.test_st_cycle import END, Feed, OFF, ON, V1


COLD = "kalt-start B D 20 4\n"
FLAG = "--zweiter-kaltlauf"
SNAPSHOT = "--taktbild"
LABEL = "Taktbild vorläufig"
QUERY = "stand\n"
SENTINEL = "weiterer Befehl\n"


class ColdRun(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.path = self.root / "mein Projekt.json"
        self.path.write_bytes(V1.read_bytes())
        self.first = [ACCEPT, f"vergleichen B {self.path}\n", START, ON]
        self.match = f"kalt-vergleichen B {self.path}\n"
        for name in ("dp_runner.open_bus", "dp_shadow._run", "sentinel.profibus.live_wire.Wire.__enter__",
                     "sentinel.projects.retain_store.lease_project", "sentinel.projects.retain_store.save_checkpoint"):
            guard = patch(name, side_effect=AssertionError(name))
            mock = guard.start()
            self.addCleanup(guard.stop)
            self.addCleanup(mock.assert_not_called)

    def drive(self, commands, *, source=None, language="ST", links=None, native=False, changes=(),
              second=True, writer=None, hook=None, station=None):
        path = source or self.path
        self.out = writer if writer is not None else StringIO()
        self.feed = Feed(path, changes)
        self.feed.lines = iter([*commands, SENTINEL])
        receive = self.feed.readline
        self.cores = []
        module = mapped_cycle if links else ct
        decode = module.decode_project

        def track(raw):
            core = decode(raw)
            self.cores.append(core)
            return core

        def read(*args, **kwargs):
            result = receive(*args, **kwargs)
            if hook:
                hook(result)
            return result

        self.feed.readline = read
        with (patch.object(ct, "token_hex", side_effect=list("ABCDEF")),
              patch.object(profile_transfer, "_send", side_effect=local) as send,
              patch.object(module, "decode_project", track),
              patch.object(memory, "monotonic_ns", lambda: self.feed.now)):
            ct.session(path, language, digest(path), self.feed, self.out, RustScan(force=True) if native else None,
                       second=second, channels=(digest(links), links) if links else None,
                       rust_io=native and links is not None, rust_clock=native, station=station)
        self.assertEqual(send.call_count, 2 if links else 1)
        self.assertEqual(next(self.feed.lines), SENTINEL)
        if isinstance(self.out, StringIO):
            return self.out.getvalue()

    def taktbild(self, commands, changes=(), *, station="S5", hook=None):
        r, w = os.pipe()
        with os.fdopen(r, "r", encoding="utf-8") as reader:
            try:
                with os.fdopen(w, "w", encoding="utf-8") as writer:
                    self.drive(commands, changes=changes, writer=writer, station=station, hook=hook)
            finally:
                self.report = reader.read()
        return re.findall(r"^Taktbild vorläufig · (.*) · nur Speicher$", self.report, re.MULTILINE)

    def test_taktbild_stand_then_operator_stop(self):
        rows = self.taktbild([ACCEPT, QUERY, *self.first[1:]], [
            (1, OFF), (2, QUERY), (20_000_000, None), (21_000_000, QUERY), (22_000_000, "stop\n"),
        ])
        self.assertEqual(rows, [
            "Bild 1 · +0 ns · S5 IW=1 Soll-QW=1",
            "Bild 2 · +20000000 ns · S5 IW=0 Soll-QW=7",
        ])
        before_start = self.report.split("ram-start B C", 1)[0].split("STOP · RAM-Stand B")
        self.assertEqual(len(before_start), 3)  # Dialog und STOP-stand.
        for status in before_start[1:]:
            self.assertIn("Taktbild S5", status)
            self.assertIn("Prozessdaten", status)
        self.assertIn("Bediener-STOP", self.report)
        self.assertNotIn("kalt-vergleichen", self.report)
        self.assertEqual(len(self.cores), 2)
        self.assertTrue(self.cores[-1].confirms_stop((5,), 0, inputs={5: 0}, scans=2))

    def test_taktbild_rebound_and_reset_for_second_cold_run(self):
        with patch.object(cycle_snapshot, "bind", wraps=cycle_snapshot.bind) as bind:
            def check_binding(command):
                if command in (self.first[1], self.match):
                    self.assertEqual(bind.call_count, 1 if command == self.first[1] else 2)

            rows = self.taktbild([*self.first, self.match, COLD, OFF], [
                (1, QUERY), (20_000_000, None), (21_000_000, QUERY),
                (40_000_000, None), (60_000_000, None),
                (60_000_001, QUERY), (80_000_000, None), (81_000_000, QUERY),
                (100_000_000, None), (120_000_000, None),
            ], hook=check_binding)
        self.assertEqual(bind.call_args_list, [call(self.out, "S5", (5,))] * 2)
        self.assertEqual(rows, [
            "Bild 1 · +0 ns · S5 IW=1 Soll-QW=1",
            "Bild 2 · +20000000 ns · S5 IW=1 Soll-QW=7",
            "Bild 1 · +0 ns · S5 IW=0 Soll-QW=0",
            "Bild 2 · +20000000 ns · S5 IW=0 Soll-QW=0",
        ])
        first, cold, tail = self.report.split(END)
        self.assertEqual((first.count(LABEL), cold.count(LABEL)), (2, 2))
        self.assertIn("ram-start B C TAKT_MS ANZAHL", first)
        self.assertRegex(cold, r"(?s)kalt-vergleichen B PFAD.*bytegleich.*kalt-start B D TAKT_MS ANZAHL")
        self.assertEqual(tail, "")
        self.assertEqual(self.report.count("Anzahl erreicht"), 2)
        _, old, new = self.cores
        self.assertIsNot(old, new)
        self.assertTrue(old.confirms_stop((5,), 0, inputs={5: 1}, scans=4))
        self.assertTrue(new.confirms_stop((5,), 0, inputs={5: 0}, scans=4))

    def test_taktbild_bad_station_and_double_query_do_not_offer_cold_run(self):
        with (patch.object(Runtime, "scan", side_effect=AssertionError),
              self.assertRaisesRegex(ValueError, "Projektstation")):
            self.taktbild(self.first, station="S6")
        self.assertNotIn("ram-start", self.report)
        self.assertNotIn("Speicher bereit", self.report)
        self.assertNotIn(LABEL, self.report)
        self.assertNotIn("kalt-vergleichen", self.report)

        with self.assertRaisesRegex(ValueError, "eine Taktbild-Abfrage je Intervall"):
            self.taktbild(self.first, [(1, QUERY), (2, QUERY)])
        self.assertEqual(self.report.count(LABEL), 1)
        self.assertNotIn(END, self.report)
        self.assertNotIn("kalt-vergleichen", self.report)
        self.assertTrue(self.cores[-1].confirms_stop((5,), 0, inputs={5: 1}, scans=1))

    def test_taktbild_cli_conflicts_before_project_access(self):
        for extra in ([SNAPSHOT, "S5"], ["--kanaele", "b" * 64, "nicht-vorhandene-kanaele.json"]):
            with (self.subTest(extra=extra), redirect_stderr(StringIO()) as err,
                  patch.object(ct, "MemoryInput", side_effect=AssertionError),
                  patch.object(ct, "session", side_effect=AssertionError),
                  self.assertRaises(SystemExit) as caught):
                ct.main(["ST", "a" * 64, "nicht-vorhandenes-projekt.json", SNAPSHOT, "S5", *extra])
            self.assertEqual(caught.exception.code, 2)
            self.assertIn(SNAPSHOT, err.getvalue())

    def originals(self, native):
        for language, path, value, expected in CASES:
            with self.subTest(path=path):
                match = f"vergleichen B {path}\n"
                report = self.drive([ACCEPT, match, START, line(value), "stand\n", "kalt-" + match, COLD, OFF],
                                    source=path, language=language, native=native)
                self.assertEqual(report.count(END), 2)
                self.assertEqual(report.count("Taktprüfung Rust"), 2 if native else 0)
                self.assertEqual(report.count("Nach Prüfung: uebernehmen"), 1)
                self.assertEqual(len(self.cores), 3)
                _, old, new = self.cores
                self.assertIsNot(old, new)
                self.assertTrue(old.confirms_stop((5,), 0, inputs={5:value}, scans=4))
                self.assertTrue(new.confirms_stop((5,), 0, inputs={5:0}, scans=4))
                expected2 = [0, 2, 2, 2] if language == "SFC" else [0] * 4
                self.assertEqual(list(map(int, re.findall(r"berechnet=(\d+)", report))), expected + expected2)
                if language == "SFC":
                    self.assertIn("ausgeführt 1 → nächster Schritt 3", report.split(END)[1])

    def test_originals(self):
        self.originals(False)

    def mapped(self, native):
        files = path, links = pair("einschaltzeit")
        match = compare(files)
        report = self.drive([ACCEPT, match, PAIR_START, frame(), match.replace("ea-", "ea-kalt-", 1),
                             "ea-" + COLD, frame()], links=links, source=path, native=native)
        self.assertEqual(report.count(END), 2)
        self.assertEqual(report.count("Zuordnung Rust"), 2 if native else 0)
        self.assertEqual(list(map(int, re.findall(r"S6 IW=0 berechnet=(\d+)", report))), [0, 0, 0, 32768] * 2)
        self.assertEqual(len(self.cores), 3)
        self.assertTrue(all(core.confirms_stop((5,), 0, scans=4) for core in self.cores[1:]))

    def test_mapped_timer_starts_again_at_zero(self):
        self.mapped(False)

    @unittest.skipUnless(LIBRARY.is_file(), "Rust-Bibliothek fehlt")
    def test_native_scan_clock_and_projection(self):
        self.originals(True)
        self.mapped(True)

    def test_recompare_copy_not_original_after_transfer(self):
        copy = self.root / "vergleich.json"
        copy.write_bytes(self.path.read_bytes())
        match = f"kalt-vergleichen B {copy}\n"

        def change(command):
            if command == START:
                self.path.write_bytes(b"{}")
            if command == COLD:
                self.path.unlink()
                copy.unlink()

        report = self.drive([*self.first, self.match, match, COLD, OFF], hook=change)
        self.assertIn("Start gesperrt", report)
        self.assertEqual(report.count(END), 2)
        self.assertFalse(copy.exists())

    def test_reject_stale_wrong_missing_or_invalid_second_approval(self):
        other = self.root / "andere.json"
        other.write_bytes(self.path.read_bytes() + b" ")
        mismatch = f"kalt-vergleichen B {other}\n"
        for commands in ([COLD], [START], [ON], [""], [self.first[1]], [self.match, START],
                         [self.match, COLD.replace(" D ", " C ")], [self.match, COLD.replace(" B ", " A ")],
                         [self.match, mismatch, COLD], [self.match, self.match, COLD],
                         [self.match, COLD.replace("20 4", "1000 61")]):
            with self.subTest(commands=commands), self.assertRaises(ValueError):
                self.drive([*self.first, *commands])
            self.assertEqual(self.out.getvalue().count(END), 1)
            self.assertEqual(self.out.getvalue().count("Speicher bereit"), 1)
            self.assertTrue(self.cores[-1].confirms_start((5,)))

    def test_changed_channel_file_revokes_second_match(self):
        path, links = pair("einschaltzeit")
        other = self.root / "kanaele.json"
        other.write_bytes(links.read_bytes() + b" ")
        match = compare((path, links))
        mismatch = compare((path, other)).replace("ea-", "ea-kalt-", 1)
        with self.assertRaises(ValueError):
            self.drive([ACCEPT, match, PAIR_START, frame(), match.replace("ea-", "ea-kalt-", 1),
                        mismatch, "ea-" + COLD], source=path, links=links)
        self.assertIn("Abweichung", self.out.getvalue())
        self.assertTrue(self.cores[-1].confirms_start((5,)))

    def test_single_run_default_and_stop_are_final(self):
        for commands, second, changes in ((self.first, False, ()), (self.first, True, [(1, "stop\n")]),
                                          (self.first[:-1] + ["stop\n"], True, ())):
            report = self.drive(commands, second=second, changes=changes)
            self.assertEqual(len(self.cores), 2)
            self.assertNotIn("kalt-vergleichen", report)
            self.assertNotIn("Taktbild", report)
            self.assertNotIn("Prozessdaten", report)
            self.assertEqual(report.count(END), 1)
        for before in ([], [self.match], [self.match, COLD]):
            report = self.drive([*self.first, *before, "stop\n"])
            self.assertEqual(report.count("berechnet="), 4)
            self.assertEqual(self.cores[-1].mode, "STOP")

    def test_bad_first_run_cannot_offer_restart(self):
        class Short(StringIO):
            def write(self, text):
                return 1 if END in text else super().write(text)

        for changes, writer, failure in (([(40_000_000, None)], None, ScanError),
                                         ([(1, "")], None, ValueError),
                                         ([(1, KeyboardInterrupt())], None, KeyboardInterrupt),
                                         ([], Short(), OSError)):
            with self.assertRaises(failure):
                self.drive(self.first, writer=writer, changes=changes)
            self.assertEqual(len(self.cores), 2)
            self.assertNotIn("kalt-vergleichen", self.out.getvalue())
        with patch.object(Runtime, "confirms_stop", return_value=False), self.assertRaises(ScanError):
            self.drive(self.first)
        self.assertNotIn("kalt-vergleichen", self.out.getvalue())

    def test_first_stop_rechecked_after_output_and_before_second_image(self):
        for when in ("report", self.match, COLD, OFF):
            def change(event):
                if event == when:
                    self.cores[1].set_mode("STOP")

            class Writer(StringIO):
                def write(self, text):
                    if END in text:
                        change("report")
                    return super().write(text)

            with self.subTest(when=when), self.assertRaises(ScanError):
                self.drive([*self.first, self.match, COLD, OFF], hook=change, writer=Writer())
            self.assertEqual(self.out.getvalue().count("berechnet="), 4)
            self.assertEqual(self.cores[1].stop_generation, 2)
            if when == "report":
                self.assertNotIn("kalt-vergleichen", self.out.getvalue())

    def test_second_run_fault_and_duplicate_flag(self):
        changes = [(i * 20_000_000, None) for i in range(1, 4)] + [(100_000_000, None)]
        with self.assertRaises(ScanError):
            self.drive([*self.first, self.match, COLD, OFF], changes=changes)
        self.assertEqual(self.out.getvalue().count(END), 1)
        self.assertTrue(self.cores[-1].confirms_stop((5,), 0, inputs={5:0}, scans=1))
        with (redirect_stderr(StringIO()), patch.object(ct, "MemoryInput", side_effect=AssertionError),
              self.assertRaises(SystemExit) as caught):
            ct.main(["ST", digest(V1), str(V1), FLAG, FLAG])
        self.assertEqual(caught.exception.code, 2)

    @unittest.skipUnless(profile_transfer._SENDER.is_file(), "Rust-Sender fehlt")
    def test_cli_separate_approval_after_report(self):
        args = [sys.executable, "-B", "cycle_transfer.py", "ST", digest(V1), str(V1), FLAG]
        with subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE) as proc:
            try:
                def send(text):
                    proc.stdin.write(text.encode())
                    proc.stdin.flush()

                read = pipes.Native().read_until
                offer = read(proc, rb"uebernehmen ([a-f0-9]{16}) oder stop\n")
                send(f"uebernehmen {offer}\n")
                identity = read(proc, rb"(?s)RAM-Stand ([a-f0-9]{16}).*PFAD .*stop\n")
                send(f"vergleichen {identity} {V1}\n")
                code = read(proc, rb"ram-start \S+ ([a-f0-9]{16}) TAKT_MS ANZAHL oder stop\n")
                send(f"ram-start {identity} {code} 100 2\n" + ON)
                result = read(proc, rb"(?s)(.*kalt-vergleichen \S+ PFAD .*stop\n)")
                self.assertIn(END, result)
                self.assertIn(f"kalt-vergleichen {identity} ", result)
                send(f"kalt-vergleichen {identity} {V1}\n")
                cold = read(proc, rb"kalt-start \S+ ([a-f0-9]{32}) TAKT_MS ANZAHL oder stop\n")
                send(f"kalt-start {identity} {cold} 100 2\n" + OFF)
                self.assertEqual(proc.wait(timeout=5), 0, proc.stderr.read())
                out = proc.stdout.read().decode()
                self.assertEqual(re.findall(r"berechnet=(\d+)", out), ["0", "0"])
                self.assertTrue(out.endswith(END))
                self.assertNotIn("kalt-vergleichen", out)
            finally:
                if proc.poll() is None:
                    proc.kill()
