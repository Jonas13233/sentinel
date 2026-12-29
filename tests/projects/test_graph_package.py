"""V3/V4 als gemeinsame RAM-Pakete. Nur temporäre Dateien und Speicherbus."""

from contextlib import redirect_stdout
from dataclasses import FrozenInstanceError, replace
from hashlib import sha256
from io import StringIO
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import profile_map
import project_versions
from sentinel.projects.profile_console import ProfileStation, _command, select_profile
from sentinel.projects.project_store import canonical_json
from project_versions import read_regular_file
from runtime import Runtime, ScanError
from sentinel.native.rust_scan import LIBRARY, RustScan
from tests.projects import test_fup_profile as fup
from tests.projects import test_kop_profile as kop
from tests.projects.test_profile_console import CODE, JOB
from tests.projects.test_profile_package import export_words
from tests.profibus import test_shadow_service as service


CASES = (("kop", kop, profile_map.preview_kop, 16), ("fup", fup, profile_map.preview_fup, 8))


def write(folder, graph, preview, pair=None):
    project, channels = pair or (graph.PROJECT.read_bytes(), graph.CHANNELS.read_bytes())
    raw = preview(project, channels)[0]
    paths = folder / graph.PROJECT.name, folder / graph.CHANNELS.name, folder / "mischprofil.shadow.json"
    for path, data in zip(paths, (project, channels, raw)):
        path.write_bytes(data)
    return paths


