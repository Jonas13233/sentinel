"""Eine lokale V2-Revision in STOP prüfen; weder Restore noch Gerätezugriff."""

from dataclasses import replace
from io import StringIO
import json
import os
import unittest
from unittest.mock import patch

import profile_map
import project_versions as versions
from sentinel.projects.profile_console import ProfileStation, _command, select_profile
from sentinel.native.rust_scan import LIBRARY
from tests.projects import test_package_versions as archive
from tests.projects.test_profile_package import export_words
from tests.profibus import test_shadow_service as service
from tests.projects.test_package_versions import ST, MAP, TARGET, encode
from tests.projects.test_project_versions import sha, seal


class RevisionTests(unittest.TestCase):
    def setUp(self):
        t = archive.PackageVersions()
        self.addCleanup(t.doCleanups)
        t.setUp()
        t.save()
        self.src, self.files = t.src, t.files
        folder = t.root / "Einzeldatei für Prüfung"
        folder.mkdir()
        self.path = folder / t.first.name
        self.raw = t.first.read_bytes()
        self.path.write_bytes(self.raw)
        self.record = json.loads(self.raw)
        self.station = ProfileStation()
        self.prepare = f"v2-revision-pruefen {self.path}"

    def command(self, line):
        return _command(self.station, line)

    def install(self):
        proposal = self.command(self.prepare)
        self.assertIn("V2-Quelltext (JSON)", proposal)
        self.assertIn("Revisionsdatei SHA-256: " + sha(self.raw), proposal)
        self.assertIn("Mischpaket SHA-256: " + self.record["sha256"], proposal)
        self.assertNotIn("SENTINEL-MISCHPAKET", proposal)
        result = self.command(proposal.split("Nach Abgleich: ")[1])
        self.assertIn("V2-Paket · Revision 0001", result)
        return self.station.installed

    def revision(self, **files):
        source = {**self.record["source"], **files}
        return encode(seal(dict(self.record, source=source, sha256=sha(encode(source)))))

    def test_exact_package_and_probe_without_archive_or_source(self):
        with patch.object(versions, "_restore", side_effect=AssertionError), \
                patch.object(versions, "_archive_metadata", side_effect=AssertionError), \
                patch.object(profile_map, "preview", wraps=profile_map.preview) as preview:
            job = self.install()
            self.assertEqual(preview.call_count, 2)
            self.assertEqual(list(self.path.parent.iterdir()), [self.path])
            self.path.unlink()
            self.assertEqual(job.source, self.files[TARGET])
            self.assertEqual(job.package.revision.raw, self.raw)
            status = self.command("stand")
            self.assertIn("Revisionsdatei SHA-256: " + sha(self.raw), status)
            line = f"SENTINEL-MISCHPAKET 1 {job.installation} " + " ".join(
                sha(self.files[k]) for k in (ST, MAP, TARGET))
            self.assertIn(line + " " + sha(line.encode()), status.splitlines())
            self.assertTrue(status.splitlines()[-1].startswith("SENTINEL-MISCHSTAND 1 "))
            for byte, expected in (("00", 0), ("80", 32768), ("00", 0)):
                result = self.command(f"probe {job.installation} S5:0000 S6:0000 S7:000000{byte}")
                self.assertIn(f"berechnet={expected}", next(s for s in result.splitlines() if s.startswith("S6 ")))
            self.assertIn("Plan und ST: gleich", self.command(f"paket-vergleichen {self.src}"))
            self.assertIn("Ordnerübernahme ersetzt", self.command(f"paket-pruefen {self.src}"))

    def test_only_explicit_verified_v2_with_matching_name(self):
        record = self.record
        for changes in ({"number": 2}, {"number": True}, {"version": True}, {"version": 2},
                        {"label": "a\nb"}, {"created_utc": "2025-02-29T00:00:00Z"},
                        {"sha256": "0"*64}, {"extra": 1},
                        *({"format": k.format} for k in (versions._MIXED, versions._SIMULATOR,
                                                         versions._BUNDLE, versions._KOP_PACKAGE,
                                                         versions._FUP_PACKAGE))):
            self.path.write_bytes(encode(seal(dict(record, **changes))))
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.command(self.prepare)
        bad = (b"", b"\xff", self.raw[:-1], b'{"version":1,' + self.raw[1:],
               self.raw.replace(b'"version":1', b'"version":1.0'),
               self.raw.replace('"Prüfung"'.encode(), b'"\\ud800"'),
               encode(dict(record, checksum="0"*64)), b"["*5000 + b"]"*5000,
               self.revision(**{"../projekt.json": "x"}), self.revision(**{ST: "x"}),
               self.revision(**{MAP: "{}"}), self.revision(**{TARGET: self.files[TARGET].decode()+"\n"}))
        for i, raw in enumerate(bad):
            self.path.write_bytes(raw)
            with self.subTest(i=i), self.assertRaises(ValueError):
                self.command(self.prepare)
        self.path.write_bytes(self.raw)
        for arg in ("", " "+str(self.path), str(self.path)+"/", str(self.path)+" ", str(self.src / TARGET)):
            with self.assertRaises(ValueError):
                self.command("v2-revision-pruefen " + arg)
        for number in (0, 256, 257):
            path = self.path.with_name(f"{number:04d}.sentinel-rev")
            path.write_bytes(encode(seal(dict(record, number=number))))
            if number == 256:
                self.assertIn("Revision 0256", self.command(f"v2-revision-pruefen {path}"))
            else:
                with self.assertRaises(ValueError):
                    self.command(f"v2-revision-pruefen {path}")
        with self.assertRaises(ValueError):
            self.command(f"pruefen {self.path}")
        self.assertIsNone(self.station.installed)

    def test_exact_container_and_file_limits(self):
        project = self.files[ST].ljust(65536)
        mapping = encode(dict(json.loads(self.files[MAP]), project_sha256=sha(project))).ljust(65536)
        files = {ST: project.decode(), MAP: mapping.decode()}
        raw = self.revision(**files).ljust(512*1024)
        self.path.write_bytes(raw)
        self.assertIn("V2-Quelltext", self.command(self.prepare))
        for bad in (raw+b" ", *(self.revision(**{**files, k: v+" "}) for k, v in files.items())):
            self.path.write_bytes(bad)
            with self.assertRaisesRegex(ValueError, "KiB"):
                self.command(self.prepare)

    def test_intervening_commands_and_one_volatile_slot(self):
        old = self.install()
        for cmd in ("stop", "stand", "uebernehmen falsch", "v2-revision-pruefen fehlt",
                    f"paket-pruefen {self.src}", f"pruefen {self.src / TARGET}",
                    f"v2-revision-vergleichen {old.installation} {self.path}", self.prepare):
            offer = self.station.prepare_revision(self.path)
            if cmd.startswith(("uebernehmen", "v2-revision-vergleichen")) or cmd.endswith("fehlt"):
                with self.assertRaises(ValueError):
                    self.command(cmd)
            else:
                self.command(cmd)
            with self.assertRaises(ValueError):
                self.station.install(offer.confirmation)
            self.assertIs(self.station.installed, old)
        new = self.install()
        self.assertNotEqual(old.installation, new.installation)
        with self.assertRaisesRegex(ValueError, "ersetzt"):
            self.command(f"v2-revision-vergleichen {old.installation} {self.path}")

    def test_change_even_in_wrapper_only_consumes_offer_and_keeps_old_job(self):
        old = self.station.install(self.station.prepare_package(self.src).confirmation)
        for raw in (self.raw + b"\n", encode(seal(dict(self.record, label="Neu"))),
                    self.revision(**{MAP: self.files[MAP].decode()+" "}), self.raw[:-1], None):
            self.path.write_bytes(self.raw)
            offer = self.station.prepare_revision(self.path)
            self.path.unlink()
            if raw is not None:
                self.path.write_bytes(raw)
            with self.assertRaises((ValueError, OSError)):
                self.station.install(offer.confirmation)
            self.path.write_bytes(self.raw)
            with self.assertRaisesRegex(ValueError, "offene Prüfung"):
                self.station.install(offer.confirmation)
            self.assertIs(self.station.installed, old)

    def test_change_during_translation_and_late_read_error(self):
        old = self.install()
        preview = profile_map.preview

        def changed(*args):
            result = preview(*args)
            # Beim Vergleich wird zuerst das RAM-Paket geprüft, dann die Datei.
            if mocked.call_count == (2 if compare else 1):
                self.path.write_bytes(self.raw + b"\n")
            return result

        for compare in (True, False):
            self.path.write_bytes(self.raw)
            if not compare:
                offer = self.station.prepare_revision(self.path)
            with patch.object(profile_map, "preview", side_effect=changed) as mocked, \
                    self.assertRaisesRegex(ValueError, "während der Prüfung"):
                if compare:
                    self.command(f"v2-revision-vergleichen {old.installation} {self.path}")
                else:
                    self.station.install(offer.confirmation)
            self.assertIs(self.station.installed, old)
        self.path.write_bytes(self.raw)
        offer = self.station.prepare_revision(self.path)
        with patch.object(versions, "read_regular_file", side_effect=[self.raw, OSError]), \
                self.assertRaises(OSError):
            self.station.install(offer.confirmation)
        self.assertIs(self.station.installed, old)

    def test_no_partial_results_or_reuse_of_unchecked_ram(self):
        job = self.install()
        ram = job.package
        for damaged in (replace(ram, project=ram.project+b" "), replace(ram, review="0"*64),
                        replace(ram, revision=replace(ram.revision, raw=self.raw+b" "))):
            self.station._installed = replace(job, package=damaged)
            for cmd in ("stand", f"probe {job.installation} S5:0000 S6:0000 S7:00000000",
                        f"v2-revision-vergleichen {job.installation} {self.path}"):
                with self.assertRaisesRegex(ValueError, "RAM-Paket"):
                    self.command(cmd)

    def test_comparison_distinguishes_container_and_three_files(self):
        job = self.install()
        compare = f"v2-revision-vergleichen {job.installation} {self.path}"
        self.assertEqual(self.command(compare).count(": gleich"), 5)
        self.path.write_bytes(self.raw+b" ")
        result = self.command(compare)
        self.assertIn("Revisionsbytes: abweichend", result)
        self.assertEqual(result.count(": gleich"), 4)
        project = self.files[ST]+b" "
        mapping = encode(dict(json.loads(self.files[MAP]), project_sha256=sha(project)))
        self.path.write_bytes(self.revision(**{ST: project.decode(), MAP: mapping.decode()}))
        for cmd in (compare, self.prepare):
            result = self.command(cmd)
            self.assertIn("V2-Projektbytes: abweichend", result)
            self.assertIn("Kanaldateibytes: abweichend", result)
            self.assertIn("Profilbytes: gleich", result)
            self.assertIn("Plan und ST: gleich", result)
        self.assertIs(self.station.installed, job)
        folder = self.station.install(self.station.prepare_package(self.src).confirmation)
        self.assertIn("nicht vergleichbar", self.command(f"v2-revision-vergleichen {folder.installation} {self.path}"))
        single = self.station.install(self.station.prepare(self.src / TARGET)["confirmation"])
        with self.assertRaisesRegex(ValueError, "V2-Paket"):
            self.command(f"v2-revision-vergleichen {single.installation} {self.path}")

    def test_no_link_fifo_or_directory_and_no_close_error_ignored(self):
        old = self.install()
        link = self.path.parent.with_name("Link")
        link.symlink_to(self.path.parent)
        with self.assertRaises(OSError):
            self.station.prepare_revision(link / self.path.name)
        close = os.close

        def failed(fd):
            close(fd)
            raise OSError

        offer = self.station.prepare_revision(self.path)
        with patch.object(versions.os, "close", side_effect=failed), self.assertRaises(OSError):
            self.station.install(offer.confirmation)
        self.path.unlink()
        self.path.symlink_to(self.src / ST)
        with self.assertRaises(ValueError):
            self.command(self.prepare)
        self.path.unlink()
        os.mkfifo(self.path)
        with self.assertRaises(ValueError):
            self.command(self.prepare)
        self.path.unlink()
        self.path.mkdir()
        with self.assertRaises(ValueError):
            self.command(self.prepare)
        self.assertIs(self.station.installed, old)

    def test_no_automatic_selection_or_confirmation_after_short_report(self):
        class Short(StringIO):
            def write(self, text):
                return super().write(text[:2] if "Nach Abgleich:" in text else text)

        code, identity = "1"*16, "2"*32
        script = f"{self.prepare}\nuebernehmen {code}\nstand\n"
        with patch("sentinel.projects.profile_console.secrets.token_hex", side_effect=[code, identity]):
            reader = StringIO(script + f"nulllauf {identity}\n")
            with self.assertRaises(OSError):
                select_profile(reader, Short(), allow_shadow=True)
            self.assertEqual(reader.readline(), f"uebernehmen {code}\n")
        for extra in ("", "stop\n"):
            out = StringIO()
            with patch("sentinel.projects.profile_console.secrets.token_hex", side_effect=[code, identity]):
                self.assertIsNone(select_profile(StringIO(script.replace("\nuebernehmen", "\n"+extra+"uebernehmen")),
                                                 out, allow_shadow=True))
            self.assertEqual("SENTINEL-MISCHPAKET" in out.getvalue(), not extra)


