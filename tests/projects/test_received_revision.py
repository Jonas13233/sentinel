"""Nur lokale Empfangskonsole, temporäre Ordner, keine Geräte."""

from dataclasses import replace
from io import StringIO
import json
import os
import stat
import unittest
from unittest.mock import patch

import profile_transfer as transfer
import project_versions as versions
from dp_profile import ProfileScan
from runtime import ScanError
from sentinel.native.rust_scan import LIBRARY, RustScan
from sentinel.projects import profile_console as console
from tests.projects.test_package_versions import encode, seal, sha
from tests.projects.test_profile_transfer import Fixture


@unittest.skipUnless(transfer._SENDER.is_file(), "Rust-V2-Sender lokal bauen")
class Received(Fixture):
    def setUp(self):
        super().setUp()
        self.dest = self.path.parent / "Sicherung ä"
        self.dest.mkdir(mode=0o700)
        for target in ("dp_shadow._run", "dp_runner.open_bus", "project_versions._restore"):
            guard = patch(target, side_effect=AssertionError)
            guard.start()
            self.addCleanup(guard.stop)

    def receive(self):
        message = self.command(self.line)
        job = self.station.install(message.split()[-1])
        self.assertEqual(job.received_sha256, sha(self.raw))
        return job

    def save(self, job):
        return f"empfang-sichern {job.installation} {sha(self.raw)} {self.dest}"

    def test_exact_last_number_max_bytes_no_source_or_second_sender(self):
        self.raw = encode(seal(dict(json.loads(self.raw), number=256))).ljust(512*1024)
        self.path = self.path.with_name("0256.sentinel-rev")
        self.path.write_bytes(self.raw)
        self.line = f"v2-empfangen {sha(self.raw).upper()} {self.path}"
        job = self.receive()
        self.path.unlink()
        line = self.save(job).replace(sha(self.raw), sha(self.raw).upper())
        with (patch.object(transfer, "_send", side_effect=AssertionError),
              patch.object(versions.PackageRevision, "read", side_effect=AssertionError)):
            result = self.command(line)
        self.assertIn(f"RAM-Stand {job.installation} · V2 · 0256.sentinel-rev", result)
        self.assertIn("Revisionsdatei SHA-256: "+sha(self.raw), result)
        self.assertIn("Empfang gesichert", result)
        self.assertIs(job, self.station.installed)
        target = self.dest / self.path.name
        self.assertEqual(list(self.dest.iterdir()), [target])
        self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o600)
        self.assertEqual(versions.PackageRevision.read(target), job.package.revision)
        self.assertEqual(target.read_bytes(), self.raw)

    @unittest.skipUnless(LIBRARY.is_file(), "optionaler Rust-Kern nicht gebaut")
    def test_graph_recheck_all_masks_and_native_failure_without_resend(self):
        from tests.projects.test_graph_transfer import CASES, GraphTransfer

        evaluate = ProfileScan.evaluate
        for case in CASES:
            lang, graph, _, _ = case
            t = GraphTransfer()
            self.addCleanup(t.doCleanups)
            t.setUp()
            line = t.request(case, graph.boundary(12) if lang == "kop" else graph.network(12))
            backend = RustScan(force=True)
            job = t.station.install(t.command(line, backend).split()[-1])
            t.path.unlink()
            dest = self.dest / lang
            dest.mkdir(mode=0o700)
            save = f"empfang-sichern {job.installation} {sha(t.raw)} {dest}"
            masks = []

            def observe(scan, *args, **kwargs):
                if kwargs.get("with_inputs"):
                    masks.append(kwargs["now_ns"])
                return evaluate(scan, *args, **kwargs)

            with patch.object(transfer, "_send", side_effect=AssertionError):
                with patch.object(backend, "_execute_flow", return_value=1) as bad, self.assertRaises(ScanError):
                    t.command(save)
                bad.assert_called_once()
                self.assertEqual(list(dest.iterdir()), [])
                self.assertIs(t.station.installed, job)
                with patch.object(ProfileScan, "evaluate", observe):
                    self.assertIn("Empfang gesichert", t.command(save))
                self.assertEqual(masks, list(range(4096)))
                self.assertEqual((dest / t.path.name).read_bytes(), t.raw)

    def test_only_confirmed_channel_not_direct_or_service(self):
        job = self.t.install()
        with self.assertRaisesRegex(ValueError, "Projektkanal"):
            self.command(self.save(job))
        job = self.receive()
        with self.assertRaisesRegex(ValueError, "Unbekannter"):
            console._command(self.station, self.save(job))
        newer = self.t.install()  # dieselben Bytes direkt, kein Empfang
        with self.assertRaisesRegex(ValueError, "RAM-Stand"):
            self.command(self.save(job))
        with self.assertRaisesRegex(ValueError, "Projektkanal"):
            self.command(self.save(newer))
        self.assertEqual(list(self.dest.iterdir()), [])

    def test_pending_offer_consumed_without_saving_or_installing(self):
        old = self.receive()
        code = self.command(self.line).split()[-1]
        with self.assertRaisesRegex(ValueError, "Offene Übernahme"):
            self.command(self.save(old))
        with self.assertRaisesRegex(ValueError, "offene Prüfung"):
            self.station.install(code)
        self.assertIs(self.station.installed, old)
        self.assertEqual(list(self.dest.iterdir()), [])

    def test_incorrect_id_hash_path_or_ram_no_write(self):
        job = self.receive()
        line = self.save(job)
        with patch.object(console, "_export_new", side_effect=AssertionError):
            for bad in (line.replace(job.installation, "abc"), line.replace(sha(self.raw), "0"*64),
                        line.replace(sha(self.raw), ""), line.replace(str(self.dest), ""),
                        line+" ", line+"\t", line+"ä"*2100):
                with self.assertRaises(ValueError):
                    self.command(bad)
            for changed in (replace(job, received_sha256="a"*64),
                            replace(job, package=replace(job.package, profile=job.target+b" "))):
                self.station._installed = changed
                with self.assertRaises(ValueError):
                    self.command(line)
        self.assertEqual(list(self.dest.iterdir()), [])

    def test_nonempty_wrong_permissions_and_link(self):
        job = self.receive()
        line = self.save(job)
        link = self.dest.with_name("Link")
        link.symlink_to(self.dest)
        with self.assertRaises(ValueError):
            self.command(line.replace(str(self.dest), str(link)))
        self.dest.chmod(0o755)
        with self.assertRaisesRegex(ValueError, "0700"):
            self.command(line)
        self.dest.chmod(0o700)
        for name in (self.path.name, "fremd"):
            other = self.dest / name
            other.write_bytes(b"fremd")
            with self.assertRaisesRegex(ValueError, "Leerer"):
                self.command(line)
            self.assertEqual(list(self.dest.iterdir()), [other])
            self.assertEqual(other.read_bytes(), b"fremd")
            other.unlink()

    def test_changed_installation_before_publication(self):
        job = self.receive()
        sync = os.fsync

        def switch(fd):
            sync(fd)
            self.station._installed = replace(job)

        with patch.object(os, "fsync", switch), self.assertRaisesRegex(ValueError, "RAM-Stand"):
            self.command(self.save(job))
        self.assertEqual(list(self.dest.iterdir()), [])

    def test_second_export_no_other_number_in_same_empty_directory(self):
        job = self.receive()
        link = os.link
        rejected = []

        def compete(src, dst, **kwargs):
            if dst == self.path.name:
                with self.assertRaisesRegex(ValueError, "exklusiv") as error:
                    versions._export_new(self.dest, "0002.sentinel-rev", b"2", require_empty=True)
                rejected.append(error.exception)
            return link(src, dst, **kwargs)

        with (patch.object(os, "link", compete),
              patch.object(os, "supports_follow_symlinks", os.supports_follow_symlinks | {compete})):
            self.assertIn("Empfang gesichert", self.command(self.save(job)))
        self.assertEqual(len(rejected), 1)
        self.assertEqual(list(self.dest.iterdir()), [self.dest / self.path.name])
        # Sperre nach Schließen weg, beim zweiten Versuch ist das Ziel nicht mehr leer.
        with self.assertRaisesRegex(ValueError, "Leerer"):
            self.command(self.save(job))

    def test_unrelated_writer_ignoring_lock_after_link(self):
        job = self.receive()
        sync = os.fsync

        def add_other(fd):
            sync(fd)
            if stat.S_ISDIR(os.fstat(fd).st_mode):
                (self.dest / "fremd").write_bytes(b"fremd")

        with patch.object(os, "fsync", add_other), self.assertRaises(versions.ExportUnconfirmed):
            self.command(self.save(job))
        self.assertEqual((self.dest / "fremd").read_bytes(), b"fremd")
        self.assertEqual((self.dest / self.path.name).read_bytes(), self.raw)

    def test_late_failures_abort_without_repeat_or_delete(self):
        job = self.receive()
        line = self.save(job)
        sync = os.fsync
        target = self.dest / self.path.name

        class Short(StringIO):
            def write(self, text):
                if "Empfang gesichert" in text:
                    return super().write(text[:-1])
                return super().write(text)

        def finish(fd):
            sync(fd)
            if stat.S_ISDIR(os.fstat(fd).st_mode):
                if fault == "wechsel":
                    self.station._installed = replace(job)
                elif fault == "sync":
                    raise OSError("privat")

        for fault in ("wechsel", "sync", "kurz"):
            self.station._installed = job
            reader = StringIO(line+"\n"+line+"\nende\n")
            out = Short() if fault == "kurz" else StringIO()
            err = StringIO()
            with (self.subTest(fault=fault), patch.object(os, "fsync", finish),
                  patch.object(console, "ProfileStation", return_value=self.station),
                  patch("sys.stdin", reader), patch("sys.stdout", out), patch("sys.stderr", err)):
                self.assertEqual(transfer.main([]), 1)
            self.assertIn("Datei kann bereits vorliegen", err.getvalue())
            self.assertNotIn("privat", err.getvalue())
            if fault != "kurz":
                self.assertNotIn("Empfang gesichert", out.getvalue())
            self.assertEqual(reader.read(), line+"\nende\n")
            self.assertEqual(target.read_bytes(), self.raw)
            target.unlink()
