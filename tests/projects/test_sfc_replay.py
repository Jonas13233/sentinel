"""Synthetische V2-Eingangsfolgen, keine Übertragung und kein Adapter."""

from contextlib import redirect_stderr, redirect_stdout
from hashlib import sha256
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from dp_profile import ProfileScan
import profile_replay as replay
from sentinel.projects.project_store import canonical_json
from sentinel.profibus.runner_shadow import ShadowTrace
from runtime import Runtime, ScanError
from sentinel.native.rust_scan import LIBRARY, RustScan
import sfc_profile as sfc
from sentinel.profibus.shadow_events import ShadowEvents
from tests.projects.test_profile_replay import HISTORY, PROFILE, RAW, series
from tests.monitoring.test_round_checksum import CHECKED, copied, seal
from tests.projects.test_sfc_profile import CHANNELS, MAP, PROJECT, SOURCE, tagged


EXAMPLE = PROJECT.with_name("schrittkette.verlauf-v2.txt")
STARTS = (0, 40_000_001, 90_000_000, 150_000_000, 200_000_000, 250_000_000, 300_000_000)
WORDS = ((0, 1, 0x80000001), (0, 0, 0), (1, 0, 0), (0, 0, 65536), (0, 0, 0),
         (1, 1, 0xffffffff), (0, 0, 0))


def history():
    # Unabhängige Sollwerte des ST-Beispiels, keine SFC-Rechenergebnisse.
    trace = ShadowTrace()
    trace.claim()
    for stamp, (a, b, c) in zip(STARTS, WORDS):
        trace.record(stamp, {5: a, 6: b, 7: c}, {5: 32768 if b and c >> 31 else 0, 6: c & 1, 7: None})
    with patch("sentinel.profibus.shadow_events.urandom", return_value=(4).to_bytes(8, "big")):
        events = ShadowEvents(sha256(RAW).hexdigest(), None,
                              target_digest=sha256(canonical_json(json.loads(RAW))).hexdigest())
    report = trace.report()
    return copied(report + "\n" + events.comparison_line(len(WORDS), report=report) + "\n")


