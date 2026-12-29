"""Einzelrevisionen für KOP und FUP: Sprache, vollständige Masken und RAM-Bindung."""

from dataclasses import replace
import json
import unittest
from unittest.mock import patch

from dp_profile import ProfileScan
from sentinel.projects.profile_console import ProfileStation, _command
from runtime import ScanError
from sentinel.native.rust_scan import LIBRARY, RustScan
from tests.projects import test_graph_versions as archive
from tests.projects.test_graph_package import CASES, write
from tests.projects.test_package_versions import encode, TARGET
from tests.projects.test_project_versions import seal, sha


class GraphRevisions(unittest.TestCase):
    def setUp(self):
        for name in ("dp_shadow._run", "dp_runner.open_bus", "sentinel.profibus.live_wire._pinned_port",
                     "project_versions._restore"):
            guard = patch(name, side_effect=AssertionError)
            guard.start()
            self.addCleanup(guard.stop)
        self.station = ProfileStation()

    def save(self, lang, graph, preview, pair=None):
        fixture = archive.GraphVersions()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        paths = write(fixture.folder, graph, preview, pair)
        fixture.save(lang)
        path = fixture.root / lang / "0001.sentinel-rev"
        self.check = fixture.cli(lang, "check", 1)
        self.folder = fixture.folder
        self.files = tuple(p.read_bytes() for p in paths)
        self.prepare = f"{lang}-revision-pruefen {path}"
        return path

    def install(self, backend=None):
        text = _command(self.station, self.prepare, backend)
        self.offer_text = text
        self.assertIn("Revision 0001", text)
        self.assertIn(next(s for s in self.check.splitlines() if "Mischpaket SHA-256:" in s), text)
        self.assertNotIn("SENTINEL-GRAFIKPAKET", text)
        return self.station.install(text.split()[-1])

    def test_graph_package_receipt_comparison_and_ram_only_after_removal(self):
        for lang, graph, preview, count in CASES:
            path = self.save(lang, graph, preview)
            old = self.station.installed
            with patch("project_versions._archive_metadata", side_effect=AssertionError):
                job = self.install()
            if old:
                self.assertIn("Achtung: FUP-Paket ersetzt KOP-Paket", self.offer_text)
            self.assertIn(f"{count} von {count} Eingangsbildern gleich", job.package.report)
            self.assertEqual(job.package.revision.raw, path.read_bytes())
            self.assertEqual(job.source, self.files[2])
            compare = f"{lang}-revision-vergleichen {job.installation} {path}"
            self.assertEqual(_command(self.station, compare).count(": gleich"), 5)
            self.assertEqual(self.station.compare_package(self.folder, lang.upper()).count(": gleich"), 4)
            self.assertIn("Ordnerübernahme ersetzt", _command(self.station, f"{lang}-paket-pruefen {self.folder}"))
            self.station.stop()
            path.unlink()
            for p in self.folder.iterdir():
                p.unlink()
            status = _command(self.station, "stand")
            prefix = f"SENTINEL-GRAFIKPAKET 1 {lang.upper()} {job.installation} "
            line = prefix + " ".join(sha(b) for b in self.files)
            self.assertIn(line + " " + sha(line.encode()), status.splitlines())
            self.assertNotIn("SENTINEL-MISCHPAKET", status)
            for byte, expected in (("00", 0), ("80", 32768), ("00", 0)):
                result = _command(self.station, f"probe {job.installation} S5:0100 S6:0000 S7:000000{byte}")
                self.assertIn(f"berechnet={expected}", next(s for s in result.splitlines() if s.startswith("S6 ")))

    def test_explicit_language_and_no_resealed_wrong_export(self):
        for lang, graph, preview, _ in CASES:
            path = self.save(lang, graph, preview)
            old = self.install()
            record = json.loads(path.read_bytes())
            for wrong in {"v2", "kop", "fup"} - {lang}:
                with self.assertRaisesRegex(ValueError, "Containerformat"):
                    _command(self.station, f"{wrong}-revision-pruefen {path}")
                with self.assertRaisesRegex(ValueError, "Paket im RAM"):
                    _command(self.station, f"{wrong}-revision-vergleichen {old.installation} {path}")
            for name in (graph.PROJECT.name, graph.CHANNELS.name, TARGET):
                source = dict(record["source"])
                source[name] += "\n" if name != graph.CHANNELS.name else "!"
                path.write_bytes(encode(seal(dict(record, source=source, sha256=sha(encode(source))))))
                with self.assertRaises(ValueError):
                    _command(self.station, self.prepare)
                self.assertIs(self.station.installed, old)
            with self.assertRaises(ValueError):
                self.station.prepare_revision(path, "SFC")

    def test_same_target_different_mapping_and_container(self):
        for lang, graph, preview, _ in CASES:
            path = self.save(lang, graph, preview)
            job = self.install()
            record = json.loads(path.read_bytes())
            source = record["source"]
            source[graph.CHANNELS.name] += "\r\n"
            changed = encode(seal(dict(record, sha256=sha(encode(source)))))
            offer = self.station.prepare_revision(path, lang.upper())
            path.write_bytes(changed)
            with self.assertRaisesRegex(ValueError, "geändert"):
                self.station.install(offer.confirmation)
            compare = f"{lang}-revision-vergleichen {job.installation} {path}"
            for cmd in (compare, self.prepare):
                text = _command(self.station, cmd)
                self.assertIn("Kanaldateibytes: abweichend", text)
                self.assertIn("Revisionsbytes: abweichend", text)
                self.assertIn("Profilbytes: gleich", text)
                self.assertIn("Plan und ST: gleich", text)
            with self.assertRaisesRegex(ValueError, "Offene Übernahme"):
                _command(self.station, compare)
            self.assertIs(self.station.installed, job)
            folder = self.station.install(self.station.prepare_package(self.folder, lang.upper()).confirmation)
            self.assertIn("nicht vergleichbar", _command(self.station, compare.replace(job.installation, folder.installation)))
            with self.assertRaisesRegex(ValueError, "ersetzt"):
                _command(self.station, compare)

    def test_all_4096_masks_before_offer_confirmation_and_selection(self):
        evaluate = ProfileScan.evaluate
        for lang, graph, preview, _ in CASES:
            pair = graph.boundary(12) if lang == "kop" else graph.network(12)
            path = self.save(lang, graph, preview, pair)
            masks = []

            def observed(target, replies, **options):
                if options.get("with_inputs"):
                    masks.append(options["now_ns"])
                return evaluate(target, replies, **options)

            with patch.object(ProfileScan, "evaluate", observed):
                offer = self.station.prepare_revision(path, lang.upper())
                self.assertEqual(masks, list(range(4096)))
                masks.clear()
                job = self.station.install(offer.confirmation)
                self.assertEqual(masks, list(range(4096)))
                masks.clear()
                path.unlink()
                self.assertIs(self.station.select(job.installation), job)
                self.assertEqual(masks, list(range(4096)))

    def test_last_mask_error_stop_and_late_wrapper_change_keep_old_job(self):
        evaluate = ProfileScan.evaluate
        for lang, graph, preview, count in CASES:
            path = self.save(lang, graph, preview)
            old = self.install()
            raw = path.read_bytes()

            def interrupted(target, replies, **options):
                result = evaluate(target, replies, **options)
                if options.get("with_inputs") and options["now_ns"] == count - 1:
                    if fault == "stop":
                        target.stop()
                    elif fault == "file":
                        path.write_bytes(raw + b" ")
                    else:
                        result[1][6] ^= 1
                return result

            for fault in ("stop", "word", "file"):
                offer = self.station.prepare_revision(path, lang.upper())
                expected = "während der Prüfung" if fault == "file" else f"Maske {count-1}"
                with patch.object(ProfileScan, "evaluate", interrupted), self.assertRaisesRegex(ValueError, expected):
                    self.station.install(offer.confirmation)
                with self.assertRaisesRegex(ValueError, "offene Prüfung"):
                    self.station.install(offer.confirmation)
                self.assertIs(self.station.installed, old)

    @unittest.skipUnless(LIBRARY.exists(), "optionaler Rust-Kern nicht gebaut")
    def test_native_binding_failure_never_falls_back_or_selects(self):
        for lang, graph, preview, _ in CASES:
            path = self.save(lang, graph, preview, graph.wide(16) if lang == "kop" else graph.full())
            backend = RustScan()
            job = self.install(backend)
            self.assertIn(f"{lang.upper()} Rust · Mischprofil Rust", job.package.report)
            offer = self.station.prepare_revision(path, lang.upper(), backend)
            with patch.object(backend, "_execute_flow", return_value=1) as bad:
                for action in (lambda: self.station.install(offer.confirmation),
                               lambda: self.station.select(job.installation),
                               lambda: _command(self.station, "stand"),
                               lambda: _command(self.station, self.prepare, backend)):
                    with self.assertRaises(ScanError):
                        action()
                    bad.assert_called_once()
                    bad.reset_mock()
                    self.assertIs(self.station.installed, job)
            self.station._installed = replace(job, package=replace(job.package, language="V2"))
            with self.assertRaisesRegex(ValueError, "Containerformat"):
                self.station.select(job.installation)
