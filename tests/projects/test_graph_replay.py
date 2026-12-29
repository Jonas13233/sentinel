"""Historische Grafik-Nachrechnung: lokale Dateien, Signalbilder und private Scans."""

from contextlib import redirect_stderr, redirect_stdout
from hashlib import sha256
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import profile_map
import profile_replay as replay
import runtime
from dp_profile import ProfileScan
from sentinel.projects.profile_console import ProfileStation, _command
from sentinel.profibus.runner_shadow import ShadowTrace
from sentinel.native.rust_scan import LIBRARY, RustScan
from sentinel.profibus.shadow_events import ShadowEvents
from tests.projects.test_graph_package import CASES, fup, kop, write


def record(language, files, rows, stand="a"*32):
    # Kann auch formal passende Zeilen für ein absichtlich falsches Paket erzeugen.
    hashes = [sha256(blob).hexdigest() for blob in files]
    head = f"SENTINEL-GRAFIKPAKET 1 {language} {stand} " + " ".join(hashes)
    line = head + " " + sha256(head.encode()).hexdigest()
    receipt = ShadowEvents(hashes[2], stand, target_digest=hashes[2]).comparison_line(len(rows))
    return ("\n".join([line, *rows, receipt]) + "\n").encode()


def series(language, files, pairs):
    trace = ShadowTrace()
    for i, (iw, qw) in enumerate(pairs):
        trace.record(i * 30000000, {5: 0, 6: 0, 7: iw}, {5: 0, 6: qw, 7: None})
    return record(language, files, trace.report().splitlines()[3:])