class GraphPackages(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name) / "Paket mit Leerzeichen"
        self.folder.mkdir(mode=0o700)
        self.station = ProfileStation()
        for name in ("dp_shadow._run", "dp_runner.open_bus", "sentinel.profibus.live_wire._pinned_port"):
            guard = patch(name, side_effect=AssertionError(name))
            mock = guard.start()
            self.addCleanup(guard.stop)
            self.addCleanup(mock.assert_not_called)

    def prepare(self, language, backend=None):
        return _command(self.station, f"{language}-paket-pruefen {self.folder}", backend)

    def install(self, language, backend=None):
        proposal = self.prepare(language, backend)
        status = _command(self.station, proposal.split("Nach Abgleich: ")[1], backend)
        job = self.station.installed
        self.assertIn(f"STOP · RAM-Stand {job.installation}", status)
        self.assertIn(f"{language.upper()}-RAM-Paket", status)
        return job

    def compare(self, language):
        return _command(self.station, f"{language}-paket-vergleichen {self.folder}")

    def test_examples_are_distinct_from_target_comparison_and_legacy_package(self):
        for language, graph, preview, count in CASES:
            paths = write(self.folder, graph, preview)
            job = self.install(language)
            p = job.package
            self.assertEqual((p.project, p.channels, p.profile), tuple(path.read_bytes() for path in paths))
            self.assertEqual((job.source, job.target), (p.profile, p.profile))
            self.assertEqual(p.review, graph.REVIEW)
            self.assertIn(f"{count} von {count} Eingangsbildern gleich · beide Prüfkerne in STOP", p.report)
            self.assertIn(graph.TARGET, p.report)
            with self.assertRaises(FrozenInstanceError):
                p.project = b""
            self.assertEqual(self.compare(language).count(": gleich"), 4)
            self.assertIn("kein Quellenvergleich", _command(self.station, f"vergleichen {paths[2]}"))
            target = _command(self.station, f"{language}-vergleichen {job.installation} {self.folder}")
            self.assertIn("Nur Zielvergleich", target)
            with self.assertRaisesRegex(ValueError, "V2"):
                job.comparison_line()
            for path in paths:
                path.unlink()
            with patch("sentinel.projects.profile_console.read_regular_file", side_effect=AssertionError):
                status = _command(self.station, "stand")
                self.assertIn(p.report, status)
                digest = sha256(p.profile).hexdigest()
                self.assertEqual([x for x in status.splitlines() if x.startswith("SENTINEL-")],
                                 [job.graph_package_line(),
                                  f"SENTINEL-MISCHSTAND 1 {job.installation} {digest} {digest}"])
                for word, value in (("00000000", 0), ("00000080", 32768), ("00000000", 0)):
                    response = _command(self.station, f"probe {job.installation} S5:0100 S6:0000 S7:{word}")
                    self.assertIn(f"S6 · 0x0017 · E/A 2/2 Byte · Eingang=00 00 · berechnet={value}", response)
                self.assertIs(self.station.select(job.installation), job)
        self.assertIsNone(ProfileStation().installed)

    def test_graph_package_copy_only_after_accepted_stand_and_complete_report(self):
        for language, graph, preview, _ in CASES:
            paths = write(self.folder, graph, preview)
            script = (f"{language}-paket-pruefen {self.folder}\nuebernehmen {CODE}\n"
                      f"stop\nprobe {JOB} S5:0000 S6:0000 S7:00000000\n"
                      f"{language}-vergleichen {JOB} {self.folder}\nstand\n")
            result = StringIO()
            with patch("runner_service.secrets.token_hex", side_effect=[CODE, JOB]):
                self.assertIsNone(select_profile(StringIO(script + "ende\n"), result))
            text = result.getvalue()
            hashes = " ".join(sha256(path.read_bytes()).hexdigest() for path in paths)
            body = f"SENTINEL-GRAFIKPAKET 1 {language.upper()} {JOB} {hashes}"
            copy = body + " " + sha256(body.encode("ascii")).hexdigest()
            self.assertEqual(text.count("SENTINEL-GRAFIKPAKET"), 1)
            self.assertIn("\n" + copy + "\n", text)
            self.assertNotIn("SENTINEL-MISCHPAKET", text)
            self.assertLess(text.index("SENTINEL-GRAFIKZIEL"), text.index("Übernommene Vorschau:"))
            self.assertLess(text.index("Übernommene Vorschau:"), text.index(copy))
            self.assertTrue(text.splitlines()[-1].startswith("SENTINEL-MISCHSTAND 1 " + JOB))

            class Broken(StringIO):
                def write(self, data):
                    return super().write(data[:-1] if fault == "kurz" and copy in data else data)

                def flush(self):
                    if fault == "Bericht" and "Übernommene Vorschau:" in self.getvalue():
                        raise OSError
                    super().flush()

            for fault in ("Bericht", "kurz"):
                reader, writer = StringIO(script + f"nulllauf {JOB}\n"), Broken()
                with patch("runner_service.secrets.token_hex", side_effect=[CODE, JOB]), self.assertRaises(OSError):
                    select_profile(reader, writer, allow_shadow=True)
                self.assertEqual(reader.read(), f"nulllauf {JOB}\n")
                if fault == "Bericht":
                    self.assertNotIn("SENTINEL-GRAFIKPAKET", writer.getvalue())

    def test_no_graph_package_copy_on_rejected_stand(self):
        write(self.folder, kop, profile_map.preview_kop)
        job = self.install("kop")
        copies = []

        def exchange(*args, **kwargs):
            self.station._installed = replace(job)
            return profile_map.preview_kop(*args, **kwargs)

        with patch("sentinel.projects.profile_console._preview", side_effect=lambda language, p, m, backend: exchange(p, m)), \
                self.assertRaisesRegex(ValueError, "ersetzt"):
            _command(self.station, "stand", copies=copies)
        self.assertEqual(copies, [])
        self.station._installed = replace(job, package=replace(job.package, profile=job.source + b" "))
        with self.assertRaisesRegex(ValueError, "bytegleiche"):
            _command(self.station, "stand", copies=copies)
        self.assertEqual(copies, [])

    def test_rereads_all_three_files_and_consumes_offer_on_error(self):
        for language, graph, preview, _ in CASES:
            paths = write(self.folder, graph, preview)
            job = self.install(language)
            for path in paths:
                code = self.prepare(language).split()[-1]
                data = path.read_bytes()
                path.write_bytes(data + b" ")
                with self.assertRaises(ValueError):
                    self.station.install(code)
                path.write_bytes(data)
                with self.assertRaisesRegex(ValueError, "offene Prüfung"):
                    self.station.install(code)
                self.assertIs(self.station.installed, job)
            code = self.prepare(language).split()[-1]
            new = paths[0].read_bytes() + b"\n"
            write(self.folder, graph, preview, (new, graph.tagged(new)))
            with self.assertRaisesRegex(ValueError, "Prüfergebnis geändert"):
                self.station.install(code)
            self.assertEqual(self.compare(language).count(": abweichend"), 2)
            again = self.install(language)
            self.assertNotEqual(job.installation, again.installation)
            self.assertEqual(job.source, again.source)
            with self.assertRaisesRegex(ValueError, "ersetzt"):
                self.station.select(job.installation)

    def test_invalid_packages_distinguish_file_bytes_from_new_translation(self):
        for language, graph, preview, _ in CASES:
            source, mapping, target = write(self.folder, graph, preview)
            job = self.install(language)
            source.write_bytes(job.package.project + b" ")
            with self.assertRaisesRegex(ValueError, "Übersetzung nicht bestätigt.*Projektbytes: abweichend"
                                        ".*Kanaldateibytes: gleich.*Profilbytes: gleich") as error:
                self.compare(language)
            self.assertNotIn("Plan und ST:", str(error.exception))
            source.write_bytes(job.package.project)
            mapping.write_bytes(graph.tagged(job.package.project, master=9))
            with self.assertRaisesRegex(ValueError, "Kanaldateibytes: abweichend.*Profilbytes: gleich"
                                        ".*Neu übersetztes Ziel gegen RAM: abweichend") as error:
                self.compare(language)
            self.assertNotIn("Plan und ST: gleich", str(error.exception))
            mapping.write_bytes(job.package.channels)
            for bad in (job.source + b" ", b'{"version":1}', job.source.replace(b"Q15", b"Q14")):
                target.write_bytes(bad)
                with self.assertRaisesRegex(ValueError, "Profilbytes: abweichend.*Ziel gegen RAM: gleich"):
                    self.compare(language)
                with self.assertRaisesRegex(ValueError, "bytegleiche"):
                    self.prepare(language)
            self.assertIs(self.station.installed, job)

    def test_partial_read_and_distinct_reviews_for_ram_and_retranslation(self):
        for language, graph, preview, _ in CASES:
            source, mapping, target = write(self.folder, graph, preview)
            job = self.install(language)
            mapping.write_bytes(job.package.channels + b" ")
            new_review = preview(job.package.project, mapping.read_bytes())[2]
            self.assertNotEqual(job.package.review, new_review)
            report = _command(self.station, f"{language}-vergleichen {job.installation} {self.folder}")
            self.assertIn("RAM-Paket · Prüfsumme für Export: " + job.package.review, report)
            self.assertIn("Neue Übersetzung · Prüfsumme für Export: " + new_review, report)
            mapping.write_bytes(job.package.channels)
            source.write_bytes(job.package.project + b" ")
            target.unlink()
            with self.assertRaisesRegex(ValueError, "mischprofil.shadow.json nicht lesbar.*Ziel nicht geprüft"
                                        ".*Projektbytes: abweichend.*Kanaldateibytes: gleich"
                                        ".*Profilbytes: nicht geprüft"):
                self.compare(language)
            self.assertIs(self.station.installed, job)

    def test_explicit_kind_even_with_all_sources_and_same_st(self):
        source, channels, target = write(self.folder, fup, profile_map.preview_fup)
        doc = json.loads(source.read_bytes())
        del doc["graph"]
        doc.update(version=2, program="Lampe := Wahl AND Links OR NOT Wahl AND Rechts;")
        v2 = canonical_json(doc)
        (self.folder / "projekt.json").write_bytes(v2)
        (self.folder / "mischprofil.kanaele.json").write_bytes(fup.tagged(v2))
        old = self.install("fup")
        for command in ("kop-paket-vergleichen", "paket-vergleichen"):
            with self.assertRaisesRegex(ValueError, "FUP-Paket im RAM"):
                _command(self.station, f"{command} {self.folder}")
        proposal = _command(self.station, f"paket-pruefen {self.folder}")
        self.assertIn("V2-Paket ersetzt FUP-Paket", proposal)
        self.assertIn("kein Quellenvergleich", proposal)
        self.assertNotIn("Projektbytes:", proposal)
        self.assertIn("Plan und ST: gleich", proposal)
        self.station.install(proposal.split()[-1])
        self.assertIn("SENTINEL-MISCHPAKET", _command(self.station, "stand"))
        self.assertIn("FUP-Paket ersetzt V2-Paket", self.prepare("fup"))
        new = self.install("fup")
        self.assertEqual(new.source, old.source)
        with self.assertRaisesRegex(ValueError, "kontaktplan.json"):
            self.prepare("kop")
        proposal = _command(self.station, f"pruefen {target}")
        self.assertIn("Einzelprofil ersetzt das Paket", proposal)
        self.station.install(proposal.split()[-1])
        with self.assertRaisesRegex(ValueError, "Einzelprofile"):
            self.compare("fup")

    def test_single_offer_and_no_launch_on_install_or_short_output(self):
        write(self.folder, kop, profile_map.preview_kop)
        job = self.install("kop")
        for cmd in ("stop", "stand", "uebernehmen falsch", "fup-paket-pruefen fehlt",
                    "kop-paket-vergleichen " + str(self.folder), "kop-paket-pruefen " + str(self.folder)):
            code = self.prepare("kop").split()[-1]
            if cmd in ("uebernehmen falsch", "fup-paket-pruefen fehlt"):
                with self.assertRaises(ValueError):
                    _command(self.station, cmd)
            else:
                _command(self.station, cmd)
            with self.assertRaises(ValueError):
                self.station.install(code)
            self.assertIs(self.station.installed, job)
        self.prepare("kop")
        with self.assertRaisesRegex(ValueError, "Offene Übernahme"):
            self.station.select(job.installation)
        script = f"kop-paket-pruefen {self.folder}\nuebernehmen {CODE}\n"
        with patch("runner_service.secrets.token_hex", side_effect=[CODE, JOB]):
            self.assertIsNone(select_profile(StringIO(script + "ende\n"), StringIO(), allow_shadow=True))

        class Short(StringIO):
            def write(self, text):
                return super().write(text[:-1] if "Nach Abgleich:" in text else text)

        lines = StringIO(script + f"nulllauf {JOB}\n")
        with patch("runner_service.secrets.token_hex", return_value=CODE), self.assertRaises(OSError):
            select_profile(lines, Short(), allow_shadow=True)
        self.assertTrue(lines.read().startswith("uebernehmen "))

    def test_paths_and_pinned_directory(self):
        source, mapping, target = write(self.folder, fup, profile_map.preview_fup)
        job = self.install("fup")
        for directory in (" " + str(self.folder), str(self.folder) + " ", "name\t"):
            with self.assertRaisesRegex(ValueError, "Quellordner"):
                _command(self.station, "fup-paket-pruefen " + directory)
        for path in (source, mapping, target):
            for fault in ("link", "fifo", "size", "missing"):
                pending = self.prepare("fup").split()[-1]
                original = path.with_suffix(".original")
                path.rename(original)
                if fault == "link":
                    path.symlink_to(original)
                elif fault == "fifo":
                    os.mkfifo(path)
                elif fault == "size":
                    path.write_bytes(bytes(65537))
                with self.assertRaisesRegex(ValueError, path.name):
                    self.station.install(pending)
                self.assertIs(self.station.installed, job)
                path.unlink(missing_ok=True)
                original.rename(path)
        reads = []

        def move(name, limit, *, directory):
            reads.append(directory)
            if len(reads) == 1:
                self.folder.rename(self.folder.with_name("alt"))
                self.folder.mkdir()
            return read_regular_file(name, limit, directory=directory)

        with patch("sentinel.projects.profile_console.read_regular_file", move):
            code = self.prepare("fup").split()[-1]
        self.assertEqual((len(reads), len(set(reads))), (3, 1))
        with self.assertRaises(ValueError):
            self.station.install(code)
        self.assertIs(self.station.installed, job)

    def test_exact_limits_and_no_format_detection_from_filenames(self):
        for language, graph, preview, _ in CASES:
            source = graph.PROJECT.read_bytes().ljust(65536)
            mapping = graph.tagged(source).ljust(65536)
            paths = write(self.folder, graph, preview, (source, mapping))
            job = self.install(language)
            self.assertEqual(self.compare(language).count(": gleich"), 4)
            other = kop if graph is fup else fup
            paths[0].write_bytes(other.PROJECT.read_bytes())
            paths[1].write_bytes(other.CHANNELS.read_bytes())
            with self.assertRaises(ValueError):
                self.prepare(language)
            self.assertIs(self.station.installed, job)

    def test_validation_limits_and_zero_warning(self):
        for language, graph, make, preview in (("kop", kop, kop.boundary, profile_map.preview_kop),
                                               ("fup", fup, fup.network, profile_map.preview_fup)):
            write(self.folder, graph, preview, make(12))
            self.assertIn("4096 von 4096", self.prepare(language))
            src, mapping = make(13)
            (self.folder / graph.PROJECT.name).write_bytes(src)
            (self.folder / graph.CHANNELS.name).write_bytes(mapping)
            with self.assertRaisesRegex(ValueError, "12"):
                self.prepare(language)
        write(self.folder, fup, profile_map.preview_fup, fup.network(1, invert=1))
        self.install("fup")
        self.assertIn("WARNUNG: Bei Eingängen 0 wären Ausgänge EIN.", _command(self.station, "stand"))

    def test_status_probe_compare_and_selection_reverify_ram_only(self):
        for language, graph, preview, _ in CASES:
            write(self.folder, graph, preview)
            job = self.install(language)
            self.station._installed = replace(job, package=replace(job.package, report="falsch"))
            for cmd in ("stand", f"probe {job.installation} S5:0000 S6:0000 S7:00000000",
                        f"{language}-paket-vergleichen {self.folder}", f"{language}-vergleichen {job.installation} {self.folder}"):
                with self.assertRaisesRegex(ValueError, "RAM-Paket"):
                    _command(self.station, cmd)
            with self.assertRaisesRegex(ValueError, "RAM-Paket"):
                self.station.select(job.installation)
            self.station._installed = job
            for cmd in ("stand", f"probe {job.installation} S5:0000 S6:0000 S7:00000000"):
                def exchanged(*args, **kwargs):
                    self.station._installed = replace(job)
                    return preview(*args, **kwargs)
                with patch.object(profile_map, "preview_" + language, exchanged), self.assertRaisesRegex(
                        ValueError, "ersetzt"):
                    _command(self.station, cmd)

    def _package_scan_faults(self, language, count, backend=None):
        def prepare():
            return self.station.prepare_package(self.folder, language, backend)

        old = self.station.install(prepare().confirmation)
        run, mode = Runtime.scan, Runtime.set_mode
        # Erst Quelle und Ziel je Maske, dann das separate Nullbild. Bei
        # V2 gibt es nur das Nullbild, keinen grafischen Vergleich.
        for position in range(3 if count else 1):
            preview = not count or position == 2
            for fault in ("skip", "double", "stop-i", "stop-scan", "stop-tick"):
                for stage in ("offer", "install", "select"):
                    code = prepare().confirmation if stage == "install" else None
                    cores = []
                    calls = []

                    def scan(core, words, **options):
                        if core not in cores:
                            cores.append(core)
                        if cores.index(core) == position:
                            calls.append(options["now_ns"])
                            if len(calls) == 1:
                                if fault == "skip":
                                    return core._outputs.copy()
                                if fault == "double":
                                    run(core, words, **options)
                        return run(core, words, **options)

                    def change(core, value, **options):
                        selected = value == "STOP" and core in cores and cores.index(core) == position
                        if selected and fault == "stop-scan":
                            run(core, core._inputs.copy(), now_ns=calls[-1])
                        mode(core, value, **options)
                        if selected and fault == "stop-i":
                            core._inputs[core.addresses[-1]] ^= 1
                        if selected and fault == "stop-tick":
                            run(core, core._inputs.copy(), now_ns=calls[-1])

                    message = ("STOP nach" if fault.startswith("stop-") else
                               "Prozessabbild" if preview else "Maske 0")
                    with self.subTest(language=language, core=position, fault=fault, stage=stage), \
                            patch.object(Runtime, "scan", scan), patch.object(Runtime, "set_mode", change):
                        with self.assertRaisesRegex(ValueError, message):
                            if stage == "offer":
                                prepare()
                            elif stage == "install":
                                self.station.install(code)
                            else:
                                self.station.select(old.installation)
                        self.assertIs(self.station.installed, old)
                        self.assertIsNone(self.station._offer)
                        self.assertEqual(calls, list(range(count)) if not preview and fault.startswith("stop-")
                                         else [0])
                        self.assertEqual(cores[position].native_scan_bound, backend is not None and not preview)
                        for core in cores:
                            self.assertEqual((core.mode, core.stop_generation), ("STOP", 1))
                            self.assertTrue(core.confirms_words())
                        if code:
                            with self.assertRaisesRegex(ValueError, "offene Prüfung"):
                                self.station.install(code)
        self.assertIs(self.station.select(old.installation), old)

    def test_package_needs_each_committed_scan_and_retained_inputs(self):
        export_words(self.folder)
        self._package_scan_faults("V2", 0)
        for language, graph, preview, count in CASES:
            write(self.folder, graph, preview)
            self._package_scan_faults(language.upper(), count)

    @unittest.skipUnless(LIBRARY.exists(), "optionaler Rust-Kern nicht gebaut")
    def test_native_package_needs_each_committed_scan_and_retained_inputs(self):
        for language, graph, preview, count in CASES:
            write(self.folder, graph, preview)
            self._package_scan_faults(language.upper(), count, RustScan(force=True))

    @unittest.skipUnless(LIBRARY.exists(), "optionaler Rust-Kern nicht gebaut")
    def test_manual_probe_requires_one_scan_even_with_identical_words(self):
        path = export_words(self.folder)
        job = self.station.install(self.station.prepare(path)["confirmation"])
        command = f"probe {job.installation} S1:0000 S2:0000 S3:01000080"
        run, mode = Runtime.scan, Runtime.set_mode
        for backend in (None, RustScan(force=True)):
            report = _command(self.station, command, backend)
            self.assertIn("berechnet=32768", report)
            for fault in ("double", "stop-i", "stop-tick"):
                seen = []

                def scan(core, words, **options):
                    seen.append(core)
                    if fault == "double":
                        run(core, words, **options)
                    return run(core, words, **options)

                def change(core, value, **options):
                    mode(core, value, **options)
                    if value == "STOP" and fault == "stop-i":
                        core._inputs[3] ^= 1 << 31
                    if value == "STOP" and fault == "stop-tick":
                        run(core, core._inputs.copy(), now_ns=0)

                with self.subTest(native=bool(backend), fault=fault), patch.object(Runtime, "scan", scan), \
                        patch.object(Runtime, "set_mode", change):
                    with self.assertRaisesRegex(ValueError, "nicht bestätigt"):
                        _command(self.station, command, backend)
                    self.assertIs(self.station.installed, job)
                    self.assertEqual(len(seen), 1)
                    self.assertEqual(seen[0].native_scan_bound, backend is not None)
                    self.assertEqual((seen[0].mode, seen[0].stop_generation), ("STOP", 1))

    def test_stop_at_last_mask_prevents_install(self):
        for language, graph, preview, count in CASES:
            write(self.folder, graph, preview)
            old = self.install(language)
            code = self.prepare(language).split()[-1]
            verify = profile_map._verified
            pairs = []

            def interrupted(*args, **kwargs):
                pair = verify(*args, **kwargs)
                evaluate = pair.scan.evaluate

                def step(*values, **options):
                    result = evaluate(*values, **options)
                    if options["now_ns"] == count - 1:
                        pair.runtime.set_mode("STOP")
                    return result

                pair.scan.evaluate = step
                pairs.append(pair)
                return pair

            with patch.object(profile_map, "_verified", interrupted), self.assertRaisesRegex(ValueError, "Maske"):
                self.station.install(code)
            self.assertEqual(len(pairs), 1)
            self.assertEqual((pairs[0].runtime.mode, pairs[0].scan.mode), ("STOP", "STOP"))
            self.assertIs(self.station.installed, old)

    @unittest.skipUnless(LIBRARY.exists(), "optionaler Rust-Kern nicht gebaut")
    def test_native_selection_retained_and_no_retry_on_failure(self):
        for language, graph, data, preview in (("kop", kop, kop.wide(16), profile_map.preview_kop),
                                               ("fup", fup, fup.full(), profile_map.preview_fup)):
            write(self.folder, graph, preview, data)
            old = self.install(language)
            backend = RustScan()
            job = self.install(language, backend)
            self.assertEqual((old.source, old.package.review), (job.source, job.package.review))
            self.assertIn(f"{language.upper()} Rust · Mischprofil Rust", _command(self.station, "stand"))
            code = self.prepare(language, backend).split()[-1]
            with patch.object(backend, "_execute_flow", return_value=1) as execute:
                for action in (lambda: self.station.install(code), lambda: self.station.select(job.installation),
                               lambda: _command(self.station, "stand")):
                    with self.assertRaises(ScanError):
                        action()
                    execute.assert_called_once()
                    execute.reset_mock()
                    self.assertIs(self.station.installed, job)


