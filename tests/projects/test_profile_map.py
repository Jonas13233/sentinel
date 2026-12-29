"""V2-Quelle und Mischplan über den realen Parser zur lokalen STOP-Konsole."""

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

from dp_profile import ProfileScan
from sentinel.projects.profile_console import ProfileStation, _command
import profile_map as pm
from sentinel.projects.project_store import decode_project


EXAMPLES = (Path(__file__).resolve().parents[2] / "examples")
PROJECT = EXAMPLES / "symbolik.json"
CHANNELS = EXAMPLES / "mischprofil.kanaele.json"


def encoded(doc):
    return json.dumps(doc, separators=(",", ":")).encode()


class ProfileMapTests(unittest.TestCase):
    def setUp(self):
        self.source = PROJECT.read_bytes()
        self.mapping = CHANNELS.read_bytes()
        self.doc = json.loads(self.mapping)
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.output = self.folder / "mischprofil.shadow.json"

    def invoke(self, *args, source=PROJECT, mapping=CHANNELS):
        out, err = StringIO(), StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = pm.main([str(source), str(mapping), *args])
        return code, out.getvalue(), err.getvalue()

    def tagged(self, source, **changes):
        return encoded({**self.doc, "project_sha256": sha256(source).hexdigest(), **changes})

    def test_export_and_existing_console_probe_no_implicit_install(self):
        code, report, err = self.invoke()
        self.assertEqual(code, 0, err)
        self.assertFalse(self.output.exists())
        self.assertIn("Start: S5.I0 → S7.I31", report)
        self.assertIn("Lampe: S5.Q0 → S6.Q15", report)
        review = report.splitlines()[-1].split(": ")[1]
        station = ProfileStation()
        self.assertEqual(self.invoke("--export", str(self.folder), review)[0], 0)
        self.assertIsNone(station.installed)
        self.assertEqual(stat.S_IMODE(self.output.stat().st_mode), 0o600)
        raw = self.output.read_bytes()
        self.assertIn("Zieldatei SHA-256: " + sha256(raw).hexdigest(), report)
        self.assertEqual(json.loads(raw), {
            "format": "sentinel-dp-shadow", "version": 1, "master": 0,
            "stations": self.doc["stations"], "program": "S6.Q15 := S7.I31;\n"})
        offer = station.prepare(self.output)
        self.assertIsNone(station.installed)
        job = station.install(offer["confirmation"])
        self.assertEqual((job.source, job.target), (raw, raw))
        self.output.write_bytes(b"{}")
        for sample, value in (("00000000", 0), ("00000080", 32768), ("00000000", 0)):
            text = _command(station, f"probe {job.installation} S5:0000 S6:0000 S7:{sample}")
            self.assertIn("STOP · RAM-Stand", text)
            self.assertIn(f"S6 · 0x0017 · E/A 2/2 Byte · Eingang=00 00 · berechnet={value}", text)
        self.assertEqual(station.installed, job)

    def test_stale_review_and_exact_source_binding(self):
        raw, _, review = pm.preview(self.source, self.mapping)
        other = self.source + b" "
        with self.assertRaisesRegex(ValueError, "Projektdatei"):
            pm.preview(other, self.mapping)
        for source, mapping in ((other, self.tagged(other)), (self.source, self.mapping+b" "),
                                (self.source, encoded({**self.doc, "master": 9})),
                                (self.source, encoded({**self.doc, "stations": self.doc["stations"][::-1]}))):
            project, channels = self.folder / "p", self.folder / "k"
            project.write_bytes(source)
            channels.write_bytes(mapping)
            code, out, err = self.invoke("--export", str(self.folder), review, source=project, mapping=channels)
            self.assertEqual((code, out, self.output.exists()), (1, "", False))
            self.assertIn("Prüfsumme", err)
        self.assertEqual(pm.preview(other, self.tagged(other))[0], raw)

    def test_new_target_only_no_links_and_no_empty_directory(self):
        review = pm.preview(self.source, self.mapping)[2]
        self.assertEqual(self.invoke("--export", "", review)[0], 1)
        link = self.folder / "link"
        link.symlink_to(self.folder)
        self.assertEqual(self.invoke("--export", str(link), review)[0], 1)
        self.assertEqual(self.invoke(source=link)[0], 1)
        self.assertFalse(self.output.exists())
        self.output.write_bytes(b"fremd")
        self.assertEqual(self.invoke("--export", str(self.folder), review)[0], 1)
        self.assertEqual(self.output.read_bytes(), b"fremd")
        self.assertEqual(set(self.folder.iterdir()), {link, self.output})

    def test_private_export_without_visible_temporary_file(self):
        raw, _, review = pm.preview(self.source, self.mapping)
        self.folder.chmod(0o770)
        code, _, err = self.invoke("--export", str(self.folder), review)
        self.assertEqual((code, list(self.folder.iterdir())), (1, []))
        self.assertIn("0700", err)
        self.folder.chmod(0o700)
        sync = os.fsync
        states = []

        def verify(fd):
            info = os.fstat(fd)
            if stat.S_ISREG(info.st_mode):
                self.assertEqual(info.st_nlink, 0)
                self.assertEqual(os.pread(fd, len(raw) + 1, 0), raw)
            states.append(list(self.folder.iterdir()))
            sync(fd)

        with patch.object(os, "fsync", verify):
            self.assertEqual(self.invoke("--export", str(self.folder), review)[0], 0)
        self.assertEqual(states, [[], [self.output]])
        self.assertEqual(self.output.read_bytes(), raw)

    def test_changed_bytes_before_link_rejected(self):
        review = pm.preview(self.source, self.mapping)[2]
        with patch.object(os, "fsync", lambda fd: os.pwrite(fd, b"?", 0)):
            code, out, err = self.invoke("--export", str(self.folder), review)
        self.assertEqual((code, list(self.folder.iterdir())), (1, []))
        self.assertNotIn("neu angelegt", out)
        self.assertIn("Dateiinhalt", err)

    def test_uncertain_publication_preserves_complete_result(self):
        raw, _, review = pm.preview(self.source, self.mapping)
        with patch.object(os, "fsync", side_effect=[None, OSError("intern")]):
            code, out, err = self.invoke("--export", str(self.folder), review)
        self.assertEqual((code, self.output.read_bytes()), (1, raw))
        self.assertNotIn("neu angelegt", out)
        self.assertIn("Dauerhaftigkeit nicht bestätigt", err)
        self.assertNotIn("intern", err)

    def test_invalid_assignments(self):
        i, q = self.doc["links"]
        for change in (dict(address=8), dict(address=True), dict(bit=32), dict(bit=-1),
                       dict(address=6, bit=16), dict(bit=1.0), dict(bit=False), dict(bit="0"),
                       dict(symbol="start"), dict(symbol="undefiniert"), dict(port="Q", address=5, bit=1),
                       dict(port="IW"), dict(stationId=1)):
            with self.subTest(change=change), self.assertRaises(ValueError):
                pm.preview(self.source, self.tagged(self.source, links=[{**i, **change}, q]))
        for links in ([i], [q], [i, i, q], [i, {**q, "bit": 16}], [i, {**q, "address": 7}]):
            with self.subTest(links=links), self.assertRaises(ValueError):
                pm.preview(self.source, self.tagged(self.source, links=links))

    def test_no_implicit_links_aliases_or_multiple_writers(self):
        doc = json.loads(self.source)
        doc["symbols"].append(dict(name="Zwei", address=5, port="I", bit=1))
        i, q = self.doc["links"]
        for st, extra in (("Lampe := Start;", [{**i, "symbol": "Zwei", "bit": 0}]),
                          ("Lampe := Start OR Zwei;", [{**i, "symbol": "Zwei"}]),
                          ("Lampe := Start OR S5.I1;", []), ("Lampe := Start OR S5.I3;", []),
                          ("Lampe := Start; S5.Q0 := TRUE;", [])):
            source = encoded({**doc, "program": st})
            with self.subTest(st=st), self.assertRaises(ValueError):
                pm.preview(source, self.tagged(source, links=[i, q, *extra]))

    def test_input_and_target_compilers_must_agree(self):
        raw = pm.preview(self.source, self.mapping)[0]
        for change in (dict(master=9), dict(stations=self.doc["stations"][::-1]),
                       dict(program="S6.Q15 := NOT S7.I31;"), dict(program="S6.Q14 := S7.I31;")):
            other = ProfileScan(encoded({**json.loads(raw), **change}))
            with patch.object(pm.profile, "ProfileScan", return_value=other), self.assertRaisesRegex(ValueError, "weicht"):
                pm.preview(self.source, self.mapping)

    def test_source_language_and_file_boundaries(self):
        source = self.source.ljust(65536)
        pm.preview(source, self.tagged(source).ljust(65536))
        for bad in (b"", b"\xff", self.source.ljust(65537), self.source.replace(b'"version"', b'"version":2,"version"'),
                    encoded(dict(version=1, addresses=[5], program="S5.Q0 := S5.I0;")),
                    encoded({**json.loads(self.source), "program": "Lampe := Start; (*\ud800*)"}),
                    (EXAMPLES / "zeitzaehler.json").read_bytes(), (EXAMPLES / "kontaktplan.json").read_bytes()):
            with self.assertRaises(ValueError):
                pm.preview(bad, self.tagged(bad))
        for bad in (b"", b"\xff", self.mapping.ljust(65537), self.mapping.replace(b'"master"', b'"master":0,"master"'),
                    self.tagged(self.source, master=7), self.tagged(self.source, version=True),
                    self.tagged(self.source, program=""), (EXAMPLES / "et200l-runner.map.json").read_bytes()):
            with self.assertRaises(ValueError):
                pm.preview(self.source, bad)

    def test_plan_order_master_and_input_zero_warning(self):
        source = encoded({**json.loads(self.source), "program": "Lampe := NOT Start;"})
        stations = [*self.doc["stations"][::-1], *[dict(address=a, ident=23) for a in range(10, 39)]]
        raw, report, _ = pm.preview(source, self.tagged(source, master=125, stations=stations))
        self.assertIn("WARNUNG", report)
        self.assertIn("nur Offline-Prüfung", report)
        self.assertEqual(json.loads(raw)["stations"], stations)
        with self.assertRaises(ValueError):
            pm.preview(source, self.tagged(source, stations=stations + [dict(address=39, ident=23)]))

    def test_distinct_writers_across_stations_through_console(self):
        doc = json.loads(self.source)
        doc["program"] = "Lampe := Start; Ruhe := NOT Start; Kopie := Start;"
        for bit, name in enumerate(("Ruhe", "Kopie"), 1):
            doc["symbols"].append(dict(name=name, address=5, port="Q", bit=bit))
        source = encoded(doc)
        self.doc["links"].extend([dict(symbol="Kopie", address=6, port="Q", bit=0),
                                  dict(symbol="Ruhe", address=5, port="Q", bit=15)])
        mapping = self.tagged(source)
        project, channels = self.folder / "projekt.json", self.folder / "kanaele.json"
        project.write_bytes(source)
        channels.write_bytes(mapping)
        _, report, review = pm.preview(source, mapping)
        self.assertIn("WARNUNG", report)
        code, _, err = self.invoke("--export", str(self.folder), review, source=project, mapping=channels)
        self.assertEqual(code, 0, err)
        station = ProfileStation()
        job = station.install(station.prepare(self.output)["confirmation"])
        self.assertEqual(json.loads(job.target)["program"],
                         "S6.Q15 := S7.I31;\nS5.Q15 := NOT S7.I31;\nS6.Q0 := S7.I31;\n")
        scan = ProfileScan(job.source)
        for time, (bit, pair) in enumerate(((0, (32768, 0)), (1, (0, 32769)), (0, (32768, 0)))):
            replies = {5: bytes(2), 6: bytes(2), 7: (bit << 31).to_bytes(4, "little")}
            self.assertEqual(scan.evaluate(replies, now_ns=time), {5: pair[0], 6: pair[1]})
        scan.stop()
        self.assertEqual(scan.mode, "STOP")

    def test_expression_grouping_and_upper_bits_on_distinct_stations(self):
        doc = json.loads(self.source)
        doc["program"] = "Lampe := NOT (Start OR B) XOR (C AND NOT Start);"
        links = self.doc["links"]
        for bit, symbol in enumerate(("B", "C"), 1):
            doc["symbols"].append(dict(name=symbol, address=5, port="I", bit=bit))
            links.append(dict(symbol=symbol, address=bit+4, port="I", bit=15))
        source = encoded(doc)
        target = ProfileScan(pm.preview(source, self.tagged(source))[0])
        sim = decode_project(source)
        sim.set_mode("RUN")
        for mask in range(8):
            inputs = {5: ((mask & 2) << 14).to_bytes(2, "little"), 6: ((mask & 4) << 13).to_bytes(2, "little"),
                      7: ((mask & 1) << 31).to_bytes(4, "little")}
            expected = sim.scan({5: mask}, now_ns=mask)[5] << 15
            self.assertEqual(target.evaluate(inputs, now_ns=mask), {5: 0, 6: expected})
        target.stop()
        self.assertEqual(target.mode, "STOP")
        self.assertEqual(target.plan.zero_payloads(), {5: bytes(2), 6: bytes(2), 7: b""})
