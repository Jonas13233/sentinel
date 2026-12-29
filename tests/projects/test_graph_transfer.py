"""KOP- und FUP-Einzelrevisionen am lokalen Projektkanal. Kein Bus, keine Netzverbindung."""

import io
import json
import unittest
from unittest.mock import patch

from dp_profile import ProfileScan
from sentinel.projects import profile_console as console
import profile_map
import profile_transfer as transfer
from runtime import ScanError
from sentinel.native.rust_scan import LIBRARY, RustScan
from tests.projects.test_graph_package import CASES
from tests.projects import test_graph_revision as revision
from tests.projects.test_package_versions import TARGET, encode, seal, sha


class Proof(unittest.TestCase):
    def test_graph_stop_and_held_image_damage_before_export(self):
        for lang, graph, _, count in CASES:
            for issue in ("source-bool", "extra-stop", "held", "extra-i", "extra-q", "restart", "ended"):
                job = profile_map._verified(graph.PROJECT.read_bytes(), graph.CHANNELS.read_bytes(), **{lang: True})
                target, source = job.scan, job.runtime
                evaluate, stop = target.evaluate, target.stop

                def change(*args, **kwargs):
                    result = evaluate(*args, **kwargs)
                    if kwargs["now_ns"] == count - 1:
                        if issue == "held":
                            target._core._outputs[6] ^= 1
                        if issue == "extra-i":
                            source._inputs[99] = 0
                        if issue == "extra-q":
                            target._core._outputs[99] = 1
                        if issue == "restart":
                            target._core.set_mode("STOP")
                            target._core.set_mode("RUN")
                    return result

                def close():
                    stop()
                    if issue == "source-bool":
                        source._outputs[5] = False
                    if issue == "extra-stop":
                        source.set_mode("STOP")
                    if issue == "ended":
                        target._ended = False

                compare = profile_map._compare_kop if lang == "kop" else profile_map._compare_fup
                expected = "STOP nach" if issue in ("source-bool", "extra-stop", "ended") else f"Maske {count-1}"
                with self.subTest(lang=lang, issue=issue), patch.object(target, "evaluate", change), \
                        patch.object(target, "stop", close), self.assertRaisesRegex(ValueError, expected):
                    compare(job)

    def test_interrupt_in_either_stop_only_retries_reset(self):
        for lang, graph, _, count in CASES:
            for which in ("source", "target"):
                job = profile_map._verified(graph.PROJECT.read_bytes(), graph.CHANNELS.read_bytes(), **{lang: True})
                target, source = job.scan, job.runtime
                calls = []
                core = source if which == "source" else target._core
                mode = core.set_mode

                def cancel(value, **kwargs):
                    if value == "STOP":
                        calls.append(value)
                        if len(calls) == 1:
                            raise KeyboardInterrupt
                    return mode(value, **kwargs)

                compare = profile_map._compare_kop if lang == "kop" else profile_map._compare_fup
                with patch.object(core, "set_mode", cancel), patch.object(target, "evaluate",
                        wraps=target.evaluate) as scans, self.assertRaises(KeyboardInterrupt):
                    compare(job)
                self.assertEqual((scans.call_count, len(calls)), (count, 2))
                self.assertTrue(target.stopped_at_zero(0))
                self.assertTrue(source.mode == "STOP" and source.confirms_words())

    def test_missing_optional_scan_library_does_not_read_commands(self):
        with patch("sentinel.native.rust_scan.ctypes.CDLL", side_effect=OSError), patch.object(transfer, "select_profile",
                side_effect=AssertionError), patch("sys.stderr", io.StringIO()) as err:
            self.assertEqual(transfer.main(["--rust-scan"]), 1)
            self.assertIn("Rust-Scankern nicht verfügbar", err.getvalue())


