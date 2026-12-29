"""Timer erst nach vollständig geprüfter Paketrevision. Nur synthetische Speicherläufe."""

from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
from pathlib import Path
import unittest
from unittest.mock import patch

import profile_replay as replay
from runtime import Runtime
from sentinel.monitoring import ton_replay
from sentinel.native.rust_scan import LIBRARY, RustScan
from sentinel.projects.project_store import canonical_json
from tests.monitoring.test_round_checksum import copied
from tests.profibus.test_shadow_timer import options, pair
from tests.projects import test_revision_run as revisions


class RevisionTimers(unittest.TestCase):
    def prepare(self, language="V2", kind="TP", *, number=1, rounds=2, native=False):
        case = self.case = revisions.RevisionRun()
        self.addCleanup(case.doCleanups)
        case.prepare(language, number=number)
        digest = revisions.sha(case.raw)
        config = options(case.s.path.parent, kind, rounds=rounds, native=native)
        flag = config["args"]
        self.timer = ["--" + kind.lower(), *flag[2:4]]
        self.revision = ["--revision", language, digest]
        config["args"] = ["--revisionsbeleg", digest, *flag]
        code, result, err, asks, opens = case.s.invoke(
            package=True, package_command=language.lower()+"-revision-pruefen", revision=case.path, **config)
        self.assertEqual((code, asks, opens, case.s.bus.dx), (0, 1, 1, 3*(rounds+4)), err)
        self.assertTrue(case.s.bus.closed)
        self.assertFalse(case.marker.exists())
        self.rows = [row for row in result.splitlines() if row.startswith(kind+" #")]
        self.assertEqual(len(self.rows), rounds)
        case.path.write_bytes(case.raw)  # Testterminal entfernt das Original bei Bestätigung.
        self.history = copied(result)
        self.copy = case.s.path.parent / "verlauf.txt"
        self.copy.write_bytes(self.history)
        self.paths = [str(case.path), str(self.copy)]

    def cli(self, code=0, *, args=None, native=False, output=None):
        out = output if output is not None else StringIO()
        err = StringIO()
        if args is None:
            args = [*self.revision, *self.timer, *self.paths]
        with (redirect_stdout(out), redirect_stderr(err), patch("dp_shadow._run", side_effect=AssertionError),
              patch("dp_runner.open_bus", side_effect=AssertionError),
              patch("project_versions._restore", side_effect=AssertionError),
              patch("profile_map._export_new", side_effect=AssertionError),
              patch.object(type(self.case.s.bus), "write", side_effect=AssertionError)):
            try:
                status = replay.main([*args, *(["--rust-vergleich"] if native else [])])
            except SystemExit as exc:
                status = exc.code
        self.assertEqual(status, code, err.getvalue())
        if code:
            if output is None:
                self.assertEqual(out.getvalue(), "")
            return err.getvalue()
        self.assertEqual(err.getvalue(), "")
        return out.getvalue()

    def test_all_languages_and_timers_match_service(self):
        for language in ("V2", "KOP", "FUP"):
            for kind, bits in (("TON", "0011"), ("TOF", "1110"), ("TP", "1100")):
                with self.subTest(language=language, kind=kind):
                    self.prepare(language, kind, rounds=4, number=256)
                    result = self.cli()
                    self.assertIn(f"{language} · Revision 0256", result)
                    for raw in (self.case.raw, *self.case.files, self.history, *pair(kind)):
                        self.assertIn(revisions.sha(raw), result)
                    self.assertIn("8 Ausgangswörter · 0 abweichend", result)
                    self.assertIn("Die Revision bindet weder Timerprojekt noch Timerergebnis.", result)
                    self.assertIn(f"kein Nachweis einer damaligen {kind}-Ausführung", result)
                    self.assertLess(result.index("ST-STOP bestätigt."), result.index(f"Getrennte {kind}-Probe"))
                    self.assertEqual([s for s in result.splitlines() if s.startswith(kind+" #")], self.rows)
                    self.assertEqual("".join(s.split(" · Q=")[1][0] for s in self.rows), bits)
                    self.assertTrue(result.endswith("alle berechneten Ausgänge 0.\n"))
                    self.assertEqual(self.case.path.read_bytes(), self.case.raw)
                    self.assertEqual(self.copy.read_bytes(), self.history)

    def test_line_endings_and_order_of_options(self):
        self.prepare("KOP")
        for data in (self.history.rstrip(b"\n"), self.history.replace(b"\n", b"\r\n")):
            self.copy.write_bytes(data)
            result = self.cli(args=[*self.timer, *self.revision, "--runden-pruefsumme", *self.paths])
            self.assertIn("Verlaufsdatei SHA-256: "+revisions.sha(data), result)
            self.assertIn(self.rows[1], result)

    def test_mode_errors_before_io(self):
        self.prepare()
        with (patch.object(replay, "read_regular_file", side_effect=AssertionError),
              patch.object(replay.PackageRevision, "read", side_effect=AssertionError)):
            for extra in (self.timer, self.revision, ["--ton", "a", "b"], ["--rust-scan"],
                          ["--rueckmeldung", "S2.Q0", "S3.I0"], ["--kop-paket"], ["--fup-paket"]):
                self.cli(2, args=[*self.revision, *self.timer, *extra, *self.paths])
            for name in ("profil.json", "0000.sentinel-rev", "0257.sentinel-rev"):
                self.cli(2, args=[*self.revision, *self.timer, name, self.paths[1]])
            for language, expected in (("ST", "a"*64), ("FUP", "0"*63), ("V2", "A"*64)):
                self.cli(2, args=["--revision", language, expected, *self.timer, *self.paths])

    def test_invalid_archive_or_receipts_no_timer_read(self):
        self.prepare()
        a, b, rev, run = self.history.decode().splitlines()
        read = replay.read_regular_file

        def history_only(path, limit):
            self.assertEqual(path, self.paths[1])
            return read(path, limit)

        with (patch.object(replay, "read_regular_file", history_only),
              patch.object(ton_replay, "compare", side_effect=AssertionError)):
            for rows in ([a, b, run], [a, b, run, rev], [a, b, rev, rev, run], [a, b, rev[:-1], run],
                         [a, b, rev, run[:-1]], [b, a, rev, run], [a, b, rev, run.replace("LAUF 2", "LAUF 1")]):
                self.copy.write_bytes("\n".join(rows).encode())
                self.cli(1)
            changed = a.replace("berechnet=1 ·", "berechnet=0 ·", 1)
            self.assertNotEqual(a, changed)
            self.copy.write_bytes(revisions.bind([changed, b], rev.rsplit(" ", 1)[0], run.rsplit(" ", 1)[0]))
            self.assertIn("ST-Nachrechnung abweichend", self.cli(1))
            self.copy.write_bytes(self.history)
            self.cli(1, args=["--revision", "FUP", self.revision[2], *self.timer, *self.paths])
            self.case.path.write_bytes(self.case.raw+b" ")
            self.assertIn("Sollwert", self.cli(1))
            self.revision[2] = revisions.sha(self.case.raw+b" ")
            self.assertIn("passen nicht", self.cli(1))
            self.case.path.write_bytes(bytes(524289))
            self.cli(1)

    def test_ordinary_receipt_does_not_replace_revision(self):
        self.prepare()
        target = self.copy.with_name("profil.json")
        target.write_bytes(self.case.files[2])
        args = [*self.timer, str(target), str(self.copy)]
        self.cli(1, args=args)
        a, b, _, run = self.history.splitlines()
        self.copy.write_bytes(b"\n".join((a, b, run)))
        self.cli(1)
        # Die gewöhnliche Laufzeile allein enthält kein Revisionsmerkmal.
        text = self.cli(args=args)
        self.assertNotIn("Revisionsbeleg", text)
        self.assertIn(self.rows[0], text)

    def test_channel_plan_and_kind_before_timer_start(self):
        self.prepare("FUP")
        channel = Path(self.timer[2])
        original = json.loads(channel.read_bytes())
        with (patch.object(ton_replay, "_run", side_effect=AssertionError),
              patch.object(Runtime, "enable_rust_scan", side_effect=AssertionError)):
            self.cli(1, args=[*self.revision, "--tof", *self.timer[1:], *self.paths])
            for change in (dict(master=9), dict(stations=original["stations"][::-1]), dict(project_sha256="0"*64)):
                channel.write_bytes(canonical_json({**original, **change}))
                self.cli(1, native=True)

    def test_both_stops_required_before_output(self):
        self.prepare()
        mode = Runtime.set_mode
        for address in (3, 5):
            for fault in ("iw", "tick"):
                stopped = []

                def stop(core, command, **kwargs):
                    mode(core, command, **kwargs)
                    if command == "STOP":
                        stopped.append(core)
                        if address in core.addresses:
                            if fault == "iw":
                                core._inputs[address] ^= 1
                            else:
                                core.scan(core._inputs.copy(), now_ns=45_000_000)

                with (self.subTest(address=address, fault=fault), patch.object(Runtime, "set_mode", stop),
                      patch.object(replay, "read_regular_file", wraps=replay.read_regular_file) as read):
                    self.assertIn("STOP", self.cli(1))
                    self.assertEqual(len(stopped), 1 if address == 3 else 2)
                    expected = [self.paths[1]] if address == 3 else [self.paths[1], *self.timer[1:]]
                    self.assertEqual([call.args[0] for call in read.call_args_list], expected)

    def test_equal_times_deadline_and_swapped_receipt(self):
        self.prepare(kind="TON")
        first, _, rev, run = self.history.decode().splitlines()
        fields = run.split()[:-1]
        fields[4] = "4"
        starts = ("0.000000", "0.000000", "59.999999", "60.000000")
        rows = [f"#{i} +{stamp} ms · " + first.split(" · ", 1)[1] for i, stamp in enumerate(starts, 1)]
        data = revisions.bind(rows, rev.rsplit(" ", 1)[0], " ".join(fields))
        self.copy.write_bytes(data)
        text = self.cli()
        self.assertIn("TON #2 +0.000000 ms · IN=1 · ET=0 ms · Q=0", text)
        self.assertIn("TON #3 +59.999999 ms · IN=1 · ET=59 ms · Q=0", text)
        self.assertIn("TON #4 +60.000000 ms · IN=1 · ET=60 ms · Q=1", text)
        self.copy.write_bytes(data.replace(data.splitlines()[-2], rev.encode()))
        self.assertIn("passen nicht", self.cli(1))

    def test_interrupt_with_no_report_or_retry(self):
        self.prepare()
        cores = []
        scan = Runtime.scan

        def interrupt(core, image, *, now_ns):
            result = scan(core, image, now_ns=now_ns)
            if 5 in core.addresses:
                cores.append(core)
                raise KeyboardInterrupt
            return result

        out = StringIO()
        with patch.object(Runtime, "scan", interrupt), self.assertRaises(KeyboardInterrupt):
            self.cli(output=out)
        self.assertEqual(out.getvalue(), "")
        self.assertEqual(len(cores), 1)
        self.assertEqual(cores[0].mode, "STOP")
        self.assertTrue(cores[0].confirms_words(scans=1))

    @unittest.skipUnless(LIBRARY.is_file(), "Rust-Bibliothek lokal bauen")
    def test_st_then_python_then_rust_with_separate_stop(self):
        self.prepare("KOP", native=True)
        reference = self.cli()
        events = []
        scan = Runtime.scan

        def observe(core, image, *, now_ns):
            if events and events[-1][0] is not core:
                self.assertEqual(events[-1][0].mode, "STOP")
                self.assertTrue(events[-1][0].confirms_words(scans=2))
            events.append((core, now_ns))
            return scan(core, image, now_ns=now_ns)

        with patch.object(Runtime, "scan", observe):
            report = self.cli(native=True)
        self.assertEqual([(core.addresses, core.native_scan_bound, t) for core, t in events],
                         [(a, native, t) for a, native in (((1, 2, 3), False), ((5,), False), ((5,), True))
                          for t in (0, 45_000_000)])
        self.assertTrue(events[-1][0].confirms_words(scans=2))
        self.assertEqual(events[-1][0].mode, "STOP")
        self.assertIn("Python und Rust gleich", report)
        self.assertEqual(report.replace("Python und Rust gleich", "Python"), reference)

    @unittest.skipUnless(LIBRARY.is_file(), "Rust-Bibliothek lokal bauen")
    def test_no_result_on_native_error(self):
        self.prepare()
        backend = RustScan(force=True)
        with (patch("sentinel.native.rust_scan.RustScan", return_value=backend),
              patch.object(backend, "_execute_blocks", return_value=1) as execute):
            self.cli(1, native=True)
            self.assertEqual(execute.call_count, 1)

    def test_short_output_not_success(self):
        self.prepare()

        class Short(StringIO):
            def write(self, text):
                return super().write(text[:-1])

        self.assertIn("Bericht verwerfen", self.cli(1, output=Short()))