class Historical(unittest.TestCase):
    def setUp(self):
        for name in ("dp_runner.open_bus", "sentinel.profibus.live_wire._DiagnosticLink.__enter__",
                     "dp_shadow._run", "sentinel.projects.project_store.save_project", "profile_map._export_new"):
            guard = patch(name, side_effect=AssertionError(name))
            mock = guard.start()
            self.addCleanup(guard.stop)
            self.addCleanup(mock.assert_not_called)

    def cli(self, *extra, path=EXAMPLE, profile=PROFILE, code=0, output=None):
        out = StringIO() if output is None else output
        err = StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            try:
                status = sfc.main([str(PROJECT), str(MAP), "--verlauf", str(profile), str(path), *extra])
            except SystemExit as exc:
                status = exc.code
        self.assertEqual(status, code, err.getvalue())
        if code:
            if output is None:
                self.assertEqual(out.getvalue(), "")
            return err.getvalue()
        self.assertEqual(err.getvalue(), "")
        return out.getvalue()

    def test_exact_example_two_distinct_phases_and_separate_results(self):
        self.assertEqual(EXAMPLE.read_bytes(), history())
        snapshot = replay.checked_inputs(RAW, history())
        self.assertEqual(snapshot.summary, ("0000000000000004", True, 7, 14, 0, ""))
        self.assertEqual(snapshot.starts, STARTS)
        self.assertEqual(snapshot.images, tuple(((5, a.to_bytes(2, "little")), (6, b.to_bytes(2, "little")),
                                                (7, c.to_bytes(4, "little"))) for a, b, c in WORDS))
        report = self.cli()
        old, new = report.split("Getrennte SFC-Probe")
        self.assertIn("V2 stimmt", old)
        self.assertIn("14 Ausgangswörter · 0 abweichend", old)
        self.assertIn("ST-Nachrechnung in STOP beendet.", old)
        self.assertNotIn("Soll-QW", old)
        self.assertIn("Kein Nachweis einer damaligen SFC-Ausführung", new)
        for raw in (RAW, history(), SOURCE, CHANNELS):
            self.assertIn(sha256(raw).hexdigest(), report)
        expected = [(1, 2, 0, 0), (2, 2, 0, 32768), (2, 4, 0, 32768), (4, 1, 8, 0),
                    (1, 3, 0, 0), (3, 4, 0, 1), (4, 4, 8, 0)]
        rows = [line for line in new.splitlines() if line.startswith("SFC #")]
        self.assertEqual(len(rows), len(STARTS))
        for i, (stamp, inputs, action) in enumerate(zip(STARTS, WORDS, expected), 1):
            a, b, c = inputs
            active, following, left, right = action
            self.assertEqual(rows[i-1], f"SFC #{i} +{stamp/1e6:.6f} ms Schritt {active} → {following} · "
                             f"S5 IW={a} Soll-QW={left} · S6 IW={b} Soll-QW={right} · S7 IW={c} ohne Q")
        self.assertTrue(report.endswith("STOP · zurück auf Schritt 1 · alle berechneten Ausgänge 0.\n"))

    def test_no_interleaving_and_real_timestamps_in_both_kernels(self):
        original = Runtime.scan
        log = []
        first = None

        def trace(core, words, *, now_ns):
            nonlocal first
            if first is None:
                first = core
            if first is not core:
                self.assertTrue(first.mode == "STOP" and first.confirms_words())
            log.append((first is core, now_ns, words.copy()))
            return original(core, words, now_ns=now_ns)

        with patch.object(Runtime, "scan", trace):
            self.cli()
        self.assertEqual(log[:7], [(True, stamp, dict(zip((5, 6, 7), row))) for stamp, row in zip(STARTS, WORDS)])
        self.assertEqual(log[7:], [(False, stamp, {5: iw}) for stamp, iw in zip(STARTS, (1, 0, 2, 4, 0, 7, 0))])

    def test_reject_legacy_incomplete_and_resealed_inconsistent_st(self):
        old = HISTORY.read_bytes()
        with patch.object(sfc, "_Probe", side_effect=AssertionError):
            for bad in (old, history()[:-3], b"Vorspann\n" + history(), history().replace(b"000001 ms", b"000002 ms"),
                        seal(old.replace(b"#5 ", b"#4 ")), seal(old.replace(b"+200.", b"+450.")),
                        seal(old.replace(b"IW=0", b"IW=65536", 1)), seal(old.replace(b"S7 IW", b"S6 IW")),
                        seal(old.replace(b"S7 IW=0 keine Ausg", b"S7 IW=4294967296 keine Ausg"))):
                with patch.object(Runtime, "scan", side_effect=AssertionError), self.assertRaises(ValueError):
                    sfc._historical(SOURCE, CHANNELS, RAW, bad, None)
            changed = seal(old.replace(b"berechnet=32768", b"berechnet=1"))
            with self.assertRaisesRegex(ValueError, "Runde 3 · S5 .*Q0, Q15"):
                sfc._historical(SOURCE, CHANNELS, RAW, changed, None)
            self.assertIn("V2", self.cli(path=HISTORY, code=1))

    def test_exact_file_and_plan_required_not_just_canonical_match(self):
        self.assertFalse(replay.replay(RAW + b" ", history()).same_bytes)
        with patch.object(Runtime, "scan", side_effect=AssertionError):
            with self.assertRaisesRegex(ValueError, "Originaldatei"):
                replay.checked_inputs(RAW + b" ", history())
            with self.assertRaisesRegex(ValueError, "Plan oder ST"):
                replay.checked_inputs(RAW.replace(b"S7.I31", b"S7.I30"), history())
        stations = json.loads(CHANNELS)["stations"]
        for mapping in (tagged(master=9), tagged(stations=stations[::-1]),
                        tagged(stations=stations + [dict(address=8, ident=23)])):
            with patch.object(sfc._Probe, "run", side_effect=AssertionError), self.assertRaisesRegex(ValueError, "Plan"):
                sfc._historical(SOURCE, mapping, RAW, history(), None)
        with self.assertRaisesRegex(ValueError, "Kanaldatei"):
            sfc._historical(SOURCE + b" ", CHANNELS, RAW, history(), None)

    def test_same_address_other_type_is_not_same_plan(self):
        doc = json.loads(CHANNELS)
        doc["stations"][2]["ident"] = 23
        doc["links"][0]["bit"] = 15
        doc["links"][2]["bit"] = 14
        with patch.object(sfc._Probe, "run", side_effect=AssertionError), self.assertRaisesRegex(ValueError, "Typen"):
            sfc._historical(SOURCE, canonical_json(doc), RAW, history(), None)

    def test_one_round_equal_starts_and_256_images(self):
        for times in (["0.000000"], ["0.000000"] * 2 + ["299.999999"], [f"{i*39}.000000" for i in range(256)]):
            data = seal(series(times)).replace(b"\n", b"\r\n")
            result = sfc._historical(SOURCE, CHANNELS, RAW, data, None)
            self.assertEqual(result.count("SFC #"), len(times))
            self.assertIn(f"SFC #{len(times)} +{times[-1]} ms", result)
        with self.assertRaises(ValueError):
            replay.checked_inputs(RAW, seal(series(["0.000000"] * 257)))
        with self.assertRaises(ValueError):
            replay.checked_inputs(RAW, seal(series(["0.000000", "300.000000"])))

    def test_stop_interrupted_missing_reset_or_extra_stop_blocks_transfer(self):
        # Letzte ST-Runde mit beiden Q-Wörtern ungleich 0.
        row = history().splitlines()[0]
        data = seal(series(["0.000000"]).replace(HISTORY.read_bytes().splitlines()[0], row))
        for fault in ("interrupted", "missing", "mode", "generation", "extra"):
            scan = ProfileScan(RAW)
            stop = scan.stop
            calls = []

            def broken():
                calls.append(1)
                if fault == "interrupted" and len(calls) == 1:
                    raise KeyboardInterrupt
                if fault == "missing":
                    return
                if fault in ("mode", "generation"):
                    scan._core._mode = "STOP"
                    scan._ended = True
                    scan._core._stop_generation += int(fault == "generation")
                    return
                stop()
                if fault == "extra":
                    stop()

            error = KeyboardInterrupt if fault == "interrupted" else ScanError
            with (self.subTest(fault=fault), patch.object(replay, "ProfileScan", return_value=scan),
                  patch.object(scan, "stop", broken), patch.object(sfc, "_Probe", side_effect=AssertionError),
                  self.assertRaises(error)):
                sfc._historical(SOURCE, CHANNELS, RAW, data, None)
            if fault == "interrupted":
                self.assertEqual(len(calls), 2)
                self.assertTrue(scan.stopped_at_zero(0))
            stop()

    def test_changed_last_committed_input_or_abort_ends_before_sfc(self):
        for fault in ("word", "abort", "stop"):
            scan = ProfileScan(RAW)
            evaluate = scan.evaluate

            def altered(replies, *, now_ns, with_inputs):
                actual, result = evaluate(replies, now_ns=now_ns, with_inputs=with_inputs)
                if now_ns == STARTS[-1]:
                    if fault == "word":
                        actual[7] |= 4  # Das ST liest dieses Bit nicht.
                    elif fault == "abort":
                        raise KeyboardInterrupt
                    else:
                        scan.stop()
                return actual, result

            with (patch.object(replay, "ProfileScan", return_value=scan), patch.object(scan, "evaluate", altered),
                  patch.object(sfc, "_Probe", side_effect=AssertionError)):
                self.assertIn("Bericht verwerfen", self.cli(code=1))
            self.assertEqual(scan.mode, "STOP")

    def test_sfc_decoder_cannot_move_reference_by_mutating_input_copy(self):
        from dp_profile import Plan
        decode = Plan.words
        run = sfc._Probe.run

        def swap(plan, image):
            image[7] = bytes(4)
            return decode(plan, image)

        def wrap(job, images, *, starts):
            with patch.object(Plan, "words", swap), patch.object(Runtime, "scan", side_effect=AssertionError):
                return run(job, images, starts=starts)

        with patch.object(sfc._Probe, "run", wrap):
            self.assertIn("Eingangsfolge", self.cli(code=1))

    def test_incomplete_or_unconfirmed_st_round_blocks_sfc(self):
        for fault in ("short", "held", "truthy"):
            scan = ProfileScan(RAW)
            calculate = scan.evaluate

            def changed(replies, **kwargs):
                sample = calculate(replies, **kwargs)
                if fault == "short":
                    return sample[:1]
                if fault == "held":
                    scan._core._outputs[7] = 1  # Reine E-Station, im Bericht ohne Q.
                return sample

            if fault == "truthy":
                scan.confirms_round = lambda *a, **kw: 1
            with (self.subTest(fault=fault), patch.object(replay, "ProfileScan", return_value=scan),
                  patch.object(scan, "evaluate", changed), patch.object(sfc, "_Probe", side_effect=AssertionError)):
                self.assertIn("ST-Nachrechnung", self.cli(code=1))
            self.assertEqual(scan.mode, "STOP")

    def test_no_boolean_st_output_even_if_equal_to_reported_integer(self):
        evaluate = ProfileScan.evaluate

        def convert(scan, replies, **kwargs):
            iw, q = evaluate(scan, replies, **kwargs)
            q[6] = bool(q[6])
            return iw, q

        with patch.object(ProfileScan, "evaluate", convert), patch.object(sfc, "_Probe", side_effect=AssertionError):
            self.assertIn("Ausgangswörter", self.cli(code=1))

    def test_order_and_types_of_held_and_expected_words(self):
        core = Runtime((1, 0))
        self.assertTrue(core.confirms_words(inputs={0: 0, 1: 0}, outputs={0: 0, 1: 0}))
        for invalid in ({1: 0}, {True: 0, 0: 0}, {1: 0, 0: False}, {1: 0, 3: 0}, [(1, 0), (0, 0)]):
            self.assertFalse(core.confirms_words(inputs=invalid))
            self.assertFalse(core.confirms_words(outputs=invalid))
        reversed_words = core.station_words()[::-1]
        with patch.object(core, "station_words", return_value=reversed_words):
            self.assertFalse(core.confirms_words())

    def test_wrong_station_snapshot_in_run_or_stop(self):
        original = Runtime.station_words
        for mode, bad in (("RUN", ((5, 0, 1), (5, 1, 0))), ("STOP", ()), ("STOP", ((5, 0, False),)),
                          ("STOP", ((5.0, 0, 0),)), ("STOP", ((5, 0, 0, 0),))):
            def wrong(core):
                return bad if core.addresses == (5,) and core.mode == mode else original(core)
            with patch.object(Runtime, "station_words", wrong):
                self.assertIn("nicht bestätigt", self.cli(code=1))

    def test_late_sfc_error_and_interruption_suppress_both_reports(self):
        original = Runtime.scan
        for error in (KeyboardInterrupt, ScanError):
            stopped = []

            def inject(core, words, *, now_ns):
                result = original(core, words, now_ns=now_ns)
                if core.addresses == (5,) and now_ns == STARTS[-1]:
                    stopped.append(core)
                    raise error()
                return result

            with patch.object(Runtime, "scan", inject):
                self.assertIn("Bericht verwerfen", self.cli(code=1))
            self.assertEqual(len(stopped), 1)
            self.assertTrue(stopped[0].confirms_words())
            self.assertEqual(stopped[0].sfc_position(), (1, None))

    def test_cli_exclusive_inputs_files_and_short_output(self):
        for extra in (["--verlauf", str(PROFILE), str(EXAMPLE)], ["--bild", "S5:0000"],
                      ["--port", "/synthetic"], ["--export", "disabled"]):
            self.cli(*extra, code=2)
        with TemporaryDirectory() as root:
            path = Path(root) / "copy"
            path.symlink_to(EXAMPLE.resolve())
            self.cli(path=path, code=1)
            self.cli(profile=path, code=1)
            path.unlink()
            path.write_bytes(b" " * 65537)
            self.cli(path=path, code=1)
            self.cli(profile=path, code=1)

        class Short(StringIO):
            def write(self, text):
                return super().write(text[:8])
        self.assertIn("Bericht verwerfen", self.cli(output=Short(), code=1))

    @unittest.skipUnless(LIBRARY.is_file(), "Rust-Bibliothek lokal bauen")
    def test_native_table_same_report_and_rejected_last_binding(self):
        python = self.cli()
        native = self.cli("--rust-scan")
        self.assertEqual(native.replace("in STOP geprüfte Rust-Tabelle", "Python"), python)
        backend = RustScan()
        execute = backend._execute_sfc
        calls = []

        def reject(*args):
            calls.append(args)
            return execute(*args) if len(calls) < 8 else 0
        with (patch("sentinel.native.rust_scan.RustScan", return_value=backend), patch.object(backend, "_execute_sfc", reject),
              patch.object(sfc._Probe, "run", side_effect=AssertionError)):
            self.assertIn("SFC-Plan", self.cli("--rust-scan", code=1))
        self.assertEqual(len(calls), 8)


