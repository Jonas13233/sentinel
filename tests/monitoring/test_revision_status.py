"""Revisionsstand mit Originalarchiv, Speicherbus und anonymer Linux-Pipe."""

from contextlib import redirect_stderr, redirect_stdout
from hashlib import sha256
from io import StringIO
import os
import unittest
from unittest.mock import patch

from project_versions import PackageRevision
from sentinel.profibus.shadow_service import Progress
from sentinel.projects.revision_run import RevisionBinding
import shadow_status as status
from tests.projects import test_revision_run as fixtures


def digest(raw):
    return sha256(raw).hexdigest()


class RevisionStatus(unittest.TestCase):
    def setUp(self):
        self.now = 10
        clock = patch.object(status, "monotonic_ns", lambda: self.now)
        clock.start()
        self.addCleanup(clock.stop)

    def archive(self, language="V2", **options):
        case = fixtures.RevisionRun()
        self.addCleanup(case.doCleanups)
        case.prepare(language, **options)
        return case

    def pipe(self):
        r, w = os.pipe2(os.O_NONBLOCK | os.O_CLOEXEC)
        self.addCleanup(os.close, r)
        return r, w

    def reader(self, r, case):
        return status.Observer.from_revision(r, case.path, case.language, digest(case.raw))

    def identity(self, case):
        target = digest(case.files[2])
        return ("a" * 16, "b" * 32, target, target)

    def binding(self, case):
        return RevisionBinding.read(PackageRevision.read(case.path), case.language, digest(case.raw))[0]

    def record(self, case, count=1):
        run, ram, _, target = self.identity(case)
        return (f"SENTINEL-MISCHBLICK 2 REV {run} {ram} {digest(case.raw)} {target}"
                f" NULL {count} 256 {self.now} {self.now}\n").encode()

    def test_exact_record_all_intermediate_scans_and_expiry(self):
        case = self.archive(number=256)
        r, w = self.pipe()
        writer = status.Publisher(w, self.identity(case), 256, revision=self.binding(case))
        self.addCleanup(writer.close)
        reader = self.reader(r, case)
        case.path.unlink()  # Keine automatische Nachladung.
        progress = Progress()
        self.now = 10**19 - 1_000_000_000
        for n in range(1, 256):
            self.now += 1
            progress.scan(n, self.now)
            writer.publish(progress, lambda: True)
            wire = os.read(r, 512)
            self.assertEqual(wire, self.record(case, n))
            self.assertLessEqual(len(wire), 320)
            os.write(w, wire)
            item = reader.current()
            self.assertEqual(item.scans, n)
            self.assertIn("Sollrevision V2 0256 gleich · Plan und ST gleich", reader.describe(item))
        self.now += 299_999_999
        self.assertIs(reader.current(), item)
        self.now += 1
        self.assertIsNone(reader.current())
        progress.scan(256, self.now)
        writer.publish(progress, lambda: True)
        self.assertIsNone(reader.current())
        self.assertTrue(reader.ended)

    def test_no_version_fallback_or_changed_digest(self):
        a, b = self.archive(), self.archive(space=b" ")
        self.assertNotEqual(a.files[1], b.files[1])
        self.assertEqual(a.files[2], b.files[2])
        target = digest(a.files[2]).encode()
        good = self.record(a)
        v1 = ("SENTINEL-MISCHBLICK 1 " + " ".join(self.identity(a)) + " NULL 1 256 10 10\n").encode()
        for bad in (v1, good + v1, good + self.record(b, 2), good[:-1], good.replace(b" REV ", b" "),
                    good.replace(target, b"0"*64), good.replace(b"2 REV", b"1 REV"),
                    good.replace(target, b"0"*321), good + self.record(a, 2).replace(b"b"*32, b"c"*32),
                    good.replace(digest(a.raw).encode(), b"G"*64), good + b"IW=0\n"):
            with self.subTest(length=len(bad)):
                r, w = self.pipe()
                self.addCleanup(os.close, w)
                reader = self.reader(r, a)
                os.write(w, bad)
                with self.assertRaises(ValueError):
                    reader.current()
                self.assertTrue(reader.ended)
                self.assertIsNone(reader.current())
        r, w = self.pipe()
        self.addCleanup(os.close, w)
        reader = status.Observer(r, a.files[2])
        os.write(w, good)
        with self.assertRaises(ValueError):
            reader.current()
        self.assertTrue(reader.ended)

    def test_archive_limit_and_changed_number(self):
        a, b = self.archive(), self.archive(number=256)
        self.assertEqual(a.files, b.files)
        self.cli(a, self.record(b), digest(a.raw), 3)
        r, w = self.pipe()
        self.addCleanup(os.close, w)
        raw = a.raw.ljust(512 * 1024, b" ")
        a.path.write_bytes(raw)
        reader = status.Observer.from_revision(r, a.path, "V2", digest(raw))
        self.assertEqual(reader.source, digest(raw))
        raw += b" "
        a.path.write_bytes(raw)
        with self.assertRaises(ValueError):
            status.Observer.from_revision(r, a.path, "V2", digest(raw))

    def test_mismatch_and_cli_original_bytes(self):
        a, b = self.archive(), self.archive(space=b" ")
        for case, wire, expected, code in (
                (a, self.record(a), digest(a.raw), 0),
                (b, self.record(a), digest(b.raw), 3),
                (b, self.record(b), digest(a.raw), 1),
                (a, self.record(a), digest(a.files[2]), 1)):
            with self.subTest(code=code):
                self.cli(case, wire, expected, code)
        a.path.write_bytes(a.raw + b" ")
        self.cli(a, self.record(a), digest(a.raw), 1)

    def cli(self, case, wire, expected, code):
        r, w = os.pipe2(os.O_NONBLOCK | os.O_CLOEXEC)
        output = StringIO()
        with os.fdopen(r) as reader, os.fdopen(w, "wb", buffering=0) as writer:
            writer.write(wire)

            def show(stream, line):
                stream.write(line + "\n")
                writer.close()

            with (patch.object(status.sys, "stdin", reader), patch.object(status, "write_line", show),
                  redirect_stdout(output), redirect_stderr(StringIO())):
                result = status.main(["--revision", case.language, expected, str(case.path)])
        self.assertEqual(result, code)
        text = output.getvalue()
        if code == 1:
            self.assertNotIn("Momentaufnahme", text)
        else:
            same = "gleich" if code == 0 else "abweichend"
            self.assertIn(f"Sollrevision {case.language} 0001 {same} · Plan und ST gleich", text)
            self.assertIn("kein Betriebs- oder AUS-Nachweis", text)
            self.assertNotIn(expected, text)

    def test_bad_options_and_unrelated_target(self):
        case = self.archive()
        r, w = self.pipe()
        self.addCleanup(os.close, w)
        binding = self.binding(case)
        identity = self.identity(case)
        for hashes in ((identity[2], "0"*64), ("0"*64, identity[3]), ("0"*64, "0"*64)):
            with self.assertRaises(ValueError):
                status.Publisher(w, identity[:2] + hashes, 2, revision=binding)
        with self.assertRaises(ValueError):
            status.Observer.from_revision(r, case.path, "KOP", binding.revision)
        option = ["--revision", "V2", binding.revision]
        for args in (option * 2, ["--revision", "ST", binding.revision], ["--revision", "KOP", "a"*63]):
            with (redirect_stderr(StringIO()), patch.object(PackageRevision, "read", side_effect=AssertionError),
                  self.assertRaises(SystemExit) as exc):
                status.main([*args, str(case.path)])
            self.assertEqual(exc.exception.code, 2)
        fd = ["--stand-fd", str(w)]
        proof = ["--revisionsbeleg", binding.revision, "--runden-pruefsumme"]
        for options in (proof, fd, [*proof, *fd, "--stand-revision"], [*proof, "--local-engineering", "x"]):
            result = case.s.invoke(args=["--stand-revision", *options, *fixtures.service.ARGS])
            self.assertEqual((result[0], *result[3:]), (2, 0, 0))
        with self.assertRaises(BlockingIOError):
            os.read(r, 1)

    def test_service_to_cli_rejects_another_revision_with_the_same_target(self):
        reference = self.archive()
        case = self.archive(space=b" ")
        self.assertNotEqual(case.files[1], reference.files[1])
        self.assertEqual(case.files[2], reference.files[2])
        r, w = self.pipe()
        publish = status.Publisher.publish
        codes = []
        output = StringIO()

        def read_after_write(writer, progress, running):
            before = writer.last
            publish(writer, progress, running)
            if before == writer.last:
                return  # Poll ohne neue Meldung, z. B. nach Schließen des Kanals.
            self.assertEqual(writer.last, 1)

            # Der echte Leser liest direkt vom Dienst. Nach der ersten Ausgabe
            # endet der Kanal, nicht der Versuch.
            def show(stream, line):
                stream.write(line + "\n")
                writer.close()

            with (os.fdopen(r, closefd=False) as reader, redirect_stdout(output),
                  patch.object(status.sys, "stdin", reader), patch.object(status, "write_line", show)):
                codes.append(status.main(["--revision", "V2", digest(reference.raw), str(reference.path)]))

        commands = iter((None, b"stand\n"))

        def command():
            self.now = round(case.s.bus.now * 1e9)
            return next(commands)

        with patch.object(status.Publisher, "publish", read_after_write):
            result, _, err, asks, opens = self.run_service(case, w, command=command)
        self.assertEqual((result, asks, opens, case.s.bus.dx), (0, 1, 1, 18), err)
        self.assertEqual(codes, [3])
        self.assertIn("Sollrevision V2 0001 abweichend · Plan und ST gleich", output.getvalue())

    def test_stop_before_first_publication_leaves_pipe_empty(self):
        case = self.archive()
        r, w = self.pipe()
        result, out, err, asks, opens = self.run_service(case, w, command=b"stop\n")
        self.assertEqual((result, asks, opens, case.s.bus.dx), (1, 1, 1, 15), err)
        self.assertEqual(os.read(r, 512), b"")
        self.assertTrue(case.marker.exists())
        self.assertNotIn("SENTINEL-REVISIONSLAUF", out)

    def test_old_approval_cannot_enable_revision_pipe(self):
        case = self.archive()
        r, w = self.pipe()
        self.addCleanup(os.close, w)
        service = fixtures.service
        answer = (f"NULLRUN M0 S1 S2 S3 2 {digest(case.files[2])[:12]} {service.STAND} DIENST"
                  f" STAND-FD-{w} REV-0001-{digest(case.raw)[:12]} {service.NONCE}")
        result, _, err, asks, opens = self.run_service(case, w, answer=answer)
        self.assertEqual((result, asks, opens, case.s.bus.dx), (1, 1, 0, 0), err)
        self.assertIn("Keine Bestätigung", err)
        self.assertFalse(case.marker.exists())
        with self.assertRaises(BlockingIOError):
            os.read(r, 1)

    def run_service(self, case, w, *, legacy=False, native=False, **kwargs):
        args = ["--stand-fd", str(w), "--revisionsbeleg", digest(case.raw), "--runden-pruefsumme"]
        if not legacy:
            args.append("--stand-revision")
        if native:
            args.append("--rust-scan")
        return case.s.invoke(args=args + fixtures.service.ARGS, revision=case.path, package=True,
                             package_command=case.language.lower()+"-revision-pruefen", **kwargs)

    def service(self, case, *, stop=False, native=False, legacy=False):
        r, w = self.pipe()
        reader = status.Observer(r, case.files[2]) if legacy else self.reader(r, case)
        received = []
        calls = 0

        def command():
            nonlocal calls
            calls += 1
            self.now = round(case.s.bus.now * 1e9)
            if calls == 1:
                return None
            received.append(reader.current())
            return b"stop\n" if stop else b"stand\n"

        result, out, err, asks, opens = self.run_service(case, w, command=command, legacy=legacy, native=native)
        self.assertEqual((asks, opens, result, case.s.bus.dx), (1, 1, int(stop), 15 if stop else 18), err)
        self.assertFalse(case.path.exists())
        item, = received
        self.assertEqual((item.scans, item.rounds, item.installation), (1, 2, fixtures.service.STAND))
        self.assertEqual(item.source, digest(case.files[2] if legacy else case.raw))
        self.assertEqual(item.target, digest(case.files[2]))
        self.assertIsNone(reader.current())
        self.assertTrue(reader.ended)
        self.assertEqual(case.marker.exists(), stop)
        if stop:
            self.assertNotIn("SENTINEL-REVISIONSLAUF", out)
        else:
            self.assertIn(f"SENTINEL-MISCHLAUF 2 {item.run} {item.installation} 2 {item.target} {item.target}", out)
            self.assertIn(f"SENTINEL-REVISIONSLAUF 1 {case.language} 0001 {digest(case.raw)}", out)

    def test_service_binds_selected_revision_in_all_languages(self):
        for language in ("V2", "KOP", "FUP"):
            with self.subTest(language=language):
                self.service(self.archive(language))
        self.service(self.archive(), legacy=True)

    def test_stop_withdraws_revision_status(self):
        self.service(self.archive(), stop=True)

    @unittest.skipUnless(fixtures.LIBRARY.is_file(), "Optionalen Rust-Kern zuerst lokal bauen.")
    def test_native_target_with_revision_status(self):
        self.service(self.archive(), native=True)
