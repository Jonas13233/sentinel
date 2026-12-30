"""Vollständige synthetische FDL-Folgen, kein Treiber und keine Wanduhr."""

from copy import deepcopy
from hashlib import sha256
import io
import json
from pathlib import Path
import unittest
from unittest.mock import patch

from sentinel.native.rust_scan import LIBRARY
from sentinel.profibus import memory_bus as bus


PROFILE = Path("examples/mischprofil.shadow.json")
SCRIPT = Path("examples/mischprofil.speicherbus.json")
EA = (Path("examples/zeitzaehler.json"), Path("examples/zeitzaehler.kanaele.json"))


def encode(doc):
    return json.dumps(doc).encode()


def expanded(count, delay=1):
    doc = json.loads(SCRIPT.read_bytes())
    rows = doc["pairs"]
    doc["rounds"] = count
    program = [deepcopy(row) for i in range(count) for row in rows[21 + 3*(i % 2):24 + 3*(i % 2)]]
    doc["pairs"] = rows[:21] + program + rows[-6:]
    for row in doc["pairs"]:
        row[1] = delay
    return doc


def changed(raw, offset, value):
    data = bytearray.fromhex(raw)
    data[offset] = value
    data[-2] = sum(data[4:-2]) % 256
    return data.hex()


class ScriptTests(unittest.TestCase):
    def test_strict_envelope_and_bytes(self):
        raw = PROFILE.read_bytes()
        doc = json.loads(SCRIPT.read_bytes())
        self.assertEqual(bus._script(encode(doc), raw)[0], 3)
        for key, value in (("rounds", False), ("rounds", 257), ("rounds", 0), ("version", True),
                           ("pairs", []), ("pairs", doc["pairs"] * 2), ("port", "x"),
                           ("format", "sentinel-dp-shadow"), ("profile_sha256", sha256(raw+b" ").hexdigest())):
            with self.subTest(key=key), self.assertRaises(ValueError):
                bus._script(encode({**doc, key: value}), raw)
        for row in (None, [], ["", 0, ""], ["", True, ""], ["", 1.0, ""], ["", 1000001, ""],
                    ["", 1, "E5"], ["", 1, "e5  "], ["", 1, "e"], ["", 1, "00"*18], ["", 1, 0]):
            with self.subTest(row=row), self.assertRaises(ValueError):
                bus._script(encode({**doc, "pairs": [row]}), raw)
        for bad in (b"", b"\xff", b" "*131073, b"["*2000, b'{"version":1,' + encode(doc)[1:]):
            with self.assertRaises(ValueError):
                bus._script(bad, raw)

    def test_only_one_complete_probe_option_before_any_read(self):
        option = ["--ea-probe", *map(str, EA)]
        for extra in (option[:-1], option * 2, ["--ea", *option[1:]]):
            with patch.object(bus.sys, "argv", ["memory_bus", str(PROFILE), str(SCRIPT), *extra]), \
                    patch.object(bus.sys, "stderr", io.StringIO()), patch.object(bus, "read_regular_file") as read:
                with self.assertRaises(SystemExit) as result:
                    bus.main()
                self.assertEqual(result.exception.code, 2)
                read.assert_not_called()

    def test_no_port_option_or_driver_fallback(self):
        with patch.object(bus.sys, "argv", ["memory_bus", str(PROFILE), str(SCRIPT), "--port", "x"]), \
                patch.object(bus.sys, "stderr", io.StringIO()), patch.object(bus, "read_regular_file") as read:
            with self.assertRaises(SystemExit) as exit_code:
                bus.main()
            self.assertEqual(exit_code.exception.code, 2)
            read.assert_not_called()
        with patch.object(bus, "RustScan", side_effect=ValueError("fehlt")), \
                patch.object(bus, "_MemoryLink") as link, self.assertRaisesRegex(ValueError, "fehlt"):
            bus.replay(PROFILE.read_bytes(), SCRIPT.read_bytes())
        link.assert_not_called()


