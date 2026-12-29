"""Versehentlich vermischte Berichte erkennen. Keine Echtheitsprüfung, nur Speicherbus."""

from contextlib import redirect_stderr, redirect_stdout
from hashlib import sha256
from io import StringIO
import os
import unittest
from unittest.mock import patch

import profile_replay as replay
from sentinel.profibus.shadow_events import ShadowEvents
from tests.projects.test_profile_replay import EXAMPLES, HISTORY, PROFILE, RAW, ROWS, RECEIPT, series
from tests.projects import test_graph_replay as graph
from tests.profibus import test_shadow_lock as lock
from tests.profibus import test_shadow_service as service


OPTION = "--runden-pruefsumme"
CHECKED = EXAMPLES / "mischprofil.verlauf-v2.txt"


def seal(history, *, package=False):
    lines = history.decode().splitlines()
    prefix = lines.pop().replace("SENTINEL-MISCHLAUF 1 ", "SENTINEL-MISCHLAUF 2 ")
    body = "\n".join(lines[int(package):])
    digest = sha256((prefix + "\n" + body).encode()).hexdigest()
    return ("\n".join([*lines, prefix + " " + digest]) + "\n").encode()


def copied(text):
    return ("#1 +" + text.split("\n#1 +", 1)[1]).encode()


class RoundChecksum(unittest.TestCase):
    def test_exact_v2_report_and_unchanged_legacy_copy(self):
        raw = CHECKED.read_bytes()
        self.assertEqual(raw, seal(HISTORY.read_bytes()))
        _, _, run, _, _, source, target = RECEIPT.split()
        with patch("sentinel.profibus.shadow_events.urandom", return_value=bytes.fromhex(run)):
            events = ShadowEvents(source, None, target_digest=target)
        self.assertEqual(events.comparison_line(5), RECEIPT)
        report = "Vorspann\n" + "\n".join(ROWS)
        self.assertEqual(events.comparison_line(5, report=report), raw.decode().splitlines()[-1])
        for bad in ("", report.rsplit("\n", 1)[0], report + "\n", report.replace("#5", "#4")):
            with self.assertRaises(ValueError):
                events.comparison_line(5, report=bad)
        for ending in (b"\n", b"\r\n"):
            for extra in (ending, b""):
                history = raw.rstrip(b"\n").replace(b"\n", ending) + extra
                result = replay.replay(RAW, history, require_checksum=True)
                self.assertEqual(result, replay.replay(RAW, HISTORY.read_bytes()))
                self.assertIn("Rundenprüfsumme V2 stimmt", result.report())

    def test_changed_rows_or_header_rejected_even_when_still_consistent(self):
        checked = CHECKED.read_bytes().strip()
        prefix, digest = checked.rsplit(b" ", 1)
        other = checked.replace(b"2147483649", b"1").replace(b"berechnet=32768", b"berechnet=0")
        # Jeder formgültige Austausch darf erst gar nicht in den Rechenkern gelangen.
        with patch.object(replay, "ProfileScan", side_effect=AssertionError):
            for bad in (other, checked.replace(b"+90.", b"+91."), checked.replace(b"0c3a", b"1c3a"),
                        checked.replace(b"e2e9", b"a2e9"), checked.replace(b"#5", b"#4"),
                        checked.replace(b"IW=0", b"IW=9", 1), checked.replace(b" - ", b" "+b"b"*32+b" "),
                        checked.replace(b"0000000000000001", b"fedcba9876543210"),
                        checked.replace(b"berechnet=0", b"berechnet=1", 1), checked[:-1],
                        prefix, prefix+b" "+digest.upper(), checked+b" ", checked+b"\n\n",
                        checked.replace(b"MISCHLAUF 2", b"MISCHLAUF 1"), checked+b" "+digest):
                with self.assertRaises(ValueError):
                    replay.replay(RAW, bad)
            with self.assertRaisesRegex(ValueError, "V2"):
                replay.replay(RAW, HISTORY.read_bytes(), require_checksum=True)
        # Wer die Summe neu bildet, kann auch bearbeitete Daten vorlegen.
        altered = HISTORY.read_bytes().replace(b"2147483649", b"1").replace(b"berechnet=32768", b"berechnet=0")
        self.assertEqual(replay.replay(RAW, seal(altered)).differences, 0)
        self.assertEqual(replay.replay(RAW, seal(altered.replace(b"berechnet=0", b"berechnet=1", 1))).differences, 1)

    def test_foreign_complete_run_and_copy_size_boundary(self):
        other = HISTORY.read_bytes().replace(b"0000000000000001", b"0000000000000002")
        other = seal(other.replace(b"2147483649", b"1").replace(b"berechnet=32768", b"berechnet=0"))
        self.assertEqual(replay.replay(RAW, other).differences, 0)
        rows = other.splitlines(keepends=True)[:-1]
        receipt = CHECKED.read_bytes().splitlines()[-1]
        for body in (rows, rows[::-1], rows[:-1], [rows[0], *rows[:-1]]):
            with self.assertRaises(ValueError):
                replay.replay(RAW, b"".join(body) + receipt)
        for last in (receipt.replace(b"MISCHLAUF 2", b"MISCHLAUF 3"), receipt + b"\n" + receipt):
            with self.assertRaises(ValueError):
                replay.replay(RAW, b"".join(rows) + last)
        # 64 KiB reichen bis zur Summenprüfung, ein Byte mehr nicht.
        boundary = other.rstrip(b"\n").rjust(65536, b" ")
        with self.assertRaisesRegex(ValueError, "Rundenprüfsumme"):
            replay.replay(RAW, boundary)
        with self.assertRaisesRegex(ValueError, "64 KiB"):
            replay.replay(RAW, boundary + b"\n")

    def test_one_and_256_rounds_and_resealed_semantic_error(self):
        for count in (1, 256):
            history = series(["0.000000"] * count)
            self.assertEqual(replay.replay(RAW, seal(history)).rounds, count)
            with self.assertRaisesRegex(ValueError, "Eingangswort"):
                replay.replay(RAW, seal(history.replace(b"S7 IW=0", b"S7 IW=4294967296", 1)))

    def test_graph_history_before_any_translation_or_scan(self):
        t = graph.GraphReplay()
        self.addCleanup(t.doCleanups)
        t.setUp()
        for case in graph.CASES:
            t.example(case)
            raw = seal(t.history, package=True)
            t.path.write_bytes(raw)
            self.assertIn("Rundenprüfsumme V2 stimmt", t.cli(OPTION))
            self.assertIn("0 abweichend", t.cli())
            with patch("profile_map._verified", side_effect=AssertionError):
                t.path.write_bytes(t.history)
                self.assertIn("V2", t.cli(OPTION, code=1))
                t.path.write_bytes(raw.replace(b"+90.", b"+91."))
                self.assertIn("Rundenprüfsumme", t.cli(code=1))

    def test_cli_no_partial_output_and_no_silent_v1_fallback(self):
        for path, code in ((CHECKED, 0), (HISTORY, 1)):
            with redirect_stdout(StringIO()) as out, redirect_stderr(StringIO()) as err:
                self.assertEqual(replay.main([OPTION, str(PROFILE), str(path)]), code)
            if code:
                self.assertEqual(out.getvalue(), "")
                self.assertIn("V2", err.getvalue())
            else:
                self.assertIn("Rundenprüfsumme V2 stimmt", out.getvalue())
                self.assertEqual(err.getvalue(), "")


