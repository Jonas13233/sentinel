"""Grafische Dateistände gegen das übernommene Ziel, ohne Port oder Prozesswerte."""

from contextlib import redirect_stderr
from hashlib import sha256
from io import StringIO
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import dp_shadow
from sentinel.projects.profile_console import ProfileStation, _command, select_profile
import profile_map
from sentinel.projects.project_store import canonical_json
from project_versions import read_regular_file
from runtime import ScanError
from sentinel.native.rust_scan import LIBRARY, RustScan
from tests.projects import test_fup_profile as fup
from tests.projects import test_kop_profile as kop
from tests.projects.test_profile_console import CODE, JOB


class GraphComparison(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name) / "Pläne mit Leerzeichen"
        self.folder.mkdir(mode=0o700)
        self.path = self.folder / "mischprofil.shadow.json"
        self.station = ProfileStation()
        for name in ("dp_shadow._run", "dp_runner.open_bus", "sentinel.profibus.live_wire._pinned_port"):
            guard = patch(name, side_effect=AssertionError(name))
            mock = guard.start()
            self.addCleanup(guard.stop)
            self.addCleanup(mock.assert_not_called)

    def write(self, graph, pair=None):
        data = pair or (graph.PROJECT.read_bytes(), graph.CHANNELS.read_bytes())
        for path, raw in zip((graph.PROJECT, graph.CHANNELS), data):
            (self.folder / path.name).write_bytes(raw)
        return data

    def install(self, raw):
        self.path.write_bytes(raw)
        offer = self.station.prepare(self.path)
        return self.station.install(offer["confirmation"])

    def compare(self, language="fup", backend=None):
        identity = self.station.installed.installation
        return _command(self.station, f"{language}-vergleichen {identity} {self.folder}", backend)

    def test_examples_are_read_again_but_original_installation_file_is_not(self):
        for graph, language, size, preview in ((kop, "kop", 16, profile_map.preview_kop),
                                               (fup, "fup", 8, profile_map.preview_fup)):
            raw, report, review = preview(*self.write(graph))
            job = self.install(raw)
            self.path.unlink()
            before = {p: p.read_bytes() for p in self.folder.iterdir()}
            text = self.compare(language)
            self.assertIn("Profilbytes: gleich\nPlan und ST: gleich", text)
            self.assertIn(f"{size} von {size} Eingangsbildern gleich · beide Prüfkerne in STOP", text)
            self.assertIn(report, text)
            self.assertIn(graph.REVIEW, text)
            self.assertTrue(text.endswith("Ende Zielvergleich · RAM-Stand " + job.installation))
            self.assertNotIn("uebernehmen ", text)
            self.assertNotIn("SENTINEL-MISCH", text)
            self.assertEqual(before, {p: p.read_bytes() for p in self.folder.iterdir()})
            channel = self.folder / graph.CHANNELS.name
            channel.write_bytes(channel.read_bytes() + b" ")
            changed = self.compare(language)
            self.assertNotIn(review, changed)
            self.assertIn("Plan und ST: gleich", changed)
            project = self.folder / graph.PROJECT.name
            project.write_bytes(project.read_bytes() + b" ")
            with self.assertRaisesRegex(ValueError, "Kanaldatei"):
                self.compare(language)
            self.assertIs(self.station.installed, job)

    def test_bytes_master_stations_and_text_are_distinct(self):
        raw = profile_map.preview_fup(*self.write(fup))[0]
        self.install(json.dumps(json.loads(raw), indent=2).encode())
        self.assertIn("Profilbytes: abweichend\nPlan und ST: gleich", self.compare())
        doc = json.loads(raw)
        stations = doc["stations"]
        for reason, changes in (
            ("Master", dict(master=9)),
            ("Stationsfolge oder Typen", dict(stations=stations[::-1])),
            ("Stationsfolge oder Typen", dict(stations=[dict(address=5, ident=21), *stations[1:]])),
            ("ST-Text", dict(program=doc["program"] + "(* \x1b[2J \u202e *)")),
            ("Master, Stationsfolge oder Typen, ST-Text", dict(master=9, stations=stations[::-1],
                                                               program=kop.TARGET)),
        ):
            job = self.install(canonical_json({**doc, **changes}))
            text = self.compare()
            self.assertIn("Profilbytes: abweichend\nPlan und ST: abweichend\nAbweichung: " + reason + "\n", text)
            self.assertLess(text.index("Plan und ST: abweichend"), text.index("8 von 8"))
            self.assertIn("nur für die neue Übersetzung", text)
            self.assertNotIn("\x1b", text)
            self.assertNotIn("\u202e", text)
            self.assertIs(self.station.installed, job)

    def test_same_target_does_not_identify_source_or_replace_v2_package(self):
        source, channels = self.write(fup)
        doc = json.loads(source)
        del doc["graph"]
        doc.update(version=2, program="Lampe := Wahl AND Links OR NOT Wahl AND Rechts;")
        v2 = canonical_json(doc)
        mapping = canonical_json({**json.loads(channels), "project_sha256": sha256(v2).hexdigest()})
        (self.folder / "projekt.json").write_bytes(v2)
        (self.folder / "mischprofil.kanaele.json").write_bytes(mapping)
        self.path.write_bytes(profile_map.export_bytes(v2, mapping))
        job = self.station.install(self.station.prepare_package(self.folder).confirmation)
        before = _command(self.station, "stand")
        text = self.compare()
        self.assertIn("Plan und ST: gleich", text)
        self.assertIn("keine Aussage zur Herkunft", text)
        self.assertNotIn("V2-Projektbytes: gleich", text)
        self.assertNotIn("SENTINEL-MISCHPAKET", text)
        self.assertEqual(_command(self.station, "stand"), before)
        self.assertIs(self.station.installed, job)
        with self.assertRaises(ValueError):
            profile_map.preview(source, channels)

    def test_no_read_on_missing_stale_id_or_pending_offer(self):
        raw = profile_map.preview_kop(*self.write(kop))[0]
        with patch("sentinel.projects.profile_console._directory", side_effect=AssertionError):
            with self.assertRaisesRegex(ValueError, "RAM-Stand"):
                _command(self.station, f"kop-vergleichen {JOB} {self.folder}")
            old = self.install(raw)
            job = self.install(raw)
            for identity in ("", old.installation, job.installation[:12]):
                with self.assertRaisesRegex(ValueError, "RAM-Stand"):
                    _command(self.station, f"kop-vergleichen {identity} {self.folder}")
            for path in ("", " ", " extra", "extra ", "x\ty"):
                with self.assertRaisesRegex(ValueError, "Quellordner"):
                    _command(self.station, f"kop-vergleichen {job.installation} {path}")
            offer = self.station.prepare(self.path)
            with self.assertRaisesRegex(ValueError, "Offene Übernahme"):
                self.compare("kop")
            with self.assertRaisesRegex(ValueError, "offene Prüfung"):
                self.station.install(offer["confirmation"])
        self.assertIs(self.station.installed, job)

    def test_inconsistent_ram_and_replacement_during_comparison(self):
        raw = profile_map.preview_fup(*self.write(fup))[0]
        job = self.install(raw)
        self.station._installed = job._replace(target=raw + b" ")
        with self.assertRaisesRegex(ValueError, "RAM-Ziel"):
            self.compare()
        self.station._installed = job
        preview = profile_map.preview_fup

        def replace(*args, **kwargs):
            result = preview(*args, **kwargs)
            self.install(raw)
            return result

        with patch.object(profile_map, "preview_fup", replace), self.assertRaisesRegex(ValueError, "ersetzt"):
            self.compare()

    def test_bad_files_no_partial_results_or_new_stand(self):
        job = self.install(profile_map.preview_kop(*self.write(kop))[0])
        self.write(fup, (kop.PROJECT.read_bytes(), kop.CHANNELS.read_bytes()))
        with self.assertRaisesRegex(ValueError, "FUP-Projekt"):
            self.compare()
        for directory in (self.folder / "fehlt", self.folder / "Verweis"):
            if directory.name == "Verweis":
                directory.symlink_to(self.folder, target_is_directory=True)
            with self.assertRaisesRegex(ValueError, "Quellordner nicht lesbar"):
                _command(self.station, f"kop-vergleichen {job.installation} {directory}")
        for filename in (fup.PROJECT.name, fup.CHANNELS.name):
            self.write(fup)
            path = self.folder / filename
            path.unlink()
            with self.assertRaisesRegex(ValueError, f"^{filename} nicht lesbar"):
                self.compare()
            path.symlink_to(self.path)
            with self.assertRaisesRegex(ValueError, f"^{filename}: Reguläre Datei"):
                self.compare()
            path.unlink()
            os.mkfifo(path)
            with self.assertRaisesRegex(ValueError, f"^{filename}: Reguläre Datei"):
                self.compare()
            path.unlink()
            path.write_bytes(b" " * 65537)
            with self.assertRaisesRegex(ValueError, f"^{filename}: .*64 KiB"):
                self.compare()
        self.assertIs(self.station.installed, job)

    def test_exact_byte_limits_null_warning_and_pinned_directory(self):
        project, mapping = fup.network(1, invert=1)
        project = project.ljust(65536)
        mapping = fup.tagged(project, links=json.loads(mapping)["links"]).ljust(65536)
        raw, _, review = profile_map.preview_fup(*self.write(fup, (project, mapping)))
        job = self.install(raw)
        opened = self.folder.with_name("geöffnet")

        def move_after_first(name, limit, *, directory):
            data = read_regular_file(name, limit, directory=directory)
            if name == fup.PROJECT.name:
                self.folder.rename(opened)
                self.folder.mkdir()
                self.write(fup)
            return data

        with patch("sentinel.projects.profile_console.read_regular_file", move_after_first):
            report = self.compare()
        self.assertIn("WARNUNG: Bei Eingängen 0 wären Ausgänge EIN.", report)
        self.assertIn(review, report)
        self.assertIn("Plan und ST: gleich", report)
        self.assertIn("Plan und ST: abweichend", self.compare())
        self.assertIs(self.station.installed, job)

    def test_stop_during_last_image_prevents_a_verdict(self):
        for graph, language, size, preview in ((kop, "kop", 16, profile_map.preview_kop),
                                              (fup, "fup", 8, profile_map.preview_fup)):
            job = self.install(preview(*self.write(graph))[0])
            verify = profile_map._verified
            calls = []

            def interrupt(*args, **kwargs):
                pair = verify(*args, **kwargs)
                evaluate = pair.scan.evaluate

                def step(*values, **options):
                    result = evaluate(*values, **options)
                    calls.append(pair)
                    if len(calls) == size:
                        pair.runtime.set_mode("STOP")
                    return result

                pair.scan.evaluate = step
                return pair

            with patch.object(profile_map, "_verified", interrupt), self.assertRaisesRegex(ValueError, "Maske"):
                self.compare(language)
            self.assertEqual(len(calls), size)
            pair = calls[-1]
            self.assertEqual((pair.runtime.mode, pair.scan.mode), ("STOP", "STOP"))
            self.assertTrue(all(word == 0 for _, _, word in pair.runtime.station_words()))
            self.assertIs(self.station.installed, job)

    def test_input_boundary_and_expansion_limit(self):
        for graph, language, make, preview in ((kop, "kop", kop.boundary, profile_map.preview_kop),
                                                (fup, "fup", fup.network, profile_map.preview_fup)):
            job = self.install(preview(*self.write(graph))[0])
            self.write(graph, make(12))
            self.assertIn("4096 von 4096", self.compare(language))
            self.write(graph, make(13))
            with self.assertRaisesRegex(ValueError, "12"):
                self.compare(language)
            self.assertIs(self.station.installed, job)
        self.write(fup, fup.network(1, repeat=8))
        with self.assertRaisesRegex(ValueError, "256 ST-Schritte"):
            self.compare()

    def test_compare_alone_never_selects_a_run_even_in_start_capable_console(self):
        self.path.write_bytes(profile_map.preview_fup(*self.write(fup))[0])
        for command in ("fup-vergleichen", "kop-vergleichen"):
            lines = StringIO(f"pruefen {self.path}\nuebernehmen {CODE}\n"
                             f"{command} {JOB} {self.folder}\nstop\nende\n")
            out = StringIO()
            with patch("runner_service.secrets.token_hex", side_effect=[CODE, JOB]):
                self.assertIsNone(select_profile(lines, out, allow_shadow=True))
            if command == "fup-vergleichen":
                self.assertIn("Ende Zielvergleich", out.getvalue())
            else:
                self.assertIn("Abgelehnt: kontaktplan.json nicht lesbar.", out.getvalue())
                self.assertNotIn("Ende Zielvergleich", out.getvalue())
            self.assertIn("STOP · RAM-Stand " + JOB, out.getvalue().splitlines()[-3])

    def test_short_or_unflushed_output_ends_session_before_next_command(self):
        self.write(fup)
        self.path.write_bytes((fup.EXAMPLES / "mischprofil.shadow.json").read_bytes())
        for error in ("header", "install", "report", "flush"):
            class Broken(StringIO):
                def write(self, text):
                    if error == "header" or error == "install" and "STOP · RAM-Stand" in text:
                        return super().write(text[:2])
                    if error == "report" and "8 von 8" in text:
                        return super().write(text.split("8 von 8")[0])
                    return super().write(text)

                def flush(self):
                    if error == "flush" and "Ende Zielvergleich" in self.getvalue():
                        raise OSError("flush")

            lines = StringIO(f"pruefen {self.path}\nuebernehmen {CODE}\n"
                             f"fup-vergleichen {JOB} {self.folder}\nnulllauf {JOB}\n")
            output = Broken()
            with patch("runner_service.secrets.token_hex", side_effect=[CODE, JOB]), self.assertRaises(OSError):
                select_profile(lines, output, allow_shadow=True)
            self.assertIn(f"nulllauf {JOB}\n", lines.read())
            if error == "report":
                self.assertIn("Plan und ST: abweichend", output.getvalue())
                self.assertNotIn("Ende Zielvergleich", output.getvalue())

    def test_graph_line_binds_both_inputs_translation_and_actual_ram(self):
        for graph, language, preview in ((fup, "fup", profile_map.preview_fup),
                                         (kop, "kop", profile_map.preview_kop)):
            project, channels = self.write(graph)
            raw = preview(project, channels)[0]
            modified = json.loads(raw)
            modified["master"] = 9
            for profile in (raw, raw + b" ", canonical_json(modified)):
                self.path.write_bytes(profile)
                lines = StringIO(f"pruefen {self.path}\nuebernehmen {CODE}\nstand\n"
                                 f"{language}-vergleichen alt {self.folder}\n"
                                 f"{language}-vergleichen {JOB} {self.folder}\nstop\nende\n")
                output = StringIO()
                with patch("runner_service.secrets.token_hex", side_effect=[CODE, JOB]):
                    self.assertIsNone(select_profile(lines, output))
                text = output.getvalue()
                self.assertIn("Abgelehnt: RAM-Stand", text)
                end = text.index("Ende Zielvergleich · RAM-Stand " + JOB)
                self.assertLess(end, text.index("SENTINEL-GRAFIKZIEL"))
                target = canonical_json(json.loads(profile))
                data = [project, channels, raw, profile, target]
                prefix = " ".join(["SENTINEL-GRAFIKZIEL", "1", language.upper(), JOB]
                                  + [sha256(blob).hexdigest() for blob in data])
                expected = prefix + " " + sha256(prefix.encode("ascii")).hexdigest()
                self.assertLessEqual(len(expected), 480)
                self.assertEqual([line for line in text.splitlines() if "SENTINEL-GRAFIKZIEL" in line], [expected])

    def test_graph_line_only_after_complete_flushed_report(self):
        self.path.write_bytes(profile_map.preview_fup(*self.write(fup))[0])
        for failure in ("short", "flush"):
            class Broken(StringIO):
                def write(self, text):
                    if failure == "short" and "Ende Zielvergleich" in text:
                        return super().write(text.split("Ende Zielvergleich")[0])
                    return super().write(text)

                def flush(self):
                    if failure == "flush" and "Ende Zielvergleich" in self.getvalue():
                        raise OSError("flush")

            lines = StringIO(f"pruefen {self.path}\nuebernehmen {CODE}\nfup-vergleichen {JOB} {self.folder}\nende\n")
            output = Broken()
            with patch("runner_service.secrets.token_hex", side_effect=[CODE, JOB]), self.assertRaises(OSError):
                select_profile(lines, output)
            self.assertNotIn("SENTINEL-GRAFIKZIEL", output.getvalue())
            self.assertEqual(lines.read(), "ende\n")

    def test_short_copy_stops_before_following_request(self):
        class Short(StringIO):
            def write(self, text):
                if "SENTINEL-GRAFIKZIEL" in text:
                    return super().write(text[:text.index("SENTINEL-GRAFIKZIEL") + 30])
                return super().write(text)

        self.path.write_bytes(profile_map.preview_kop(*self.write(kop))[0])
        lines = StringIO(f"pruefen {self.path}\nuebernehmen {CODE}\n"
                         f"kop-vergleichen {JOB} {self.folder}\nnulllauf {JOB}\n")
        output = Short()
        with patch("runner_service.secrets.token_hex", side_effect=[CODE, JOB]), self.assertRaises(OSError):
            select_profile(lines, output, allow_shadow=True)
        self.assertIn("Ende Zielvergleich", output.getvalue())
        self.assertEqual(lines.read(), f"nulllauf {JOB}\n")

    def test_no_terminal(self):
        for reader, writer in ((None, StringIO()), (StringIO(), None)):
            with self.assertRaises(OSError):
                select_profile(reader, writer)
            if reader is not None:
                reader.isatty = lambda: True
            with patch.object(sys, "stdin", reader), patch.object(sys, "stdout", writer), \
                    redirect_stderr(StringIO()), self.assertRaises(SystemExit) as failure:
                dp_shadow.main(["--console", "--port", "/synthetic", "--rounds", "1"])
            self.assertEqual(failure.exception.code, 2)

    @unittest.skipUnless(LIBRARY.exists(), "optionaler Rust-Kern nicht gebaut")
    def test_auto_and_forced_rust_and_failed_native_scan(self):
        for graph, language, data, preview in ((kop, "kop", kop.wide(16), profile_map.preview_kop),
                                                (fup, "fup", fup.full(), profile_map.preview_fup)):
            job = self.install(preview(*self.write(graph, data))[0])
            reference = self.compare(language)
            for backend in (RustScan(), RustScan(force=True)):
                native = self.compare(language, backend)
                choice = f"Kernwahl im Vergleich: {language.upper()} Rust · Mischprofil Rust\n"
                self.assertIn(choice, native)
                self.assertEqual(native.replace(choice, ""), reference)
            broken = RustScan(force=True)
            with patch.object(broken, "_execute_flow", return_value=1) as execute, self.assertRaises(ScanError):
                self.compare(language, broken)
            self.assertEqual(execute.call_count, 1)
            self.assertIs(self.station.installed, job)
