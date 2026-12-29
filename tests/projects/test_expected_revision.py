"""Sollabgleich einer Originalrevision in STOP, ohne Projektkanal oder Bus."""

from io import StringIO
import json
from unittest import skipUnless
from unittest.mock import patch

from dp_profile import ProfileScan
from runtime import ScanError
from sentinel.native.rust_scan import LIBRARY, RustScan
from sentinel.projects import profile_console as console
from tests.projects import test_graph_revision as graphics
from tests.projects.test_package_versions import encode, seal, sha
from tests.projects.test_profile_transfer import Fixture


class ExpectedRevision(Fixture):
    def setUp(self):
        super().setUp()
        self.digest = sha(self.raw)
        self.check = f"revision-pruefen V2 {self.digest} {self.path}"
        for name in ("dp_shadow._run", "dp_runner.open_bus", "profile_transfer._send",
                     "project_versions._restore", "profile_map._export_new"):
            guard = patch(name, side_effect=AssertionError)
            guard.start()
            self.addCleanup(guard.stop)

    def direct(self, line, backend=None):
        with patch("project_versions._archive_metadata", side_effect=AssertionError):
            return console._command(self.station, line, backend)

    def test_explicit_offer_no_transfer_privilege_even_in_receiver(self):
        for command in (self.direct, self.command):
            old = self.station.installed
            report = command(self.check)
            self.assertIn("V2-Revisionsdatei mit Soll-SHA-256 geprüft · noch nicht übernommen.", report)
            self.assertIn("Revisionsdatei SHA-256: "+self.digest, report)
            self.assertIs(self.station.installed, old)
            approval = report.split("Nach Abgleich: ")[1]
            self.assertIn("STOP · RAM-Stand ", command(approval))
            job = self.station.installed
            self.assertIsNone(job.received_sha256)
            self.assertEqual(job.package.revision.raw, self.raw)
            with self.assertRaisesRegex(ValueError, "Projektkanal"):
                self.command(f"empfang-sichern {job.installation} {self.digest} {self.path.parent}")
            self.assertEqual(command(f"v2-revision-vergleichen {job.installation} {self.path}").count(": gleich"), 5)
            with self.assertRaisesRegex(ValueError, "offene Prüfung"):
                command(approval)

    def test_reject_invalid_arguments_before_read_and_cancel_previous(self):
        for arg in ("", "V2", "V2 "+self.digest, "ST "+self.digest, "v2 "+self.digest,
                    "V2 "+"1"*63, "KOP "+"b"*65, "V2 "+"z"*64, "FUP "+"A"*64, "V2  "+self.digest):
            code = self.direct(self.check).split()[-1]
            with (self.subTest(arg=arg), patch.object(console.PackageRevision, "read", side_effect=AssertionError),
                  self.assertRaises(ValueError)):
                self.direct("revision-pruefen "+arg+(" "+str(self.path) if arg != "V2 "+self.digest else ""))
            with self.assertRaisesRegex(ValueError, "offene Prüfung"):
                self.station.install(code)
            self.assertIsNone(self.station.installed)

    def test_same_target_different_archive_rejected_before_unpack(self):
        old = self.t.install()
        for changed in (self.raw+b" ", encode(seal(dict(json.loads(self.raw), label="Andere Fassung")))):
            self.path.write_bytes(changed)
            self.assertEqual(console.PackageRevision.read(self.path).unpack()[1][2], old.target)
            with (patch.object(console.PackageRevision, "unpack", side_effect=AssertionError),
                  self.assertRaisesRegex(ValueError, "Sollwert")):
                self.direct(self.check)
            self.assertIs(self.station.installed, old)
            self.assertIsNone(self.station._offer)

    def test_exact_hash_does_not_replace_schema_or_package_checks(self):
        with self.assertRaisesRegex(ValueError, "Containerformat"):
            self.direct(self.check.replace(" V2 ", " FUP "))
        for raw in (b"{}", encode(seal(dict(json.loads(self.raw), number=2))), self.raw.ljust(524289)):
            self.path.write_bytes(raw)
            with self.assertRaises(ValueError):
                self.direct(self.check.replace(self.digest, sha(raw)))
            self.assertIsNone(self.station._offer)

    def test_change_during_either_translation_or_before_approval(self):
        old = self.t.install()
        preview = console.profile_map.preview

        def change(*args):
            result = preview(*args)
            self.path.write_bytes(self.raw+b" ")
            return result

        for phase in ("first", "before", "second"):
            self.path.write_bytes(self.raw)
            command = self.check if phase == "first" else self.direct(self.check).split("Nach Abgleich: ")[1]
            if phase == "before":
                self.path.write_bytes(self.raw+b" ")
            with (self.subTest(phase=phase), patch.object(console.profile_map, "preview",
                  side_effect=AssertionError if phase == "before" else change),
                  self.assertRaisesRegex(ValueError, "geändert")):
                self.direct(command)
            self.assertIs(self.station.installed, old)
            self.assertIsNone(self.station._offer)

    def test_atomic_swap_at_last_read_rejects_and_consumes_code(self):
        old = self.t.install()
        code = self.direct(self.check).split()[-1]
        replacement = self.path.with_name("ersatz")
        replacement.write_bytes(self.raw+b" ")
        confirm = console._confirm_revision

        def swap(path, revision):
            replacement.replace(path)
            confirm(path, revision)

        with patch.object(console, "_confirm_revision", swap), self.assertRaisesRegex(ValueError, "geändert"):
            self.station.install(code)
        self.path.write_bytes(self.raw)
        with self.assertRaisesRegex(ValueError, "offene Prüfung"):
            self.station.install(code)
        self.assertIs(self.station.installed, old)

    def test_stop_or_failed_output_no_adoption(self):
        old = self.t.install()
        code = self.direct(self.check).split()[-1]
        self.direct("stop")
        with self.assertRaisesRegex(ValueError, "offene Prüfung"):
            self.station.install(code)
        for marker in ("Nach Abgleich:", "STOP · RAM-Stand "):
            class Short(StringIO):
                def write(self, text):
                    return super().write(text[:-1] if marker in text else text)

            commands = StringIO(f"{self.check}\nuebernehmen A\nstand\n")
            with (patch.object(console, "ProfileStation", return_value=self.station),
                  patch.object(console.secrets, "token_hex", side_effect=["A", "B"*32]),
                  self.assertRaises(OSError)):
                console.select_profile(commands, Short())
            self.assertIs(self.station.installed, old)
            self.assertIsNone(self.station._offer)
            self.assertTrue(commands.read().endswith("stand\n"))

    def test_last_number_and_maximum_size(self):
        path = self.path.with_name("0256.sentinel-rev")
        raw = encode(seal(dict(json.loads(self.raw), number=256))).ljust(524288)
        path.write_bytes(raw)
        offer = self.direct(f"revision-pruefen V2 {sha(raw)} {path}")
        self.assertIn("Revision 0256", offer)
        job = self.station.install(offer.split()[-1])
        self.assertEqual(job.package.revision.raw, raw)
        path.unlink()
        self.assertIn(sha(raw), self.direct("stand"))

    @skipUnless(LIBRARY.is_file(), "Optionalen Rust-Kern lokal bauen")
    def test_graph_masks_at_offer_and_confirmation_native_error_no_fallback(self):
        graphs = graphics.GraphRevisions()
        self.addCleanup(graphs.doCleanups)
        graphs.setUp()
        original = ProfileScan.evaluate
        for lang, graph, preview, _ in graphics.CASES:
            path = graphs.save(lang, graph, preview, graph.boundary(12) if lang == "kop" else graph.network(12))
            line = f"revision-pruefen {lang.upper()} {sha(path.read_bytes())} {path}"
            backend = RustScan(force=True)
            samples = []

            def evaluate(scan, *args, **kwargs):
                if kwargs.get("with_inputs"):
                    samples.append(kwargs["now_ns"])
                return original(scan, *args, **kwargs)

            with patch.object(ProfileScan, "evaluate", evaluate):
                code = self.direct(line, backend).split()[-1]
                self.assertEqual(samples, list(range(4096)))
                samples.clear()
                job = self.station.install(code)
                self.assertEqual(samples, list(range(4096)))
            code = self.direct(line, backend).split()[-1]
            with patch.object(backend, "_execute_flow", return_value=1) as bad, self.assertRaises(ScanError):
                self.station.install(code)
            bad.assert_called_once()
            self.assertIs(self.station.installed, job)
            self.assertIsNone(self.station._offer)
