"""Lokale Nachrechnung: synthetische Wörter und reguläre Dateien im Testordner."""

from contextlib import redirect_stderr, redirect_stdout
from hashlib import sha256
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from dp_profile import ProfileScan
import profile_replay as replay
from runtime import ScanError


EXAMPLES = (Path(__file__).resolve().parents[2] / "examples")
PROFILE = EXAMPLES / "mischprofil.shadow.json"
HISTORY = EXAMPLES / "mischprofil.verlauf.txt"
RAW = PROFILE.read_bytes()
TEXT = HISTORY.read_text(encoding="utf-8").rstrip("\n")
ROWS = TEXT.splitlines()[:-1]
RECEIPT = TEXT.splitlines()[-1]


def series(times):
    lines = [ROWS[0].replace("#1 +0.000000", f"#{i} +{t}") for i, t in enumerate(times, 1)]
    return "\n".join(lines + [RECEIPT.replace(" - 5 ", f" - {len(times)} ")]).encode()


class ProfileReplayTests(unittest.TestCase):
    def setUp(self):
        for name in ("dp_runner.open_bus", "dp_runner.run", "sentinel.profibus.live_wire.Wire.__enter__", "sentinel.native.rust_scan.RustScan"):
            guard = patch(name, side_effect=AssertionError(name))
            mock = guard.start()
            self.addCleanup(guard.stop)
            self.addCleanup(mock.assert_not_called)

    def test_example_complete_inputs_plan_hash_and_same_file(self):
        result = replay.replay(RAW, HISTORY.read_bytes())
        self.assertEqual(result, ("0000000000000001", True, 5, 10, 0, ""))
        self.assertIn("keine physische Rückmeldung", result.report())
        with_crlf = TEXT.replace(" - 5 ", " " + "a"*32 + " 5 ").replace("\n", "\r\n") + "\r\n"
        alternate = replay.replay(RAW + b" ", with_crlf.encode())
        self.assertFalse(alternate.same_bytes)
        self.assertIn("Datei-Hash abweichend", alternate.report())
        self.assertEqual(alternate.differences, 0)

    def test_compares_all_words_without_relaying_recorded_outputs(self):
        altered = TEXT.replace("berechnet=32768", "berechnet=1").replace("berechnet=1 · S7", "berechnet=0 · S7")
        result = replay.replay(RAW, altered.encode())
        self.assertEqual((result.rounds, result.words, result.differences), (5, 10, 3))
        self.assertIn("Runde 2 · S6 · Bericht 0 · nachgerechnet 1 · Q0", result.first)
        first = replay.replay(RAW, TEXT.replace("berechnet=32768", "berechnet=1").encode())
        self.assertIn("Runde 3 · S5 · Bericht 1 · nachgerechnet 32768 · Q0, Q15", first.first)
        changed_input = TEXT.replace("2147483649", "1")
        self.assertEqual(replay.replay(RAW, changed_input.encode()).differences, 1)
        # Die Vergleichszeile bindet die Werte nicht. Ein passendes, verändertes Paar ist nicht erkennbar.
        both = changed_input.replace("berechnet=32768", "berechnet=0")
        self.assertEqual(replay.replay(RAW, both.encode()).differences, 0)

    def test_little_endian_and_equal_times_in_full_run(self):
        calls = []
        evaluate = ProfileScan.evaluate

        def record(scan, replies, *, now_ns):
            calls.append((now_ns, replies[7]))
            return evaluate(scan, replies, now_ns=now_ns)

        with patch.object(ProfileScan, "evaluate", record):
            result = replay.replay(RAW, TEXT.replace("+90.", "+40.").encode())
        self.assertEqual(result.differences, 0)
        self.assertEqual([stamp for stamp, _ in calls], [0, 40000000, 40000000, 150000000, 200000000])
        self.assertEqual(calls[2][1], b"\x01\x00\x00\x80")

    def test_maximum_words_station_zero_nonzero_master_and_exact_utf8(self):
        doc = json.loads(RAW)
        doc["master"] = 125
        doc["stations"] = [{"address": 0, "ident": 21}, {"address": 2, "ident": 23}]
        doc["program"] = "(* Prüfung *)\r\n" + "".join(f"S2.Q{i} := S0.I{i + 16};" for i in range(16))
        raw = json.dumps(doc, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
        digest = sha256(raw).hexdigest()
        text = ("#1 +0.000000 ms · S0 IW=4294967295 keine Ausgänge · S2 IW=65535 berechnet=65535\n"
                f"SENTINEL-MISCHLAUF 1 aaaaaaaaaaaaaaaa - 1 {digest} {digest}")
        self.assertEqual(replay.replay(raw, text.encode()).differences, 0)
        with self.assertRaisesRegex(ValueError, "Plan oder ST"):
            replay.replay(raw.replace(b"\\r\\n", b"\\n"), text.encode())

    def test_time_and_count_boundaries(self):
        for times in (["0.000000"], ["0.000000"] * 256, ["0.000000", "299.999999"],
                      [f"{i*250}.000000" for i in range(40)] + ["9999.999999"]):
            self.assertEqual(replay.replay(RAW, series(times)).rounds, len(times))
        for times in ([], ["0.000000"] * 257, ["0.000001"], ["0.000000", "300.000000"],
                      [f"{i*250}.000000" for i in range(41)]):
            with self.assertRaises(ValueError):
                replay.replay(RAW, series(times))

    def test_every_line_validated_before_any_scan(self):
        with patch.object(ProfileScan, "evaluate", side_effect=AssertionError):
            for source, replacement in [
                ("#5", "#4"), ("#5", "#05"), ("#5", "#٥"), ("+200.", "+149."),
                ("+200.", "+450."), ("+200.", "+0200."), ("+200.", "+200,"),
                ("S7 IW=2147483648", "S6 IW=2147483648"), ("2147483648", "4294967296"),
                ("S5 IW=0", "S5 IW=65536"), ("IW=1 ", "IW=01 "), ("IW=1 ", "IW=-1 "),
                ("berechnet=0", "berechnet=65536"), ("berechnet=1", "keine Ausgänge"),
                ("keine Ausgänge", "berechnet=0"), (" - 5 ", " - 4 "), (" - 5 ", " - 05 "),
                (" - 5 ", " abc 5 "), ("SENTINEL-MISCHLAUF 1", "SENTINEL-MISCHLAUF 2"),
                ("0000000000000001", "000000000000000G"), (RECEIPT[-64:], "0"*64),
            ]:
                with self.subTest(source=source, replacement=replacement), self.assertRaises(ValueError):
                    replay.replay(RAW, TEXT.replace(source, replacement).encode())
            for raw in [b"", b"\xff", b" " * 65537, (TEXT + "\n\n").encode(),
                        TEXT.replace("\n", "\r").encode(), TEXT.replace("\n", "\u2028").encode()]:
                with self.assertRaises(ValueError):
                    replay.replay(RAW, raw)
            for raw in (RAW.replace(b"S7.I31", b"S7.I30"), RAW.replace(b"S6.Q0", b"S5.Q15"),
                        RAW.replace(b'"master": 0', b'"master": 0,"master": 0'),
                        RAW.replace(b'{"address": 7', b'{"address": 8,"ident":23},{"address": 7')):
                with self.assertRaises(ValueError):
                    replay.replay(raw, TEXT.encode())

    def test_stop_after_success_or_interruption(self):
        for failure in (None, ScanError("Scan abgebrochen"), KeyboardInterrupt()):
            scan = ProfileScan(RAW)
            evaluate = scan.evaluate

            def interrupted(replies, *, now_ns):
                if now_ns and failure is not None:
                    self.assertEqual(scan.mode, "RUN")
                    raise failure
                return evaluate(replies, now_ns=now_ns)

            with patch.object(replay, "ProfileScan", return_value=scan), \
                    patch.object(scan, "evaluate", side_effect=interrupted):
                if failure is None:
                    replay.replay(RAW, TEXT.encode())
                else:
                    with self.assertRaises(type(failure)):
                        replay.replay(RAW, TEXT.encode())
            self.assertEqual(scan.mode, "STOP")
            with self.assertRaisesRegex(ValueError, "beendet"):
                scan.evaluate({}, now_ns=0)

    def test_cli_no_partial_report_wrong_files_or_symlinks(self):
        def invoke(path):
            out, err = StringIO(), StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                code = replay.main([str(PROFILE), str(path)])
            return code, out.getvalue(), err.getvalue()

        self.assertEqual(invoke(HISTORY)[0], 0)
        with TemporaryDirectory() as root:
            path = Path(root) / "verlauf"
            path.write_text(TEXT.replace("berechnet=32768", "berechnet=1"), encoding="utf-8")
            code, out, err = invoke(path)
            self.assertEqual((code, err), (3, ""))
            self.assertIn("Q0, Q15", out)
            for data in [b" ", b"x"*65537, path.read_bytes().replace(b"#5", b"#4")]:
                path.write_bytes(data)
                code, out, err = invoke(path)
                self.assertEqual((code, out), (1, ""))
                self.assertIn("abgelehnt", err)
            path.unlink()
            path.symlink_to(HISTORY)
            self.assertEqual(invoke(path)[:2], (1, ""))
            self.assertEqual(invoke(root)[:2], (1, ""))
