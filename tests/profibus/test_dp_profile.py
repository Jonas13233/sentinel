"""Nur JSON, synthetische Nutzdaten und der gemeinsame Scan-Kern."""

import io
import json
from pathlib import Path
import unittest
from unittest.mock import patch

import dp_profile as profile
import dp_runner
from sentinel.profibus import live_wire
from sentinel.projects import project_store
from runtime import Runtime, ScanError, ValidationError, compile_bench_program


def doc():
    # Öffentlich dokumentierte Prüftopologie, kein ausgelesener Bus.
    return dict(format="sentinel-dp-shadow", version=1, master=0,
                stations=[dict(address=a, ident=i) for a, i in ((1, 23), (2, 23), (3, 21))],
                program="S2.Q0 := S3.I0; S1.Q15 := S3.I31 AND S2.I15;")


def encode(**changes):
    return json.dumps({**doc(), **changes}).encode()


def data(high=0, switch=0):
    return {3: bytes([switch, 0, 0, high]), 1: b"\0\0", 2: b"\0\x80"}


class MixedProfileTests(unittest.TestCase):
    def setUp(self):
        for name in ("dp_runner.open_bus", "dp_runner.run", "sentinel.profibus.live_wire.Wire.__enter__"):
            guard = patch(name, side_effect=AssertionError(name))
            mock = guard.start()
            self.addCleanup(guard.stop)
            self.addCleanup(mock.assert_not_called)

    def test_full_scan_result_before_input_only_stations_are_filtered(self):
        for invalid in ({1: 0, 2: 0, 3: 1}, {1: 0, 2: 0}, {1: 0, 2: 0, 4: 0},
                        {1: 65536, 2: 0, 3: 0}, {1: 0, 2: -1, 3: 0}, {1: 0, 2: 0, 3: False},
                        {True: 0, 2: 0, 3: 0}, {1: 0, 2: 0, 3: 0, 4: 0}, None):
            scan = profile.ProfileScan(encode())
            scan.evaluate(data(128, 1), now_ns=0)
            with self.subTest(invalid=invalid), patch.object(scan._core, "scan", return_value=invalid):
                with self.assertRaisesRegex(ScanError, "Sollabbild"):
                    scan.evaluate(data(), now_ns=1, with_inputs=True)
            self.assertEqual(scan.mode, "STOP")
            self.assertFalse(any(q for _, _, q in scan._core.station_words()))
            with self.assertRaisesRegex(ValueError, "Prüflauf beendet"):
                scan.evaluate(data(), now_ns=2)

    def test_explicit_mixed_layout_agrees_with_bench_but_preserves_all_bytes(self):
        scan = profile.ProfileScan(encode())
        plan = scan.plan
        self.assertEqual(plan.master, live_wire._MASTER)
        self.assertEqual(plan.addresses, (1, 2, 3))
        for address, layout in plan.stations[1:]:
            self.assertEqual(layout.ident, live_wire._IDS[address])
            self.assertEqual(layout.config, live_wire._CFG[address])
        self.assertEqual(plan.zero_payloads(), {1: b"\0\0", 2: b"\0\0", 3: b""})
        self.assertEqual(scan.mode, "STOP")
        for tick, (upper, lower, q1, q2) in enumerate(((0, 0, 0, 0), (0, 1, 0, 1),
                                                    (128, 1, 32768, 1), (255, 2, 32768, 0),
                                                    (127, 0, 0, 0))):
            self.assertEqual(scan.evaluate(data(upper, lower), now_ns=tick), {1: q1, 2: q2})
            self.assertEqual(scan.mode, "RUN")
            self.assertEqual(plan.zero_payloads(), {1: b"\0\0", 2: b"\0\0", 3: b""})
        scan.stop()
        self.assertEqual(scan.mode, "STOP")
        with self.assertRaises(ValueError):
            scan.evaluate(data(), now_ns=5)

    def test_all_32_inputs_individually_in_physical_byte_order(self):
        program = " ".join(f"S{1 + bit // 16}.Q{bit % 16} := S3.I{bit};" for bit in range(32))
        scan = profile.ProfileScan(encode(program=program))
        for bit in range(32):
            frame = bytearray(4)
            frame[bit // 8] = 1 << (bit % 8)
            result = scan.evaluate({**data(), 3: bytes(frame)}, now_ns=bit)
            self.assertEqual(result, {1: (1 << bit) & 65535, 2: (1 << bit) >> 16})
        self.assertEqual(scan.evaluate({**data(), 3: b"\xff" * 4}, now_ns=32), {1: 65535, 2: 65535})

    def test_width_follows_ident_not_address_or_order(self):
        scan = profile.ProfileScan(encode(master=125, stations=[
            dict(address=0, ident=21), dict(address=2, ident=23)], program="S2.Q5 := S0.I22;"))
        self.assertEqual(scan.evaluate({0: b"\0\0\x40\0", 2: b"\0\0"}, now_ns=1), {2: 32})
        self.assertEqual(scan.plan.zero_payloads(), {0: b"", 2: b"\0\0"})

    def test_no_truncation_or_implicit_inputs_and_no_resume_on_invalid_sample(self):
        bad = [{}, {True: b"\0\0", 2: b"\0\0", 3: bytes(4)}, {**data(), 4: b""},
               {**data(), 2: bytes(4)}, {**data(), 3: bytes(2)}, {**data(), 3: bytes(5)},
               {**data(), 3: None}, {**data(), 1: 0}]
        for values in bad:
            with self.subTest(values=values):
                scan = profile.ProfileScan(encode())
                scan.evaluate(data(128, 1), now_ns=0)
                with self.assertRaises(ValueError):
                    scan.evaluate(values, now_ns=1)
                self.assertEqual(scan.mode, "STOP")
                with self.assertRaises(ValueError):
                    scan.evaluate(data(), now_ns=2)

    def test_clock_regression_ends_scan(self):
        scan = profile.ProfileScan(encode())
        scan.evaluate(data(), now_ns=1)
        with self.assertRaises(ScanError):
            scan.evaluate(data(), now_ns=0)
        self.assertEqual(scan.mode, "STOP")
        with self.assertRaises(ValueError):
            scan.evaluate(data(), now_ns=2)

    def test_strict_st_and_positions(self):
        for source in ("", "S3.Q0 := FALSE;", "S1.Q16 := TRUE;", "S1.Q0 := S3.I32;",
                       "S1.Q0 := S2.I16;", "S1.Q0 := S4.I0;", "S1.Q0 := TRUE; S1.Q0 := FALSE;",
                       "VAR x: BOOL; END_VAR S1.Q0 := x;", "S2.QW := S3.IW;"):
            with self.subTest(source=source), self.assertRaises(ValueError):
                profile.ProfileScan(encode(program=source))
        with self.assertRaises(ValidationError) as cm:
            profile.ProfileScan(encode(program="(* Test *)\nS3.Q0 := S1.I0;"))
        self.assertEqual(cm.exception.diagnostic["line"], 2)
        self.assertEqual(cm.exception.diagnostic["column"], 4)

    def test_network_conflicts_and_no_guessing(self):
        for master in (1, 2, 3, 126, -1, False, 0.0, "0", None):
            with self.subTest(master=master), self.assertRaises(ValueError):
                profile.ProfileScan(encode(master=master))
        for changes in (dict(address=3), dict(address=False), dict(address=126), dict(address=2.0),
                        dict(ident=23.0), dict(ident=22), dict(ident="0x0017"), dict(slots=[])):
            stations = doc()["stations"]
            stations[1].update(changes)
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                profile.ProfileScan(encode(stations=stations))
        stations = [dict(address=i, ident=23) for i in range(1, 34)]
        self.assertEqual(len(profile.ProfileScan(encode(stations=stations[:32],
                             program="S32.Q0 := TRUE;")).plan.stations), 32)
        for invalid in (stations, [], None, [None]):
            with self.assertRaises(ValueError):
                profile.ProfileScan(encode(stations=invalid, program="S1.Q0 := TRUE;"))

    def test_envelope_and_limits(self):
        raw = encode().ljust(profile.MAX_BYTES)
        profile.ProfileScan(raw)
        for bad in (b"", raw + b" ", b"\xff", b"[]", b"[" * 1200 + b"]" * 1200,
                    encode(format="sentinel-dp-plan"), encode(version=True), encode(extra=1),
                    encode(program="(* \ud800 *) S1.Q0 := TRUE;"),
                    encode().replace(b'"master": 0', b'"master": 2, "master": 0'),
                    encode().replace(b'"ident": 23', b'"ident": 23, "ident": 23')):
            with self.subTest(prefix=bad[:60]), self.assertRaises(ValueError):
                profile.ProfileScan(bad)

    def test_other_execution_profiles_do_not_accept_new_widths_or_files(self):
        for decoder in (dp_runner.decode_project, project_store.decode_project):
            with self.assertRaises(ValueError):
                decoder(encode())
        with self.assertRaises(ValueError):
            Runtime([1, 2, 3])
        core = Runtime([1, 3])
        with self.assertRaises(ValueError):
            core.set_program("S1.Q0 := S3.I31;")
        with self.assertRaises(ScanError):
            core.scan({1: 0, 3: 65536})
        with self.assertRaises(ValueError):
            compile_bench_program("S2.Q0 := S3.I31;")

    def test_command_line_example_and_invalid_reply(self):
        raw = (Path(__file__).resolve().parents[2] / "examples/mischprofil.shadow.json").read_bytes()
        text = profile.check(raw, ["S7:01000080", "S5:0000", "S6:0100"])
        self.assertIn("berechnet=32768", text)
        self.assertIn("berechnet=1\n", text)
        self.assertIn("keine Ausgänge", text)
        self.assertIn("WARNUNG", profile.check(encode(program="S1.Q2 := NOT S3.I31;"), []))
        for args in (["S5:0000"], ["S7:00000000", "S6:0000", "S5:0000", "S05:0000"],
                     ["S7:0000", "S5:0000", "S6:0000"], ["S7:1234 ZZ"]):
            stdin, stdout, stderr = io.TextIOWrapper(io.BytesIO(raw)), io.StringIO(), io.StringIO()
            with (stdin, patch.object(profile.sys, "stdin", stdin), patch.object(profile.sys, "stdout", stdout),
                  patch.object(profile.sys, "stderr", stderr), patch.object(profile.sys, "argv", ["profile", *args])):
                self.assertEqual(profile.main(), 1)
            self.assertEqual(stdout.getvalue(), "")
            self.assertIn("abgelehnt", stderr.getvalue())