class CompletedRun(unittest.TestCase):
    def setUp(self):
        self.t = lock.RestartTests()
        self.addCleanup(self.t.doCleanups)
        self.t.setUp()

    def test_closed_before_checksum_and_released_before_issue(self):
        t = self.t
        original = ShadowEvents.comparison_line

        def checked(events, *args, **kwargs):
            self.assertTrue(t.bus.closed and t.marker.is_file())
            text = original(events, *args, **kwargs)
            self.assertTrue(text.startswith("SENTINEL-MISCHLAUF 2 "))
            return text

        class Output(StringIO):
            def write(s, text):
                if "SENTINEL-MISCHLAUF" in text:
                    self.assertTrue(t.bus.closed)
                    self.assertFalse(t.marker.exists())
                return super().write(text)

        for mode in ([str(t.root / "plan.json"), OPTION], ["--console", OPTION]):
            with patch.object(ShadowEvents, "comparison_line", checked):
                code, out, err = t.completed(mode, Output())
            self.assertEqual((code, err), (0, ""))
            result = replay.replay((t.root / "plan.json").read_bytes(), copied(out), require_checksum=True)
            self.assertEqual((result.rounds, result.differences), (1, 0))

    def test_checksum_error_keeps_lock_without_report_or_legacy_line(self):
        with patch("sentinel.profibus.shadow_events.sha256", side_effect=ValueError("Fehler")):
            code, out, error = self.t.completed(["--console", OPTION], StringIO())
        self.assertEqual(code, 1)
        self.assertTrue(self.t.marker.exists())
        self.assertNotIn(" IW=", out)
        self.assertNotIn("SENTINEL-MISCHLAUF", out + error)

    def test_late_failure_cannot_be_inferred_from_copy(self):
        with patch.object(os, "fsync", side_effect=[None, None, OSError]):
            code, out, _ = self.t.completed(["--console", OPTION], StringIO())
        self.assertEqual(code, 1)
        self.assertFalse(self.t.marker.exists())
        self.assertNotIn("SENTINEL-MISCHLAUF", out)

        class LostLF(StringIO):
            def write(self, text):
                return super().write(text[:-1] if text.startswith("SENTINEL-MISCHLAUF") else text)

        code, out, err = self.t.completed(["--console", OPTION], LostLF())
        self.assertEqual(code, 1)
        self.assertIn("Vergleichszeile nicht bestätigt", err)
        self.assertFalse(self.t.marker.exists())
        result = replay.replay((self.t.root / "plan.json").read_bytes(), copied(out), require_checksum=True)
        self.assertIn("kein Abschlussnachweis", result.report())

    def test_service_success_and_stop(self):
        for stop in (False, True):
            t = service.ServiceTests()
            t.setUp()
            try:
                raw = t.path.read_bytes()
                code, out, err, asks, opens = t.invoke(args=[OPTION, *service.ARGS],
                                                       command=b"stop\n" if stop else b"stand\n")
                self.assertEqual((code, asks, opens, t.bus.dx), (int(stop), 1, 1, 15 if stop else 18), err)
                if stop:
                    self.assertNotIn("SENTINEL-MISCHLAUF", out)
                    self.assertTrue((t.path.parent / service.cli.shadow_lock._NAME).exists())
                else:
                    self.assertEqual(replay.replay(raw, copied(out), require_checksum=True).differences, 0)
            finally:
                t.doCleanups()
