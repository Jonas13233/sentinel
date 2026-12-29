"""Synthetische V2-Verläufe, kein Bus, keine Übertragung."""

from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace
from hashlib import sha256
from io import StringIO
import json
from tempfile import TemporaryDirectory
from pathlib import Path
import unittest
from unittest.mock import patch

import profile_map
import profile_replay as replay
from runtime import Runtime, ScanError
from sentinel.languages.st_blocks import BlockState
from sentinel.monitoring import ton_replay as ton
from sentinel.native.rust_scan import LIBRARY, RustScan
from sentinel.projects.project_store import canonical_json, decode_project
from tests.monitoring.test_round_checksum import CHECKED, seal
from tests.projects.test_profile_replay import EXAMPLES, HISTORY, PROFILE, RAW, series


SOURCE = (EXAMPLES / "einschaltzeit.json").read_bytes()
CHANNELS = (EXAMPLES / "einschaltzeit.kanaele.json").read_bytes()
TIMER_FILES = {"TON": "einschaltzeit", "TOF": "ausschaltzeit", "TP": "impulszeit"}
RUST = "--rust-vergleich"


def timer_args(kind):
    name = TIMER_FILES[kind]
    return ["--" + kind.lower(), str(EXAMPLES / f"{name}.json"), str(EXAMPLES / f"{name}.kanaele.json")]


ARGS = timer_args("TON")


def history(stamps, levels):
    """S7.I31 variieren, S6.I0 bleibt 0: beide historischen Zielwörter immer 0."""
    rows = series([f"{t//1_000_000}.{t%1_000_000:06d}" for t in stamps]).splitlines()
    for i, high in enumerate(levels):
        if high:
            rows[i] = rows[i].replace(b"S7 IW=0", b"S7 IW=2147483648")
    return seal(b"\n".join(rows))


def pair(source=SOURCE, **changes):
    doc = json.loads(CHANNELS)
    doc.update(project_sha256=sha256(source).hexdigest(), **changes)
    return source, canonical_json(doc)


