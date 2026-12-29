"""KOP-Quellplan und explizit belegtes Prüfprofil. Keine Geräte oder Dienste."""

from contextlib import redirect_stderr, redirect_stdout
from hashlib import sha256
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from dp_profile import ProfileScan
import profile_map as pm
from sentinel.projects.profile_console import ProfileStation, _command
from sentinel.projects.project_store import canonical_json, decode_project
from runtime import Runtime, ScanError
from sentinel.native.rust_scan import LIBRARY, RustScan
from tests.languages.test_flow import contact, project, rung, section


EXAMPLES = (Path(__file__).resolve().parents[2] / "examples")
PROJECT = EXAMPLES / "kontaktplan.json"
CHANNELS = EXAMPLES / "kontaktplan.kanaele.json"
REVIEW = "2c41829a5dabd24666f418494f7489050e6b42e7357aa0bc8b036b0595957290"
TARGET = "S6.Q15 := S7.I31 AND (S5.I0 OR S7.I16) AND NOT S6.I15;\n"


def tagged(source, **changes):
    doc = json.loads(CHANNELS.read_bytes())
    return canonical_json({**doc, "project_sha256": sha256(source).hexdigest(), **changes})


def make_plan(n, rungs):
    draft = project("KOP", rungs=rungs)
    symbols, links = draft["symbols"], []
    for port, count in (("I", n), ("Q", len(rungs))):
        for bit in range(count):
            name = f"Signal{port}{bit}"
            symbols.append(dict(name=name, address=5, port=port, bit=bit))
            links.append(dict(symbol=name, address=7 if port == "I" else 6,
                              port=port, bit=(31 if port == "I" else 15) - bit))
    source = canonical_json(dict(version=3, **draft))
    return source, tagged(source, links=links)


def boundary(n):
    return make_plan(n, [rung(0, section([contact(i) for i in range(8)]),
                              section([contact(i, True) for i in range(8, n)]))])


def wide(count):
    # Gleiche acht Signale, bis zu 16 Netzwerke mit je 64 Kontakten.
    paths = [[contact(i, i == branch) for i in range(8)] for branch in range(8)]
    return make_plan(8, [rung(bit, section(*paths)) for bit in range(count)])