class GraphReplay(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name) / "Grafik mit Leerzeichen"
        self.folder.mkdir(mode=0o700)
        self.path = Path(tmp.name) / "Bericht.txt"
        for name in ("dp_runner.open_bus", "dp_shadow._run", "sentinel.profibus.live_wire._pinned_port", "sentinel.profibus.shadow_lock.restart_lock"):
            guard = patch(name, side_effect=AssertionError(name))
            mock = guard.start()
            self.addCleanup(guard.stop)
            self.addCleanup(mock.assert_not_called)

    def example(self, case):
        lang, graph, preview, _ = case
        files = write(self.folder, graph, preview)
        self.history = graph.PROJECT.with_suffix(".verlauf.txt").read_bytes()
        self.path.write_bytes(self.history)
        self.lang = lang.upper()
        self.option = f"--{lang}-paket"
        self.files = tuple(p.read_bytes() for p in files)
        return files

    def cli(self, *extra, code=0):
        out, err = StringIO(), StringIO()
        with (redirect_stdout(out), redirect_stderr(err), patch.object(ProfileStation, "install", side_effect=AssertionError)):
            try:
                status = replay.main([self.option, *extra, str(self.folder), str(self.path)])
            except SystemExit as exc:
                status = exc.code
        self.assertEqual(status, code, err.getvalue())
        if code in (0, 3):
            self.assertEqual(err.getvalue(), "")
            return out.getvalue()
        self.assertEqual(out.getvalue(), "")
        return err.getvalue()

    def test_examples_bound_to_real_stand_copy_and_each_scan(self):
        for case, first, signal in zip(CASES, ("Start", "Wahl"), ("010100", "011010")):
            self.example(case)
            station = ProfileStation()
            offer = station.prepare_package(self.folder, self.lang)
            stand = self.history.decode().splitlines()[0].split()[3]
            with patch("runner_service.secrets.token_hex", return_value=stand):
                station.install(offer.confirmation)
            self.assertIn(self.history.decode().splitlines()[0], _command(station, "stand").splitlines())
            with patch("sentinel.native.rust_scan.RustScan", side_effect=AssertionError):
                out = self.cli()
            self.assertIn("6 Rechenrunden · 12 Ausgangswörter · 0 abweichend", out)
            self.assertIn(f"{self.lang}-Paket · RAM-ID der Kopie: {stand}", out)
            self.assertIn(f"{first} · S5.I0 ← S7.I31 · Eingang 011100", out)
            self.assertIn(f"Lampe · S5.Q0 → S6.Q15 · Grafik/ST {signal} · Bericht {signal}", out)
            self.assertIn("0.000000 · 40.000000 · 90.000000 · 150.000000 · 200.000000 · 250.000000", out)
            self.assertIn("kein Live-Stand", out)
            self.path.write_bytes(self.history.replace(b"\n", b"\r\n"))
            self.assertEqual(self.cli(), out)

    def test_all_words_and_mapped_changes_without_feeding_back_outputs(self):
        self.example(CASES[0])
        self.path.write_bytes(self.history.replace(b"berechnet=32768", b"berechnet=1"))
        out = self.cli(code=3)
        self.assertIn("12 Ausgangswörter · 2 abweichend", out)
        self.assertIn("Runde 2 · S6 · Bericht 1 · nachgerechnet 32768 · Q0, Q15", out)
        self.assertIn("Grafik/ST 010100 · Bericht 000000", out)
        self.path.write_bytes(self.history.replace(b"S5 IW=0 berechnet=0", b"S5 IW=0 berechnet=1", 1))
        out = self.cli(code=3)
        self.assertIn("Runde 1 · S5 · Bericht 1 · nachgerechnet 0 · Q0", out)
        self.assertIn("Grafik/ST 010100 · Bericht 010100", out)
        # Passend geänderte Daten können den Vergleich bestehen.
        self.path.write_bytes(self.history.replace(b"berechnet=32768", b"berechnet=0", 1)
                              .replace(b"2147483648", b"0", 1))
        self.assertIn("Grafik/ST 000100 · Bericht 000100", self.cli())

    def test_bad_late_row_language_ids_and_hashes_before_any_scan(self):
        self.example(CASES[1])
        header, *rows, receipt = self.history.decode().splitlines()
        head, _ = header.rsplit(" ", 1)
        prefix, digest = receipt.rsplit(" ", 1)
        for text in (rows + [receipt], [header, *rows[:-1], receipt],
                     [head + " " + "0"*64, *rows, receipt],
                     [header.replace("FUP", "KOP"), *rows, receipt],
                     [header.replace("GRAFIKPAKET", "GRAFIKZIEL"), *rows, receipt],
                     [header, *rows, receipt.replace("4"*32, "-")],
                     [header, *rows, receipt.replace("4"*32, "1"*32)],
                     [header, *rows, prefix + " " + "0"*64],
                     [header, *rows, receipt.replace(digest, "1"*64, 1)],
                     [header, *rows, receipt, "", ""],
                     [header, *rows[:-1], rows[-1].replace("250.", "500."), receipt],
                     [header, *rows[:-1], rows[-1].replace("S7 IW=0", "S7 IW=4294967296"), receipt]):
            with (patch.object(runtime.Runtime, "scan", side_effect=AssertionError),
                  patch.object(ProfileScan, "evaluate", side_effect=AssertionError)):
                self.path.write_text("\n".join(text))
                self.cli(code=1)
        self.path.write_bytes(self.history)
        self.cli("--kop-paket", code=2)
        self.cli("--port", code=2)
        with self.assertRaisesRegex(ValueError, "KOP oder FUP"):
            replay.replay_graph("V2", self.files, self.history)

    def test_no_inference_from_equal_st_and_no_resealed_foreign_export(self):
        paths = self.example(CASES[0])
        project, channels, target = self.files
        source = project + b" "
        changed = channels.replace(sha256(project).hexdigest().encode(), sha256(source).hexdigest().encode())
        self.assertEqual(profile_map.graph_export_bytes(source, changed, "KOP"), target)
        for i, blob in enumerate(self.files):
            paths[i].write_bytes(blob + b" ")
            self.assertIn("Kopien", self.cli(code=1))
            paths[i].write_bytes(blob)
        paths[0].write_bytes(source)
        paths[1].write_bytes(changed)
        self.assertIn("Kopien", self.cli(code=1))
        rows = self.history.decode().splitlines()[1:-1]
        for files in ((source, channels, target), (source, changed, target + b" ")):
            with self.assertRaises(ValueError):
                replay.replay_graph("KOP", files, record("KOP", files, rows))
        paths[2].unlink()
        paths[2].symlink_to(self.path)
        self.cli(code=1)
        self.path.write_bytes(b"x"*65537)
        self.cli(code=1)

    def test_interruption_generation_and_full_scan_images_no_partial_result(self):
        self.example(CASES[1])
        for fault in ("none", "graph", "input", "extra", "interrupt", "stop", "restart"):
            job = profile_map._verified(*self.files[:2], fup=True)
            original = job.scan.evaluate
            stamps = []

            def evaluate(replies, *, now_ns, with_inputs):
                words, result = original(replies, now_ns=now_ns, with_inputs=with_inputs)
                stamps.append(now_ns)
                if len(stamps) == 6:
                    if fault == "graph":
                        job.runtime._outputs[5] = 2
                    if fault == "input":
                        words[7] = 1
                    if fault == "extra":
                        result[5] = 1
                    if fault == "interrupt":
                        raise KeyboardInterrupt
                    if fault == "stop":
                        job.scan.stop()
                    if fault == "restart":
                        job.runtime.set_mode("STOP")
                        job.runtime.set_mode("RUN")
                return words, result

            with patch.object(profile_map, "_verified", return_value=job), patch.object(job.scan, "evaluate", evaluate):
                if fault == "interrupt":
                    with self.assertRaises(KeyboardInterrupt):
                        replay.replay_graph("FUP", self.files, self.history)
                elif fault == "none":
                    self.cli()
                else:
                    self.assertIn("Runde 6", self.cli(code=1))
            self.assertEqual(stamps, [0, 40000000, 90000000, 150000000, 200000000, 250000000])
            self.assertEqual((job.runtime.mode, job.scan.mode), ("STOP", "STOP"))
            self.assertFalse(any(q for _, _, q in job.runtime.station_words()))

    def test_kop_plan_checked_against_structure_alias_and_negation_before_export(self):
        self.example(CASES[0])
        compile_graph = runtime.compile_kop

        def changed(*args):
            snapshot, plan = compile_graph(*args)
            (station, mask, sections), = plan
            altered = {
                "contact": sections[:-1] + ((((5, 8, False),),),),
                "alias": (sections[0], sections[1][::-1], sections[2]),
                "branch": (sections[0], sections[1][:1], sections[2]),
                "series": (sections[0], (sections[1][0] + sections[1][1],), sections[2]),
            }.get(fault, sections)
            return snapshot, ((station, 2 if fault == "coil" else mask, altered),)

        for fault in ("contact", "alias", "branch", "series", "coil"):
            with patch.object(runtime, "compile_kop", changed):
                self.assertIn("KOP-Scanplan", self.cli(code=1))
                with self.assertRaisesRegex(ValueError, "KOP-Scanplan"):
                    profile_map.preview_kop(*self.files[:2])

    def test_256_samples_count_time_and_unused_input_bits(self):
        self.example(CASES[1])
        raw = series("FUP", self.files, [(1, 0), (0xffffffff, 0)] * 128)
        summary, signals = replay.replay_graph("FUP", self.files, raw)
        self.assertEqual((summary.rounds, summary.words, summary.differences), (256, 512, 0))
        self.assertIn("Eingang " + "01"*128, signals)
        self.assertIn("7650.000000", signals)
        with self.assertRaises(ValueError):
            replay.replay_graph("FUP", self.files, raw.replace(b"30.000000", b"300.000000", 1))

    @unittest.skipUnless(LIBRARY.is_file(), "Optionalen Rust-Kern zuerst lokal bauen.")
    def test_native_large_projects_and_shared_wrong_operator(self):
        for lang, pair in (("KOP", kop.wide(16)), ("FUP", fup.full())):
            files = (*pair, profile_map.graph_export_bytes(*pair, lang))
            history = series(lang, files, [(0, 0), (0x7f000000, 65535 if lang == "KOP" else 65534)])
            ref, text = replay.replay_graph(lang, files, history)
            self.assertEqual(ref.differences, 0)
            for backend in RustScan(), RustScan(force=True):
                result, actual = replay.replay_graph(lang, files, history, rust_backend=backend)
                self.assertEqual(result, ref)
                self.assertIn(f"{lang} Rust · ST Rust", actual)
                self.assertEqual(actual.replace("Rust", "Python"), text)
        pair = fup.network(2)
        files = (*pair, profile_map.graph_export_bytes(*pair, "FUP"))
        history = series("FUP", files, [(0xc0000000, 32768)])
        with patch.dict("sentinel.native.rust_scan._OPS", {"OR": 5}), self.assertRaisesRegex(runtime.ScanError, "Runde 1"):
            replay.replay_graph("FUP", files, history, rust_backend=RustScan(force=True))

    def test_twelve_input_limit_before_either_scan(self):
        for lang, make in (("KOP", kop.boundary), ("FUP", fup.network)):
            for n in (12, 13):
                pair = make(n)
                raw = profile_map._verified(*pair, kop=lang == "KOP", fup=lang == "FUP").raw
                files = (*pair, raw)
                history = series(lang, files, [(0xff000000, 32768)])
                if n == 12:
                    summary, _ = replay.replay_graph(lang, files, history)
                    self.assertEqual(summary.differences, 0)
                else:
                    with (patch.object(runtime.Runtime, "scan", side_effect=AssertionError),
                          self.assertRaisesRegex(ValueError, "höchstens 12")):
                        replay.replay_graph(lang, files, history)

    @unittest.skipUnless(LIBRARY.is_file(), "Optionalen Rust-Kern zuerst lokal bauen.")
    def test_native_error_no_retry_and_both_stopped(self):
        pair = fup.full()
        files = (*pair, profile_map.graph_export_bytes(*pair, "FUP"))
        history = series("FUP", files, [(0, 0), (0x80000000, 65534)])
        backend = RustScan()
        with patch.object(backend, "_execute_flow", return_value=1) as execute:
            job = profile_map._verified(*pair, fup=True, rust_backend=backend)
            self.assertTrue(job.runtime.native_scan_bound and job.scan.native_inputs)
            with patch.object(profile_map, "_verified", return_value=job), self.assertRaises(runtime.ScanError):
                replay.replay_graph("FUP", files, history, rust_backend=backend)
        execute.assert_called_once()
        self.assertEqual((job.runtime.mode, job.scan.mode), ("STOP", "STOP"))

    def test_missing_rust_and_short_report_output(self):
        self.example(CASES[0])
        with patch("sentinel.native.rust_scan.ctypes.CDLL", side_effect=OSError):
            self.assertIn("Rust-Scankern nicht verfügbar", self.cli("--rust-scan", code=1))
        with patch.object(replay, "write_line", side_effect=BrokenPipeError):
            self.assertIn("Bericht verwerfen", self.cli(code=1))
