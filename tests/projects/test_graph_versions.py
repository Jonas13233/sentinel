"""Separate KOP-/FUP-Archive: statisch in STOP, nur private Testverzeichnisse."""

from contextlib import redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import stat
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import profile_map
from sentinel.projects.profile_console import ProfileStation
import project_versions as versions
from tests.projects.test_graph_package import CASES, write
from tests.projects.test_package_versions import encode, TARGET
from tests.projects.test_project_versions import seal, sha
from tests.projects import test_fup_profile as fup
from tests.projects import test_kop_profile as kop


class GraphVersions(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.folder = self.root / "Pläne mit Leerzeichen"
        self.folder.mkdir(mode=0o700)

    def cli(self, lang, op, *args, status=0, flags=None):
        out, err = io.StringIO(), io.StringIO()
        if flags is None:
            flags = ("--" + lang + "-paket",)
        with redirect_stdout(out), redirect_stderr(err), \
                patch("runtime.Runtime.scan", side_effect=AssertionError), \
                patch("runtime.Runtime.set_mode", side_effect=AssertionError), \
                patch("dp_profile.ProfileScan.evaluate", side_effect=AssertionError), \
                patch("runner_service.Station.install", side_effect=AssertionError), \
                patch("project_versions.subprocess.run", side_effect=AssertionError), \
                patch("dp_shadow._run", side_effect=AssertionError):
            code = versions.main([*flags, op, str(self.root / lang), *map(str, args)])
        text = out.getvalue() + err.getvalue()
        self.assertEqual(code, status, text)
        self.assertFalse(out.getvalue() if status else err.getvalue())
        for private in ("Lampe", "S6.Q15", "FremderName", "SENTINEL-MISCHSTAND"):
            self.assertNotIn(private, text)
        return text

    def save(self, lang, status=0):
        return self.cli(lang, "save", self.folder, "--label", "Prüfung", status=status)

    def restored(self, dest, files):
        self.assertEqual(stat.S_IMODE(dest.stat().st_mode), 0o700)
        self.assertEqual({p.name for p in dest.iterdir()}, files.keys())
        for name, raw in files.items():
            self.assertEqual((dest / name).read_bytes(), raw)
            self.assertEqual(stat.S_IMODE((dest / name).stat().st_mode), 0o600)

    def test_roundtrip_distinct_revisions_and_separate_console(self):
        (self.folder / "projekt.json").write_bytes(b"fremd")
        os.mkfifo(self.folder / "fremd")
        for lang, graph, preview, count in CASES:
            paths = write(self.folder, graph, preview)
            first = {p.name: p.read_bytes() for p in paths}
            self.assertIn("0001", self.save(lang))
            rev = self.root / lang / "0001.sentinel-rev"
            self.assertEqual(stat.S_IMODE(rev.stat().st_mode), 0o600)
            record = json.loads(rev.read_bytes())
            self.assertEqual(record["format"], f"sentinel-dp-{lang}-package-revision")
            self.assertEqual(record["source"], {name: data.decode() for name, data in first.items()})
            self.assertEqual(record["sha256"], sha(encode(record["source"])))
            self.assertEqual(record, seal(record))
            paths[1].write_bytes(paths[1].read_bytes().replace(b"\n", b"\r\n"))
            second = {p.name: p.read_bytes() for p in paths}
            self.assertNotEqual(first, second)
            self.assertIn("0002", self.save(lang))
            rows = self.cli(lang, "list").splitlines()
            self.assertEqual(len(rows), 2)
            self.assertNotEqual(rows[0].split("\t")[-1], rows[1].split("\t")[-1])
            self.assertTrue(rows[0].endswith(record["sha256"]))
            result = self.cli(lang, "check", 1)
            self.assertIn(record["sha256"], result)
            for name, data in first.items():
                self.assertIn(f"{name} SHA-256: {sha(data)}", result)
            station = ProfileStation()
            job = station.install(station.prepare_package(self.folder, lang.upper()).confirmation)
            for number, files in enumerate((first, second), 1):
                dest = self.root / f"{lang} alt {number}"
                self.cli(lang, "restore", number, dest)
                self.restored(dest, files)
                match = "abweichend" if number == 1 else "gleich"
                self.assertIn("Kanaldateibytes: " + match, station.compare_package(dest, lang.upper()))
                offer = station.prepare_package(dest, lang.upper())
                self.assertIn(f"{count} von {count} Eingangsbildern gleich", offer.package.report)
                self.assertIs(station.installed, job)
                self.cli(lang, "restore", 3 - number, dest, status=1)
                self.restored(dest, files)

    def test_reject_stale_binding_foreign_language_and_nonexport(self):
        for lang, graph, preview, _ in CASES:
            paths = write(self.folder, graph, preview)
            project, channels, target = (path.read_bytes() for path in paths)
            other = kop if graph is fup else fup
            source, mapping = other.PROJECT.read_bytes(), other.CHANNELS.read_bytes()
            # Sogar ein in sich gültiges Paket unter falschen Namen muss scheitern.
            other_preview = profile_map.preview_kop if other is kop else profile_map.preview_fup
            foreign = other_preview(source, mapping)[0]
            for data in ((project + b" ", channels, target),
                         (project, graph.tagged(project, master=9), target),
                         (source, mapping, foreign),
                         (project, channels.replace(b"Lampe", b"FremderName"), target),
                         (project, channels, target + b"\n"),
                         (project, channels, target.replace(b"I31", b"I30"))):
                for path, raw in zip(paths, data):
                    path.write_bytes(raw)
                self.save(lang, 1)
                self.assertFalse((self.root / lang).exists())

    def test_twelve_inputs_and_expansion_limit_even_with_matching_st(self):
        for lang, graph, make, preview in (("kop", kop, kop.boundary, profile_map.preview_kop),
                                           ("fup", fup, fup.network, profile_map.preview_fup)):
            paths = write(self.folder, graph, preview, make(12))
            self.save(lang)
            source, mapping = make(13)
            raw = profile_map._verified(source, mapping, kop=lang == "kop", fup=lang == "fup").raw
            for path, data in zip(paths, (source, mapping, raw)):
                path.write_bytes(data)
            with self.assertRaisesRegex(ValueError, "12"):
                profile_map.graph_export_bytes(source, mapping, lang.upper())
            self.save(lang, 1)
            self.assertEqual(len(self.cli(lang, "list").splitlines()), 1)
        source, mapping = fup.network(1, repeat=7, extra=1)
        with self.assertRaisesRegex(ValueError, "256"):
            profile_map.graph_export_bytes(source, mapping, "FUP")
        with self.assertRaises(ValueError):
            profile_map.graph_export_bytes(source, mapping, "ST")

    def test_exact_limits_large_graph_and_file_types(self):
        for lang, graph, preview, _ in CASES:
            source = graph.PROJECT.read_bytes().replace(b"\n", b"\r\n").ljust(65536, b"\t")
            mapping = graph.tagged(source).ljust(65536, b"\t")
            paths = write(self.folder, graph, preview, (source, mapping))
            self.save(lang)
            dest = self.root / (lang + " Grenze")
            self.cli(lang, "restore", 1, dest)
            self.restored(dest, {p.name: p.read_bytes() for p in paths})
            for path in paths:
                backup = path.with_suffix(".original")
                path.rename(backup)
                path.symlink_to(backup)
                self.save(lang, 1)
                path.unlink()
                os.mkfifo(path)
                self.save(lang, 1)
                path.unlink()
                path.write_bytes(backup.read_bytes().ljust(65537))
                self.assertIn("64 KiB", self.save(lang, 1))
                path.unlink()
                backup.rename(path)
            pair = kop.wide(16) if lang == "kop" else fup.full()
            write(self.folder, graph, preview, pair)
            self.assertIn("0002", self.save(lang))

    def test_resealed_bad_revision_rejected_but_first_still_recoverable(self):
        for lang, graph, preview, _ in CASES:
            paths = write(self.folder, graph, preview)
            self.save(lang)
            self.save(lang)
            rev = self.root / lang / "0002.sentinel-rev"
            record = json.loads(rev.read_bytes())
            files = record["source"]
            dest = self.root / (lang + " zurück")
            for bad in ({**files, TARGET: files[TARGET] + " "}, {**files, "../fremd": "x"},
                        {**files, paths[0].name: files[paths[0].name] + " "},
                        {**files, paths[1].name: "{}"}, {TARGET: files[TARGET]}):
                rev.write_bytes(encode(seal(dict(record, source=bad, sha256=sha(encode(bad))))))
                self.cli(lang, "list", status=1)
                self.save(lang, 1)
                self.cli(lang, "check", 2, status=1)
                self.cli(lang, "restore", 2, dest, status=1)
                self.assertFalse(dest.exists())
                self.assertFalse((self.root / "fremd").exists())
            self.cli(lang, "check", 1)
            self.cli(lang, "restore", 1, dest)
            self.restored(dest, {p.name: p.read_bytes() for p in paths})

    def test_dedicated_modes_and_no_nested_restore(self):
        for lang, graph, preview, _ in CASES:
            write(self.folder, graph, preview)
            self.save(lang)
            for flags in ((), ("--mischprofil",), ("--mischpaket",), ("--bedienprojekt",),
                          ("--fup-paket" if lang == "kop" else "--kop-paket",)):
                self.cli(lang, "check", 1, flags=flags, status=1)
                if flags:
                    self.cli(lang, "list", flags=(f"--{lang}-paket", *flags), status=2)
            self.cli(lang, "restore", 1, self.root / lang / "innen", status=1)
            self.assertEqual(len(self.cli(lang, "list").splitlines()), 1)

    def test_readback_before_rename_and_existing_destination(self):
        lang, graph, preview, _ = CASES[0]
        paths = write(self.folder, graph, preview)
        self.save(lang)
        dest = self.root / "zurück"
        publish = versions._publish

        def change(directory, parent, filename, data, result):
            publish(directory, parent, filename, data, result)
            if filename == TARGET:
                fd = os.open(paths[0].name, os.O_APPEND | os.O_WRONLY, dir_fd=directory)
                with os.fdopen(fd, "ab") as file:
                    file.write(b"\n")

        with patch.object(versions, "_publish", change), patch.object(versions, "_rename_new", side_effect=AssertionError):
            self.assertIn("Rücklesung", self.cli(lang, "restore", 1, dest, status=1))
        self.assertFalse(dest.exists())
        self.assertEqual(set(self.root.iterdir()), {self.folder, self.root / lang})
        dest.mkdir()
        self.cli(lang, "restore", 1, dest, status=1)
        self.assertFalse(list(dest.iterdir()))

    def test_missing_and_nonblocking_output_prevent_publication(self):
        class Drop(io.RawIOBase):
            def writable(self):
                return True

            def write(self, data):
                return None

        lang, graph, preview, _ = CASES[0]
        write(self.folder, graph, preview)
        archive = self.root / lang
        read_fd, write_fd = os.pipe2(os.O_NONBLOCK)
        self.addCleanup(os.close, read_fd)
        with io.FileIO(write_fd, "w") as pipe, \
                io.TextIOWrapper(pipe, write_through=True) as nonblocking, \
                io.TextIOWrapper(Drop(), write_through=True) as drop:
            for stream in (None, drop, nonblocking):
                with redirect_stdout(stream), redirect_stderr(io.StringIO()) as err:
                    self.assertEqual(versions.main([f"--{lang}-paket", "save", str(archive), str(self.folder),
                                                    "--label", "Prüfung"]), 1)
                self.assertIn("Standardausgabe", err.getvalue())
                self.assertFalse(archive.exists())

    def test_unbuffered_archive_output_checks_encoded_bytes(self):
        class Short(io.FileIO):
            def write(self, data):
                return super().write(data[:2])

        lang, graph, preview, _ = CASES[0]
        write(self.folder, graph, preview)
        self.save(lang)
        log = self.root / "bericht"
        expected = self.cli(lang, "list")
        for raw, status in ((Short, 1), (io.FileIO, 0)):
            with io.TextIOWrapper(raw(log, "w"), encoding="utf-8", write_through=True) as stream, \
                    redirect_stdout(stream), redirect_stderr(io.StringIO()) as err:
                self.assertEqual(versions.main([f"--{lang}-paket", "list", str(self.root / lang)]), status)
            if status:
                self.assertIn("Erfolgsausgabe fehlgeschlagen", err.getvalue())
                self.assertEqual(log.read_bytes(), expected.encode()[:2])
            else:
                self.assertEqual(log.read_text(), expected)

    def test_late_short_write_does_not_remove_published_data(self):
        class Short(io.StringIO):
            def write(self, text):
                return super().write(text[:-1])

        lang, graph, preview, _ = CASES[1]
        paths = write(self.folder, graph, preview)
        archive = self.root / lang
        dest = self.root / "wieder da"
        for args in (("save", archive, self.folder, "--label", "Prüfung"),
                     ("list", archive), ("check", archive, 1), ("restore", archive, 1, dest)):
            with redirect_stdout(Short()), redirect_stderr(io.StringIO()) as err:
                self.assertEqual(versions.main([f"--{lang}-paket", *map(str, args)]), 1)
            self.assertIn("Erfolgsausgabe fehlgeschlagen", err.getvalue())
            if args[0] in ("save", "restore"):
                self.assertIn("angelegt", err.getvalue())
        self.restored(dest, {p.name: p.read_bytes() for p in paths})
