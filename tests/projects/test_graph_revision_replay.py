"""KOP/FUP aus Einzelrevision und Revisionslauf: nur lokale Kopien und private Kerne."""

from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import profile_map
import profile_replay as replay
from project_versions import PackageRevision, graph_revision
from runtime import Runtime, ScanError
from sentinel.native.rust_scan import LIBRARY, RustScan
from tests.projects import test_graph_replay as graph
from tests.projects import test_revision_run as revisions
from tests.projects.test_revision_run import bind, encode, seal, sha


OPTION = "--grafik-revision"


def bound(lang, files, legacy):
    """Synthetische V2-Belegpaare über den Runden der Ordnerbeispiele."""
    _, raw, _ = graph_revision(lang, *files)
    raw = encode(seal(dict(json.loads(raw), created_utc="2025-01-01T00:00:00Z")))
    _, *rows, run = legacy.decode().splitlines()
    prefix = f"SENTINEL-REVISIONSLAUF 1 {lang} 0001 {sha(raw)} {sha(files[0])} {sha(files[1])}"
    return PackageRevision(1, raw), bind(rows, prefix, run.replace("MISCHLAUF 1 ", "MISCHLAUF 2 "))


class RevisionGraphs(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.path = self.root / "0001.sentinel-rev"
        self.copy = self.root / "Originaler Verlauf.txt"

    def prepare(self, case):
        lang, model, _, _ = case
        self.lang = lang.upper()
        pair = model.PROJECT.read_bytes(), model.CHANNELS.read_bytes()
        self.files = (*pair, profile_map.graph_export_bytes(*pair, self.lang))
        self.legacy = model.PROJECT.with_suffix(".verlauf.txt").read_bytes()
        self.revision, self.history = bound(self.lang, self.files, self.legacy)
        self.path.write_bytes(self.revision.raw)
        self.copy.write_bytes(self.history)
        self.args = [OPTION, self.lang, sha(self.revision.raw)]

    def cli(self, code=0, *flags, args=None):
        out, err = StringIO(), StringIO()
        with (redirect_stdout(out), redirect_stderr(err),
              patch("dp_runner.open_bus", side_effect=AssertionError),
              patch("dp_shadow._run", side_effect=AssertionError),
              patch("project_versions._restore", side_effect=AssertionError),
              patch("sentinel.projects.profile_console._read_package", side_effect=AssertionError),
              patch("sentinel.projects.profile_console.ProfileStation.install", side_effect=AssertionError)):
            try:
                status = replay.main([*(args or self.args), *flags, str(self.path), str(self.copy)])
            except SystemExit as exc:
                status = exc.code
        self.assertEqual(status, code, err.getvalue())
        if code in (1, 2):
            self.assertFalse(out.getvalue())
            return err.getvalue()
        self.assertFalse(err.getvalue())
        return out.getvalue()

    def test_examples_are_equivalent_and_read_only(self):
        for case, lamps in zip(graph.CASES, ("010100", "011010")):
            self.prepare(case)
            with patch("sentinel.native.rust_scan.RustScan", side_effect=AssertionError):
                text = self.cli()
            result, signals = replay.replay_graph(self.lang, self.files, self.legacy)
            self.assertEqual(result.differences, 0)
            # Das Ordnerbeispiel hat einen V1-Beleg; V2 trägt die Rundenprüfsumme.
            expected = signals.replace("Die Zeilen binden keine Messwerte.", "Prüfsumme ist kein Echtheitsbeleg.")
            self.assertTrue(text.endswith(expected + "\n"))
            self.assertIn(f"Grafik/ST {lamps} · Bericht {lamps}", text)
            self.assertIn("Grafik und Ziel-ST nachgerechnet · STOP bestätigt", text)
            self.assertIn("Rundenprüfsumme V2 stimmt", text)
            self.assertIn("Start [ms]: 0.000000 · 40.000000 · 90.000000 · 150.000000 · 200.000000 · 250.000000", text)
            self.assertIn(sha(self.revision.raw), text)
            self.assertEqual(self.cli(0, "--runden-pruefsumme"), text)
            self.copy.write_bytes(self.history.replace(b"\n", b"\r\n"))
            self.assertEqual(self.cli(), text)
            plain = self.cli(args=["--revision", *self.args[1:]])
            self.assertIn("nur Ziel-ST", plain)
            self.assertNotIn("Grafik/ST", plain)
            self.assertEqual(set(self.root.iterdir()), {self.path, self.copy})
            self.assertEqual(self.path.read_bytes(), self.revision.raw)

    def test_actual_service_copy_last_revision(self):
        for language in ("KOP", "FUP"):
            t = revisions.RevisionRun()
            self.addCleanup(t.doCleanups)
            t.prepare(language, number=256)
            self.copy.write_bytes(t.complete())
            self.path = t.path
            self.args = [OPTION, language, sha(t.raw)]
            with patch.object(PackageRevision, "read", wraps=PackageRevision.read) as read:
                text = self.cli()
                read.assert_called_once_with(str(t.path))
            self.assertIn("Revision 0256", text)
            self.assertIn("S5.I0 ← S3.I31 · Eingang 10", text)
            self.assertIn("S5.Q0 → S2.Q15 · Grafik/ST 00 · Bericht 00", text)

    def test_wrong_modes_before_any_io(self):
        self.prepare(graph.CASES[0])
        with patch.object(replay, "read_regular_file", side_effect=AssertionError):
            for bad in ([OPTION, "V2", self.args[2]], [OPTION, "KOP", "A"*64],
                        self.args*2, self.args+["--fup-paket"], self.args+["--revision", *self.args[1:]],
                        self.args+["--tp", "a", "b"], self.args+["--rust-vergleich"],
                        self.args+["--port", "x"]):
                self.cli(2, args=bad)

    def test_actual_file_and_bound_language_before_scan(self):
        self.prepare(graph.CASES[1])
        with patch.object(Runtime, "scan", side_effect=AssertionError):
            with patch.object(PackageRevision, "unpack", side_effect=AssertionError):
                self.assertIn("Sollwert", self.cli(1, args=[OPTION, self.lang, "0"*64]))
            self.cli(1, args=[OPTION, "KOP", self.args[2]])
            self.path.write_bytes(self.revision.raw + b" ")
            self.assertIn("Sollwert", self.cli(1))
            self.assertIn("passen nicht", self.cli(1, args=[OPTION, self.lang, sha(self.path.read_bytes())]))
            self.path.write_bytes(b" "*524289)
            self.cli(1)

    def test_no_downgrade_or_partial_scans(self):
        self.prepare(graph.CASES[0])
        *rows, revision, run = self.history.decode().splitlines()
        with patch.object(Runtime, "scan", side_effect=AssertionError):
            self.copy.write_bytes(self.legacy)
            self.cli(1)
            for changed in ([*rows, run], [*rows, run, revision], [*rows, revision, revision, run],
                            [*rows, revision, run[:-1]], [*rows, revision[:-1], run],
                            [*rows, revision, run.replace("LAUF 2", "LAUF 1")],
                            [*rows, revision.replace("KOP", "FUP"), run],
                            [rows[0].replace("IW=0", "IW=1"), *rows[1:], revision, run]):
                self.copy.write_text("\n".join(changed))
                self.cli(1)
            for wrong in ("250.", "S7 IW=0"):
                late = rows[-1].replace(wrong, "500." if wrong == "250." else "S7 IW=4294967296")
                self.assertNotEqual(late, rows[-1])
                self.copy.write_bytes(bind([*rows[:-1], late], revision.rsplit(" ", 1)[0], run.rsplit(" ", 1)[0]))
                self.cli(1)

    def test_feedback_and_resealed_recorded_q_never_controls_execution(self):
        self.prepare(graph.CASES[0])
        feedback = ("--rueckmeldung", "S6.Q15", "S7.I31")
        self.assertIn("Eingang laut Kopie (1 = aktiv): 011100", self.cli(4, *feedback))
        *rows, revision, run = self.history.decode().splitlines()
        rows[1] = rows[1].replace("berechnet=32768", "berechnet=0")
        self.copy.write_bytes(bind(rows, revision.rsplit(" ", 1)[0], run.rsplit(" ", 1)[0]))
        for args in ((), feedback):
            text = self.cli(3, *args)
            self.assertIn("Runde 2 · S6 · Bericht 0 · nachgerechnet 32768", text)
            self.assertIn("Grafik/ST 010100 · Bericht 000100", text)

    def test_exact_scan_count_stamp_held_words_and_stop_for_both_paths(self):
        self.prepare(graph.CASES[1])
        for revision in (False, True):
            for source in (False, True):
                for fault in ("double", "time", "iw", "qw", "stop-iw", "stop-q", "stop-tick",
                              "_last_scan_ns", "_observation", "_observation_clock_ns", "interrupt"):
                    with self.subTest(revision=revision, source=source, fault=fault):
                        self.inject(revision, source, fault)

    def inject(self, revision, source, fault):
        job = profile_map._verified(*self.files[:2], fup=True)
        core = job.runtime if source else job.scan._core
        scan, switch = core.scan, core.set_mode
        resets = []

        def damaged(iw, *, now_ns):
            if fault == "double":
                scan(iw, now_ns=now_ns)
            result = scan(iw, now_ns=now_ns + int(fault == "time"))
            if fault == "iw":
                core._inputs[5] ^= 1
            if fault == "qw":
                core._outputs[5] ^= 1
            return result

        def mode(state, **kw):
            if state != "STOP":
                return switch(state, **kw)
            resets.append(state)
            if fault == "interrupt" and len(resets) == 1:
                raise KeyboardInterrupt
            switch(state)
            if fault.startswith("_"):
                setattr(core, fault, 0)
            if fault == "stop-iw":
                core._inputs[5] ^= 1
            if fault == "stop-q":
                core._outputs[5] = 1
            if fault == "stop-tick":
                scan(dict.fromkeys(core.addresses, 0), now_ns=300000000)

        error = KeyboardInterrupt if fault == "interrupt" else ScanError
        with (patch.object(profile_map, "_verified", return_value=job), patch.object(core, "scan", damaged),
              patch.object(core, "set_mode", mode), self.assertRaises(error)):
            if revision:
                replay.replay_graph_revision(self.revision, self.lang, self.args[2], self.history)
            else:
                replay.replay_graph(self.lang, self.files, self.legacy)
        self.assertEqual((job.runtime.mode, job.scan.mode), ("STOP", "STOP"))

    def test_incomplete_output_is_failure(self):
        self.prepare(graph.CASES[0])
        with patch.object(replay, "write_line", side_effect=BrokenPipeError):
            self.assertIn("Bericht verwerfen", self.cli(1))

    @unittest.skipUnless(LIBRARY.is_file(), "Rust-Bibliothek lokal bauen")
    def test_real_automatic_selection(self):
        for case in graph.CASES:
            self.prepare(case)
            self.assertIn(f"{self.lang} Python · ST Python", self.cli(0, "--rust-scan"))
            pair = graph.kop.wide(16) if self.lang == "KOP" else graph.fup.full()
            files = (*pair, profile_map.graph_export_bytes(*pair, self.lang))
            q = 65535 if self.lang == "KOP" else 65534
            data = graph.series(self.lang, files, [(0, 0), (0x7f000000, q)] * 128)
            revision, history = bound(self.lang, files, data)
            self.path.write_bytes(revision.raw)
            self.copy.write_bytes(history)
            self.args[2] = sha(revision.raw)
            reference = self.cli()
            native = self.cli(0, "--rust-scan")
            self.assertIn("256 Rechenrunden · 512 Ausgangswörter · 0 abweichend", native)
            self.assertIn(f"{self.lang} Rust · ST Rust", native)
            self.assertEqual(native.replace("Rust", "Python"), reference)

    @unittest.skipUnless(LIBRARY.is_file(), "Rust-Bibliothek lokal bauen")
    def test_forced_native_and_failure_without_retry(self):
        for case in graph.CASES:
            self.prepare(case)
            backend = RustScan(force=True)
            with patch("sentinel.native.rust_scan.RustScan", return_value=backend):
                self.assertIn(f"{self.lang} Rust · ST Rust", self.cli(0, "--rust-scan"))
                with patch.object(backend, "_execute_flow", return_value=1) as execute:
                    self.cli(1, "--rust-scan")
                    execute.assert_called_once()
            with patch("sentinel.native.rust_scan.ctypes.CDLL", side_effect=OSError):
                self.cli(1, "--rust-scan")
