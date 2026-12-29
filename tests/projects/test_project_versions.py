"""Offline-Vertrag der CLI; alle Schreibzugriffe liegen im temporären Testordner."""
import hashlib
import io
import json
import re
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime
from pathlib import Path

from project_versions import main


EXAMPLES = (Path(__file__).resolve().parents[2] / "examples")
V1 = (b' \t{\r\n  "program" : "(* Anlauf *) S9.Q0 := S5.I0;\\r\\n",\r\n'
      b'  "addresses": [5, 9],\r\n  "version": 1\r\n}\r\n')
SOURCE_LIMIT = 64 * 1024
CONTAINER_LIMIT = 512 * 1024
ISO_SECOND = r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}"


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def seal(fields):
    """Independent checksum oracle as specified by the on-disk format."""
    payload = {key: value for key, value in fields.items() if key != "checksum"}
    canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return dict(payload, checksum=sha(canonical.encode("utf-8")))


def revision(raw=V1, number=1):
    return seal({"format": "sentinel-project-revision", "version": 1, "number": number,
                 "created_utc": "2025-02-13T04:05:06Z", "label": "Prüfstand",
                 "source": raw.decode("utf-8"), "sha256": sha(raw)})


def corrupt_hash(digest):
    return ("1" if digest.startswith("0") else "0") + digest[1:]


