"""Mischprofil-Typabgleich: nur gespeicherte Zeilen und Speicher-Doubles."""

from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from sentinel.profibus.dp_diagnosis import Diagnosis, RustDiagnosis, UNBOUND, WATCHDOG, OTHER, standard
import dp_identify as cli
import dp_shadow
from sentinel.profibus.live_wire import WireError
from sentinel.native.rust_scan import LIBRARY
from tests.profibus.test_dp_profile import encode
from tests.profibus import test_dp_identify as fixture


EXAMPLES = (Path(__file__).resolve().parents[2] / "examples")
PROFILE = EXAMPLES / "mischprofil.shadow.json"
RECORD = EXAMPLES / "mischprofil.typabgleich.txt"


def invoke(entry, *options):
    out, err = StringIO(), StringIO()
    with (redirect_stdout(out), redirect_stderr(err),
          patch.object(entry, "_pinned_port", side_effect=AssertionError),
          patch("builtins.input", side_effect=AssertionError)):
        try:
            code = entry.main([str(PROFILE), *map(str, options)])
        except SystemExit as exc:
            code = exc.code
    return code, out.getvalue(), err.getvalue()


class DiagnosisTest(unittest.TestCase):
    def test_strict_states_and_ident_numbers(self):
        for status in ("000400", "000500", "020400", "020500"):
            self.assertEqual(standard(bytes.fromhex(status+"FF1234"), 2).phase(), UNBOUND)
        self.assertEqual(standard(bytes.fromhex("000C00021234"), 2), Diagnosis(0x1234, 2, 0, 12, 0))
        self.assertEqual(standard(bytes.fromhex("000C00021234"), 2).phase(), WATCHDOG)
        for status in ("000C00FF", "00040002", "000D0002", "000C0102", "040400FF", "080400FF"):
            self.assertEqual(standard(bytes.fromhex(status+"1234"), 2).phase(), OTHER)
        for invalid in ("", "000400FF00", "000400FF000000", "000400FF0000", "000400FFFFFF",
                        "000000FF1234", "800400FF1234", "000400001234"):
            with self.assertRaises(WireError):
                standard(bytes.fromhex(invalid), 2)
        for master in (False, 1.0, -1, 126, 2**32):
            with self.assertRaises(WireError):
                standard(bytes.fromhex("000400FF1234"), master)

    def test_historical_sample_no_port_and_no_new_receipt(self):
        code, out, err = invoke(cli, "--replay", RECORD)
        self.assertEqual((code, err), (1, ""))
        self.assertIn("Historische Kopie", out)
        self.assertIn("Profildatei: gleich", out)
        self.assertIn("Status=04 04 00", out)
        self.assertIn("Identnummer in beiden Antwortfenstern passend", out)
        self.assertIn("Abweichende Identnummer", out)
        self.assertIn("Nur eine passende Beobachtung", out)
        self.assertNotIn("SENTINEL-MISCHDIAG", out)
        for opts in (("--port", "/synthetic"), ("--replay", RECORD)):
            self.assertEqual(invoke(cli, "--replay", RECORD, *opts)[0], 2)

    def test_binding_and_all_or_nothing(self):
        raw, line = PROFILE.read_bytes(), RECORD.read_bytes()
        same, rows = cli.replay(raw, line)
        self.assertTrue(same)
        self.assertEqual([r.matches() for r in rows], [True, False, False])
        self.assertEqual(cli.replay(b" " + raw, line.rstrip() + b"\r\n"), (False, rows))
        self.assertEqual(cli.replay(raw, line.rstrip()), (True, rows))
        for field in ("master", "program", "stations"):
            project = json.loads(raw)
            if field == "master":
                project[field] = 9
            elif field == "program":
                project[field] += " "
            else:
                project[field].reverse()
            with self.assertRaisesRegex(ValueError, "Plan oder ST"):
                cli.replay(json.dumps(project).encode(), line)
        with TemporaryDirectory() as tmp:
            file = Path(tmp) / "record"
            for bad in (b"", line+b"\n", line+b"x"*1201, b"\xff", line.replace(b" 1 ", b" 2 "),
                        line.replace(line.split()[2], b"A"*64), line.replace(b"S7=", b"S07="),
                        line.replace(b"S6=", b"S5="), line.replace(b"-/", b"-/-/"), line[:-5],
                        *(line.replace(b"-/000400FF0015", b"-/"+v) for v in (
                            b"000400ff0015", b"800400FF0015", b"000400090015", b"000000FF0015",
                            b"000400FF0000", b"000400FFFFFF"))):
                file.write_bytes(bad)
                code, out, err = invoke(cli, "--replay", file)
                self.assertEqual(code, 1, bad[:32])
                self.assertNotIn("Status=", out)
                self.assertNotIn("SENTINEL-MISCHDIAG", out)
                self.assertTrue(err)
            file.write_bytes(line.replace(b"S6=000400FF0015/000400FF0015", b"S6=000400FF0017/000400FF0017")
                             .replace(b"S7=-/", b"S7=000400FF0015/"))
            self.assertEqual(invoke(cli, "--replay", file)[0], 0)  # Kein Authentizitäts- oder Statusbeleg.

    def test_missing_symbol_or_library_never_falls_back_when_requested(self):
        for opts in ({"return_value": object()}, {"side_effect": OSError}):
            with patch("ctypes.CDLL", **opts):
                for entry in (cli, dp_shadow):
                    code, out, err = invoke(entry, "--rust-diagnosis")
                    self.assertEqual(code, 1)
                    self.assertIn("neu bauen", err)
                    self.assertNotIn("Status=", out)
                    self.assertEqual(invoke(entry)[0], 0)


