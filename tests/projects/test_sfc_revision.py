"""SFC aus der unveränderten Kopie eines revisionsgebundenen Speicherbuslaufs."""

from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
import unittest
from unittest.mock import patch

import sfc_profile as sfc
from runtime import Runtime
from sentinel.native.rust_scan import LIBRARY
from sentinel.projects.project_store import canonical_json
from tests.profibus.test_shadow_sfc import files, mapping
from tests.projects import test_revision_run as revisions


class HistoricalRevision(unittest.TestCase):
    def prepare(self, language="V2", number=1):
        case = revisions.RevisionRun()
        self.addCleanup(case.doCleanups)
        case.prepare(language, number=number)
        expected = revisions.sha(case.raw)
        self.history = case.complete()
        self.assertTrue(case.s.bus.closed)
        self.case = case
        folder = case.path.parent
        self.pair = files(folder, mapping())[1:]
        self.copy = folder / "Verlauf.txt"
        self.copy.write_bytes(self.history)
        self.args = ["--revision", language, expected, str(case.path), str(self.copy)]

    def cli(self, code=0, *, args=None, native=False, output=None):
        out = StringIO() if output is None else output
        err = StringIO()
        options = self.args if args is None else args
        with (redirect_stdout(out), redirect_stderr(err),
              patch("dp_shadow._run", side_effect=AssertionError),
              patch("dp_runner.open_bus", side_effect=AssertionError),
              patch("project_versions._restore", side_effect=AssertionError),
              patch.object(sfc, "_export_new", side_effect=AssertionError),
              patch.object(type(self.case.s.bus), "write", side_effect=AssertionError)):
            try:
                status = sfc.main([*self.pair, *options, *(["--rust-scan"] if native else [])])
            except SystemExit as exc:
                status = exc.code
        self.assertEqual(status, code, err.getvalue())
        self.assertEqual(self.case.s.bus.dx, 18)
        if code:
            if output is None:
                self.assertEqual(out.getvalue(), "")
            return err.getvalue()
        self.assertEqual(err.getvalue(), "")
        return out.getvalue()

    def test_exact_package_history_and_independent_sfc_pair(self):
        for language in ("V2", "KOP", "FUP"):
            with self.subTest(language=language):
                self.prepare(language, 256)
                for data in (self.history, self.history.rstrip(b"\n"), self.history.replace(b"\n", b"\r\n")):
                    self.copy.write_bytes(data)
                    text = self.cli()
                    self.assertIn(f"{language} · Revision 0256 · Revisionsdatei SHA-256: {self.args[2]}", text)
                    for raw in (*self.case.files, data, mapping()):
                        self.assertIn(revisions.sha(raw), text)
                    self.assertIn("4 Ausgangswörter · 0 abweichend", text)
                    self.assertIn("Kein Nachweis einer damaligen SFC-Ausführung", text)
                    self.assertIn("SFC #1 +0.000000 ms Schritt 1 → 2", text)
                    self.assertIn("SFC #2 +45.000000 ms Schritt 2 → 2", text)
                    self.assertIn("S2 IW=32768 Soll-QW=32768", text)
                    self.assertTrue(text.endswith("STOP · zurück auf Schritt 1 · alle berechneten Ausgänge 0.\n"))
                    self.assertEqual(self.copy.read_bytes(), data)
                    self.assertEqual(self.case.path.read_bytes(), self.case.raw)

    def test_one_and_256_rounds_and_rejected_transplant(self):
        self.prepare()
        first, _, rev, run = self.history.decode().splitlines()
        copies = []
        for n in (1, 256):
            rows = [first.replace("#1 +0.", f"#{i+1} +{i*39}.") for i in range(n)]
            fields = run.split()[:-1]
            fields[4] = str(n)
            history = revisions.bind(rows, rev.rsplit(" ", 1)[0], " ".join(fields))
            copies.append(history.splitlines())
            self.copy.write_bytes(history)
            result = self.cli()
            self.assertEqual(result.count("SFC #"), n)
            self.assertIn(f"SFC #{n} +{(n-1)*39}.000000 ms", result)
        copies[1][-2] = copies[0][-2]
        self.copy.write_bytes(b"\n".join(copies[1]))
        self.assertIn("passen nicht", self.cli(1))

    def test_no_downgrade_and_no_sfc_for_resealed_incorrect_st(self):
        self.prepare()
        a, b, rev, run = self.history.decode().splitlines()
        with patch.object(sfc, "_Probe", side_effect=AssertionError):
            for altered in ([a, b, run], [a, b, run, rev], [a, b, rev, rev, run], [a, b, rev, run[:-1]],
                            [b, a, rev, run], [a, b, rev, run.replace("MISCHLAUF 2", "MISCHLAUF 1")]):
                self.copy.write_bytes("\n".join(altered).encode())
                self.cli(1)
            changed = a.replace("berechnet=1 ·", "berechnet=0 ·", 1)
            self.assertNotEqual(a, changed)
            self.copy.write_bytes(revisions.bind([changed, b], rev.rsplit(" ", 1)[0], run.rsplit(" ", 1)[0]))
            self.assertIn("ST-Nachrechnung abweichend", self.cli(1))
            self.copy.write_bytes(self.history)
            target = self.copy.with_name("profil.json")
            target.write_bytes(self.case.files[2])
            self.cli(1, args=["--verlauf", str(target), str(self.copy)])

    def test_different_archive_with_identical_target_is_not_equivalent(self):
        self.prepare()
        original = self.case.raw
        with patch.object(sfc, "_Probe", side_effect=AssertionError):
            self.cli(1, args=["--revision", "FUP", *self.args[2:]])
            self.case.path.write_bytes(original + b" ")
            self.assertIn("Sollwert", self.cli(1))
            self.args[2] = revisions.sha(original + b" ")
            self.assertIn("passen nicht", self.cli(1))
            self.case.path.write_bytes(bytes(524289))
            self.cli(1)

    def test_plan_and_pair_before_sfc_scan_or_native_binding(self):
        self.prepare()
        doc = json.loads(mapping())
        for change in (dict(master=9), dict(stations=doc["stations"][::-1]), dict(project_sha256="0" * 64)):
            self.pair = files(self.copy.parent, canonical_json({**doc, **change}))[1:]
            with (patch.object(sfc._Probe, "run", side_effect=AssertionError),
                  patch.object(Runtime, "enable_rust_scan", side_effect=AssertionError)):
                self.cli(1, native=LIBRARY.is_file())

    def test_no_mixed_modes_or_unbound_diagram(self):
        self.prepare()
        with patch.object(sfc, "read_regular_file", side_effect=AssertionError):
            for tail in (self.args, ["--bild", "S1:0000"], ["--verlauf", "profil", "verlauf"],
                         ["--diagramm", str(self.copy.parent)]):
                self.cli(2, args=self.args + tail)
            for language, expected in (("ST", self.args[2]), ("KOP", "A"*64), ("V2", "1"*63), ("FUP", "z"*64)):
                self.cli(2, args=["--revision", language, expected, *self.args[3:]])

    def test_no_report_after_late_damage_in_either_phase(self):
        self.prepare()
        original = Runtime.set_mode
        for address in (3, 5):
            for fault in ("tick", "iw"):
                stopped = []

                def switch(core, command, **kwargs):
                    original(core, command, **kwargs)
                    if command == "STOP":
                        stopped.append(core)
                        if address in core.addresses:
                            if fault == "iw":
                                core._inputs[address] ^= 1
                            else:
                                core.scan(core._inputs.copy(), now_ns=45_000_000)

                with self.subTest(address=address, fault=fault), patch.object(Runtime, "set_mode", switch):
                    self.assertIn("STOP", self.cli(1))
                    self.assertEqual(len(stopped), 1 if address == 3 else 2)
                    self.assertTrue(all(core.mode == "STOP" and core.confirms_words() for core in stopped))

    def test_explicit_revision_required_even_when_ordinary_receipt_would_match(self):
        self.prepare()
        target = self.copy.with_name("profil.json")
        target.write_bytes(self.case.files[2])
        rows = self.history.splitlines()
        # Eine normale V2-Laufzeile bindet die Runden, nicht das Vorhandensein
        # eines zusätzlichen Belegs. Der explizite Modus darf nie zurückfallen.
        self.copy.write_bytes(b"\n".join([*rows[:-2], rows[-1]]))
        self.assertIn("passen nicht", self.cli(1))
        plain = self.cli(args=["--verlauf", str(target), str(self.copy)])
        self.assertNotIn("Revisionsbeleg", plain)
        self.assertIn("4 Ausgangswörter · 0 abweichend", plain)

    @unittest.skipUnless(LIBRARY.is_file(), "Rust-Bibliothek lokal bauen")
    def test_no_fallback_or_report_if_native_binding_fails(self):
        self.prepare("KOP")
        with (patch.object(Runtime, "enable_rust_scan", return_value=False) as bind,
              patch.object(sfc._Probe, "run", side_effect=AssertionError)):
            self.assertIn("Kein Ersatzlauf", self.cli(1, native=True))
            bind.assert_called_once()

    def test_short_output_is_not_success(self):
        self.prepare()

        class Short(StringIO):
            def write(self, text):
                return super().write(text[:-1])

        self.assertIn("Bericht verwerfen", self.cli(1, output=Short()))

    @unittest.skipUnless(LIBRARY.is_file(), "Rust-Bibliothek lokal bauen")
    def test_native_matches_python_with_exact_two_phase_sequence(self):
        self.prepare("FUP")
        reference = self.cli()
        events = []
        original = Runtime.scan

        def scan(core, words, *, now_ns):
            if core.sfc_table_bound:
                self.assertTrue(events[0][0].mode == "STOP" and events[0][0].confirms_words())
            events.append((core, now_ns))
            return original(core, words, now_ns=now_ns)

        with patch.object(Runtime, "scan", scan):
            report = self.cli(native=True)
        self.assertEqual([(core.sfc_table_bound, ns) for core, ns in events],
                         [(False, 0), (False, 45_000_000), (True, 0), (True, 45_000_000)])
        self.assertIn("in STOP geprüfte Rust-Tabelle", report)
        self.assertEqual(report.replace("in STOP geprüfte Rust-Tabelle", "Python"), reference)