class ProjectVersionsCLI(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.archive = self.root / "archiv"
        self.source = self.root / "eingabe.json"
        self.restored = self.root / "wiederhergestellt"

    def cli(self, expected, *args):
        stdout, stderr = io.StringIO(), io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            code = main([str(arg) for arg in args])
        output = stdout.getvalue() + stderr.getvalue()
        self.assertIs(type(code), int)
        self.assertEqual(code, expected, output)
        if expected in (1, 2):
            self.assertTrue(stderr.getvalue().strip(), "Fehlerhinweis fehlt auf stderr")
        if expected != 0:
            self.assertTrue(output.strip(), "Fehler ohne Hinweis")
            self.assertNotIn("Traceback", output)
        return output

    def save(self, raw=V1, label="Anlauf", expected=0):
        self.source.write_bytes(raw)
        return self.cli(expected, "save", self.archive, self.source, "--label", label)

    def rev_path(self, number):
        return self.archive / ("%04d.sentinel-rev" % number)

    def write_revision(self, fields, number=1):
        self.archive.mkdir(exist_ok=True)
        # Non-canonical container encoding is intentional: the checksum uses
        # canonical bytes of the *fields*, not the bytes of this file.
        self.rev_path(number).write_text(json.dumps(fields, indent=2), encoding="utf-8")

    def test_main_return_codes_including_argparse(self):
        self.assertIn("--help", self.cli(0, "--help"))
        self.assertIn("NEUER_ORDNER", self.cli(0, "restore", "--help"))
        for args in ((), ("unbekannt", self.archive), ("restore", self.archive, 1),
                     ("check", self.archive, "keine-zahl"), ("save", self.archive, self.source)):
            with self.subTest(args=args):
                self.cli(2, *args)
        output = self.cli(1, "save", self.archive, self.source, "--label", "Fehlende Quelle")
        self.assertIn("Quelle: Datei oder Ordner fehlt.", output)
        self.assertIn("Label", self.save(label=" ", expected=1))
        self.assertFalse(self.rev_path(1).exists())
        self.save()

    def test_projects_v1_through_v5_in_one_series_and_selected_restore(self):
        sources = [V1] + [(EXAMPLES / name).read_bytes() for name in (
            "symbolik.json", "kontaktplan.json", "funktionsplan.json", "schrittkette.json")]
        labels = ("Anlauf", "Symbolik", "Kontaktplan", "Funktionsplan", "Schrittkette")
        for number, (raw, label) in enumerate(zip(sources, labels), 1):
            with self.subTest(version=number):
                self.save(raw, "  " + label + "  ")
                self.assertEqual(self.source.read_bytes(), raw)
                path = self.rev_path(number)
                self.assertLessEqual(path.stat().st_size, CONTAINER_LIMIT)
                fields = json.loads(path.read_text(encoding="utf-8"))
                fixed = revision(raw, number)
                self.assertEqual(set(fields), set(fixed))
                for key in ("format", "version", "number", "source", "sha256"):
                    self.assertEqual(fields[key], fixed[key], key)
                self.assertIs(type(fields["number"]), int)
                self.assertIs(type(fields["version"]), int)
                self.assertEqual(fields["label"], label)
                stamp = fields["created_utc"]
                self.assertRegex(stamp, r"^" + ISO_SECOND + r"(?:\.[0-9]+)?Z\Z")
                datetime.fromisoformat(stamp[:19])  # Also reject impossible calendar dates.
                self.assertEqual(fields["checksum"], seal(fields)["checksum"])

        self.assertEqual(set(self.archive.iterdir()), {self.rev_path(i) for i in range(1, 6)})
        listing = self.cli(0, "list", self.archive)
        for number, (raw, label) in enumerate(zip(sources, labels), 1):
            with self.subTest(listed=number):
                rows = [line for line in listing.splitlines() if sha(raw) in line]
                self.assertEqual(len(rows), 1)
                utc = ISO_SECOND + r"(?:\.[0-9]+)?(?:Z|\+00:00)"
                self.assertRegex(rows[0], utc)
                self.assertRegex(re.sub(utc, "", rows[0]), r"(?<!\w)0*" + str(number) + r"(?!\w)")
                self.assertRegex(rows[0], r"\bV" + str(number) + r"\b")
                self.assertIn(label, rows[0])
                self.assertTrue(self.cli(0, "check", self.archive, number).strip())
        self.assertNotIn("S9.Q0 := S5.I0", listing)
        self.assertNotIn("Lampe := Start", listing)
        self.cli(1, "check", self.archive, 6)
        self.cli(1, "restore", self.archive, 6, self.restored)
        self.assertFalse(self.restored.exists())
        # Restore every explicitly selected revision even though the source now contains V5.
        for number, raw in enumerate(sources, 1):
            with self.subTest(series="V1–V5", restored=number):
                target = self.restored if number == 1 else self.root / f"stand-{number:04d}"
                self.assert_restore_bytes(number, target, raw)
        self.assertEqual(self.source.read_bytes(), sources[-1])

        updated = sources[-1] + b" \t\r\n"
        self.save(updated, "Schrittkette aktualisiert")
        for number, raw in enumerate([*sources, updated], 1):
            with self.subTest(series="fortgeschrieben", restored=number):
                target = self.root / f"fortgeschrieben-{number:04d}"
                self.assert_restore_bytes(number, target, raw)
        self.assertEqual(self.source.read_bytes(), updated)

    def assert_restore_bytes(self, number, target, raw):
        self.assertFalse(target.exists())
        self.cli(0, "restore", self.archive, number, target)
        project = target / "projekt.json"
        self.assertEqual(list(target.iterdir()), [project])
        self.assertEqual(project.read_bytes(), raw)

    def test_save_validates_unicode_labels_by_character(self):
        label = "ä" * 79 + "🧪"
        self.save(label=label)
        fields = json.loads(self.rev_path(1).read_text(encoding="utf-8"))
        self.assertEqual(fields["checksum"], seal(fields)["checksum"])
        self.assertIn(label, self.cli(0, "list", self.archive))
        for bad in (" \t ", label + "ä", "A\nB", "A\rB", "A\x01B", "A\x85B", "A\u2028B", "A\ud800B"):
            with self.subTest(label=bad):
                self.save(label=bad, expected=1)
                self.assertFalse(self.rev_path(2).exists())

    def test_project_64_kib_limit_counts_original_utf8_bytes(self):
        prefix = V1.replace(b"Anlauf", "Anläuf".encode("utf-8"))  # One extra byte, same character count.
        at_limit = prefix.ljust(SOURCE_LIMIT, b" ")
        self.save(at_limit)
        self.cli(0, "check", self.archive, 1)
        self.cli(0, "restore", self.archive, 1, self.restored)
        self.assertEqual((self.restored / "projekt.json").read_bytes(), at_limit)
        over = at_limit + b" "
        self.assertEqual(len(over.decode("utf-8")), SOURCE_LIMIT)
        self.save(over, expected=1)
        self.assertFalse(self.rev_path(2).exists())
        # A manually sealed container cannot bypass the source-size check.
        self.write_revision(revision(over, 2), 2)
        self.cli(1, "check", self.archive, 2)

    def test_container_512_kib_limit_includes_json_whitespace(self):
        self.write_revision(revision())
        path = self.rev_path(1)
        at_limit = path.read_bytes().ljust(CONTAINER_LIMIT, b" ")
        path.write_bytes(at_limit)
        self.cli(0, "check", self.archive, 1)
        path.write_bytes(at_limit + b" ")
        self.cli(1, "check", self.archive, 1)

    def test_strict_revision_schema_even_with_matching_checksum(self):
        good = revision()
        mutations = (
            {"format": "fremd"}, {"version": 2}, {"version": True}, {"version": 1.0},
            {"number": True}, {"number": 1.0}, {"number": 2}, {"number": "1"},
            {"label": 1}, {"label": ""}, {"label": " Anlauf "}, {"label": "ä" * 81},
            {"label": "A\nB"}, {"label": "A\x00B"}, {"label": "A\u2029B"},
            {"created_utc": "2025-02-30T04:05:06Z"}, {"created_utc": "2025-02-13Z"},
            {"created_utc": "2025-02-13T04:05:06+01:00"}, {"created_utc": 0},
            {"sha256": good["sha256"].upper()}, {"source": [good["source"]]}, {"extra": 1},
        )
        for changes in mutations:
            with self.subTest(changes=changes):
                self.write_revision(seal(dict(good, **changes)))
                self.cli(1, "check", self.archive, 1)
        for field in good:
            with self.subTest(missing=field):
                fields = seal({k: v for k, v in good.items() if k != field})
                if field == "checksum":
                    del fields[field]
                self.write_revision(fields)
                self.cli(1, "check", self.archive, 1)

    def test_duplicate_fields_invalid_utf8_and_surrogates_are_rejected(self):
        good = revision()
        self.write_revision(good)
        original = self.rev_path(1).read_bytes()
        # Duplicating the same value preserves both hashes after a lossy decode.
        invalid = (b'{"number": 1,' + original[1:], original + b"\xff",
                   original + b"{}", json.dumps(dict(good, label="\ud800")).encode("ascii"),
                   json.dumps(dict(good, source="\ud800")).encode("ascii"))
        for index, raw in enumerate(invalid):
            with self.subTest(case=index):
                self.rev_path(1).write_bytes(raw)
                self.cli(1, "check", self.archive, 1)

    def test_each_checksum_is_checked_independently(self):
        good = revision()
        wrong_project = seal(dict(good, sha256=corrupt_hash(good["sha256"])))
        wrong_container = dict(good, checksum=corrupt_hash(good["checksum"]))
        for field, fields in (("sha256", wrong_project), ("checksum", wrong_container)):
            with self.subTest(field=field):
                self.write_revision(fields)
                self.cli(1, "check", self.archive, 1)
                self.cli(1, "restore", self.archive, 1, self.restored)
                self.assertFalse(self.restored.exists())

    def test_real_project_validation_after_two_correct_checksums(self):
        invalid = {
            "utf8-bom": b"\xef\xbb\xbf" + V1,
            "duplicate-project-key": V1.replace(b'"version": 1', b'"version": 1, "version": 1'),
            "bool-version": V1.replace(b'"version": 1', b'"version": true'),
            "hardware-only": (EXAMPLES / "schalter-schuetz.json").read_bytes(),
            "invalid-st": V1.replace(b"S5.I0", b"PRIVATE_ST_MARKER"),
            "empty-v2-symbols": b'{"version":2,"addresses":[5],"program":"","symbols":[]}',
            "invalid-kop": (EXAMPLES / "kontaktplan.json").read_bytes().replace(b'"KOP"', b'"SFC"'),
            "invalid-fup": (EXAMPLES / "funktionsplan.json").read_bytes().replace(b'"to":4', b'"to":65535'),
            "invalid-sfc": (EXAMPLES / "schrittkette.json").read_bytes().replace(b'"initial":false', b'"initial":true'),
        }
        self.save(b"\xff", expected=1)
        self.assertFalse(self.rev_path(1).exists())
        for name, raw in invalid.items():
            with self.subTest(project=name):
                output = self.save(raw, expected=1)
                self.assertNotIn("private_st_marker", output.casefold())
                self.assertFalse(self.rev_path(1).exists())
        for name, raw in invalid.items():
            with self.subTest(sealed_project=name):
                self.write_revision(revision(raw))
                for command in (("check", self.archive, 1), ("restore", self.archive, 1, self.restored)):
                    output = self.cli(1, *command)
                    self.assertNotIn("private_st_marker", output.casefold())
                self.assertFalse(self.restored.exists())

    def test_broken_middle_revision_blocks_list_and_save_but_not_targeted_restore(self):
        surviving = (EXAMPLES / "schrittkette.json").read_bytes()
        for number, raw in enumerate((V1, V1, surviving), 1):
            self.write_revision(revision(raw, number), number)
        damaged = self.rev_path(2)
        damaged.write_bytes(b"not JSON")
        before = {path.name: path.read_bytes() for path in self.archive.iterdir()}
        for output in (self.cli(1, "list", self.archive), self.save(expected=1)):
            self.assertRegex(output, r"(?<!\d)0*2(?!\d)")
        self.assertEqual({path.name: path.read_bytes() for path in self.archive.iterdir()}, before)
        self.cli(0, "check", self.archive, 3)
        self.cli(0, "restore", self.archive, 3, self.restored)
        self.assertEqual((self.restored / "projekt.json").read_bytes(), surviving)

    def test_gap_cannot_be_filled_or_appended_over(self):
        for number in (1, 3):
            self.write_revision(revision(number=number), number)
        self.cli(1, "list", self.archive)
        self.save(expected=1)
        self.assertEqual(set(self.archive.iterdir()), {self.rev_path(1), self.rev_path(3)})
        self.cli(0, "check", self.archive, 3)

    def test_archive_capacity_accepts_revision_256_but_no_257(self):
        for number in range(1, 256):
            self.write_revision(revision(number=number), number)
        self.save()
        last = self.rev_path(256).read_bytes()
        self.cli(0, "check", self.archive, 256)
        self.save(label="Über Grenze", expected=1)
        self.assertEqual(self.rev_path(256).read_bytes(), last)
        self.assertEqual(set(self.archive.iterdir()), {self.rev_path(i) for i in range(1, 257)})


if __name__ == "__main__":
    unittest.main()