class TimedReplay(unittest.TestCase):
    def cli(self, *extra, code=0, args=ARGS, data=CHECKED, output=None):
        out = output if output is not None else StringIO()
        err = StringIO()
        with (redirect_stdout(out), redirect_stderr(err), patch("dp_shadow._run", side_effect=AssertionError),
              patch("dp_runner.open_bus", side_effect=AssertionError),
              patch("profile_map._export_new", side_effect=AssertionError)):
            try:
                status = replay.main([*args, *extra, str(PROFILE), str(data)])
            except SystemExit as exc:
                status = exc.code
        self.assertEqual(status, code, err.getvalue())
        if code:
            if output is None:
                self.assertEqual(out.getvalue(), "")
            return err.getvalue()
        self.assertFalse(err.getvalue())
        return out.getvalue()

    def test_exact_example_no_export(self):
        with patch("sentinel.native.rust_scan.RustScan", side_effect=AssertionError):
            text = self.cli()
        self.assertIn("10 Ausgangswörter · 0 abweichend", text)
        self.assertIn("S7.I31 → T1 (PT=60 ms) → S6.Q15", text)
        self.assertIn("kein Nachweis einer damaligen TON-Ausführung", text)
        for raw in (SOURCE, CHANNELS, RAW, CHECKED.read_bytes()):
            self.assertIn(sha256(raw).hexdigest(), text)
        for i, (t, high, et, q) in enumerate(((0, 0, 0, 0), (40, 0, 0, 0), (90, 1, 0, 0),
                                              (150, 1, 60, 1), (200, 0, 0, 0)), 1):
            self.assertIn(f"TON #{i} +{t}.000000 ms · IN={high} · ET={et} ms · Q={q} · S6 Soll-QW={q*32768}", text)
        self.assertTrue(text.endswith("STOP · TON zurückgesetzt · ET=0 ms · Q=0 · alle berechneten Ausgänge 0.\n"))
        with self.assertRaisesRegex(ValueError, "zustandslose"):
            profile_map.preview(SOURCE, CHANNELS)

    def test_boundary_in_ns_reset_and_fresh_start(self):
        ns = [0, 1, 60_000_000, 60_000_001, 60_000_002, 60_000_002, 90_000_000, 150_000_000]
        checked = replay.checked_inputs(RAW, history(ns, [0]*len(ns)))
        self.assertNotIn("Q=1", ton.compare(SOURCE, CHANNELS, checked))
        checked = replay.checked_inputs(RAW, history(ns, [0, 1, 1, 1, 1, 0, 1, 1]))
        for _ in range(2):
            text = ton.compare(SOURCE, CHANNELS, checked)
            for i, (et, q) in enumerate(((0, 0), (0, 0), (59, 0), (60, 1), (60, 1), (0, 0), (0, 0), (60, 1)), 1):
                line, = [l for l in text.splitlines() if l.startswith(f"TON #{i} ")]
                self.assertIn(f"ET={et} ms · Q={q} · S6 Soll-QW={32768*q}", line)

    def test_literal_limits_and_maximum_rounds(self):
        stamps = [i*39_000_000 for i in range(256)]
        checked = replay.checked_inputs(RAW, history(stamps, [1]*256))
        for literal, pt, count in ((b"0ms", 0, 256), (b"1s", 1000, 230), (b"86400s", 86400000, 0)):
            text = ton.compare(*pair(SOURCE.replace(b"60ms", literal)), checked)
            self.assertIn(f"(PT={pt} ms)", text)
            self.assertEqual(text.count("TON #"), 256)
            self.assertEqual(text.count("Q=1 ·"), count)
        with self.assertRaises(ValueError):
            ton.compare(*pair(SOURCE.replace(b"60ms", b"86401s")), checked)

    def test_non_direct_programs_and_wrong_binding_never_start(self):
        checked = replay.checked_inputs(RAW, CHECKED.read_bytes())
        doc = json.loads(CHANNELS)
        with patch.object(Runtime, "scan", side_effect=AssertionError):
            for src in (SOURCE.replace(b"TON;", b"TOF;"), SOURCE.replace(b"T1.Q;", b"NOT T1.Q;"),
                        SOURCE.replace(b":= Start,", b":= NOT Start,"), SOURCE.replace(b":= Start,", b":= TRUE,"),
                        SOURCE.replace(b"T1 : TON;", b"T1 : TON; X : BOOL;"),
                        SOURCE.replace(b"Lampe := T1.Q;", b"Lampe := T1.Q; Lampe := Start;")):
                with self.assertRaises(ValueError):
                    ton.compare(*pair(src), checked)
            for src, channels in ((SOURCE + b" ", CHANNELS), pair(master=2),
                                  pair(stations=doc["stations"][::-1]), pair(links=doc["links"][:1]),
                                  pair(links=[doc["links"][0], dict(doc["links"][1], address=7)])):
                with self.assertRaises(ValueError):
                    ton.compare(src, channels, checked)
            with self.assertRaises(ValueError):
                ton.compare(*pair(b"["*2000 + b'{"a":1,"a":2}' + b"]"*2000), checked)

    def test_unchecked_or_wrong_target_no_ton(self):
        with TemporaryDirectory() as tmp, patch.object(ton, "compare", side_effect=AssertionError):
            path = Path(tmp) / "probe.txt"
            self.cli(code=1, data=HISTORY)
            path.write_bytes(seal(HISTORY.read_bytes().replace(b"berechnet=32768", b"berechnet=0")))
            self.assertIn("abweichend", self.cli(code=1, data=path))
            path.write_bytes(history([0, 300_000_000], [1, 1]))
            self.assertIn("Startzeit", self.cli(code=1, data=path))

    def test_modes_rejected_before_file_access(self):
        with patch.object(replay, "read_regular_file", side_effect=AssertionError):
            for extra in (ARGS, ["--kop-paket"], ["--revision", "V2", "0"*64], ["--rust-scan"],
                          ["--rueckmeldung", "S6.Q15", "S7.I31"]):
                self.cli(*extra, code=2)
            self.cli(RUST, args=[], code=2)

    def test_lost_stop_after_scan_error_is_retried_but_never_success(self):
        scan, mode = Runtime.scan, Runtime.set_mode
        stops = []

        def fail(core, inputs, *, now_ns):
            if core.addresses == (5,) and now_ns == 200_000_000:
                self.assertEqual(core.station_words(), ((5, 1, 1),))
                raise ScanError("Ausfall")
            return scan(core, inputs, now_ns=now_ns)

        def drop(core, command, **kwargs):
            if core.addresses == (5,) and command == "STOP":
                stops.append(core)
                if len(stops) == 1:
                    return
            mode(core, command, **kwargs)

        with patch.object(Runtime, "scan", fail), patch.object(Runtime, "set_mode", drop):
            self.assertIn("zweiten Versuch", self.cli(code=1))
        self.assertEqual(len(stops), 2)
        self.assertEqual(stops[0].mode, "STOP")
        self.assertEqual(stops[0]._locals, {"T1": BlockState()})
        self.assertTrue(stops[0].confirms_words())

    def test_timing_state_count_and_stop_errors_suppress_both_reports(self):
        scan, mode = Runtime.scan, Runtime.set_mode
        for fault in ("stamp", "double", "et", "origin", "word", "stop-tick", "iw", "reset"):
            def compute(core, inputs, *, now_ns):
                if core.addresses != (5,) or now_ns != 150_000_000:
                    return scan(core, inputs, now_ns=now_ns)
                if fault == "double":
                    scan(core, inputs, now_ns=now_ns)
                result = scan(core, inputs, now_ns=now_ns + int(fault == "stamp"))
                if fault == "et":
                    core._locals["T1"] = replace(core._locals["T1"], et=59)
                if fault == "origin":
                    core._locals["T1"] = replace(core._locals["T1"], _start_ns=1)
                if fault == "word":
                    core._outputs[5] = True
                return result

            def change(core, command, **kwargs):
                mode(core, command, **kwargs)
                if core.addresses == (5,) and command == "STOP":
                    if fault == "iw":
                        core._inputs[5] ^= 1
                    if fault == "stop-tick":
                        scan(core, core._inputs.copy(), now_ns=200_000_000)
                    if fault == "reset":
                        core._locals = {"T1": BlockState(et=1)}

            with self.subTest(fault=fault), patch.object(Runtime, "scan", compute), patch.object(Runtime, "set_mode", change):
                self.cli(code=1)

    def test_runtime_restart_has_no_elapsed_time(self):
        for backend in (None, RustScan(force=True)) if LIBRARY.is_file() else (None,):
            core = decode_project(SOURCE)
            if backend:
                self.assertTrue(core.enable_rust_scan(backend))
            core.set_mode("RUN")
            for t, q in ((0, 0), (60_000_000, 1)):
                self.assertEqual(core.scan({5: 1}, now_ns=t), {5: q})
            core.set_mode("STOP")
            self.assertTrue(core.confirms_ton("T1", start_ns=None, et=0, q=False))
            core.set_mode("RUN")
            self.assertEqual(core.scan({5: 1}, now_ns=200_000_000), {5: 0})
            self.assertTrue(core.confirms_ton("T1", start_ns=200_000_000, et=0, q=False))
            core.set_mode("STOP")

    @unittest.skipUnless(LIBRARY.is_file(), "Rust-Bibliothek lokal bauen")
    def test_rust_executes_every_image_and_failure_never_falls_back(self):
        reference = self.cli()
        backend = RustScan(force=True)
        with (patch("sentinel.native.rust_scan.RustScan", return_value=backend),
              patch.object(backend, "_execute_blocks", wraps=backend._execute_blocks) as execute):
            self.assertEqual(self.cli(RUST).replace("Python und Rust gleich", "Python"), reference)
            self.assertEqual(execute.call_count, 5)
        # Status 1 bricht sofort ab. Ein fälschlicher Erfolg (0) ohne
        # Berechnung fällt spätestens beim ersten hohen Eingang auf.
        for status, calls in ((1, 1), (0, 3)):
            with (patch("sentinel.native.rust_scan.RustScan", return_value=backend),
                  patch.object(backend, "_execute_blocks", return_value=status) as execute):
                self.cli(RUST, code=1)
                self.assertEqual(execute.call_count, calls)

    def check_timer(self, kind, stamps, levels, expected_et, expected_q, *, pt=60):
        source, channels = pair(SOURCE.replace(b"TON", kind.encode()).replace(b"60ms", f"{pt}ms".encode()))
        checked = replay.checked_inputs(RAW, history(stamps, levels))
        text = ton.compare(source, channels, checked, kind=kind, rust=LIBRARY.is_file())
        rows = [line for line in text.splitlines() if line.startswith(kind + " #")]
        self.assertEqual(len(rows), len(stamps))
        for i, t in enumerate(stamps):
            self.assertEqual(rows[i], f"{kind} #{i+1} +{t//1_000_000}.{t%1_000_000:06d} ms · IN={levels[i]} · "
                             f"ET={expected_et[i]} ms · Q={expected_q[i]} · S6 Soll-QW={expected_q[i]*32768}")
        self.assertTrue(text.endswith(f"STOP · {kind} zurückgesetzt · ET=0 ms · Q=0 · alle berechneten Ausgänge 0."))

    def test_tof_falling_edge_cancel_and_restart(self):
        self.check_timer("TOF", [0, 1, 2, 60_000_001, 60_000_002, 60_000_003, 70_000_000],
                         [0, 1, 0, 0, 0, 0, 1], [0, 0, 0, 59, 60, 60, 0], [0, 1, 1, 1, 0, 0, 1])
        self.check_timer("TOF", [0, 1, 1, 20_000_000, 60_000_001, 80_000_000],
                         [1, 0, 1, 0, 0, 0], [0, 0, 0, 0, 40, 60], [1, 1, 1, 1, 1, 0])

    def test_tp_short_pulse_ignores_rises_including_expiry_scan(self):
        # Auch eine Flanke erst nach der rechnerischen Frist liegt noch
        # im Ablaufscan, wenn zwischenzeitlich kein Scan stattgefunden hat.
        for end in (60_000_000, 60_000_001, 100_000_000):
            self.check_timer("TP", [0, 1, 20_000_000, 59_999_999, end, end+1, end+2, end+2, end+60_000_002],
                             [1, 0, 1, 0, 1, 1, 0, 1, 0], [0, 0, 20, 59, 60, 60, 0, 0, 0],
                             [1, 1, 1, 1, 0, 0, 0, 1, 0])
        self.check_timer("TP", [0, 0, 60_000_000, 60_000_001],
                         [1, 0, 0, 1], [0, 0, 0, 0], [1, 1, 0, 1])

    def test_zero_and_maximum_preset_and_last_high(self):
        for kind in ("TOF", "TP"):
            self.check_timer(kind, [0, 0, 1, 2], [1, 0, 0, 1], [0]*4,
                             [1, 0, 0, 1] if kind == "TOF" else [0]*4, pt=0)
            stamps = [i*39_000_000 for i in range(256)]
            elapsed = [39*max(0, i-int(kind == "TOF")) for i in range(256)]
            self.check_timer(kind, stamps, [1] + [0]*255, elapsed, [1]*256, pt=86_400_000)

    def test_examples_bound_to_explicit_mode_no_transfer(self):
        for kind, sequence in (("TOF", "1110011"), ("TP", "1100011")):
            args = timer_args(kind)
            project, mapping = map(Path, args[1:])
            data = EXAMPLES / "schrittkette.verlauf-v2.txt"
            text = self.cli(args=args, data=data)
            self.assertIn("14 Ausgangswörter · 0 abweichend", text)
            self.assertIn(f"Getrennte {kind}-Probe · Python", text)
            rows = [line for line in text.splitlines() if line.startswith(kind + " #")]
            self.assertEqual("".join(line.split(" · Q=")[1][0] for line in rows), sequence)
            with self.assertRaisesRegex(ValueError, "zustandslose"):
                profile_map.preview(project.read_bytes(), mapping.read_bytes())
            with self.assertRaises(ValueError):
                decode_project(project.read_bytes()).ton_plan()
            with patch.object(ton, "_run", side_effect=AssertionError):
                for flag in {"--ton", "--tof", "--tp"} - {args[0]}:
                    self.cli(code=1, args=[flag, *args[1:]], data=data)
                self.cli(code=1, args=[*args[:2], ARGS[2]], data=data)
                self.cli(code=1, args=args, data=HISTORY)
            with patch.object(replay, "read_regular_file", side_effect=AssertionError):
                for extra in (args, ARGS, ["--rueckmeldung", "S6.Q15", "S7.I31"], ["--rust-scan"]):
                    self.cli(*extra, args=args, code=2)

    def test_timer_restart_drops_pulse_and_previous_edge(self):
        for backend in (None, RustScan(force=True)) if LIBRARY.is_file() else (None,):
            for kind in ("TOF", "TP"):
                core = decode_project(SOURCE.replace(b"TON", kind.encode()))
                if backend:
                    self.assertTrue(core.enable_rust_scan(backend))
                core.set_mode("RUN")
                for t, high in ((0, 1), (10_000_000, 0)):
                    self.assertEqual(core.scan({5: high}, now_ns=t), {5: 1})
                core.set_mode("STOP")
                self.assertTrue(core.confirms_timer("T1", high=False, start_ns=None, et=0, q=False))
                core.set_mode("RUN")
                self.assertEqual(core.scan({5: 0}, now_ns=11_000_000), {5: 0})
                self.assertEqual(core.scan({5: 1}, now_ns=12_000_000), {5: 1})
                core.set_mode("STOP")
                core.set_mode("RUN")
                self.assertEqual(core.scan({5: 1}, now_ns=13_000_000), {5: 1})
                self.assertTrue(core.confirms_timer("T1", high=True, start_ns=13_000_000 if kind == "TP" else None,
                                                    et=0, q=True))
                core.set_mode("STOP")

    def test_wrong_input_memory_or_start_hidden_by_same_q_and_et(self):
        scan = Runtime.scan
        for kind in ("TOF", "TP"):
            args = timer_args(kind)
            for fault in ("edge", "start"):
                cores = []

                def compute(core, inputs, *, now_ns):
                    result = scan(core, inputs, now_ns=now_ns)
                    if core.addresses == (5,) and now_ns == 40_000_001:
                        cores.append(core)
                        state = core._locals["T1"]
                        if fault == "edge":
                            core._locals["T1"] = replace(state, _input_high=True)
                        else:
                            core._locals["T1"] = replace(state, _start_ns=state._start_ns - 1)
                    return result

                with patch.object(Runtime, "scan", compute):
                    self.assertIn(f"{kind}-Runde 2", self.cli(code=1, args=args,
                                                            data=EXAMPLES / "schrittkette.verlauf-v2.txt"))
                self.assertEqual(len(cores), 1)
                self.assertEqual(cores[0].mode, "STOP")
                self.assertTrue(cores[0].confirms_words())
                self.assertEqual(cores[0]._locals, {"T1": BlockState()})

    @unittest.skipUnless(LIBRARY.is_file(), "Rust-Bibliothek lokal bauen")
    def test_optional_rust_checks_both_kinds_and_stops_at_native_failure(self):
        for kind in ("TOF", "TP"):
            args = timer_args(kind)
            reference = self.cli(args=args)
            self.assertEqual(self.cli(RUST, args=args).replace("Python und Rust gleich", "Python"), reference)
            backend = RustScan(force=True)
            execute = backend._execute_blocks

            def reject(*values):
                return 1 if values[-1] == 150_000_000 else execute(*values)

            with (patch("sentinel.native.rust_scan.RustScan", return_value=backend),
                  patch.object(backend, "_execute_blocks", side_effect=reject) as calls):
                self.cli(RUST, args=args, code=1)
                self.assertEqual(calls.call_count, 4)

    def test_explicit_comparison_requires_library(self):
        for kind in TIMER_FILES:
            args = timer_args(kind)
            with patch("sentinel.native.rust_scan.ctypes.CDLL", side_effect=OSError):
                self.assertIn("Rust-Scankern nicht verfügbar", self.cli(RUST, args=args, code=1))

    def test_stop_with_stale_scan_time_never_confirms(self):
        mode = Runtime.set_mode

        def leave_stamp(core, command, **kwargs):
            last = core._last_scan_ns
            mode(core, command, **kwargs)
            if core.addresses == (5,) and command == "STOP":
                core._last_scan_ns = last

        with patch.object(Runtime, "set_mode", leave_stamp):
            self.assertIn("STOP", self.cli(code=1))

    @unittest.skipUnless(LIBRARY.is_file(), "Rust-Bibliothek lokal bauen")
    def test_corrupted_last_native_record_is_not_hidden_by_boolean_projection(self):
        backend = RustScan(force=True)
        execute = backend._execute_blocks
        for kind in TIMER_FILES:
            args = timer_args(kind)
            # Q, IN, Reset, Flags und bei inaktivem Timer verdeckte Startzeit.
            for index in (0, 1, 2, 3, 8):
                def change(*values):
                    rc = execute(*values)
                    if values[-1] == 200_000_000:
                        values[5][index] ^= 4
                    return rc

                with (self.subTest(kind=kind, index=index),
                      patch("sentinel.native.rust_scan.RustScan", return_value=backend),
                      patch.object(backend, "_execute_blocks", side_effect=change) as calls):
                    self.assertIn(f"{kind}-Runde 5", self.cli(RUST, args=args, code=1))
                    self.assertEqual(calls.call_count, 5)

    def test_short_write_is_not_success(self):
        class Short(StringIO):
            def write(self, text):
                return super().write(text[:-1])

        self.assertIn("nicht vollständig", self.cli(output=Short(), code=1))
