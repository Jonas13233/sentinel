"""Mischprofil-Archiv: nur private Testpfade, kein Scan, kein Adapter."""

from contextlib import redirect_stderr, redirect_stdout
import io
import json
from pathlib import Path
import stat
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from sentinel.projects.profile_console import ProfileStation
from project_versions import main
from tests.profibus.test_dp_profile import encode
from tests.projects.test_project_versions import EXAMPLES, V1, seal, sha


MODE = "--mischprofil"
RAW = (EXAMPLES / "mischprofil.shadow.json").read_bytes()
OUTPUT = "mischprofil.shadow.json"


class ProfileVersionsTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.source = self.root / "quelle.json"
        self.archive = self.root / "archiv"
        self.target = self.root / "wiederhergestellt"
        self.first = self.archive / "0001.sentinel-rev"

    def cli(self, *args, status=0, mixed=True):
        out, err = io.StringIO(), io.StringIO()
        argv = ([MODE] if mixed else []) + list(map(str, args))
        with (redirect_stdout(out), redirect_stderr(err),
              patch("runtime.Runtime.scan", side_effect=AssertionError),
              patch("runtime.Runtime.set_mode", side_effect=AssertionError),
              patch("dp_shadow._pinned_port", side_effect=AssertionError),
              patch("sentinel.projects.profile_console.ProfileStation.install", side_effect=AssertionError)):
            code = main(argv)
        self.assertEqual(code, status, out.getvalue() + err.getvalue())
        if status:
            self.assertTrue(err.getvalue())
            self.assertFalse(out.getvalue())
        else:
            self.assertFalse(err.getvalue())
        return err.getvalue() if status else out.getvalue()

    def save(self, raw, *, status=0, mixed=True):
        self.source.write_bytes(raw)
        return self.cli("save", self.archive, self.source, "--label", "Prüfung", status=status, mixed=mixed)

    def test_exact_restore_and_explicit_reinstallation_only(self):
        raw = RAW.replace(b"\n", b"\r\n").replace(b"S7.I31", "(* Grüße *) S7.I31".encode())
        self.save(raw)
        self.save(encode())
        station = ProfileStation()
        job = station.install(station.prepare(self.source)["confirmation"])
        listing = self.cli("list", self.archive)
        self.assertEqual(listing.count("Mischprofil V1"), 2)
        self.assertIn(sha(raw), listing)
        self.assertIn(sha(encode()), listing)
        self.assertIn(sha(raw), self.cli("check", self.archive, 1))
        self.assertIn(OUTPUT, self.cli("restore", self.archive, 1, self.target))
        restored = self.target / OUTPUT
        self.assertEqual(list(self.target.iterdir()), [restored])
        self.assertEqual(restored.read_bytes(), raw)
        self.assertEqual(self.source.read_bytes(), encode())
        self.assertEqual(stat.S_IMODE(restored.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(self.target.stat().st_mode), 0o700)
        self.assertIs(station.installed, job)
        self.assertEqual(station.compare(restored), (False, False))
        proposal = station.prepare(restored)
        self.assertIs(station.installed, job)
        changed = station.install(proposal["confirmation"])
        self.assertNotEqual(job.installation, changed.installation)
        self.assertEqual(station.compare(restored), (True, True))
        self.assertEqual(changed.source, raw)

    def test_formats_are_not_auto_detected_or_appended_to_one_another(self):
        self.save(RAW, mixed=False, status=1)
        self.save(V1, status=1)
        self.assertFalse(self.archive.exists())
        for mixed, source, other in ((True, RAW, V1), (False, V1, RAW)):
            self.archive = self.root / str(mixed)
            self.save(source, mixed=mixed)
            first = self.archive / "0001.sentinel-rev"
            before = first.read_bytes()
            self.save(other, mixed=not mixed, status=1)
            for args in (("list", self.archive), ("check", self.archive, 1),
                         ("restore", self.archive, 1, self.target)):
                self.cli(*args, mixed=not mixed, status=1)
            self.assertFalse(self.target.exists())
            self.assertEqual(list(self.archive.iterdir()), [first])
            self.assertEqual(first.read_bytes(), before)

    def test_both_checksums_and_real_profile_validation_even_after_resealing(self):
        self.save(RAW)
        good = json.loads(self.first.read_bytes())
        self.assertEqual(good["format"], "sentinel-dp-shadow-revision")
        self.assertEqual(good, seal(good))
        bad = [dict(good, label="geändert"), seal(dict(good, sha256="0"*64)),
               seal(dict(good, format="sentinel-project-revision"))]
        for raw in (V1, encode(master=2), encode(program="S3.Q1 := S1.I0;"),
                    encode(program="S2.Q0 := S3.I32;"), encode(program="PRIVATE_MARKER;"),
                    RAW.replace(b'"master": 0', b'"master": 0, "master": 1'),
                    RAW.ljust(65537)):
            bad.append(seal(dict(good, source=raw.decode(), sha256=sha(raw))))
        for item in bad:
            self.first.write_text(json.dumps(item), encoding="utf-8")
            self.assertNotIn("PRIVATE_MARKER", self.cli("check", self.archive, 1, status=1))
            self.cli("restore", self.archive, 1, self.target, status=1)
            self.assertFalse(self.target.exists())

    def test_input_boundaries_and_reset_only_on_explicit_new_destination(self):
        self.save(RAW.ljust(65537), status=1)
        self.save(RAW.ljust(65536))
        self.cli("restore", self.archive, 1, self.archive / "kopie", status=1)
        self.assertFalse((self.archive / "kopie").exists())
        self.target.mkdir()
        original = self.target / OUTPUT
        original.write_bytes(encode())
        self.cli("restore", self.archive, 1, self.target, status=1)
        self.assertEqual(original.read_bytes(), encode())
        self.cli("restore", self.archive, 1, self.root / "kopie")
        self.assertEqual((self.root / "kopie" / OUTPUT).read_bytes(), RAW.ljust(65536))

    def test_damaged_middle_does_not_prevent_targeted_rescue(self):
        self.save(encode())
        self.save(encode(master=9))
        self.save(RAW)
        (self.archive / "0002.sentinel-rev").write_bytes(b"{")
        self.cli("list", self.archive, status=1)
        self.save(RAW, status=1)
        self.assertFalse((self.archive / "0004.sentinel-rev").exists())
        self.cli("restore", self.archive, 3, self.target)
        self.assertEqual((self.target / OUTPUT).read_bytes(), RAW)

    def test_cli_requires_full_explicit_option_and_regular_source(self):
        self.source.symlink_to(EXAMPLES / "mischprofil.shadow.json")
        args = ("save", self.archive, self.source, "--label", "Stand")
        self.cli("--misch", *args, mixed=False, status=2)
        self.cli(*args, status=1)
        self.assertFalse(self.archive.exists())
