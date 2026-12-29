"""V2-Mischpakete: privates Offline-Archiv, kein Scan, keine automatische Übernahme."""

from contextlib import redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import stat
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import project_versions as versions
from sentinel.projects.profile_console import ProfileStation
from profile_map import preview
from tests.projects.test_profile_map import PROJECT, CHANNELS
from tests.projects.test_profile_package import export_words
from tests.projects.test_project_versions import EXAMPLES, V1, seal, sha


MODE = "--mischpaket"
ST, MAP, TARGET = "projekt.json", "mischprofil.kanaele.json", "mischprofil.shadow.json"


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()


class PackageVersions(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.src = self.root / "V2 mit Kanälen"
        self.src.mkdir(mode=0o700)
        self.archive = self.root / "Archiv"
        self.first = self.archive / "0001.sentinel-rev"
        self.dest = self.root / "Alt"
        p, c = PROJECT.read_bytes(), CHANNELS.read_bytes()
        self.files = {ST: p, MAP: c, TARGET: preview(p, c)[0]}
        self.write(self.files)

    def write(self, files):
        for name, raw in files.items():
            (self.src / name).write_bytes(raw)

    def cli(self, op, *args, status=0, flags=(MODE,), output=None):
        out, err = output or io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err), \
                patch("runtime.Runtime.scan", side_effect=AssertionError), \
                patch("runtime.Runtime.set_mode", side_effect=AssertionError), \
                patch("dp_profile.ProfileScan.evaluate", side_effect=AssertionError), \
                patch("runner_service.Station.install", side_effect=AssertionError), \
                patch("project_versions.subprocess.run", side_effect=AssertionError):
            code = versions.main([*flags, op, str(self.archive), *map(str, args)])
        text = out.getvalue() + err.getvalue()
        self.assertEqual(code, status, text)
        self.assertNotIn("Lampe :=", text)
        self.assertNotIn("S6.Q15", text)
        if output is None:
            self.assertFalse(out.getvalue() if status else err.getvalue())
        return err.getvalue() if status else out.getvalue()

    def save(self, status=0):
        return self.cli("save", self.src, "--label", "Prüfung", status=status)

    def restored(self, expected):
        self.assertEqual(stat.S_IMODE(self.dest.stat().st_mode), 0o700)
        self.assertEqual({p.name for p in self.dest.iterdir()}, set(expected))
        for name, raw in expected.items():
            self.assertEqual((self.dest / name).read_bytes(), raw)
            self.assertEqual(stat.S_IMODE((self.dest / name).stat().st_mode), 0o600)

    def test_two_revisions_same_target_different_sources_and_separate_console_review(self):
        (self.src / "live.lockout").write_text("Kein Paketinhalt")
        os.mkfifo(self.src / "unbenutzt")
        self.assertIn("0001", self.save())
        self.assertEqual(stat.S_IMODE(self.first.stat().st_mode), 0o600)
        record = json.loads(self.first.read_bytes())
        self.assertEqual(record["format"], "sentinel-dp-package-revision")
        self.assertEqual(record["source"], {k: v.decode() for k, v in self.files.items()})
        self.assertEqual(record["sha256"], sha(encode(record["source"])))
        self.assertEqual(record, seal(record))
        second = {**self.files, MAP: self.files[MAP].replace(b"\n", b"\r\n")}
        self.write(second)
        self.assertIn("0002", self.save())
        rows = self.cli("list").splitlines()
        self.assertEqual(len(rows), 2)
        self.assertNotEqual(rows[0].split("\t")[-1], rows[1].split("\t")[-1])
        self.assertTrue(rows[0].endswith(record["sha256"]))
        check = self.cli("check", 1)
        self.assertIn(record["sha256"], check)
        for name, raw in self.files.items():
            self.assertIn(f"{name} SHA-256: {sha(raw)}", check)
        station = ProfileStation()
        job = station.install(station.prepare_package(self.src).confirmation)
        self.cli("restore", 1, self.dest)
        self.restored(self.files)
        self.assertIs(station.installed, job)
        self.assertIn("Kanaldateibytes: abweichend", station.compare_package(self.dest))
        self.assertEqual(station.prepare_package(self.dest).package.review,
                         preview(self.files[ST], self.files[MAP])[2])
        self.assertIs(station.installed, job)
        self.cli("restore", 2, self.dest, status=1)
        self.restored(self.files)
        self.dest = self.root / "Neu"
        self.cli("restore", 2, self.dest)
        self.restored(second)

    def test_limit_unicode_crlf_and_32_stations(self):
        source = self.files[ST].replace(b"Lampe :=", "(* ä *) Lampe :=".encode()).replace(b"\n", b"\r\n")
        source = source.ljust(65536, b"\t")
        mapping = json.loads(self.files[MAP])
        mapping["project_sha256"] = sha(source)
        mapping["stations"].extend(dict(address=i, ident=21) for i in range(8, 37))
        channels = encode(mapping).ljust(65536, b"\t")
        files = {ST: source, MAP: channels, TARGET: preview(source, channels)[0]}
        self.write(files)
        self.save()
        self.cli("restore", 1, self.dest)
        self.restored(files)
        for name in files:
            self.write({name: files[name].ljust(65537)})
            self.assertIn("64 KiB", self.save(1))
            self.write({name: files[name]})
        self.assertEqual(list(self.archive.iterdir()), [self.first])

    def test_bad_source_or_channel_binding_and_wrong_export_before_creation(self):
        for source in (V1, (EXAMPLES / "kontaktplan.json").read_bytes(),
                       self.files[ST].replace(b"Start;", b"Start AND ;")):
            mapping = encode(dict(json.loads(self.files[MAP]), project_sha256=sha(source)))
            self.write({ST: source, MAP: mapping})
            self.assertIn("V2-Projekt", self.save(1))
        for name, raw, detail in (
                (ST, self.files[ST] + b" ", "Projektbindung"),
                (MAP, self.files[MAP].replace(b'"bit": 31', b'"bit": 32'), "Kanalzuordnung"),
                (MAP, self.files[MAP].replace(b'"bit": 31', b'"bit": 30'), "bytegleicher Export"),
                (TARGET, self.files[TARGET] + b"\n", "bytegleicher Export"),
                (TARGET, (EXAMPLES / TARGET).read_bytes(), "bytegleicher Export")):
            self.write({**self.files, name: raw})
            self.assertIn(detail, self.save(1))
        self.assertFalse(self.archive.exists())

    def test_resealed_mismatch_extra_key_and_invalid_text_rejected_on_every_path(self):
        self.save()
        record = json.loads(self.first.read_bytes())
        src = record["source"]
        for changed in ({**src, ST: src[ST] + " "}, {**src, MAP: "{}"},
                        {**src, TARGET: src[TARGET].replace("I31", "I30")},
                        {**src, "../fremd": "x"}, {**src, TARGET: None}, {ST: src[ST]}, "Datei"):
            with self.subTest(keys=list(changed)):
                modified = seal(dict(record, source=changed, sha256=sha(encode(changed))))
                self.first.write_bytes(encode(modified))
                self.cli("check", 1, status=1)
                self.cli("restore", 1, self.dest, status=1)
                self.cli("list", status=1)
                self.save(1)
                self.assertFalse(self.dest.exists())
                self.assertFalse((self.root / "fremd").exists())
                self.assertEqual(list(self.archive.iterdir()), [self.first])
        self.first.write_text(json.dumps(dict(record, source={**src, MAP: "\ud800"})))
        self.assertIn("Unicode", self.cli("check", 1, status=1))
        self.first.write_bytes(encode(seal(dict(record, sha256="0" * 64))))
        self.assertIn("SHA-256", self.cli("check", 1, status=1))
        self.first.write_bytes(encode(dict(record, label="Neu")))
        self.assertIn("Prüfsumme", self.cli("check", 1, status=1))

    def test_regular_endpoints_only(self):
        for filename, original in self.files.items():
            path = self.src / filename
            path.unlink()
            self.save(1)
            path.symlink_to(PROJECT)
            self.save(1)
            path.unlink()
            os.mkfifo(path)
            self.save(1)
            path.unlink()
            for data in (b"", b"\xff"):
                path.write_bytes(data)
                self.save(1)
            path.write_bytes(original)
        link = self.root / "Link"
        link.symlink_to(self.src)
        self.cli("save", link, "--label", "Link", status=1)
        self.assertFalse(self.archive.exists())

    def test_recovery_of_one_valid_revision_and_separate_modes(self):
        export_words(self.src)
        expected = {name: (self.src / name).read_bytes() for name in self.files}
        self.save()
        for flags in ((), ("--mischprofil",), ("--bedienprojekt",)):
            self.cli("check", 1, flags=flags, status=1)
            if flags:
                self.cli("list", flags=(MODE, *flags), status=2)
        (self.archive / "0257.sentinel-rev").write_bytes(b"{}")
        self.cli("list", status=1)
        self.save(1)
        self.cli("check", 1)
        self.cli("restore", 1, self.archive / "innen", status=1)
        self.cli("restore", 1, self.dest)
        self.restored(expected)
        self.archive = self.root / "Einzel"
        self.cli("save", self.src / TARGET, "--label", "Nur Profil", flags=("--mischprofil",))
        self.save(1)
        self.cli("check", 1, status=1)

    def test_output_failure_on_list_and_check(self):
        class Broken(io.StringIO):
            def flush(self):
                raise OSError
        self.save()
        for args in (("list",), ("check", 1)):
            self.assertIn("Erfolgsausgabe", self.cli(*args, status=1, output=Broken()))

    def test_readback_before_rename_including_earlier_files(self):
        self.save()
        publish = versions._publish

        def altered(directory, parent, filename, data, result):
            publish(directory, parent, filename, data, result)
            if filename == TARGET:
                # Erst nach dem letzten Schreiben eine der drei Dateien verändern.
                fd = os.open(changed, os.O_WRONLY | os.O_APPEND, dir_fd=directory)
                with os.fdopen(fd, "ab") as stream:
                    stream.write(b" ")

        for changed in self.files:
            with self.subTest(changed=changed), patch.object(versions, "_publish", side_effect=altered), \
                    patch.object(versions, "_rename_new", side_effect=AssertionError):
                error = self.cli("restore", 1, self.dest, status=1)
                self.assertIn(changed + ": Rücklesung", error)
                self.assertEqual(set(self.root.iterdir()), {self.src, self.archive})

    def test_last_write_failure_racing_destination_and_late_error(self):
        self.save()
        publish, rename = versions._publish, versions._rename_new

        def fail(directory, parent, filename, data, result):
            self.assertFalse(self.dest.exists())
            if filename == TARGET:
                raise OSError
            publish(directory, parent, filename, data, result)

        def race(*args):
            self.dest.mkdir()
            rename(*args)

        def late(*args):
            rename(*args)
            raise KeyboardInterrupt

        with patch.object(versions, "_publish", side_effect=fail):
            self.cli("restore", 1, self.dest, status=1)
        self.assertEqual(set(self.root.iterdir()), {self.src, self.archive})
        with patch.object(versions, "_rename_new", side_effect=race):
            self.cli("restore", 1, self.dest, status=1)
        self.assertFalse(list(self.dest.iterdir()))
        self.dest.rmdir()
        with patch.object(versions, "_rename_new", side_effect=late):
            self.assertIn("Mischpaket angelegt", self.cli("restore", 1, self.dest, status=1))
        self.restored(self.files)