class Diagram(unittest.TestCase):
    def setUp(self):
        target = TemporaryDirectory()
        self.addCleanup(target.cleanup)
        self.directory = Path(target.name)
        self.path = self.directory / "schrittkette.sfcprobe"

    def cli(self, *extra, code=0, history=EXAMPLE, out=None):
        output = StringIO() if out is None else out
        errors = StringIO()
        with redirect_stdout(output), redirect_stderr(errors), \
                patch("dp_runner.open_bus", side_effect=AssertionError), \
                patch("dp_shadow._run", side_effect=AssertionError):
            try:
                status = sfc.main([str(PROJECT), str(MAP), "--verlauf", str(PROFILE), str(history),
                                   "--diagramm", str(self.directory), *extra])
            except SystemExit as exc:
                status = exc.code
        self.assertEqual(status, code, errors.getvalue())
        if code:
            self.assertNotIn("Diagramm gespeichert:", output.getvalue())
            return errors.getvalue()
        self.assertEqual(errors.getvalue(), "")
        return output.getvalue()

    def test_exact_private_file_after_both_stops_only(self):
        import stat
        stopped = []
        change = Runtime.set_mode
        publish = sfc._export_new

        def mode(core, command, **options):
            result = change(core, command, **options)
            if command == "STOP":
                stopped.append(core)
            return result

        def save(folder, name, data):
            self.assertEqual(len(stopped), 2)
            self.assertTrue(all(c.mode == "STOP" and c.confirms_words() for c in stopped))
            self.assertEqual(stopped[1].sfc_position(), (1, None))
            publish(folder, name, data)

        with patch.object(Runtime, "set_mode", mode), patch.object(sfc, "_export_new", save):
            stdout = self.cli()
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)
        raw = self.path.read_bytes()
        digest = sha256(raw).hexdigest()
        self.assertEqual(digest, "ac1c045cd92aee4bad0d9a2ced7c6608401e9d5337c53f92e3dced58b13a7244")
        self.assertEqual(stdout, sfc._historical(SOURCE, CHANNELS, RAW, history(), None) +
                         f"\nDiagramm gespeichert: schrittkette.sfcprobe · SHA-256 {digest}\n")
        self.assertEqual(json.loads(raw), {
            "format": "sentinel-sfc-probe", "version": 1, "profile": RAW.decode(),
            "history": history().decode(), "mapping_sha256": sha256(CHANNELS).hexdigest(),
            "project_sha256": sha256(SOURCE).hexdigest(),
            "rows": [[1, 2, [0, 0, None]], [2, 2, [0, 32768, None]], [2, 4, [0, 32768, None]],
                     [4, 1, [8, 0, None]], [1, 3, [0, 0, None]], [3, 4, [0, 1, None]], [4, 4, [8, 0, None]]],
        })

    def test_only_with_history_no_duplicate_or_unrequested_publication(self):
        with patch.object(sfc, "_export_new", side_effect=AssertionError):
            self.cli("--diagramm", str(self.directory), code=2)
            with redirect_stderr(StringIO()), self.assertRaises(SystemExit) as exc:
                sfc.main([str(PROJECT), str(MAP), "--bild", "S5:0000", "S6:0000", "S7:00000000",
                          "--diagramm", str(self.directory)])
            self.assertEqual(exc.exception.code, 2)
            with redirect_stdout(StringIO()):
                self.assertEqual(sfc.main([str(PROJECT), str(MAP), "--verlauf", str(PROFILE), str(EXAMPLE)]), 0)
        self.assertFalse(self.path.exists())

    def test_reject_legacy_wrong_st_and_unconfirmed_stop_before_export(self):
        changed = self.directory / "bad.txt"
        changed.write_bytes(seal(HISTORY.read_bytes().replace(b"berechnet=32768", b"berechnet=0")))
        with patch.object(sfc, "_export_new", side_effect=AssertionError):
            self.assertIn("V2", self.cli(code=1, history=HISTORY))
            self.assertIn("ST-Nachrechnung abweichend", self.cli(code=1, history=changed))
            with patch.object(ProfileScan, "stopped_at_zero", return_value=False):
                self.assertIn("STOP", self.cli(code=1))
            confirms = Runtime.confirms_words

            def missing(core, **kwargs):
                if core.addresses == (5,) and core.mode == "STOP":
                    return False
                return confirms(core, **kwargs)

            with patch.object(Runtime, "confirms_words", missing):
                self.assertIn("STOP nach SFC-Probe", self.cli(code=1))
        self.assertFalse(self.path.exists())

    def test_no_report_or_diagram_for_wrong_count_time_or_final_image_in_either_phase(self):
        scan, mode = Runtime.scan, Runtime.set_mode
        for phase in ("ST", "SFC"):
            for fault in ("double", "time", "iw", "tick"):
                stopped = []

                def selected(core):
                    return (core.addresses == (5,)) == (phase == "SFC")

                def calculate(core, words, *, now_ns):
                    if selected(core) and now_ns == STARTS[-1]:
                        if fault == "double":
                            scan(core, words, now_ns=now_ns)
                        if fault == "time":
                            now_ns += 1
                    return scan(core, words, now_ns=now_ns)

                def switch(core, command, **kwargs):
                    mode(core, command, **kwargs)
                    if command == "STOP":
                        stopped.append(core)
                        if selected(core):
                            if fault == "iw":
                                core._inputs[5] ^= 1
                            if fault == "tick":
                                scan(core, core._inputs.copy(), now_ns=STARTS[-1])

                with (self.subTest(phase=phase, fault=fault), patch.object(Runtime, "scan", calculate),
                      patch.object(Runtime, "set_mode", switch), patch.object(sfc, "_export_new", side_effect=AssertionError)):
                    out = StringIO()
                    error = self.cli(code=1, out=out)
                    self.assertIn("nicht bestätigt", error)
                    self.assertEqual(out.getvalue(), "")
                    self.assertFalse(self.path.exists())
                    self.assertEqual(len(stopped), 1 if phase == "ST" else 2)
                    self.assertTrue(all(core.mode == "STOP" and core.confirms_words() for core in stopped))

    def test_no_overwrite_and_failure_before_or_after_publication(self):
        self.directory.chmod(0o755)
        self.assertIn("0700", self.cli(code=1))
        self.directory.chmod(0o700)
        self.assertFalse(self.path.exists())

        class Short(StringIO):
            def __init__(self, confirmation):
                super().__init__()
                self.confirmation = confirmation

            def write(self, text):
                if text.startswith("Diagramm gespeichert") == self.confirmation:
                    text = text[:3]
                return super().write(text)

        self.assertIn("nicht bestätigt", self.cli(code=1, out=Short(False)))
        self.assertFalse(self.path.exists())
        self.assertIn("Ziel vor erneutem Versuch prüfen", self.cli(code=1, out=Short(True)))
        self.assertEqual(json.loads(self.path.read_bytes())["version"], 1)
        self.path.write_bytes(b"fremd")
        self.assertIn("existiert bereits", self.cli(code=1))
        self.assertEqual(self.path.read_bytes(), b"fremd")

    @unittest.skipUnless(LIBRARY.is_file(), "Rust-Bibliothek lokal bauen")
    def test_python_and_rust_identical_bytes_with_256_rows_and_crlf(self):
        full = self.directory / "full.txt"
        full.write_bytes(seal(series(["0.000000"] * 256)).replace(b"\n", b"\r\n"))
        self.cli(history=full)
        raw = self.path.read_bytes()
        self.assertEqual(json.loads(raw)["history"].encode(), full.read_bytes())
        self.assertEqual(len(json.loads(raw)["rows"]), 256)
        self.path.unlink()
        self.cli("--rust-scan", history=full)
        self.assertEqual(self.path.read_bytes(), raw)