@unittest.skipUnless(LIBRARY.is_file(), "Optionalen Rust-Kern zuerst lokal bauen.")
class RustDiagnosisTest(unittest.TestCase):
    def test_all_ids_and_status_pairs_including_foreign_master(self):
        native = RustDiagnosis()
        for value in range(65536):
            word = value.to_bytes(2, "big")
            for raw in (b"\x00\x04\x00\xff"+word, word+b"\x00\xff\x00\x17", word+b"\x00\x7d\x00\x15"):
                try:
                    ref = standard(raw, 125)
                except WireError:
                    expected = None
                else:
                    expected = ref.ident, ref.phase()
                self.assertEqual(native(raw, 125), expected)
        for owner in range(256):
            for extra in range(256):
                raw = bytes([0, 12, extra, owner, 0, 23])
                expected = (23, WATCHDOG if not extra and owner == 0 else OTHER) if owner in (0, 255) else None
                self.assertEqual(native(raw, 0), expected)
        for raw in (b"", bytes(7), bytearray(6), None):
            self.assertIsNone(native(raw, 0))
        for master in (-1, 126, 2**32, False):
            self.assertIsNone(native(b"\x00\x04\x00\xff\x00\x17", master))

    def test_all_station_counts_and_late_native_failure(self):
        native = RustDiagnosis()
        for count in range(1, 33):
            stations = [{"address": i, "ident": 23} for i in range(count)]
            raw = encode(master=125, stations=stations, program="(* Größe *) S0.Q0 := S0.I0;")
            d = Diagnosis(23, 255, 0, 4, 0)
            rows = tuple(cli.Observation(i, 23, (d, d)) for i in range(count))
            line = cli._comparison_line(raw, rows).encode()
            self.assertEqual(cli.replay(raw, line, native), (True, rows))
        with patch.object(RustDiagnosis, "__call__", side_effect=[(23, OTHER), (23, UNBOUND),
                                                                 (21, UNBOUND), (21, UNBOUND), None]):
            code, out, err = invoke(cli, "--replay", RECORD, "--rust-diagnosis")
            self.assertEqual(code, 1)
            self.assertIn("S7: Rust-Gegenprüfung", err)
            self.assertNotIn("Status=", out)

    def test_two_windows_on_memory_transport_unchanged(self):
        t = fixture.IdentifyTests()
        t.setUp()
        self.addCleanup(t.doCleanups)
        options = dict(tty=True, answer="DIAGNOSE M0 S1 S2 S3 11223344")
        args = ["--port", "/fake"]
        a = t.invoke(args, **options)
        t.medium = fixture.Medium()
        b = t.invoke(args+["--rust-diagnosis"], **options)
        self.assertEqual(a[0], 0)
        self.assertEqual((a[0], *a[2:]), (b[0], *b[2:]))
        self.assertEqual(a[1].splitlines()[-1], b[1].splitlines()[-1])
        self.assertEqual(t.medium.sent, [(1, 0), (2, 0), (3, 0)] * 2)
        self.assertEqual(invoke(cli, "--rust-diagnosis", "--replay", RECORD)[0], 1)