class KopMap(unittest.TestCase):
    def setUp(self):
        self.source, self.channels = PROJECT.read_bytes(), CHANNELS.read_bytes()
        self.doc = json.loads(self.channels)
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.output = self.folder / "mischprofil.shadow.json"

    def invoke(self, *args, source=PROJECT, mapping=CHANNELS):
        out, err = StringIO(), StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = pm.main(["--kop", str(source), str(mapping), *args])
        return code, out.getvalue(), err.getvalue()

    def test_example_all_images_export_and_explicit_console_probe(self):
        with patch("sentinel.native.rust_fdl.ctypes.CDLL", side_effect=AssertionError):
            code, out, err = self.invoke()
        self.assertEqual((code, err, self.output.exists()), (0, "", False))
        self.assertIn("Maskenbits ab Bit 0: Start, Freigabe, Hand, Sperre", out)
        self.assertIn("KOP V3 · 16 von 16 Eingangsbildern gleich", out)
        self.assertIn("Lampe: EIN in 3 von 16 Bildern", out)
        self.assertIn(TARGET, out)
        self.assertTrue(out.endswith("Prüfsumme für Export: " + REVIEW + "\n"))
        for i in range(16):
            expected = "Lampe" if i in (3, 5, 7) else "–"
            self.assertIn(f"Maske {i} · EIN: {expected}\n", out)
        station = ProfileStation()
        self.assertEqual(self.invoke("--export", str(self.folder), REVIEW)[0], 0)
        self.assertIsNone(station.installed)
        raw = self.output.read_bytes()
        self.assertEqual(json.loads(raw)["program"], TARGET)
        self.assertEqual(self.output.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.invoke("--export", str(self.folder), REVIEW)[0], 1)
        self.assertEqual(self.output.read_bytes(), raw)
        offer = station.prepare(self.output)
        self.assertIsNone(station.installed)
        job = station.install(offer["confirmation"])
        for i in range(16):
            s5, s6 = ("0100" if i & 2 else "0000"), ("0080" if i & 8 else "0000")
            s7 = "0000" + ("01" if i & 4 else "00") + ("80" if i & 1 else "00")
            result = _command(station, f"probe {job.installation} S5:{s5} S6:{s6} S7:{s7}")
            value = 32768 if i in (3, 5, 7) else 0
            self.assertIn("STOP · RAM-Stand", result)
            self.assertIn(f"S6 · 0x0017 · E/A 2/2 Byte · Eingang=00 {s6[2:]} · berechnet={value}", result)

    def test_v2_and_graph_boundaries_unchanged(self):
        for func in (pm.preview, pm.export_bytes):
            with self.assertRaisesRegex(ValueError, "Version 2"):
                func(self.source, self.channels)
        with self.assertRaisesRegex(ValueError, "Version 2"):
            pm.preview_request(canonical_json(dict(source=self.source.decode(), mapping=self.channels.decode())))
        for name in ("symbolik", "funktionsplan", "schrittkette"):
            raw = (EXAMPLES / (name + ".json")).read_bytes()
            with self.assertRaisesRegex(ValueError, "KOP-Projekt Version 3"):
                pm.preview_kop(raw, tagged(raw))
        core = decode_project(self.source)
        with self.assertRaises(ValueError):
            core.stateless_assignments()
        self.assertIsInstance(core.kop_plan(), tuple)
        core.set_mode("RUN")
        try:
            with self.assertRaisesRegex(ValueError, "STOP"):
                core.kop_plan()
        finally:
            core.set_mode("STOP")

    def test_recheck_file_binding_stale_review_and_station_order(self):
        path, mapping = self.folder / "quelle", self.folder / "plan"
        path.write_bytes(self.source + b" ")
        with self.assertRaisesRegex(ValueError, "Projektdatei"):
            pm.preview_kop(path.read_bytes(), self.channels)
        for data, channels in ((self.source + b" ", tagged(self.source + b" ")),
                               (self.source, self.channels + b" "),
                               (self.source, tagged(self.source, stations=self.doc["stations"][::-1])),
                               (self.source, tagged(self.source, master=9))):
            path.write_bytes(data)
            mapping.write_bytes(channels)
            code, out, err = self.invoke("--export", str(self.folder), REVIEW, source=path, mapping=mapping)
            self.assertEqual((code, out, self.output.exists()), (1, "", False))
            self.assertIn("Prüfsumme", err)
        with self.assertRaises(ValueError):
            pm.preview_kop(self.source, self.channels.replace(b'"master"', b'"master":0,"master"'))

    def test_incomplete_unused_conflicting_and_impossible_links(self):
        rows = self.doc["links"]
        bad = [rows[1:], rows[:-1], [*rows, rows[0]], [*rows[:-1], {**rows[-1], "address": 7}]]
        for change in (dict(address=8), dict(address=True), dict(bit=32), dict(bit=-1), dict(bit=1.5),
                       dict(bit=False), dict(bit=16), dict(symbol="start"), dict(address=6, port="Q", bit=1)):
            bad.append([{**rows[0], **change}, *rows[1:]])
        for links in bad:
            with self.subTest(links=links), self.assertRaises(ValueError):
                pm.preview_kop(self.source, tagged(self.source, links=links))
        draft = json.loads(self.source)
        draft["graph"]["rungs"][0]["sections"][0]["branches"][0][0]["operand"] = "S5.I4"
        raw = canonical_json(draft)
        with self.assertRaisesRegex(ValueError, "S5.I4"):
            pm.preview_kop(raw, tagged(raw, links=rows[1:]))
        draft["symbols"].append(dict(name="Extra", address=5, port="I", bit=4))
        raw = canonical_json(draft)
        with self.assertRaisesRegex(ValueError, "nicht verwendet"):
            pm.preview_kop(raw, tagged(raw, links=rows + [{**rows[0], "symbol": "Extra", "bit": 0}]))

    def test_multiple_source_stations_same_bits_direct_address_and_reverse_plan(self):
        doc = json.loads(self.source)
        doc["addresses"] = [9, 5]
        start, _, _, lock, _ = doc["symbols"]
        start.update(address=9, bit=1)
        lock.update(address=9, bit=2)
        doc["symbols"].append(dict(name="Anzeige", address=9, port="Q", bit=0))
        doc["graph"]["rungs"].append(dict(coil="Anzeige", sections=[section(
            [dict(operand="S9.I1", negated=True), dict(operand="fREIGABE", negated=False)])]))
        mapping = self.doc["links"] + [dict(symbol="Anzeige", address=5, port="Q", bit=15)]
        raw = canonical_json(doc)
        result, report, _ = pm.preview_kop(
            raw, tagged(raw, stations=self.doc["stations"][::-1], links=mapping[::-1]))
        self.assertIn("Maskenbits ab Bit 0: Freigabe, Hand, Start, Sperre", report)
        self.assertIn("Anzeige: EIN in 4 von 16 Bildern", report)
        self.assertIn("Lampe: EIN in 3 von 16 Bildern", report)
        self.assertEqual(json.loads(result)["program"], TARGET + "S5.Q15 := NOT S7.I31 AND S5.I0;\n")
        self.assertEqual(ProfileScan(result).plan.addresses, (7, 6, 5))

    def test_invalid_kop_rejected_before_target_creation(self):
        for fault in ("duplicate", "st", "writer", "contact", "branch"):
            doc = json.loads(self.source)
            network = doc["graph"]["rungs"][0]
            paths = network["sections"][0]["branches"]
            if fault == "st":
                doc["program"] = "Lampe := Start;"
            elif fault == "writer":
                doc["graph"]["rungs"].append({**network, "coil": "S5.Q0"})
            elif fault == "contact":
                paths[0][0]["negated"] = 1
            elif fault == "branch":
                paths[0].clear()
            raw = canonical_json(doc)
            if fault == "duplicate":
                raw = raw.replace(b'"coil":', b'"coil":"Lampe","coil":')
            with self.subTest(fault=fault), patch.object(pm.profile, "ProfileScan", side_effect=AssertionError):
                with self.assertRaises(ValueError):
                    pm.preview_kop(raw, tagged(raw))

    def test_unused_aliases_do_not_count_as_inputs(self):
        draft = json.loads(self.source)
        draft["addresses"].extend(range(10, 26))
        draft["symbols"].extend(dict(name=f"In{i}", port="I", address=10+i//16, bit=i%16)
                                for i in range(252))
        raw = canonical_json(draft)
        self.assertEqual(len(decode_project(raw).state()["symbols"]), 257)
        self.assertEqual(pm.preview_kop(raw, tagged(raw))[0], pm.preview_kop(self.source, self.channels)[0])

    def test_project_and_input_limits(self):
        raw = self.source.ljust(65536)
        self.assertEqual(json.loads(pm.preview_kop(raw, tagged(raw))[0])["program"], TARGET)
        with self.assertRaisesRegex(ValueError, "64 KiB"):
            pm.preview_kop(raw + b" ", tagged(raw + b" "))
        with self.assertRaisesRegex(ValueError, "64 KiB"):
            pm.preview_kop(raw, tagged(raw).ljust(65537))
        _, report, _ = pm.preview_kop(*boundary(12))
        self.assertIn("4096 von 4096", report)
        self.assertIn("EIN in 1 von 4096", report)
        with patch.object(Runtime, "scan", side_effect=AssertionError), self.assertRaisesRegex(ValueError, "12"):
            pm.preview_kop(*boundary(13))

    def test_series_parallel_negation_repeated_contacts_and_two_coils(self):
        # (I0 AND NOT I1 OR I2) AND (I3 OR I1 AND I2); NOT I0 AND NOT I3
        data = make_plan(4, [
            rung(1, section([contact(0), contact(1, True)], [contact(2)]),
                 section([contact(3)], [contact(1), contact(2)])),
            rung(0, section([contact(0, True), contact(3, True)]))])
        raw, report, _ = pm.preview_kop(*data)
        self.assertIn("WARNUNG: Bei Eingängen 0 wären Ausgänge EIN.", report)
        self.assertIn("S6.Q14 := (S7.I31 AND NOT S7.I30 OR S7.I29) AND (S7.I28 OR S7.I30 AND S7.I29);", report)
        scan = ProfileScan(raw)
        try:
            for i in range(16):
                a, b, c, d = (bool(i & 1 << k) for k in range(4))
                value = ((a and not b or c) and (d or b and c)) * 16384 + (not a and not d) * 32768
                word = sum(1 << (31-k) for k in range(4) if i & 1 << k)
                result = scan.evaluate({5: bytes(2), 6: bytes(2), 7: word.to_bytes(4, "little")}, now_ns=i)
                self.assertEqual(result, {5: 0, 6: value})
        finally:
            scan.stop()

    def test_compiler_and_independent_source_disagreements(self):
        with patch("runner_preview.render_expression", return_value="S7.I31"):
            with self.assertRaisesRegex(ValueError, "Kompilierter Zielplan"):
                pm.preview_kop(self.source, self.channels)
        lower = pm._kop_assignments

        def changed(plan):
            (a, mask, steps), = lower(plan)
            return ((a, mask, tuple("AND" if s == "OR" else s for s in steps)),)

        with patch.object(pm, "_kop_assignments", changed):
            code, out, err = self.invoke("--export", str(self.folder), REVIEW)
        self.assertEqual((code, out, self.output.exists()), (1, "", False))
        self.assertIn("Maske 3", err)
        with patch.object(pm, "_kop_assignments", return_value=((5, 1, ((5, 1),)),)):
            with self.assertRaisesRegex(ValueError, "Kanalbelegung"):
                pm.preview_kop(self.source, tagged(self.source, links=self.doc["links"][::4]))

    def test_complete_source_and_destination_images_stop_and_failure(self):
        for issue in ("source", "target", "input", "source-stop", "target-stop", "scan", "restart", "type"):
            job = pm._verified(self.source, self.channels, kop=True)
            source, target = job.runtime, job.scan
            scan, evaluate = source.scan, target.evaluate

            def inject(image, *, now_ns):
                result = scan(image, now_ns=now_ns)
                if now_ns == 3 and issue == "source":
                    source._outputs[5] |= 2
                    result[5] |= 2
                return result

            def alter(replies, *, now_ns, with_inputs):
                words, result = evaluate(replies, now_ns=now_ns, with_inputs=with_inputs)
                if now_ns == 3:
                    if issue == "target":
                        result[5] |= 1
                    if issue == "type":
                        result[5] = False
                    if issue == "input":
                        words[7] = 0
                    if issue in ("source-stop", "restart"):
                        source.set_mode("STOP")
                        if issue == "restart":
                            source.set_mode("RUN")
                    if issue == "target-stop":
                        target.stop()
                    if issue == "scan":
                        raise ScanError("Ausfall")
                return words, result

            with self.subTest(issue=issue), patch.object(source, "scan", inject), patch.object(target, "evaluate", alter):
                with self.assertRaises((ScanError, ValueError)):
                    pm._compare_kop(job)
                self.assertEqual((source.mode, target.mode), ("STOP", "STOP"))
                for core in (source, target._core):
                    self.assertTrue(all(q == 0 for _, _, q in core.station_words()))
                with self.assertRaisesRegex(ValueError, "Prüflauf beendet"):
                    evaluate({5: bytes(2), 6: bytes(2), 7: bytes(4)}, now_ns=10)

    @unittest.skipUnless(LIBRARY.is_file(), "Optionalen Rust-Kern zuerst lokal bauen.")
    def test_common_wrong_opcode_in_both_kernels_is_not_equivalence(self):
        # Drei Zweige A, fünf B. ODER und XOR unterscheiden sich nur bei Maske 3.
        paths = [[contact(0)] * 8] * 3 + [[contact(1)] * 8] * 5
        data = make_plan(2, [rung(0, section(*paths))])
        _, report, review = pm.preview_kop(*data)
        self.assertIn("Maske 3 · EIN: SignalQ0", report)
        source, mapping = self.folder / "projekt", self.folder / "kanaele"
        source.write_bytes(data[0])
        mapping.write_bytes(data[1])
        with patch.dict("sentinel.native.rust_scan._OPS", {"OR": 5}):
            job = pm._verified(*data, kop=True, rust_backend=RustScan())
            self.assertTrue(job.runtime.native_scan_bound and job.scan.native_inputs)
            code, out, err = self.invoke("--rust-scan", "--export", str(self.folder), review,
                                         source=source, mapping=mapping)
        self.assertEqual((code, out, self.output.exists()), (1, "", False))
        self.assertIn("Maske 3", err)

    def test_explicit_native_load_required_even_for_small_kop(self):
        with patch("sentinel.native.rust_scan.ctypes.CDLL", side_effect=OSError("intern")):
            code, out, err = self.invoke("--rust-scan", "--export", str(self.folder), REVIEW)
        self.assertEqual((code, out, self.output.exists()), (1, "", False))
        self.assertIn("Rust-Scankern nicht verfügbar", err)
        self.assertNotIn("intern", err)
        with redirect_stderr(StringIO()), self.assertRaises(SystemExit) as exc:
            pm.main(["--rust-scan", str(PROJECT), str(CHANNELS)])
        self.assertEqual(exc.exception.code, 2)

    @unittest.skipUnless(LIBRARY.is_file(), "Optionalen Rust-Kern zuerst lokal bauen.")
    def test_native_cli_thresholds_and_full_sixteen_rungs(self):
        for data, choice in (((self.source, self.channels), "KOP Python · Mischprofil Python"),
                             (boundary(12), "KOP Python · Mischprofil Python"),
                             (wide(16), "KOP Rust · Mischprofil Rust")):
            source, mapping = self.folder / "projekt", self.folder / "kanaele"
            source.write_bytes(data[0])
            mapping.write_bytes(data[1])
            raw, report, review = pm.preview_kop(*data)
            code, out, err = self.invoke("--rust-scan", source=source, mapping=mapping)
            self.assertEqual((code, err), (0, ""))
            self.assertIn(f"Kernwahl im Vergleich: {choice}", out)
            self.assertEqual(out.replace(f"Kernwahl im Vergleich: {choice}\n", ""),
                             report + f"\nPrüfsumme für Export: {review}\n")
        self.assertIn("SignalQ15: EIN in 8 von 256 Bildern", report)
        self.assertEqual(self.invoke("--rust-scan", "--export", str(self.folder), review,
                                     source=source, mapping=mapping)[0], 0)
        self.assertEqual(self.output.read_bytes(), raw)

    @unittest.skipUnless(LIBRARY.is_file(), "Optionalen Rust-Kern zuerst lokal bauen.")
    def test_native_interruption_error_and_wrong_coil_reject_without_retry(self):
        for issue in ("stop", "error", "output"):
            backend = RustScan()
            execute = backend._execute_flow
            calls = []

            def intercept(*args):
                status = execute(*args)
                calls.append(status)
                if len(calls) == 4:
                    if issue == "stop":
                        job.runtime.set_mode("STOP")
                    if issue == "error":
                        return 1
                    if issue == "output":
                        args[3][0] ^= 1
                return status

            backend._execute_flow = intercept
            job = pm._verified(*wide(1), kop=True, rust_backend=backend)
            self.assertTrue(job.runtime.native_scan_bound and job.scan.native_inputs)
            with self.subTest(issue=issue), self.assertRaises(ValueError if issue == "output" else ScanError):
                pm._compare_kop(job)
            self.assertEqual(len(calls), 4)
            self.assertEqual((job.runtime.mode, job.scan.mode), ("STOP", "STOP"))
            self.assertTrue(all(q == 0 for core in (job.runtime, job.scan._core) for _, _, q in core.station_words()))

    @unittest.skipUnless(LIBRARY.is_file(), "Optionalen Rust-Kern zuerst lokal bauen.")
    def test_native_source_and_destination_against_reference(self):
        for data in ((self.source, self.channels), boundary(12)):
            reference = pm._verified(*data, kop=True)
            report = pm._compare_kop(reference)
            for kop_native, target_native in ((True, False), (False, True), (True, True)):
                job = pm._verified(*data, kop=True)
                backend = RustScan(force=True)
                if kop_native:
                    self.assertTrue(job.runtime.enable_rust_scan(backend))
                if target_native:
                    job = job._replace(scan=ProfileScan(job.raw, rust_backend=backend))
                    self.assertTrue(job.scan.native_inputs)
                self.assertEqual(pm._compare_kop(job), report)
                self.assertEqual((job.runtime.mode, job.scan.mode), ("STOP", "STOP"))
                for core in (job.runtime, job.scan._core):
                    self.assertTrue(all(q == 0 for _, _, q in core.station_words()))