class GraphService(unittest.TestCase):
    def exercise(self, language, graph, preview, *, native=False, stop=False, wrong=False, revision=False):
        t = service.ServiceTests()
        t.setUp()
        self.addCleanup(t.doCleanups)
        # Nur die drei synthetischen Stationen des Speicherdoppels.
        # Für den nativen Fall groß genug für beide Automatikschwellen.
        source, channels = graph.PROJECT.read_bytes(), graph.CHANNELS.read_bytes()
        expected = 32768
        if native and graph is kop:
            rows = [kop.rung(bit, kop.section([kop.contact(0) for _ in range(8)])) for bit in range(16)]
            source, channels = kop.make_plan(1, rows)
            expected = 65535
        elif native:
            source, channels = fup.full()
            expected = 65534
        doc = json.loads(channels)
        for row in doc["stations"] + doc["links"]:
            row["address"] -= 4
        for row in doc["links"]:
            if row["symbol"] in ("Freigabe", "Links"):
                row["bit"] = 15
            if row["symbol"] == "Sperre":
                row["bit"] = 0
        data = source, canonical_json(doc)
        _, _, t.path = write(t.path.parent, graph, preview, data)
        original = t.path.read_bytes()
        digest = sha256(original).hexdigest()
        args = ["--rust-scan", *service.ARGS] if native else service.ARGS
        path = None
        command = language + "-paket-pruefen"
        if revision:
            tmp = TemporaryDirectory()
            self.addCleanup(tmp.cleanup)
            archive = Path(tmp.name) / "Archiv"
            with redirect_stdout(StringIO()):
                self.assertEqual(project_versions.main([
                    f"--{language}-paket", "save", str(archive), str(t.path.parent), "--label", "Test"]), 0)
            path = archive / "0001.sentinel-rev"
            command = language + "-revision-pruefen"
        code, result, err, asks, opens = t.invoke(
            package=True, package_command=command, args=args, copy_stand=True, revision=path,
            command=b"stop\n" if stop else b"stand\n", answer=service.CODE if wrong else None)
        self.assertIn(language.upper() + "-Paket", result)
        if revision:
            self.assertIn(language.upper() + "-RAM-Paket · Revision 0001", result)
            self.assertFalse(path.exists())  # am getrennten Startdialog entfernt
        if native:
            self.assertIn(f"Kernwahl im Vergleich: {language.upper()} Rust · Mischprofil Rust", result)
            self.assertIn("Scankern: Rust", result)
            self.assertIn("Eingangsdekodierung: Rust", result)
        else:
            self.assertIn("Scankern: Python", result)
        self.assertNotIn("SENTINEL-MISCHPAKET", result)
        self.assertEqual((code, asks, opens, t.bus.dx),
                         (int(wrong or stop), 1, int(not wrong), 0 if wrong else 15 if stop else 18), err)
        self.assertNotEqual(sha256(t.path.read_bytes()).hexdigest(), digest)
        self.assertEqual((t.path.parent / service.cli.shadow_lock._NAME).exists(), stop)
        if wrong:
            self.assertIn("Keine Bestätigung", err)
        elif stop:
            self.assertIn("Beide Abschlussrunden beantwortet", err)
        else:
            self.assertIn(f"berechnet={expected}", result)
            self.assertEqual(result.splitlines()[-1].split()[3:], [service.STAND, "2", digest, digest])
            # RAM-Kopie und Bericht stammen aus demselben tatsächlichen
            # Konsolendialog. Die Datei wurde im Doppel inzwischen ersetzt.
            from profile_replay import replay_graph
            lines = result.splitlines()
            header, = (line for line in lines if line.startswith("SENTINEL-GRAFIKPAKET "))
            start, = (i for i, line in enumerate(lines) if line.startswith("#1 +"))
            history = ("\n".join([header, *lines[start:]]) + "\n").encode()
            files = (*data, original)
            summary, signals = replay_graph(language.upper(), files, history,
                                            rust_backend=RustScan() if native else None)
            self.assertEqual((summary.rounds, summary.words, summary.differences), (2, 4, 0))
            self.assertIn("Grafik/ST 10 · Bericht 10", signals)
            with self.assertRaisesRegex(ValueError, "Kopien"):
                replay_graph(language.upper(), (*data, t.path.read_bytes()), history)

    def test_revision_requires_start_confirmation_and_preserves_stop(self):
        for language, graph, preview, _ in CASES:
            for options in ({}, {"wrong": True}, {"stop": True}):
                with self.subTest(language=language, options=options):
                    self.exercise(language, graph, preview, revision=True, **options)

    @unittest.skipUnless(LIBRARY.exists(), "optionaler Rust-Kern nicht gebaut")
    def test_revision_native_with_and_without_stop(self):
        for language, graph, preview, _ in CASES:
            for stop in (False, True):
                with self.subTest(language=language, stop=stop):
                    self.exercise(language, graph, preview, revision=True, native=True, stop=stop)

    def test_explicit_separate_confirmation_and_stop(self):
        for language, graph, preview, _ in CASES:
            for options in ({}, {"wrong": True}, {"stop": True}):
                with self.subTest(language=language, options=options):
                    self.exercise(language, graph, preview, **options)

    @unittest.skipUnless(LIBRARY.exists(), "optionaler Rust-Kern nicht gebaut")
    def test_optional_rust_and_stop(self):
        for language, graph, preview, _ in CASES:
            for stop in (False, True):
                with self.subTest(language=language, stop=stop):
                    self.exercise(language, graph, preview, native=True, stop=stop)
