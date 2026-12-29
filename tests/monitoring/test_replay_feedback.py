"""Historische Eingangspegel sind keine Schaltbestätigung. Nur Datei- und Speicherdoppel."""

from contextlib import redirect_stderr, redirect_stdout
from hashlib import sha256
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from dp_profile import ProfileScan
import profile_map
import profile_replay as replay
from sentinel.projects.project_store import canonical_json
from runtime import ScanError
from sentinel.native.rust_scan import LIBRARY, RustScan
from tests.projects import test_graph_replay as graph
from tests.projects.test_profile_replay import EXAMPLES, HISTORY, PROFILE, RAW, series
from tests.monitoring.test_round_checksum import CHECKED, OPTION, copied, seal
from tests.profibus import test_shadow_service as service


FLAG = "--rueckmeldung"
PAIR = ("S5.Q15", "S7.I30")
CONTACT = EXAMPLES / "mischprofil.rueckmeldung.txt"


class Feedback(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.path = self.folder / "Kopie.txt"
        for name in ("dp_runner.open_bus", "dp_shadow._run", "sentinel.profibus.live_wire._pinned_port", "sentinel.profibus.shadow_lock.restart_lock",
                     "sentinel.projects.profile_console.ProfileStation.install"):
            guard = patch(name, side_effect=AssertionError(name))
            mock = guard.start()
            self.addCleanup(guard.stop)
            self.addCleanup(mock.assert_not_called)

    def cli(self, history, code, *options, profile=PROFILE, pair=PAIR):
        out, err = StringIO(), StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            try:
                status = replay.main([FLAG, *pair, *options, str(profile), str(history)])
            except SystemExit as exc:
                status = exc.code
        self.assertEqual(status, code, err.getvalue())
        if code in (1, 2):
            self.assertEqual(out.getvalue(), "")
            return err.getvalue()
        self.assertEqual(err.getvalue(), "")
        return out.getvalue()

    def test_independent_input_and_never_treat_calculated_high_as_command(self):
        report = self.cli(CONTACT, 4)
        self.assertIn("10 Ausgangswörter · 0 abweichend", report)
        self.assertIn("S5.Q15 Nullvorgabe im Prüfbetrieb: 00000", report)
        self.assertIn("S5.Q15 ST nachgerechnet: 00100 · Bericht: 00100", report)
        self.assertIn("S7.I30 Eingang laut Kopie (1 = aktiv): 01010", report)
        self.assertIn("Abweichung von Null: 2 von 5 Runden", report)
        self.assertIn("Runde 2 · Rundenstart +40.000000 ms", report)
        self.assertIn("kein Sende-, Verdrahtungs- oder AUS-Nachweis", report)
        self.assertNotIn("liest auch", report)
        clean = self.cli(CHECKED, 0, OPTION)
        self.assertIn("ST nachgerechnet: 00100", clean)
        self.assertIn("Abweichung von Null: 0 von 5 Runden", clean)
        self.assertNotIn("Erster aktiver", clean)
        self.assertEqual(replay.replay(RAW, CONTACT.read_bytes()).differences, 0)

    def test_bit31_shared_input_and_different_json_spacing(self):
        result = replay.replay(RAW + b" ", CHECKED.read_bytes(), feedback=("S5.Q15", "S7.I31"))
        self.assertFalse(result.summary.same_bytes)
        self.assertEqual((result.calculated, result.inputs, result.first_ns), ("00100", "00110", 90000000))
        self.assertIn("Zielprogramm liest auch S7.I31", result.report())
        same_station = replay.replay(RAW, CHECKED.read_bytes(), feedback=("S6.Q0", "S6.I0"))
        self.assertEqual((same_station.logged, same_station.inputs), ("01100", "01100"))
        self.assertEqual(same_station.first_ns, 40000000)

    def test_resealed_wrong_value_does_not_change_input_or_computation(self):
        for bad in (b"berechnet=32768", b"berechnet=1"):
            raw = HISTORY.read_bytes().replace(b"berechnet=0", bad, 1)
            self.path.write_bytes(seal(raw))
            text = self.cli(self.path, 3, pair=("S5.Q15", "S7.I31"))
            self.assertIn("1 abweichend", text)
            self.assertIn("Abweichung von Null: 2 von 5", text)
            self.assertIn("ST nachgerechnet: 00100 · Bericht: " +
                          ("10100" if bad.endswith(b"32768") else "00100"), text)
            self.assertIn("Eingang laut Kopie (1 = aktiv): 00110", text)

    def test_explicit_target_pair_before_scanning(self):
        with patch.object(ProfileScan, "evaluate", side_effect=AssertionError):
            for pair in (("S5.Q0", "S7.I30"), ("S7.Q0", "S7.I0"), ("S5.Q16", "S5.I0"),
                         ("S5.Q15", "S6.I16"), ("S5.Q15", "S7.I32"), ("S5.Q15", "S0.I0"),
                         ("S5.Q15", "S7.I03"), ("S5.I0", "S6.Q0"), ("S5.Q15", "S7.I١"),
                         ("S05.Q15", "S5.I0"), ("S5.Q15", "S7.I0\n"), ("Lampe", "Start")):
                with self.subTest(pair=pair):
                    self.assertIn("abgelehnt", self.cli(CONTACT, 1, pair=pair))
            for invalid in (False, [], (), (*PAIR, "S5.I0"), (1, None)):
                with self.assertRaises(ValueError):
                    replay.replay(RAW, CHECKED.read_bytes(), feedback=invalid)
            self.assertIn("nur einmal", self.cli(CONTACT, 2, FLAG, *PAIR))

    def test_checksum_plan_and_all_rounds_required(self):
        with patch.object(ProfileScan, "evaluate", side_effect=AssertionError):
            self.assertIn("V2", self.cli(HISTORY, 1))
            self.path.write_bytes(CONTACT.read_bytes().replace(b"1073741825", b"1"))
            self.assertIn("Rundenprüfsumme", self.cli(self.path, 1))
            self.path.write_bytes(seal(HISTORY.read_bytes().replace(b"#5", b"#4")))
            self.assertIn("Runde 5", self.cli(self.path, 1))
            self.path.write_bytes(seal(HISTORY.read_bytes().replace(b"+200.", b"+450.")))
            self.assertIn("Abstand", self.cli(self.path, 1))
            self.path.write_bytes(RAW.replace(b"S7.I31", b"S7.I30"))
            self.assertIn("Plan oder ST", self.cli(CONTACT, 1, profile=self.path))

    def test_one_round_address_zero_maximum_address_and_first_time_zero(self):
        raw = canonical_json(dict(format="sentinel-dp-shadow", version=1, master=1, stations=[
            dict(address=125, ident=23), dict(address=0, ident=21)], program="S125.Q0 := FALSE;"))
        digest = sha256(raw).hexdigest()
        text = ("#1 +0.000000 ms · S125 IW=65535 berechnet=0 · S0 IW=2147483648 keine Ausgänge\n"
                f"SENTINEL-MISCHLAUF 1 aaaaaaaaaaaaaaaa - 1 {digest} {digest}")
        result = replay.replay(raw, seal(text.encode()), feedback=("S125.Q0", "S0.I31"))
        self.assertEqual((result.inputs, result.calculated, result.first_ns), ("1", "0", 0))
        self.assertIn("Runde 1 · Rundenstart +0.000000 ms", result.report())

    def test_last_of_256_rounds_and_equal_timestamps(self):
        rows = series(["0.000000"] * 256).decode().splitlines()
        rows[-2] = rows[-2].replace("S6 IW=0", "S6 IW=32768")
        history = seal("\n".join(rows).encode()).replace(b"\n", b"\r\n")
        result = replay.replay(RAW, history, feedback=("S5.Q15", "S6.I15"))
        self.assertEqual(result.inputs, "0" * 255 + "1")
        self.assertIn("Runde 256 · Rundenstart +0.000000 ms", result.report())

    def test_failure_during_final_scan_and_missing_stop_suppress_report(self):
        evaluate = ProfileScan.evaluate

        def interrupted(scan, replies, *, now_ns, with_inputs):
            if now_ns == 200000000:
                raise ScanError("letzte Runde")
            return evaluate(scan, replies, now_ns=now_ns, with_inputs=with_inputs)

        scan = ProfileScan(RAW)
        with patch.object(replay, "ProfileScan", return_value=scan), patch.object(ProfileScan, "evaluate", interrupted):
            self.assertIn("letzte Runde", self.cli(CONTACT, 1))
        self.assertEqual(scan.mode, "STOP")
        with patch.object(ProfileScan, "stop", return_value=None):
            self.assertIn("STOP nach ST", self.cli(CONTACT, 1))

    def test_invalid_last_scan_suppresses_feedback_even_on_discrepancy(self):
        original = ProfileScan.evaluate
        changed = HISTORY.read_bytes().replace(b"berechnet=32768", b"berechnet=1")
        self.path.write_bytes(seal(changed))
        self.assertIn("1 abweichend", self.cli(self.path, 3))

        def shifted(scan, replies, *, now_ns, with_inputs):
            stamp = now_ns + int(now_ns == 200000000)
            return original(scan, replies, now_ns=stamp, with_inputs=with_inputs)

        with patch.object(ProfileScan, "evaluate", shifted):
            for path in (self.path, CONTACT, CHECKED):
                self.assertIn("Prozessabbild nicht bestätigt", self.cli(path, 1))
        with patch.object(ProfileScan, "stopped_at_zero", return_value=1):
            self.assertIn("STOP nicht bestätigt", self.cli(CONTACT, 1))

    def test_closed_or_missing_stdout_prevents_any_read(self):
        closed = StringIO()
        closed.close()
        for stream in (closed, None):
            err = StringIO()
            with (redirect_stdout(stream), redirect_stderr(err),
                  patch.object(replay, "read_regular_file", side_effect=AssertionError)):
                self.assertEqual(replay.main([FLAG, *PAIR, str(PROFILE), str(CONTACT)]), 1)
            self.assertIn("Standardausgabe nicht verfügbar", err.getvalue())

    def test_short_write_is_not_a_valid_report(self):
        class Short(StringIO):
            def write(self, text):
                return super().write(text.splitlines(keepends=True)[0])

        out, err = Short(), StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            self.assertEqual(replay.main([FLAG, *PAIR, str(PROFILE), str(CONTACT)]), 1)
        self.assertIn("Rundenprüfsumme", out.getvalue())
        self.assertIn("Bericht verwerfen", err.getvalue())

    def test_graph_packages_only_target_channels_and_bound_rows(self):
        for case, values in zip(graph.CASES, ("010100", "011010")):
            lang, source, preview, _ = case
            graph.write(self.folder, source, preview)
            raw = source.PROJECT.with_suffix(".verlauf.txt").read_bytes()
            mode = "--" + lang + "-paket"

            def run(code, q="S6.Q15"):
                return self.cli(self.path, code, mode, profile=self.folder, pair=(q, "S7.I31"))

            self.path.write_bytes(raw)
            self.assertIn("V2", run(1))
            self.path.write_bytes(seal(raw, package=True))
            self.assertIn("nicht beschrieben", run(1, "S5.Q0"))
            text = run(4)
            self.assertIn("ST nachgerechnet: " + values, text)
            self.assertIn("Eingang laut Kopie (1 = aktiv): 011100", text)
            self.assertIn("Lampe · S5.Q0 → S6.Q15 · Grafik/ST " + values, text)
            self.path.write_bytes(self.path.read_bytes().replace(b"GRAFIKPAKET 1", b"GRAFIKPAKET 2"))
            self.assertIn("Zielhashes", run(1))

    @unittest.skipUnless(LIBRARY.is_file(), "Optionalen Rust-Kern zuerst lokal bauen.")
    def test_graph_native_equivalence_and_no_retry_on_failure(self):
        for lang, pair in (("KOP", graph.kop.wide(16)), ("FUP", graph.fup.full())):
            files = (*pair, profile_map.graph_export_bytes(*pair, lang))
            pairs = [(0, 0), (0x7f000000, 65535 if lang == "KOP" else 65534)] * 128
            history = seal(graph.series(lang, files, pairs), package=True)
            channels = ("S6.Q15", "S7.I30")
            ref, _ = replay.replay_graph(lang, files, history, feedback=channels)
            self.assertEqual((ref.summary.differences, ref.calculated, ref.inputs), (0, "01"*128, "01"*128))
            backend = RustScan()
            actual, text = replay.replay_graph(lang, files, history, feedback=channels, rust_backend=backend)
            self.assertIn(f"{lang} Rust · ST Rust", text)
            self.assertEqual(actual, ref)
            with patch.object(backend, "_execute_flow", return_value=1) as bad, self.assertRaises(ScanError):
                replay.replay_graph(lang, files, history, feedback=channels, rust_backend=backend)
            bad.assert_called_once()


class MemoryRun(unittest.TestCase):
    def test_zero_commands_and_nonzero_input_even_when_calculation_changes(self):
        t = service.ServiceTests()
        self.addCleanup(t.doCleanups)
        t.setUp()
        raw = t.path.read_bytes()
        code, out, err, asks, opens = t.invoke(args=[OPTION, *service.ARGS])
        self.assertEqual((code, asks, opens, t.bus.dx), (0, 1, 1, 18), err)
        self.assertTrue(t.bus.closed)
        self.assertEqual(len(t.bus.dx_frames), 18)
        for frame in t.bus.dx_frames:
            if frame[0] == 0x68:
                self.assertEqual(frame[7:-2], bytes(2))
        result = replay.replay(raw, copied(out), feedback=("S2.Q0", "S1.I15"))
        self.assertEqual((result.calculated, result.logged, result.inputs), ("10", "10", "11"))
        self.assertEqual(result.summary.differences, 0)
        self.assertIn("Abweichung von Null: 2 von 2", result.report())