@unittest.skipUnless(LIBRARY.is_file(), "Optionalen Rust-Kern zuerst lokal bauen.")
class FlowTests(unittest.TestCase):
    def setUp(self):
        for target in ("sentinel.profibus.live_wire._DiagnosticLink.__enter__",
                       "sentinel.profibus.live_wire.monotonic", "dp_shadow.monotonic_ns", "dp_shadow._pinned_port"):
            guard = patch(target, side_effect=AssertionError(target))
            mock = guard.start()
            self.addCleanup(guard.stop)
            self.addCleanup(mock.assert_not_called)
        self.profile = PROFILE.read_bytes()
        self.doc = json.loads(SCRIPT.read_bytes())

    def link(self, doc):
        scan = bus.ProfileScan(self.profile, rust_backend=bus.RustScan(force=True))
        rounds, pairs = bus._script(encode(doc), self.profile)
        return bus._MemoryLink(scan, pairs), rounds

    def rejected(self, doc, message="."):
        link, rounds = self.link(doc)
        with self.assertRaisesRegex(bus.WireError, message):
            link.replay(rounds)
        self.assertTrue(link._scan.stopped_at_zero(0))
        return link

    def test_cli_and_exact_trace(self):
        out = io.StringIO()
        with patch.object(bus.sys, "argv", ["memory_bus", str(PROFILE), str(SCRIPT)]), \
                patch.object(bus.sys, "stdout", out):
            self.assertEqual(bus.main(), 0)
        lines = out.getvalue().splitlines()
        self.assertIn("OFFLINE", lines[0])
        self.assertIn("36 Paare", lines[1])
        self.assertIn("48.000000 / 49.500000 / 51.000000", lines[4])
        self.assertEqual(lines[5:8], [
            "#1 +0.000000 ms · S5 IW=0 berechnet=32768 · S6 IW=1 berechnet=1 · S7 IW=2147483649 keine Ausgänge",
            "#2 +48.000000 ms · S5 IW=0 berechnet=0 · S6 IW=1 berechnet=0 · S7 IW=0 keine Ausgänge",
            "#3 +99.000000 ms · S5 IW=0 berechnet=0 · S6 IW=0 berechnet=1 · S7 IW=1 keine Ausgänge",
        ])
        self.assertIn("Kern-STOP · beide Abschlussrunden bestätigt", lines[-1])

    def test_boundaries_and_preliminary_images_ignored(self):
        for count in (1, 256):
            doc = expanded(count)
            doc["pairs"][17][2] = doc["pairs"][23][2]
            doc["pairs"][20][2], doc["pairs"][23][2] = doc["pairs"][23][2], doc["pairs"][20][2]
            report = bus.replay(self.profile, encode(doc))
            self.assertIn(f"{count} vollständige Scans", report)
            self.assertIn("#1 +0.000000 ms · S5 IW=0 berechnet=0 · S6 IW=1 berechnet=0", report)
            self.assertEqual("Kein auswertbarer" in report, count == 1)

    def test_ea_probe_at_round_limit(self):
        doc = expanded(256)
        expected = []
        for number in range(1, 257):
            s5, s6, s7 = doc["pairs"][21 + 3 * (number - 1):24 + 3 * (number - 1)]
            # S5.I0: gehaltene Impulse, Flanken bei 1/5/8; nach Reset bei 250/252/256.
            s5[2] = changed(s5[2], 7, int(number in (1, 2, 3, 5, 6, 8, 9, 10, 250, 252, 256)))
            s6[2] = changed(s6[2], 8, 0x80 if number == 10 else 0)  # S6.I15: Reset
            s7[2] = changed(s7[2], 10, 0x80)  # S7.I31: Start ab Runde 1

            # Drei Antworten à 1 µs + 10 ms Schutzzeit ergeben 30,003 ms pro Runde.
            ms, fraction = divmod((number - 1) * 30_003_000, 1_000_000)
            ctu = 8 if number in (8, 9, 256) else 0  # PV=3, S5.Q3
            ton = 32768 if number >= 35 else 0  # S6.Q15: #34 bei 990,099 ms, #35 bei 1020,102 ms
            expected.append(f"E/A #{number} +{ms}.{fraction:06d} ms · S5 Soll-QW={ctu} · S6 Soll-QW={ton} · S7 ohne Q")
        expected.append("E/A-STOP · alle berechneten Ausgänge 0.")

        script = encode(doc)
        base = bus.replay(self.profile, script).splitlines()
        lines = bus.replay(self.profile, script, ea_probe=EA).splitlines()
        self.assertEqual(lines[:len(base) - 1] + lines[-1:], base)
        probe = lines[len(base) - 1:-1]
        self.assertTrue(probe and probe[0].startswith("V2-ST-Original · getrennte Nebenrechnung"))
        self.assertEqual([line for line in probe if line.startswith(("E/A #", "E/A-STOP"))], expected)
        self.assertEqual(probe[-len(expected):], expected)

    def test_short_profile_requires_exact_end_and_matches_original(self):
        doc = deepcopy(self.doc)
        raw = encode({**json.loads(self.profile), "stations": [{"address": 5, "ident": 23}],
                      "program": "S5.Q0 := NOT S5.I0;"})
        doc["pairs"] = [row for row in doc["pairs"] if bytes.fromhex(row[0])[4] & 127 == 5
                        and row[0].startswith("68")]
        doc["profile_sha256"] = sha256(raw).hexdigest()
        self.assertIn("12 Paare", bus.replay(raw, encode(doc)))
        doc["pairs"].append(doc["pairs"][-1])
        with self.assertRaisesRegex(bus.WireError, "überzählige"):
            bus.replay(raw, encode(doc))

    def test_request_station_and_phase_binding(self):
        for index in (0, 3, 6, 7, 8, 15, 18, 21, 30, 35):
            doc = deepcopy(self.doc)
            doc["pairs"][index][0] = doc["pairs"][index-1][0]
            with self.subTest(index=index):
                self.rejected(doc, "Anfrage")
        self.doc["pairs"].pop()
        self.rejected(self.doc, "Paar 36 fehlt")

    def test_missing_and_corrupt_responses_in_each_phase(self):
        for index in (0, 4, 6, 7, 8, 11, 14, 17, 18, 23, 25, 30, 35):
            for bad in ("", "e5e5", "00"):
                doc = deepcopy(self.doc)
                doc["pairs"][index][2] = bad
                with self.subTest(index=index, bad=bad):
                    self.rejected(doc)
        for index, offset, value in ((0, 5, 134), (0, 13, 1), (0, 14, 0), (0, 8, 61),
                                     (8, 10, 4), (8, 12, 1), (14, 9, 2), (23, 6, 9), (24, 4, 1)):
            doc = deepcopy(self.doc)
            row = doc["pairs"][index]
            row[2] = changed(row[2], offset, value)
            with self.subTest(index=index, offset=offset):
                self.rejected(doc)

    def test_foreign_master_blocks_even_matching_shutdown_pairs(self):
        for offset, value in ((12, 1), (9, 128)):
            doc = deepcopy(self.doc)
            rows = doc["pairs"]
            # S5 bereit, dann S6 mit fremdem Master oder Master-Sperre.
            rows[11][2] = changed(rows[11][2], offset, value)
            rows[12:] = [rows[30], rows[33]]
            link = self.rejected(doc, "Fremde Masterbindung")
            self.assertEqual(link._serial.index, 12)
            self.assertTrue(link._contended)

    def test_bad_fcs_and_valid_but_wrong_width(self):
        row = self.doc["pairs"][23]
        row[2] = row[2][:-4] + "0016"
        self.rejected(self.doc)
        row[2] = changed(self.doc["pairs"][21][2], 5, 7)
        self.rejected(self.doc, "Data_Exchange")

    def test_exclusive_deadlines_and_first_failure(self):
        for index in (0, 6, 8, 35):
            doc = deepcopy(self.doc)
            doc["pairs"][index][1] = 54999
            self.assertIn("Kern-STOP", bus.replay(self.profile, encode(doc)))
            doc["pairs"][index][1] = 55000
            self.rejected(doc, "Antwortfenster")
        self.doc["pairs"][23][1] = 54999
        self.assertIn("Kern-STOP", bus.replay(self.profile, encode(self.doc)))
        self.doc["pairs"][23][1] = 55000
        self.rejected(self.doc, "Paar 24: Antwortfenster.*Abschluss")
        # Ab der ersten Bereitschaft: sieben vollständige Fenster in 299999 µs.
        setup = expanded(1, 32857)
        self.assertIn("Kern-STOP", bus.replay(self.profile, encode(setup)))
        setup["pairs"][14][1] += 1
        self.rejected(setup, "Keine Lauffreigabe.*Zeitgrenze")
        # Nur die DX-Paare verlängern. 2 + 64 Runden à 150 ms = 9,9 s.
        for count in (64, 65):
            doc = expanded(count, 40000)
            doc["pairs"][:15] = self.doc["pairs"][:15]
            if count == 64:
                self.assertIn("64 vollständige", bus.replay(self.profile, encode(doc)))
            else:
                self.rejected(doc, "Rechenrunde.*Zeitgrenze")

    def test_stop_and_rust_disagreement(self):
        with patch.object(bus, "RustDXInput", return_value=lambda *_: bytes(4)):
            self.rejected(self.doc, "nicht durch Rust bestätigt")
        with patch.object(bus, "RustSetup", return_value=None), self.assertRaises(ValueError):
            bus.replay(self.profile, encode(self.doc))
        link, count = self.link(self.doc)
        original = link._scan.evaluate

        def stop(*args, **kwargs):
            result = original(*args, **kwargs)
            link._scan.stop()
            return result

        with patch.object(link._scan, "evaluate", side_effect=stop), self.assertRaisesRegex(bus.WireError, "STOP"):
            link.replay(count)
        self.assertEqual(link._scan.mode, "STOP")
        with patch.object(bus.ProfileScan, "stopped_at_zero", return_value=False), \
                self.assertRaisesRegex(bus.WireError, "STOP"):
            bus.replay(self.profile, encode(self.doc))

    def test_probe_cli_single_round_and_unconfirmed_shutdown(self):
        argv = ["memory_bus", str(PROFILE), str(SCRIPT), "--ea-probe", *map(str, EA)]
        doc = expanded(1)
        for complete in (True, False):
            if not complete:
                doc["pairs"][-1][2] = ""
            with patch.object(bus.sys, "argv", argv), \
                    patch.object(bus, "read_regular_file", side_effect=[self.profile, encode(doc)]), \
                    patch.object(bus.sys, "stdout", io.StringIO()) as out, \
                    patch.object(bus.sys, "stderr", io.StringIO()) as err:
                self.assertEqual(bus.main(), 0 if complete else 1, err.getvalue())
            if complete:
                output = out.getvalue()
                self.assertIn("Kern Rust, E/A Rust", output)
                for path in EA:
                    self.assertIn(sha256(path.read_bytes()).hexdigest(), output)
                self.assertEqual(output.count("E/A #"), 1)
                self.assertIn("E/A #1 +0.000000 ms · S5 Soll-QW=0 · S6 Soll-QW=0 · S7 ohne Q", output)
                self.assertIn("E/A-STOP · alle berechneten Ausgänge 0.\nKern-STOP", output)
            else:
                self.assertEqual(out.getvalue(), "")
                self.assertIn("Abschluss-Nulltransfer nicht bestätigt", err.getvalue())

    def test_probe_rejects_pair_or_kernel_change_before_first_request(self):
        source, mapping = (p.read_bytes() for p in EA)
        wrong = json.loads(mapping)
        wrong["stations"].reverse()
        for files in ([source + b" ", mapping], [source, encode(wrong)],
                      [source, mapping, source, mapping + b" "]):
            with patch.object(bus.ShadowMapped, "_read", side_effect=[tuple(files[:2]), tuple(files[2:])]), \
                    patch.object(bus._Tape, "write") as send, self.assertRaises(bus.WireError):
                bus.replay(self.profile, encode(self.doc), ea_probe=EA)
            send.assert_not_called()
        for method in ("sentinel.native.rust_mapped.bind_routes", "sentinel.native.rust_scan.RustScan.compile_blocks"):
            with patch(method, return_value=None), patch.object(bus._Tape, "write") as send, \
                    self.assertRaises(bus.WireError):
                bus.replay(self.profile, encode(self.doc), ea_probe=EA)
            send.assert_not_called()

    def test_probe_failure_discards_even_completed_rows_and_stops_both_cores(self):
        for fault in ("observe", "late", "row", "ack"):
            doc = deepcopy(self.doc)
            if fault == "ack":
                doc["pairs"][-1][2] = ""
            observe, render = bus.ShadowMapped.observe, bus.report_lines
            probes = []

            def sample(probe, replies, number, stamp, inputs):
                probes.append(probe)
                result = observe(probe, replies, number, stamp, inputs)
                return False if fault == "observe" and number == 2 else result

            def report(rows):
                lines = render(rows)
                if fault == "late":
                    probes[0]._project.core.set_mode("STOP")
                if fault == "row":
                    probes[0]._samples.reverse()
                return lines

            with self.subTest(fault=fault), patch.object(bus.ShadowMapped, "observe", sample), \
                    patch.object(bus, "report_lines", report), patch.object(bus, "_MemoryLink", wraps=bus._MemoryLink) as link:
                with self.assertRaises(bus.WireError):
                    bus.replay(self.profile, encode(doc), ea_probe=EA)
                self.assertTrue(link.call_args.args[0].stopped_at_zero(0))
                self.assertEqual(len(probes), 2 if fault == "observe" else 3)
                self.assertTrue(probes[0]._reset())
                self.assertFalse(probes[0]._records)
                with self.assertRaises(ValueError):
                    probes[0].result()

    def test_no_partial_success_on_last_missing_ack(self):
        self.doc["pairs"][-1][2] = ""
        with patch.object(bus.sys, "argv", ["memory_bus", str(PROFILE), str(SCRIPT)]), \
                patch.object(bus, "read_regular_file", side_effect=[self.profile, encode(self.doc)]), \
                patch.object(bus.sys, "stdout", io.StringIO()) as out, \
                patch.object(bus.sys, "stderr", io.StringIO()) as err:
            self.assertEqual(bus.main(), 1)
        self.assertEqual(out.getvalue(), "")
        self.assertIn("Abschluss-Nulltransfer nicht bestätigt", err.getvalue())