class Memory(unittest.TestCase):
    def test_only_completed_memory_report_used_and_no_additional_exchange(self):
        from tests.profibus import test_shadow_service as service

        case = service.ServiceTests()
        case.setUp()
        self.addCleanup(case.doCleanups)
        raw = case.path.read_bytes()
        code, out, err, asks, opens = case.invoke(args=["--runden-pruefsumme", *service.ARGS])
        self.assertEqual((code, asks, opens, case.bus.dx), (0, 1, 1, 18), err)
        self.assertTrue(case.bus.closed)
        self.assertFalse((case.path.parent / service.cli.shadow_lock._NAME).exists())
        doc = json.loads(CHANNELS)
        for entry in doc["stations"] + doc["links"]:
            entry["address"] -= 4
        with patch.object(type(case.bus), "write", side_effect=AssertionError):
            for backend in (None, RustScan()) if LIBRARY.is_file() else (None,):
                result = sfc._historical(SOURCE, canonical_json(doc), raw, copied(out), backend)
                self.assertIn("4 Ausgangswörter · 0 abweichend", result)
                self.assertIn("Schritt 1 → 2", result)
                self.assertIn("Schritt 2 → 2", result)
                self.assertIn("S2 IW=32768 Soll-QW=32768", result)
        self.assertEqual(case.bus.dx, 18)
