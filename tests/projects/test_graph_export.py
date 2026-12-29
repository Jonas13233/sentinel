"""KOP/FUP vom geprüften Dateipaar zur Einzelrevision. Kein Bus, kein Dienst."""

from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import os
import stat
import unittest
from unittest.mock import patch

from dp_profile import ProfileScan
import profile_map as pm
from sentinel.projects.profile_console import ProfileStation, _command
import project_versions as versions
from sentinel.native.rust_scan import LIBRARY, RustScan
from tests.projects.test_graph_package import CASES
from tests.projects import test_graph_versions as archive
from tests.projects.test_project_versions import sha


class GraphExport(unittest.TestCase):
    def setUp(self):
        self.archive = archive.GraphVersions()
        self.archive.setUp()
        self.addCleanup(self.archive.doCleanups)
        self.root = self.archive.root
        self.project, self.mapping = self.root / "Quelle.json", self.root / "Kanäle.json"
        for name in ("dp_shadow._run", "dp_runner.open_bus", "sentinel.profibus.live_wire._pinned_port"):
            guard = patch(name, side_effect=AssertionError)
            guard.start()
            self.addCleanup(guard.stop)

    def inputs(self, lang, graph, pair=None):
        self.folder = self.root / lang
        self.folder.mkdir(mode=0o700, exist_ok=True)
        self.file = self.folder / "0001.sentinel-rev"
        source, channels = pair or (graph.PROJECT.read_bytes(), graph.CHANNELS.read_bytes())
        self.project.write_bytes(source)
        self.mapping.write_bytes(channels)
        self.args = ["--" + lang, str(self.project), str(self.mapping)]
        return source, channels

    def export(self, review, *extra, code=0, output=None):
        out, err = output if output is not None else StringIO(), StringIO()
        with redirect_stdout(out), redirect_stderr(err), patch("runner_service.Station.install", side_effect=AssertionError):
            result = pm.main([*self.args, *extra, "--paket-export", str(self.folder), review])
        self.assertEqual(result, code, err.getvalue())
        if code:
            self.assertNotIn("neu angelegt.", out.getvalue())
            return err.getvalue()
        self.assertEqual(err.getvalue(), "")
        return out.getvalue()

    def test_from_originals_to_archive_console_and_ram(self):
        for lang, graph, preview, count in CASES:
            pair = self.inputs(lang, graph)
            target, report, review = preview(*pair)
            self.assertEqual(review, graph.REVIEW)
            output = self.export(review)
            self.assertTrue(output.startswith(report + "\nPrüfsumme für Export: " + review))
            self.assertIn(f"{count} von {count} Eingangsbildern gleich", output)
            self.assertIn("0001.sentinel-rev neu angelegt.", output)
            self.assertEqual(list(self.folder.iterdir()), [self.file])
            self.assertEqual(stat.S_IMODE(self.file.stat().st_mode), 0o600)
            raw = self.file.read_bytes()
            digest, originals = versions.PackageRevision.read(self.file).unpack(lang.upper())
            self.assertEqual(originals, (*pair, target))
            self.assertIn("Revisionsdatei SHA-256: " + sha(raw), output)
            self.assertIn(lang.upper() + "-Mischpaket SHA-256: " + digest, output)
            self.assertIn(digest, self.archive.cli(lang, "check", 1))
            dest = self.root / ("Kopie " + lang)
            self.archive.cli(lang, "restore", 1, dest)
            self.archive.restored(dest, dict(zip((graph.PROJECT.name, graph.CHANNELS.name,
                                                  "mischprofil.shadow.json"), originals)))
            station = ProfileStation()
            self.project.unlink()
            self.mapping.unlink()
            answer = _command(station, f"{lang}-revision-pruefen {self.file}")
            self.assertIsNone(station.installed)
            for value in (digest, sha(raw), review):
                self.assertIn(value, answer)
            job = station.install(answer.split()[-1])
            compare = f"{lang}-revision-vergleichen {job.installation} {self.file}"
            self.assertEqual(_command(station, compare).count(": gleich"), 5)
            self.file.unlink()
            self.assertIn("SENTINEL-GRAFIKPAKET 1 " + lang.upper(), _command(station, "stand"))
            for high, value in (("00", 0), ("80", 32768), ("00", 0)):
                text = _command(station, f"probe {job.installation} S5:0100 S6:0000 S7:000000{high}")
                self.assertIn(f"berechnet={value}", next(s for s in text.splitlines() if s.startswith("S6 ")))

    def test_explicit_export_only_and_unchanged_review(self):
        for lang, graph, preview, _ in CASES:
            source, mapping = self.inputs(lang, graph)
            flags = ["--paket-export", str(self.folder), graph.REVIEW]
            for args in (self.args[1:] + flags, self.args + flags * 2,
                         [*self.args, *flags, "--export", str(self.folder), graph.REVIEW]):
                with self.assertRaises(SystemExit) as exc, redirect_stderr(StringIO()):
                    pm.main(args)
                self.assertEqual(exc.exception.code, 2)
            for data, links in ((source, mapping + b" "), (source + b"\n", graph.tagged(source + b"\n"))):
                self.assertEqual(preview(data, links)[0], preview(source, mapping)[0])
                self.inputs(lang, graph, (data, links))
                self.assertIn("Prüfsumme passt nicht", self.export(graph.REVIEW, code=1))
            self.assertEqual(list(self.folder.iterdir()), [])

    def test_full_size_and_last_byte_preserved(self):
        for lang, graph, preview, _ in CASES:
            source = graph.PROJECT.read_bytes().replace(b"\n", b"\r\n").ljust(65536)
            mapping = graph.tagged(source).ljust(65534) + b"\r\n"
            target, _, review = preview(source, mapping)
            self.inputs(lang, graph, (source, mapping))
            self.export(review)
            self.assertEqual(versions.PackageRevision.read(self.file).unpack(lang.upper())[1],
                             (source, mapping, target))
            self.file.unlink()
            for a, b in ((source+b" ", mapping), (source, mapping+b" ")):
                self.inputs(lang, graph, (a, b))
                self.assertIn("64 KiB", self.export(review, code=1))
                self.assertFalse(self.file.exists())

    def test_all_masks_and_no_export_on_final_stop_or_wrong_bit(self):
        evaluate = ProfileScan.evaluate
        for lang, graph, preview, _ in CASES:
            make = graph.boundary if lang == "kop" else graph.network
            self.inputs(lang, graph, make(13))
            self.assertIn("12", self.export(graph.REVIEW, code=1))
            _, _, review = preview(*self.inputs(lang, graph, make(12)))
            for fault in ("stop", "word", None):
                masks = []

                def inspect(target, replies, **options):
                    result = evaluate(target, replies, **options)
                    if options.get("with_inputs"):
                        masks.append(options["now_ns"])
                        if masks[-1] == 4095:
                            if fault == "stop":
                                target.stop()
                            elif fault == "word":
                                result[1][6] ^= 1
                    return result

                with patch.object(ProfileScan, "evaluate", inspect):
                    msg = self.export(review, code=int(bool(fault)))
                self.assertEqual(masks, list(range(4096)))
                self.assertIn("Maske 4095" if fault else "4096 von 4096", msg)
                self.assertEqual(self.file.exists(), not fault)

    def test_zero_warning_and_required_final_stop(self):
        for lang, graph, preview, _ in CASES:
            if lang == "kop":
                pair = graph.make_plan(1, [graph.rung(0, graph.section([graph.contact(0, True)]))])
            else:
                pair = graph.network(1, invert=1)
            _, _, review = preview(*self.inputs(lang, graph, pair))
            with patch.object(ProfileScan, "stop", return_value=None):
                self.assertIn("STOP nach", self.export(review, code=1))
            self.assertFalse(self.file.exists())
            self.assertIn("WARNUNG: Bei Eingängen 0 wären Ausgänge EIN.", self.export(review))

    def test_failed_directory_sync_leaves_one_unconfirmed_file(self):
        sync = os.fsync

        def fail(fd):
            if stat.S_ISDIR(os.fstat(fd).st_mode):
                raise OSError("fsync")
            sync(fd)

        lang, graph, _, _ = CASES[1]
        pair = self.inputs(lang, graph)
        with patch("os.fsync", fail):
            self.assertIn("Dauerhaftigkeit nicht bestätigt", self.export(graph.REVIEW, code=1))
        self.assertEqual(list(self.folder.iterdir()), [self.file])
        self.assertEqual(versions.PackageRevision.read(self.file).unpack("FUP")[1][:2], pair)
        self.assertIn("Leerer Zielordner", self.export(graph.REVIEW, code=1))

    def test_changed_during_file_sync_never_published(self):
        sync = os.fsync
        for lang, graph, _, _ in CASES:
            for path in (self.project, self.mapping):
                self.inputs(lang, graph)

                def changed(fd):
                    sync(fd)
                    path.write_bytes(path.read_bytes() + b"\n")

                with patch("os.fsync", changed):
                    self.assertIn("während der Prüfung geändert", self.export(graph.REVIEW, code=1))
                self.assertEqual(list(self.folder.iterdir()), [])

    def test_no_overwrite_no_archive_append_no_ambiguous_path(self):
        lang, graph, _, _ = CASES[0]
        self.inputs(lang, graph)
        self.folder.chmod(0o755)
        self.assertIn("0700", self.export(graph.REVIEW, code=1))
        self.folder.chmod(0o700)
        for f in (self.file, self.folder / "0002.sentinel-rev", self.folder / ".fremd"):
            f.write_bytes(b"fremd")
            self.assertIn("Leerer Zielordner", self.export(graph.REVIEW, code=1))
            self.assertEqual(list(self.folder.iterdir()), [f])
            self.assertEqual(f.read_bytes(), b"fremd")
            f.unlink()
        dest = self.folder
        self.folder = self.root / "Link"
        self.folder.symlink_to(dest)
        self.export(graph.REVIEW, code=1)
        self.assertEqual(list(dest.iterdir()), [])
        self.folder = self.root / "Plan\tA"
        self.folder.mkdir(mode=0o700)
        self.assertIn("STOP-Konsole", self.export(graph.REVIEW, code=1))
        self.assertEqual(list(self.folder.iterdir()), [])

    def test_damaged_and_valid_but_foreign_revisions_rejected_before_publication(self):
        lang, graph, _, _ = CASES[1]
        source, mapping = self.inputs(lang, graph)
        target = pm.graph_export_bytes(source, mapping, "FUP")
        foreign = versions.graph_revision("FUP", source, mapping + b" ", target)[1]
        for data in (foreign[:-1], foreign):
            with patch.object(versions, "_revision_bytes", return_value=data):
                self.export(graph.REVIEW, code=1)
            self.assertFalse(self.file.exists())
        with self.assertRaisesRegex(ValueError, "bytegleicher Export"):
            versions.graph_revision("FUP", source, mapping, target + b" ")

    def test_closed_output_rejected_before_argument_parser_or_file_access(self):
        lang, graph, _, _ = CASES[0]
        self.inputs(lang, graph)
        closed = StringIO()
        closed.close()
        err = StringIO()
        with redirect_stdout(closed), redirect_stderr(err), patch.object(pm, "read_regular_file", side_effect=AssertionError):
            self.assertEqual(pm.main([*self.args, "--paket-export", str(self.folder), graph.REVIEW]), 1)
        self.assertIn("Ausgabefehler", err.getvalue())
        self.assertEqual(list(self.folder.iterdir()), [])

    def test_report_and_late_errors_never_claim_success(self):
        lang, graph, _, _ = CASES[0]
        self.inputs(lang, graph)

        class Short(StringIO):
            def write(self, text):
                return super().write(text[:2] if ("neu angelegt" in text) == late else text)

        for late in (False, True):
            error = self.export(graph.REVIEW, output=Short(), code=1)
            self.assertEqual(self.file.exists(), late)
            if late:
                self.assertIn("Erfolgsausgabe fehlgeschlagen", error)
                self.file.unlink()
        publish = versions._export_new

        def interrupted(*args, **kwargs):
            publish(*args, **kwargs)
            raise KeyboardInterrupt

        with patch.object(pm, "_export_new", interrupted):
            self.assertIn("Zieldatei kann bereits vorliegen", self.export(graph.REVIEW, code=1))
        versions.PackageRevision.read(self.file).unpack("KOP")

    @unittest.skipUnless(LIBRARY.exists(), "optionaler Rust-Kern nicht gebaut")
    def test_real_native_kernels_failure_and_success(self):
        for lang, graph, preview, _ in CASES:
            pair = graph.wide(16) if lang == "kop" else graph.full()
            self.inputs(lang, graph, pair)
            target, _, review = preview(*pair)
            backend = RustScan()
            with patch("sentinel.native.rust_scan.RustScan", return_value=backend), \
                    patch.object(backend, "_execute_flow", return_value=1) as bad:
                self.export(review, "--rust-scan", code=1)
                bad.assert_called_once()
            self.assertFalse(self.file.exists())
            output = self.export(review, "--rust-scan")
            self.assertIn(lang.upper() + " Rust · Mischprofil Rust", output)
            self.assertEqual(versions.PackageRevision.read(self.file).unpack(lang.upper())[1], (*pair, target))
