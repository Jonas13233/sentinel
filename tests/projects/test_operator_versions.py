"""Bedienprojekte im privaten Testverzeichnis mit echten lokalen JS-Dateimodellen."""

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
from tests.projects.test_project_versions import EXAMPLES, V1, seal, sha


MODE = "--bedienprojekt"
PROJECT = "projekt.json"
PICTURE = "bild.hmi.json"
BOOK = "werte.recipes.json"
ORIGINALS = {name: (EXAMPLES / ("symbolik" + suffix)).read_bytes() for name, suffix in
             ((PROJECT, ".json"), (PICTURE, ".bedienung.hmi.json"), (BOOK, ".recipes.json"))}


def encode(doc):
    return json.dumps(doc, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()


class OperatorVersionsTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.src = self.root / "Quelle"
        self.src.mkdir()
        self.archive = self.root / "Archiv"
        self.out = self.root / "Stand"
        self.first = self.archive / "0001.sentinel-rev"
        self.write(ORIGINALS)

    def write(self, files):
        for name, raw in files.items():
            (self.src / name).write_bytes(raw)

    def cli(self, *args, status=0, flags=(MODE,)):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err), \
                patch("runtime.Runtime.scan", side_effect=AssertionError), \
                patch("runtime.Runtime.set_mode", side_effect=AssertionError):
            code = versions.main([*flags, *map(str, args)])
        self.assertEqual(code, status, out.getvalue() + err.getvalue())
        self.assertFalse(out.getvalue() if status else err.getvalue())
        text = err.getvalue() if status else out.getvalue()
        self.assertTrue(text)
        self.assertNotIn("Lampe :=", text)
        self.assertNotIn("Startsignal", text)
        return text

    def save(self, status=0):
        return self.cli("save", self.archive, self.src, "--label", "Prüfung", status=status)

    def restored(self, expected):
        self.assertEqual(stat.S_IMODE(self.out.stat().st_mode), 0o700)
        self.assertEqual(set(p.name for p in self.out.iterdir()), set(expected))
        for name, raw in expected.items():
            path = self.out / name
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
            self.assertEqual(path.read_bytes(), raw)

    def test_roundtrip_bound_v1_v2_images_and_only_selected_files(self):
        files = {name: raw.replace(b"\n", b"\r\n") for name, raw in ORIGINALS.items()}
        self.write(files)
        (self.src / "notiz.txt").write_text("Kein Teil des Projekts")
        os.mkfifo(self.src / "unbenutzt")
        self.assertIn("0001", self.save())
        self.assertEqual(stat.S_IMODE(self.first.stat().st_mode), 0o600)
        record = json.loads(self.first.read_bytes())
        self.assertEqual(record["format"], "sentinel-operator-revision")
        self.assertEqual(record["source"], {name: raw.decode() for name, raw in files.items()})
        self.assertEqual(record["sha256"], sha(encode(record["source"])))
        self.assertEqual(record, seal(record))
        self.write({PICTURE: (EXAMPLES / "symbolik.hmi.json").read_bytes()})
        self.assertIn("0002", self.save())
        rows = self.cli("list", self.archive).splitlines()
        self.assertEqual(len(rows), 2)
        self.assertNotEqual(rows[0].split("\t")[-1], rows[1].split("\t")[-1])
        self.assertIn(record["sha256"], self.cli("check", self.archive, 1))
        self.cli("restore", self.archive, 1, self.out)
        self.restored(files)
        self.cli("restore", self.archive, 2, self.out, status=1)
        self.restored(files)

    def test_models_and_exact_binding_before_archive_creation(self):
        for name, before, after, text in [
            (PICTURE, b'"point": "Start"', b'"point": "Lampe"', "Ungültiges HMI"),
            (PICTURE, b'"x": 1', b'"x": 0', "Ungültiges HMI"),
            (PICTURE, b'"version": 2', b'"version": 1', "Ungültiges HMI"),
            (BOOK, b'"value": true', b'"value": 1', "Ungültige Rezept"),
            (BOOK, b'"name": "Ruhe"', b'"name": "Ruhe", "name": "Test"', "Ungültige Rezept"),
            (BOOK, b'"Startsignal"', b'"RUHE"', "Ungültige Rezept"),
            (BOOK, b'Lampe := Start;', b'Lampe :=  Start;', "passt nicht"),
            (PICTURE, b'Lampe := Start;', b'Lampe :=  Start;', "passt nicht"),
            (PROJECT, b'Lampe := Start;', b'Lampe := ;', "V2-ST"),
            (PROJECT, b'"bit": 0', b'"bit": 1', "passt nicht"),
        ]:
            with self.subTest(name=name, after=after):
                changed = ORIGINALS[name].replace(before, after)
                self.assertNotEqual(changed, ORIGINALS[name])
                self.write({**ORIGINALS, name: changed})
                self.assertIn(text, self.save(1))
                self.assertFalse(self.archive.exists())
        for project in (V1, (EXAMPLES / "kontaktplan.json").read_bytes(),
                        encode({**json.loads(ORIGINALS[PROJECT]),
                                "program": json.loads((EXAMPLES / "remanenz.json").read_bytes())["program"]})):
            self.write({**ORIGINALS, PROJECT: project})
            self.assertIn("V2-ST", self.save(1))
            self.assertFalse(self.archive.exists())

    def test_invalid_unicode_in_st_comment_is_a_controlled_error(self):
        project = json.loads(ORIGINALS[PROJECT])
        project["program"] = "(* \ud800 *)" + project["program"]
        self.write({PROJECT: json.dumps(project).encode()})
        self.assertIn("projekt.json", self.save(1))
        self.assertFalse(self.archive.exists())

    def test_size_boundaries_and_regular_files(self):
        files = {key: raw.ljust(65536 if key == PROJECT else 1048576, b"\t")
                 for key, raw in ORIGINALS.items()}
        self.write(files)
        self.save()
        self.cli("restore", self.archive, 1, self.out)
        self.restored(files)
        old = self.first.read_bytes()
        for name in files:
            self.write({name: files[name] + b" "})
            self.assertIn("KiB", self.save(1))
            self.write({name: ORIGINALS[name]})
        self.assertEqual(old, self.first.read_bytes())
        self.assertEqual(list(self.archive.iterdir()), [self.first])
        self.archive = self.root / "Neu"
        path = self.src / BOOK
        path.unlink()
        self.save(1)
        path.symlink_to(self.out / BOOK)
        self.save(1)
        path.unlink()
        os.mkfifo(path)
        self.save(1)
        path.unlink()
        path.write_bytes(b"\xff")
        self.assertIn("UTF-8", self.save(1))
        self.assertFalse(self.archive.exists())

    def test_resealed_foreign_binding_and_paths_cannot_restore(self):
        self.save()
        record = json.loads(self.first.read_bytes())
        for source in (dict(record["source"], extra="x"),
                       {**record["source"], "../fremd": "x"},
                       {**record["source"], PICTURE: record["source"][PICTURE].replace(":= Start", ":= FALSE")},
                       {**record["source"], BOOK: "{}"}):
            self.first.write_bytes(encode(seal(dict(record, source=source, sha256=sha(encode(source))))))
            self.cli("check", self.archive, 1, status=1)
            self.cli("restore", self.archive, 1, self.out, status=1)
            self.assertFalse(self.out.exists())
            self.assertFalse((self.root / "fremd").exists())
            self.save(1)
        self.first.write_bytes(encode(seal(dict(record, sha256="0" * 64))))
        self.assertIn("SHA-256", self.cli("check", self.archive, 1, status=1))
        self.first.write_bytes(encode(dict(record, label="Neu")))
        self.assertIn("Prüfsumme", self.cli("check", self.archive, 1, status=1))

    def test_modes_and_destination_are_separate(self):
        self.save()
        for flags in [(), ("--mischprofil",)]:
            self.cli("check", self.archive, 1, flags=flags, status=1)
        self.cli("list", self.archive, flags=(MODE, "--mischprofil"), status=2)
        self.cli("restore", self.archive, 1, self.archive / "innen", status=1)
        self.assertEqual(list(self.archive.iterdir()), [self.first])
        self.out.mkdir()
        identity = self.out.stat().st_ino
        self.cli("restore", self.archive, 1, self.out, status=1)
        self.assertEqual(self.out.stat().st_ino, identity)
        self.assertFalse(list(self.out.iterdir()))
        other = self.root / "NurProjekt"
        self.cli("save", other, self.src / PROJECT, "--label", "V2", flags=())
        self.cli("save", other, self.src, "--label", "falsch", status=1)

    def test_no_model_fallback_or_external_preload(self):
        with patch("project_versions.shutil.which", return_value=None):
            self.assertIn("Node", self.save(1))
        self.assertFalse(self.archive.exists())
        with patch.dict(os.environ, {"NODE_OPTIONS": "--require=/keine-solche-datei.cjs"}):
            self.save()
        with patch("project_versions.subprocess.run", side_effect=OSError):
            self.cli("restore", self.archive, 1, self.out, status=1)
        self.assertFalse(self.out.exists())

    def test_second_write_fails_without_partial_destination(self):
        self.save()
        publish = versions._publish
        def fail_second(directory, parent, filename, data, result):
            if filename == PICTURE:
                raise OSError
            return publish(directory, parent, filename, data, result)

        with patch("project_versions._publish", side_effect=fail_second):
            self.cli("restore", self.archive, 1, self.out, status=1)
        self.assertEqual(set(self.root.iterdir()), {self.src, self.archive})

    def test_uncertain_publication_warns_and_preserves_complete_result(self):
        self.save()
        rename = versions._rename_new

        def interrupted(*args):
            rename(*args)
            raise OSError

        same_entry = versions._same_entry

        def uncertain(parent, name, identity):
            if name == self.out.name and self.out.exists():
                raise OSError
            return same_entry(parent, name, identity)

        with patch("project_versions._rename_new", side_effect=interrupted), \
                patch("project_versions._same_entry", side_effect=uncertain):
            self.assertIn("Ziel", self.cli("restore", self.archive, 1, self.out, status=1))
        self.restored(ORIGINALS)

    def test_racing_destination_and_interrupt_after_rename(self):
        self.save()
        rename = versions._rename_new
        def race(*args):
            self.out.mkdir()
            rename(*args)

        with patch("project_versions._rename_new", side_effect=race):
            self.cli("restore", self.archive, 1, self.out, status=1)
        self.assertFalse(list(self.out.iterdir()))
        self.out.rmdir()

        def interrupted(*args):
            rename(*args)
            raise KeyboardInterrupt

        with patch("project_versions._rename_new", side_effect=interrupted):
            self.assertIn("angelegt", self.cli("restore", self.archive, 1, self.out, status=1))
        self.restored(ORIGINALS)