class RevisionService(unittest.TestCase):
    def exercise(self, *, native=False, stop=False, wrong=False):
        t = archive.PackageVersions()
        self.addCleanup(t.doCleanups)
        t.setUp()
        profile = export_words(t.src)
        t.save()
        s = service.ServiceTests()
        self.addCleanup(s.doCleanups)
        s.setUp()
        s.path.write_bytes(profile.read_bytes())
        digest = sha(s.path.read_bytes())
        args = ["--rust-scan", *service.ARGS] if native else service.ARGS
        code, result, err, asks, opens = s.invoke(
            package=True, args=args, revision=t.first, copy_stand=True,
            command=b"stop\n" if stop else b"stand\n", answer=service.CODE if wrong else None)
        self.assertIn("V2-Paket · Revision 0001", result)
        self.assertIn("SENTINEL-MISCHPAKET 1 " + service.STAND, result)
        self.assertFalse(t.first.exists())
        self.assertEqual((code, asks, opens, s.bus.dx),
                         (int(wrong or stop), 1, int(not wrong), 0 if wrong else 15 if stop else 18), err)
        self.assertEqual((s.path.parent / service.cli.shadow_lock._NAME).exists(), stop)
        if wrong:
            self.assertIn("Keine Bestätigung", err)
        elif stop:
            self.assertIn("Beide Abschlussrunden beantwortet", err)
        else:
            self.assertIn("berechnet=32768", result)
            self.assertIn("Scankern: " + ("Rust" if native else "Python"), result)
            if native:
                self.assertIn("Eingangsdekodierung: Rust", result)
            self.assertEqual(result.splitlines()[-1].split()[3:], [service.STAND, "2", digest, digest])

    def test_separate_confirmation_zero_only_and_stop(self):
        for options in ({}, {"wrong": True}, {"stop": True}):
            with self.subTest(options=options):
                self.exercise(**options)

    @unittest.skipUnless(LIBRARY.is_file(), "Lokaler Rust-Kern fehlt")
    def test_native_zero_only_and_stop(self):
        for stop in (False, True):
            with self.subTest(stop=stop):
                self.exercise(native=True, stop=stop)
