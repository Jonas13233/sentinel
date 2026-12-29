"""Lokale SFC-Paare: nur temporäre Verzeichnisse und künstliche Signalfolgen."""

from contextlib import ExitStack, redirect_stderr, redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import stat
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import project_versions as versions
import sfc_profile
from sentinel.native.rust_scan import LIBRARY, RustScan
from tests.projects.test_package_versions import encode
from tests.projects.test_project_versions import seal, sha
from tests.projects.test_sfc_profile import CHANNELS, ROOT, SEQUENCE, SOURCE, cycle, large, tagged


FLAG = "--sfc-paar"
PROJECT = "schrittkette.json"
MAP = "schrittkette.kanaele.json"


class SfcVersions(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.folder = self.root / "Paar mit Leerzeichen"
        self.folder.mkdir(mode=0o700)
        self.archive = self.root / "Sicherungen"
        self.first = self.archive / "0001.sentinel-rev"
        self.dest = self.root / "Alt"
        self.write(SOURCE, CHANNELS)

    def write(self, source, mapping):
        (self.folder / PROJECT).write_bytes(source)
        (self.folder / MAP).write_bytes(mapping)

    def cli(self, op, *args, status=0, flags=(FLAG,)):
        out, err = StringIO(), StringIO()
        with ExitStack() as stack:
            stack.enter_context(redirect_stdout(out))
            stack.enter_context(redirect_stderr(err))
            for name in ("runtime.Runtime.scan", "runtime.Runtime.set_mode", "runtime.Runtime.set_program",
                         "runtime.Runtime.enable_rust_scan",
                         "profile_map.graph_export_bytes", "dp_shadow._run", "project_versions.subprocess.run",
                         "sentinel.profibus.live_wire._DiagnosticLink.__enter__"):
                stack.enter_context(patch(name, side_effect=AssertionError(name)))
            result = versions.main([*flags, op, str(self.archive), *map(str, args)])
        text = out.getvalue() + err.getvalue()
        self.assertEqual(result, status, text)
        self.assertFalse(out.getvalue() if status else err.getvalue())
        for private in ("Linksweg", "Wahl", "Privatname", "SENTINEL-MISCHLAUF", " IW="):
            self.assertNotIn(private, text)
        return text

    def save(self, status=0):
        return self.cli("save", self.folder, "--label", "Prüfung", status=status)

    def restore(self, number, expected):
        self.cli("restore", number, self.dest)
        self.assertEqual(stat.S_IMODE(self.dest.stat().st_mode), 0o700)
        self.assertEqual({p.name for p in self.dest.iterdir()}, {PROJECT, MAP})
        for name in (PROJECT, MAP):
            self.assertEqual(stat.S_IMODE((self.dest / name).stat().st_mode), 0o600)
        pair = tuple((self.dest / name).read_bytes() for name in (PROJECT, MAP))
        self.assertEqual(pair, expected)
        return pair

    def test_two_revisions_restore_exact_bytes_and_different_outputs(self):
        os.mkfifo(self.folder / "schrittkette.sfcprobe")
        (self.folder / "mischprofil.shadow.json").write_text("Privatname")
        self.assertIn("0001", self.save())
        self.assertEqual(stat.S_IMODE(self.first.stat().st_mode), 0o600)
        record = json.loads(self.first.read_bytes())
        self.assertEqual(record["format"], "sentinel-sfc-pair-revision")
        self.assertEqual(record["source"], {PROJECT: SOURCE.decode(), MAP: CHANNELS.decode()})
        self.assertEqual(record["sha256"], sha(encode(record["source"])))
        self.assertEqual(record, seal(record))
        source = b" \r\n" + SOURCE + b"\r\n"
        links = json.loads(CHANNELS)["links"]
        links[3]["bit"] = 14
        second = source, tagged(source, links=links) + b"\r\n"
        self.write(*second)
        self.assertIn("0002", self.save())
        rows = self.cli("list").splitlines()
        self.assertEqual(len(rows), 2)
        self.assertNotEqual(rows[0].split("\t")[-1], rows[1].split("\t")[-1])
        self.assertIn(record["sha256"], rows[0])
        text = self.cli("check", 1)
        self.assertIn(record["sha256"], text)
        for name, data in ((PROJECT, SOURCE), (MAP, CHANNELS)):
            self.assertIn(f"{name} SHA-256: {sha(data)}", text)
            (self.folder / name).unlink()
        for number, pair, left in ((1, (SOURCE, CHANNELS), 32768), (2, second, 16384)):
            self.dest = self.root / f"Stand {number}"
            restored = self.restore(number, pair)
            samples = sfc_profile.probe(*restored, SEQUENCE)
            self.assertEqual(samples, sfc_profile.probe(*pair, SEQUENCE))
            self.assertEqual([(r.executed, r.following) for r in samples],
                             [(1, 2), (2, 2), (2, 4), (4, 1), (1, 3), (3, 4), (4, 4)])
            self.assertEqual([r.stations[1][2] for r in samples], [0, left, left, 0, 0, 1, 0])
            self.assertEqual([r.stations[0][2] for r in samples], [0, 0, 0, 8, 0, 0, 8])
            self.cli("restore", 3 - number, self.dest, status=1)
            self.assertEqual((self.dest / MAP).read_bytes(), pair[1])

    def test_other_project_languages_and_invalid_binding_never_create_archive(self):
        links = json.loads(CHANNELS)["links"]
        for name in ("symbolik", "kontaktplan", "funktionsplan"):
            source = (ROOT / (name + ".json")).read_bytes()
            self.write(source, tagged(source))
            self.save(1)
        broken = SOURCE.replace(b'"to":2', b'"to":99')
        for pair in ((SOURCE + b" ", CHANNELS), (broken, tagged(broken)),
                     (SOURCE, tagged(master=5)), (SOURCE, tagged(links=links[1:])),
                     (SOURCE, tagged(links=links + links[:1])), (SOURCE, CHANNELS.replace(b"Wahl", b"Privatname")),
                     (SOURCE, CHANNELS.replace(b'"bit": 31', b'"bit": 32')),
                     (SOURCE, b"\xff"), (b"\xff", CHANNELS)):
            self.write(*pair)
            self.save(1)
        self.assertFalse(self.archive.exists())

    def test_wrong_kind_mixed_flags_and_transport_are_rejected(self):
        self.save()
        for flag in ("--bedienprojekt", "--mischprofil", "--mischpaket", "--kop-paket", "--fup-paket"):
            self.cli("list", flags=(flag,), status=1)
            self.cli("list", flags=(FLAG, flag), status=2)
        self.cli("list", flags=(), status=1)
        revision = versions.PackageRevision.read(self.first)
        for language in ("V2", "KOP", "FUP", "SFC"):
            with self.assertRaises(ValueError):
                revision.unpack(language)
        self.assertFalse(self.dest.exists())

    def test_resealed_invalid_pair_cannot_be_restored_or_extended(self):
        self.save()
        self.save()
        record = json.loads(self.first.read_bytes())
        for fields in ({PROJECT: SOURCE.decode() + " "}, {MAP: "{}"}, {"../extra": "Privatname"}):
            source = {**record["source"], **fields}
            changed = seal({**record, "source": source, "sha256": sha(encode(source))})
            self.first.write_bytes(encode(changed))
            self.cli("list", status=1)
            self.cli("check", 1, status=1)
            self.cli("restore", 1, self.dest, status=1)
            self.save(1)
            self.assertFalse(self.dest.exists())
            self.assertFalse((self.archive / "0003.sentinel-rev").exists())
        self.restore(2, (SOURCE, CHANNELS))

    def test_limits_and_nonregular_sources(self):
        path = self.folder / MAP
        path.unlink()
        self.save(1)
        path.symlink_to(ROOT / MAP)
        self.save(1)
        path.unlink()
        os.mkfifo(path)
        self.save(1)
        path.unlink()
        source = SOURCE.ljust(65536)
        mapping = tagged(source).ljust(65536)
        for pair in ((source + b" ", mapping), (source, mapping + b" ")):
            self.write(*pair)
            self.assertIn("64 KiB", self.save(1))
        self.assertFalse(self.archive.exists())
        self.write(source, mapping)
        self.save()
        self.restore(1, (source, mapping))

    def test_changed_first_file_before_final_readback_prevents_publication(self):
        self.save()
        publish = versions._publish

        def change(directory, parent, name, data, result):
            publish(directory, parent, name, data, result)
            if name == MAP:
                fd = os.open(PROJECT, os.O_WRONLY, dir_fd=directory)
                with os.fdopen(fd, "wb") as stream:
                    stream.write(b"changed")

        with patch.object(versions, "_publish", change), patch.object(versions, "_rename_new", side_effect=AssertionError):
            self.assertIn("Rücklesung", self.cli("restore", 1, self.dest, status=1))
        self.assertEqual(set(self.root.iterdir()), {self.folder, self.archive})

    def test_stray_file_not_published_or_deleted(self):
        self.save()
        publish = versions._publish

        def extra(directory, parent, name, data, result):
            publish(directory, parent, name, data, result)
            if name == MAP:
                fd = os.open("extra", os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600, dir_fd=directory)
                with os.fdopen(fd, "wb") as stream:
                    stream.write(b"Privatname")

        with patch.object(versions, "_publish", extra), patch.object(versions, "_rename_new", side_effect=AssertionError):
            text = self.cli("restore", 1, self.dest, status=1)
        self.assertIn("Unerwarteter Eintrag", text)
        self.assertIn("Bereinigung", text)
        self.assertFalse(self.dest.exists())
        temporary, = self.root.glob(".sentinel-tmp-*")
        self.assertEqual(list(temporary.iterdir()), [temporary / "extra"])
        self.assertEqual((temporary / "extra").read_bytes(), b"Privatname")

    def test_noninitial_or_unconfirmed_core_is_not_archived(self):
        for method, result in (("sfc_position", (1, 1)), ("confirms_words", 1)):
            with patch("runtime.Runtime." + method, return_value=result):
                self.save(1)
        self.assertFalse(self.archive.exists())

    @unittest.skipUnless(LIBRARY.is_file(), "Rust-Bibliothek lokal bauen")
    def test_maximum_graph_has_same_signal_sequence_with_rust_after_restore(self):
        pair = large()
        self.write(*pair)
        self.save()
        restored = self.restore(1, pair)
        sequence = [cycle(i % 2) for i in range(256)]
        expected = sfc_profile.probe(*pair, sequence)
        actual = sfc_profile.probe(*restored, sequence, rust_backend=RustScan())
        self.assertEqual((len(expected), actual), (256, expected))