@unittest.skipUnless(transfer._SENDER.is_file(), "Rust-Projektsender lokal bauen")
class GraphTransfer(unittest.TestCase):
    def setUp(self):
        t = self.t = revision.GraphRevisions()
        self.addCleanup(t.doCleanups)
        t.setUp()
        self.station = t.station

    def request(self, case, pair=None):
        lang, graph, preview, _ = case
        self.path = self.t.save(lang, graph, preview, pair)
        self.raw = self.path.read_bytes()
        return f"{lang}-empfangen {sha(self.raw)} {self.path}"

    def command(self, line, backend=None):
        return console._command(self.station, line, backend, receive=transfer.receive)

    def test_explicit_language_direct_equivalence_and_stop(self):
        for case in CASES:
            lang, graph, _, count = case
            line = self.request(case)
            previous = self.station.installed
            for other in {"v2", "kop", "fup", "sfc"} - {lang}:
                with self.assertRaisesRegex(ValueError, "Unbekannter" if other == "sfc" else "Containerformat"):
                    self.command(line.replace(lang+"-empfangen", other+"-empfangen"))
            with self.assertRaisesRegex(ValueError, "Unbekannter"):
                console._command(self.station, line)
            with self.assertRaisesRegex(ValueError, "SHA-256"):
                self.command(line.replace(sha(self.raw), "0"*64))
            report = self.command(line)
            self.assertIn(f"{lang.upper()}-Empfang mit Soll-SHA-256 geprüft", report)
            self.assertIn(f"{count} von {count} Eingangsbildern gleich", report)
            if previous:
                self.assertIn("FUP-Paket ersetzt KOP-Paket", report)
            self.command("stop")
            with self.assertRaisesRegex(ValueError, "offene Prüfung"):
                self.command(report.split("Nach Abgleich: ")[1])
            self.assertIs(self.station.installed, previous)
            direct = self.station.prepare_revision(self.path, lang.upper())
            job = self.station.install(self.command(line).split()[-1])
            self.assertEqual(job.package, direct.package)
            self.assertEqual(job.package.revision.raw, self.raw)
            self.assertEqual(self.command(f"{lang}-revision-vergleichen {job.installation} {self.path}").count(
                ": gleich"), 5)
            self.path.unlink()
            self.assertIn(f"SENTINEL-GRAFIKPAKET 1 {lang.upper()} {job.installation}", self.command("stand"))
            with (patch.object(transfer, "receive", side_effect=AssertionError) as receive,
                  patch.object(transfer, "_send", side_effect=AssertionError) as send):
                for signals, word in (("-", 0), ("@S5.I0 @S5.I1", 32768)):
                    text = self.command(f"{lang}-probe {job.installation} {signals}")
                    self.assertIn(f"S6 · Eingangsbytes=0000 · Soll-QW={word}\n", text)
                receive.assert_not_called()
                send.assert_not_called()
            self.assertIs(self.station.installed, job)
            self.assertEqual(job.received_sha256, sha(self.raw))

    def test_resealed_wrong_export_or_original_change_cannot_replace(self):
        for case in CASES:
            line = self.request(case)
            old = self.t.install()
            approval = self.command(line).split("Nach Abgleich: ")[1]
            self.path.write_bytes(self.raw+b"\n")
            with self.assertRaisesRegex(ValueError, "geändert"):
                self.command(approval)
            record = json.loads(self.raw)
            source = record["source"]
            source[TARGET] += " "
            wrong = encode(seal(dict(record, sha256=sha(encode(source)))))
            self.path.write_bytes(wrong)
            with self.assertRaises(ValueError):
                self.command(line.replace(sha(self.raw), sha(wrong)))
            self.assertIs(self.station.installed, old)

    def test_all_masks_checked_twice_with_one_transfer(self):
        evaluate = ProfileScan.evaluate
        for case in CASES:
            lang, graph, _, _ = case
            line = self.request(case, graph.boundary(12) if lang == "kop" else graph.network(12))
            masks = []

            def observe(scan, *args, **kwargs):
                if kwargs.get("with_inputs"):
                    masks.append(kwargs["now_ns"])
                return evaluate(scan, *args, **kwargs)

            with patch.object(ProfileScan, "evaluate", observe), \
                    patch.object(transfer, "_send", wraps=transfer._send) as sender:
                proposal = self.command(line)
                self.assertEqual(masks, list(range(4096)))
                masks.clear()
                self.command(proposal.split("Nach Abgleich: ")[1])
                self.assertEqual(masks, list(range(4096)))
                sender.assert_called_once()

    def test_held_word_after_comparison_or_zero_preview_blocks_both_stages(self):
        stop = ProfileScan.stop
        for case in CASES:
            line = self.request(case)
            old = self.t.install()
            for phase in ("offer", "install"):
                for position in (1, 2):
                    command = line if phase == "offer" else self.command(line).split("Nach Abgleich: ")[1]
                    seen = []

                    def damaged(scan):
                        stop(scan)
                        seen.append(scan)
                        if len(seen) == position:
                            scan._core._outputs[6] = 1

                    with self.subTest(lang=case[0], phase=phase, position=position), \
                            patch.object(ProfileScan, "stop", damaged), self.assertRaisesRegex(ValueError, "STOP nach"):
                        self.command(command)
                    self.assertEqual(len(seen), position)
                    self.assertIs(self.station.installed, old)
                    self.assertIsNone(self.station._offer)

    def test_incomplete_acknowledgment_reverts_and_ends_dialog(self):
        for case in CASES:
            line = self.request(case)
            old = self.t.install()
            for fault in ("short", "flush", "interrupt"):
                class Output(io.StringIO):
                    pending = False

                    def write(self, text):
                        self.pending = text.startswith("STOP · RAM-Stand")
                        if self.pending and fault == "short":
                            return super().write(text[:-1])
                        return super().write(text)

                    def flush(self):
                        if self.pending:
                            if fault == "interrupt":
                                raise KeyboardInterrupt
                            raise OSError()

                reader = io.StringIO(line+"\nuebernehmen A\nstand\n")
                with patch.object(console, "ProfileStation", return_value=self.station), \
                        patch.object(console.secrets, "token_hex", side_effect=["A", "B"*32]), \
                        self.assertRaises(KeyboardInterrupt if fault == "interrupt" else OSError):
                    console.select_profile(reader, Output(), receive=transfer.receive)
                self.assertIs(self.station.installed, old)
                self.assertIsNone(self.station._offer)
                self.assertEqual(reader.read(), "stand\n")

    @unittest.skipUnless(LIBRARY.is_file(), "optionaler Rust-Kern nicht gebaut")
    def test_both_rust_kernels_and_no_retry_on_native_failure(self):
        for case in CASES:
            lang, graph, _, _ = case
            line = self.request(case, graph.wide(16) if lang == "kop" else graph.full())
            backend = RustScan()
            offer = self.command(line, backend)
            self.assertIn(f"{lang.upper()} Rust · Mischprofil Rust", offer)
            old = self.station.install(offer.split()[-1])
            for install in (False, True):
                command = self.command(line, backend).split("Nach Abgleich: ")[1] if install else line
                with patch.object(backend, "_execute_flow", return_value=1) as bad, self.assertRaises(ScanError):
                    self.command(command, backend)
                bad.assert_called_once()
                self.assertIs(self.station.installed, old)
                self.assertIsNone(self.station._offer)
