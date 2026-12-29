"""Offline-Vertrag für STD.PID_U16 durch Übersetzer, Scan und Projektprofile."""

from contextlib import redirect_stderr
import io
import json
from pathlib import Path
import unittest
from unittest.mock import Mock, patch

import dp_runner
from sentinel.projects.bench_transfer import inspect_project, prepare_transfer
from live_service import Bench
from sentinel.projects.project_store import _encode_project, build_runtime, decode_project, project_of
from runtime import Runtime, ScanError, ValidationError, compile_bench_program


ADDRESSES = (5, 6, 9)
EXAMPLES = (Path(__file__).resolve().parents[2] / "examples")
MS = 1_000_000
DECL = "VAR\n    Messung : STD.SCALE_U16;\n    Regler : STD.PID_U16;\nEND_VAR\n"
SCALE = "Messung(IN := S5.IW, RAW_MIN := 0, RAW_MAX := 10000, OUT_MIN := 0, OUT_MAX := 10000);\n"
PINS = ("EN := S9.I0", "PV := Messung.VALUE", "SP := 5000", "KP := 1000",
        "KI := 500", "KD := 10", "TS := T#100ms", "MAX := 10000")
WORD = "S6.QW := Regler.OUT;\n"
FLAGS = "S9.Q0 := Regler.VALID;\nS9.Q1 := Regler.LIMIT;\nS9.Q2 := Regler.FAULT;\n"


def call(pins=PINS, name="Regler"):
    return f"{name}({', '.join(pins)});\n"


SOURCE = DECL + SCALE + call() + WORD + FLAGS


def project(source=SOURCE, **extra):
    return dict(addresses=list(ADDRESSES), program=source, **extra)


def symbol(name, address, port, bit):
    return dict(name=name, address=address, port=port, bit=bit)


def inputs(raw, enable, second=0xA55A):
    return {5: raw, 6: second, 9: int(enable)}


def images(state):
    return tuple({s["address"]: s[port] for s in state["stations"]} for port in ("inputs", "outputs"))


class PIDRuntimeTest(unittest.TestCase):
    def assert_pid(self, runtime, *, out=0, error=0, valid=False, limit=False, fault=False,
                   armed=False, integral=0, name="REGLER"):
        visible = runtime.state()["locals"]
        for pin, expected in dict(OUT=out, ERROR=error, VALID=valid, LIMIT=limit,
                                  FAULT=fault, ARMED=armed, INTEGRAL=integral).items():
            with self.subTest(instance=name, pin=pin):
                actual = visible[f"{name}.{pin}"]
                self.assertIs(type(actual), type(expected))
                self.assertEqual(actual, expected)

    def assert_scan(self, runtime, stamp, raw, enable, *, out=0, error=0, valid=False,
                    limit=False, fault=False, armed=False, integral=0):
        sample = inputs(raw, enable)
        expected = {5: 0, 6: out, 9: int(valid) | (int(limit) << 1) | (int(fault) << 2)}
        self.assertEqual(runtime.scan(sample, now_ns=stamp), expected)
        self.assertEqual(images(runtime.state()), (sample, expected))
        self.assertEqual(runtime.mode, "RUN")
        self.assertIsNone(runtime.scan_error)
        self.assert_pid(runtime, out=out, error=error, valid=valid, limit=limit, fault=fault,
                        armed=armed, integral=integral)

    def assert_stopped(self, runtime, last_sample):
        self.assertEqual(runtime.mode, "STOP")
        self.assertEqual(images(runtime.state()), (last_sample, dict.fromkeys(ADDRESSES, 0)))
        self.assert_pid(runtime)

    def test_exact_v1_example_and_reference_trace(self):
        raw_file = (EXAMPLES / "regler.json").read_bytes()
        self.assertEqual(json.loads(raw_file), {"version": 1, **project()})
        runtime = decode_project(raw_file)
        self.assertTrue(runtime.uses_locals)
        self.assert_stopped(runtime, dict.fromkeys(ADDRESSES, 0))
        runtime.set_mode("RUN")
        active = dict(valid=True, armed=True)
        # Bei 120 ms: 3000 + 150 - 100. Bei 220 ms: Kandidat I=100
        # verworfen, denn -1000 - 400 + 100 < 0; verwendetes I bleibt 150.
        for stamp, raw, enable, expected in (
            (0,              1000, True,  {}),
            (10 * MS,        1000, False, dict(armed=True)),
            (20 * MS,        1000, True,  dict(out=4000, error=4000, **active)),
            (119 * MS,       2000, True,  dict(out=4000, error=4000, **active)),
            (120 * MS,       2000, True,  dict(out=3050, error=3000, integral=150_000_000, **active)),
            (220 * MS,       6000, True,  dict(error=-1000, integral=150_000_000, limit=True, **active)),
            (221 * MS,      12000, True,  dict(fault=True)),
            (230 * MS,       4000, True,  dict(fault=True)),
            (240 * MS,       4000, False, dict(armed=True)),
            (250 * MS,       4000, True,  dict(out=1000, error=1000, **active)),
            (550 * MS,       4000, True,  dict(out=1050, error=1000, integral=50_000_000, **active)),
            (850 * MS + 1,   4000, True,  dict(fault=True)),
        ):
            with self.subTest(stamp=stamp, raw=raw, enable=enable):
                self.assert_scan(runtime, stamp, raw, enable, **expected)
        runtime.set_mode("STOP")
        self.assert_stopped(runtime, inputs(4000, True))
        runtime.set_mode("RUN")
        self.assert_scan(runtime, 0, 4000, True)

    def test_injected_clock_tick_fixed_step_and_next_deadline_from_late_scan(self):
        start = 10**18 + 123_457
        late = start + 237 * MS
        clock = Mock(side_effect=(0, start, late, late + 100 * MS - 1, late + 100 * MS))
        runtime = Runtime(ADDRESSES, clock_ns=clock)
        runtime.set_program(SOURCE)
        runtime.set_mode("RUN")
        # tick und scan teilen die Zeitbasis; der Messzeittimer darf nicht als PID-Uhr dienen.
        with patch("runtime.perf_counter", return_value=19.0):
            runtime.tick()  # Anfangsabbild null, EN=false schaltet scharf.
            self.assert_pid(runtime, armed=True)
            runtime.set_input(9, 0, True)
            runtime.tick()  # Lange Wartezeit vor der ersten Rechnung ist kein Timeout.
            self.assert_pid(runtime, out=5000, error=5000, valid=True, armed=True)
            self.assertEqual(runtime.scan(inputs(1000, True)), {5: 0, 6: 4100, 9: 1})
            # Einmal 100 ms: P=4000, I=200, D=-100, nicht zwei Schritte oder 237 ms.
            self.assert_pid(runtime, out=4100, error=4000, integral=200_000_000, valid=True, armed=True)
            self.assertEqual(runtime.scan(inputs(2000, True)), {5: 0, 6: 4100, 9: 1})
            self.assert_pid(runtime, out=4100, error=4000, integral=200_000_000, valid=True, armed=True)
            runtime.tick()  # Das gehaltene rohe Eingangswort ist jetzt 2000.
            self.assert_pid(runtime, out=3250, error=3000, integral=350_000_000, valid=True, armed=True)
            self.assertEqual(images(runtime.state()), (inputs(2000, True), {5: 0, 6: 3250, 9: 1}))
        self.assertEqual(clock.call_count, 5)

    def test_exact_scaler_binding_and_independent_instances(self):
        source = DECL.replace("END_VAR", "    Andere : STD.SCALE_U16;\n    Zweiter : STD.PID_U16;\nEND_VAR")
        source += SCALE + ("Andere(IN := S6.IW, RAW_MIN := 100, RAW_MAX := 200, "
                           "OUT_MIN := 0, OUT_MAX := 1000);\n")
        source += call().replace("Messung.VALUE", "Andere.VALUE")
        source += call(name="Zweiter").replace("S9.I0", "S9.I1")
        source += WORD + "S5.QW := Zweiter.OUT;\n" + FLAGS + "S9.Q3 := Zweiter.FAULT;\n"
        runtime = build_runtime(project(source))
        runtime.set_mode("RUN")
        for now, sample, out in (
            (0, inputs(12000, 0, 100), {5: 0, 6: 0, 9: 0}),
            (1, inputs(12000, 1, 150), {5: 0, 6: 4500, 9: 1}),  # PV=500; Messung ist ungültig.
            (2, inputs(1000, 3, 100), {5: 4000, 6: 4500, 9: 1}),  # Andere liefert gültige 0, Regler hält.
            (3, inputs(1000, 3, 201), {5: 4000, 6: 0, 9: 4}),  # Ebenfalls 0, nun aber ungültig.
        ):
            with self.subTest(now=now):
                self.assertEqual(runtime.scan(sample, now_ns=now), out)
        self.assert_pid(runtime, fault=True)
        self.assert_pid(runtime, name="ZWEITER", out=4000, error=4000, valid=True, armed=True)

    def test_initial_invalid_pv_and_disable_override_then_rearm(self):
        runtime = build_runtime(project())
        runtime.set_mode("RUN")
        active = dict(armed=True, valid=True)
        self.assert_scan(runtime, 0, 12000, True)  # Kein FAULT vor Scharfschaltung.
        self.assert_scan(runtime, 1, 12000, False, armed=True)
        self.assert_scan(runtime, 2, 12000, True, fault=True)
        self.assert_scan(runtime, 3, 1000, True, fault=True)
        self.assert_scan(runtime, 4, 12000, False, armed=True)
        self.assert_scan(runtime, 5, 1000, True, out=4000, error=4000, **active)
        self.assert_scan(runtime, 100 * MS + 5, 1000, True, out=4200, error=4000,
                         integral=200_000_000, **active)
        self.assert_scan(runtime, 800 * MS, 12000, False, armed=True)
        self.assert_scan(runtime, 800 * MS, 4000, True, out=1000, error=1000, **active)

    def test_unsigned_full_output_word_and_signed_full_error_in_monitor(self):
        scaler = SCALE.replace("10000", "65535")
        for sp, maximum, first_out, first_error, first_limit in (
            (65535, 65535, 65535, 65535, False),  # Exakt MAX, alle 16 QW-Bits.
            (0, 1, 0, -65535, True),  # ERROR bleibt vorzeichenbehaftet und kein WORD.
        ):
            with self.subTest(sp=sp, maximum=maximum):
                pins = (PINS[0], PINS[1], f"SP := {sp}", "KP := 1000", "KI := 0", "KD := 0",
                        PINS[6], f"MAX := {maximum}")
                runtime = build_runtime(project(DECL + scaler + call(pins) + WORD + FLAGS))
                runtime.set_mode("RUN")
                raw = 65535 - sp
                self.assert_scan(runtime, 0, raw, False, armed=True)
                self.assert_scan(runtime, 1, raw, True, out=first_out, error=first_error,
                                 limit=first_limit, valid=True, armed=True)
                self.assert_scan(runtime, 100 * MS, sp, True, out=first_out, error=first_error,
                                 limit=first_limit, valid=True, armed=True)
                self.assert_scan(runtime, 100 * MS + 1, sp, True, valid=True, armed=True)

    def test_stop_input_error_and_reverse_scan_time_clear_all_pid_history(self):
        for reason in ("STOP", "INPUT", "TIME"):
            with self.subTest(reason=reason):
                runtime = build_runtime(project())
                runtime.set_mode("RUN")
                self.assert_scan(runtime, 0, 4000, False, armed=True)
                self.assert_scan(runtime, 10 * MS, 4000, True, out=1000, error=1000, armed=True, valid=True)
                held = dict(out=1050, error=1000, integral=50_000_000, armed=True, valid=True)
                self.assert_scan(runtime, 110 * MS, 4000, True, **held)
                self.assert_scan(runtime, 150 * MS, 3000, True, **held)
                if reason == "STOP":
                    runtime.set_mode("STOP")
                    self.assertIsNone(runtime.scan_error)
                else:
                    with self.assertRaises(ScanError):
                        if reason == "TIME":  # Nach letzter Rechnung, aber vor letztem Scan.
                            runtime.scan(inputs(2000, True), now_ns=149 * MS)
                        else:
                            runtime.scan({5: 2000, 9: 1}, now_ns=151 * MS)  # S6 fehlt.
                    self.assertEqual(runtime.scan_error_code, reason)
                self.assert_stopped(runtime, inputs(3000, True))
                runtime.set_mode("RUN")
                self.assert_scan(runtime, 0, 2000, True)
                self.assert_scan(runtime, MS, 2000, False, armed=True)
                self.assert_scan(runtime, 2 * MS, 2000, True, out=3000, error=3000, armed=True, valid=True)

    def test_late_failure_or_stop_run_never_commits_pending_image_or_locals(self):
        source = "VAR RETAIN Saved : BOOL; END_VAR\n" + SOURCE + "Saved := Saved XOR Regler.VALID;\n"
        for reentrant in (False, True):
            with self.subTest(stop_then_run=reentrant):
                runtime = build_runtime(project(source))
                runtime.set_mode("RUN")
                runtime.scan(inputs(4000, False), now_ns=0)
                for ms in (10, 110, 210):
                    runtime.scan(inputs(4000, True), now_ns=ms * MS)
                self.assert_pid(runtime, out=1100, error=1000, integral=100_000_000, armed=True, valid=True)
                before = runtime.state()
                self.assertEqual(runtime.retained_values(), {"SAVED": True})
                generation = runtime.stop_generation
                failure = OSError("synthetischer Fehler nach Auswertung")

                def at_end():
                    self.assertEqual(runtime.state(), before)
                    if not reentrant:
                        raise failure
                    runtime.set_mode("STOP")
                    runtime.set_mode("RUN")
                    self.assertEqual(runtime.stop_generation, generation + 1)
                    return 20.25

                readings = iter((lambda: 20.0, at_end))
                with patch("runtime.perf_counter", side_effect=lambda: next(readings)()) as timer:
                    with self.assertRaises(ScanError) as caught:
                        runtime.scan(inputs(3000, True), now_ns=310 * MS)
                self.assertEqual(timer.call_count, 2)
                if reentrant:
                    self.assertEqual(runtime.scan_error_code, "MODE")
                else:
                    self.assertIs(caught.exception.__cause__, failure)
                self.assert_stopped(runtime, inputs(4000, True))
                self.assertEqual(runtime.retained_values(), {"SAVED": True})
                runtime.set_mode("RUN")
                self.assert_scan(runtime, 0, 3000, True)
                self.assert_scan(runtime, 1, 3000, False, armed=True)
                self.assert_scan(runtime, 2, 3000, True, out=2000, error=2000, armed=True, valid=True)

    def test_v1_v2_round_trip_never_persists_pid_state(self):
        cases = ((1, project()), (2, project(
            SOURCE.replace("EN := S9.I0", "EN := Freigabe").replace("S9.Q0 :=", "Aktiv :="),
            symbols=[symbol("Freigabe", 9, "I", 0), symbol("Aktiv", 9, "Q", 0)])))
        for version, definition in cases:
            with self.subTest(version=version):
                runtime = build_runtime(definition)
                runtime.set_mode("RUN")
                self.assert_scan(runtime, 0, 1000, False, armed=True)
                self.assert_scan(runtime, MS, 1000, True, out=4000, error=4000, valid=True, armed=True)
                encoded = _encode_project(runtime)
                self.assertEqual(json.loads(encoded), {"version": version, **definition})
                restored = decode_project(encoded)
                self.assertEqual(project_of(restored), definition)
                self.assertEqual(restored.retained_values(), {})
                self.assert_stopped(restored, dict.fromkeys(ADDRESSES, 0))
                restored.set_mode("RUN")
                self.assert_scan(restored, 0, 1000, True)
                self.assert_scan(restored, 1, 1000, False, armed=True)
                self.assert_scan(restored, 2, 1000, True, out=4000, error=4000, valid=True, armed=True)


class PIDTranslationTest(unittest.TestCase):
    def assert_rejected(self, source, *, symbols=()):
        runtime = Runtime(ADDRESSES)
        runtime.set_program("S9.Q7 := TRUE;")
        before = runtime.state()
        with self.assertRaises(ValidationError) as caught:
            runtime.set_program(source, symbols=list(symbols))
        self.assertEqual(runtime.state(), before)
        diagnostic = caught.exception.diagnostic
        self.assertEqual(diagnostic["field"], "program")
        self.assertTrue(diagnostic["message"])
        lines = source.splitlines() + ([""] if source.endswith(("\n", "\r")) else [])
        row, col = diagnostic["line"], diagnostic["column"]
        self.assertIs(type(row), int)
        self.assertIs(type(col), int)
        self.assertTrue(1 <= row <= len(lines), diagnostic)
        self.assertTrue(1 <= col <= len(lines[row - 1]) + 1, diagnostic)

    def test_reordered_case_insensitive_pins_and_legal_literal_boundaries(self):
        for ts, ts_ms in (("t#010mS", 10), ("T#60000ms", 60000), ("t#060S", 60000)):
            with self.subTest(ts=ts):
                pins = ("max := 65535", f"ts := {ts}", "kd := 000", "ki := 65535", "kp := 0000",
                        "sp := 00001", "pv := messung.value", "en := (s9.i0 AND NOT s9.i1)")
                source = DECL.lower() + SCALE.lower() + call(pins, "rEgLeR") + (WORD + FLAGS).lower()
                runtime = build_runtime(project(source))
                runtime.set_mode("RUN")
                self.assertEqual(runtime.scan(inputs(0, 3), now_ns=0), {5: 0, 6: 0, 9: 0})
                self.assertEqual(runtime.scan(inputs(0, 1), now_ns=1), {5: 0, 6: 0, 9: 1})
                self.assertEqual(runtime.scan(inputs(0, 1), now_ns=ts_ms * MS), {5: 0, 6: 0, 9: 1})
                expected = 1 if ts_ms == 10 else 3932  # 65535 * 1 * TS_ms in Millionsteln.
                self.assertEqual(runtime.scan(inputs(0, 1), now_ns=ts_ms * MS + 1), {5: 0, 6: expected, 9: 1})
        extreme_gains = PINS[:3] + ("KP := 65535", "KI := 0", "KD := 65535") + PINS[6:]
        build_runtime(project(DECL + SCALE + call(extreme_gains) + WORD + FLAGS))

    def test_exactly_one_call_all_required_named_pins(self):
        self.assert_rejected(DECL + SCALE)
        self.assert_rejected(DECL + SCALE + call() + call(name="rEgLeR"))
        for index, pin in enumerate(PINS):
            for pins in (PINS[:index] + PINS[index + 1:], PINS + (pin.lower(),)):
                with self.subTest(pins=pins):
                    self.assert_rejected(DECL + SCALE + call(pins))
        for args in ("", "S9.I0, Messung.VALUE, 5000, 1000, 500, 10, T#100ms, 10000",
                     ", ".join(PINS) + ",", ", ".join(PINS + ("OUT := 0",)),
                     ", ".join(PINS).replace("TS :=", "Tſ :="), ", ".join(PINS).replace("EN :=", "EN =>")):
            with self.subTest(args=args):
                self.assert_rejected(DECL + SCALE + f"Regler({args});")

    def test_types_ranges_and_exact_scale_source_in_call(self):
        for pin, bad_values in (
            ("EN", ("1", "S5.IW", "S9.Q0", "Messung.VALUE", "Regler.VALID")),
            ("PV", ("1000", "S5.IW", "S5.I0", "Messung.RAW", "Messung.VALID", "Regler.OUT",
                    "(Messung.VALUE)", "Messung.VALUE + 1", "Fremd.VALUE", "Messung.VALUＥ")),
            ("TS", ("100", "T#0ms", "T#9ms", "T#0s", "T#60001ms", "T#61s", "T#0.01s", "T#10us",
                    "T#10m", "T#-10ms", "T# 10ms", "T#１０ms", "T#" + "9" * 5000 + "s")),
            ("MAX", ("0",)),
        ):
            for bad in bad_values:
                with self.subTest(pin=pin, value=bad[:40]):
                    args = tuple(f"{pin} := {bad}" if p.startswith(pin + " ") else p for p in PINS)
                    self.assert_rejected(DECL + SCALE + call(args) + WORD)
        for position in (2, 3, 4, 5, 7):
            pin = PINS[position].split()[0]
            for bad in ("65536", "-1", "+1", "1.0", "16#10", "TRUE", "S5.I0", "０", "9" * 5000):
                with self.subTest(pin=pin, value=bad[:40]):
                    args = PINS[:position] + (f"{pin} := {bad}",) + PINS[position + 1:]
                    self.assert_rejected(DECL + SCALE + call(args) + WORD)
        self.assert_rejected(DECL + call() + SCALE + WORD)  # Skalierer erst nach dem PID-Aufruf.
        plain_value = DECL.replace("Messung : STD.SCALE_U16;", "Messung : STRUCT VALUE : BOOL; END_STRUCT;")
        self.assert_rejected(plain_value + call() + WORD)
        custom_value = ("FUNCTION_BLOCK Alt\nVAR_OUTPUT VALUE : BOOL; END_VAR\nVALUE := TRUE;\nEND_FUNCTION_BLOCK\n"
                        + DECL.replace("STD.SCALE_U16", "Alt") + "Messung();\n" + call() + WORD)
        self.assert_rejected(custom_value)

    def test_only_direct_word_use_and_reads_only_after_pid_call(self):
        for early in (WORD, *FLAGS.splitlines()):
            with self.subTest(early=early):
                self.assert_rejected(DECL + SCALE + early + "\n" + call())
        for expr in ("Regler.OUT", "Regler.ERROR", "Regler.ARMED", "Regler.INTEGRAL", "Regler.Q", "S5.IW"):
            self.assert_rejected(DECL + SCALE + call() + f"S9.Q0 := {expr};\n")
        for expr in ("(Regler.OUT)", "Regler.OUT + 1", "NOT Regler.OUT", "Regler.OUT OR TRUE", "65535",
                     "S5.IW", "Regler.VALID", "Regler.LIMIT", "Regler.FAULT", "Regler.ERROR", "Regler.ARMED",
                     "Regler.INTEGRAL", "Regler.VALUE"):
            self.assert_rejected(DECL + SCALE + call() + f"S6.QW := {expr};\n")
        for field in ("OUT", "ERROR", "VALID", "LIMIT", "FAULT", "ARMED", "INTEGRAL"):
            self.assert_rejected(SOURCE + f"Regler.{field} := TRUE;")
        for destination in ("S6.IW", "S7.QW", "Lampe"):
            self.assert_rejected(DECL + SCALE + call() + f"{destination} := Regler.OUT;",
                                 symbols=[symbol("Lampe", 6, "Q", 15)])

    def test_word_writer_conflicts_both_orders_with_all_bits_aliases_and_other_words(self):
        for bit in range(16):
            alias = symbol("Lampe", 6, "Q", bit)
            for other in (f"S6.Q{bit} := TRUE;\n", "Lampe := FALSE;\n"):
                for first, second in ((WORD, other), (other, WORD)):
                    with self.subTest(bit=bit, first=first, second=second):
                        self.assert_rejected(DECL + SCALE + call() + first + second, symbols=[alias])
        for other in (WORD.lower(), "S6.QW := Messung.VALUE;\n"):
            for first, second in ((WORD, other), (other, WORD)):
                self.assert_rejected(DECL + SCALE + call() + first + second)

    def test_main_var_only_and_ascii_qualified_type(self):
        for prefix in ("VAR RETAIN", "VAR_TEMP", "VAR_GLOBAL"):
            source = "VAR Messung : STD.SCALE_U16; END_VAR\n" + f"{prefix} Regler : STD.PID_U16; END_VAR\n"
            self.assert_rejected(source + SCALE + call() + WORD)
        for head, body, end, sections in (
            ("FUNCTION Probe : BOOL", "Probe := TRUE;", "END_FUNCTION", ("VAR", "VAR_INPUT")),
            ("FUNCTION_BLOCK Probe", "", "END_FUNCTION_BLOCK", ("VAR", "VAR_INPUT", "VAR_OUTPUT")),
        ):
            for section in sections:
                with self.subTest(head=head, section=section):
                    control = f"{head}\n{section} X : BOOL; END_VAR\n{body}\n{end}\n" + SOURCE
                    build_runtime(project(control))
                    self.assert_rejected(control.replace("X : BOOL", "X : STD.PID_U16"))
        for bad in ("PID_U16", "ſTD.PID_U16", "STD.PıD_U16", "STD．PID_U16", "OTHER.PID_U16"):
            self.assert_rejected(SOURCE.replace("STD.PID_U16", bad))
        self.assert_rejected(SOURCE.replace("Regler", "Régler"))
        self.assert_rejected("FUNCTION Probe : BOOL\nProbe := Regler.VALID;\nEND_FUNCTION\n" + SOURCE)

    def test_shared_budget_at_64_and_65_instances(self):
        custom = ("FUNCTION_BLOCK Alt\nVAR_INPUT Eingang : BOOL; END_VAR\n"
                  "VAR_OUTPUT Q : BOOL; END_VAR\nQ := Eingang;\nEND_FUNCTION_BLOCK\n")
        decl = "  Anderer : Alt;\n" + "".join(f"  E{i} : R_TRIG;\n" for i in range(61))
        calls = "Anderer(Eingang := Regler.VALID);\n" + "".join(f"E{i}(CLK := TRUE);\n" for i in range(61))
        valid = custom + SOURCE.replace("END_VAR\n", decl + "END_VAR\n", 1) + calls + "S9.Q3 := E60.Q;\n"
        runtime = build_runtime(project(valid))
        runtime.set_mode("RUN")
        self.assertEqual(runtime.scan(inputs(1000, False), now_ns=0), {5: 0, 6: 0, 9: 8})
        self.assertEqual(runtime.scan(inputs(1000, True), now_ns=1), {5: 0, 6: 4000, 9: 1})
        self.assertIs(runtime.state()["locals"]["ANDERER.Q"], True)
        for extra, scan in (("E61 : R_TRIG;", "E61(CLK := TRUE);"),
                            ("Zweiter : STD.PID_U16;", call(name="Zweiter"))):
            self.assert_rejected(valid.replace("END_VAR\nMessung(", extra + "\nEND_VAR\nMessung(") + scan)

    def test_old_names_own_pous_and_existing_standard_blocks_coexist(self):
        custom = ("FUNCTION Freigabe : BOOL\nVAR_INPUT Schalter : BOOL; END_VAR\n"
                  "Freigabe := Schalter;\nEND_FUNCTION\n"
                  "FUNCTION_BLOCK PID_U16\nVAR_INPUT Eingang : BOOL; END_VAR\n"
                  "VAR_OUTPUT OUT : BOOL; VALID : BOOL; END_VAR\n"
                  "OUT := Eingang; VALID := NOT Eingang;\nEND_FUNCTION_BLOCK\n")
        source = custom + SOURCE.replace("END_VAR\n", "    Alt : PID_U16;\n    Timer : TON;\n"
                                         "    STD : STRUCT OUT : BOOL; ERROR : BOOL; END_STRUCT;\nEND_VAR\n", 1)
        source = source.replace("EN := S9.I0", "EN := Freigabe(Schalter := S9.I0)")
        source += ("Alt(Eingang := Regler.VALID AND NOT Regler.FAULT AND NOT Regler.LIMIT);\n"
                   "STD.OUT := Alt.OUT; STD.ERROR := Alt.VALID;\n"
                   "Timer(IN := STD.OUT AND NOT STD.ERROR, PT := T#10ms); S9.Q3 := Timer.Q;")
        runtime = build_runtime(project(source))
        runtime.set_mode("RUN")
        for ms, enabled, out, flags in ((0, False, 0, 0), (1, True, 4000, 1), (10, True, 4000, 1), (11, True, 4000, 9)):
            self.assertEqual(runtime.scan(inputs(1000, enabled), now_ns=ms * MS), {5: 0, 6: out, 9: flags})
        self.assertIs(runtime.state()["locals"]["STD.OUT"], True)
        self.assertIs(runtime.state()["locals"]["STD.ERROR"], False)
        names = ("STD", "PID_U16", "OUT", "ERROR", "VALID", "LIMIT", "FAULT", "ARMED", "INTEGRAL")
        symbols = [symbol(name, 5, "I" if index < 2 else "Q", index) for index, name in enumerate(names)]
        legacy = build_runtime(project("OUT := STD; ERROR := PID_U16; VALID := STD; LIMIT := PID_U16; "
                                       "FAULT := STD; ARMED := PID_U16; INTEGRAL := STD;", symbols=symbols))
        self.assertFalse(legacy.uses_locals)
        legacy.set_mode("RUN")
        self.assertEqual(legacy.scan(inputs(3, False), now_ns=0), {5: 508, 6: 0, 9: 0})

    def test_existing_graph_examples_scan_and_reject_mixing_with_st(self):
        # Wahl selects Linksweg; its action Links drives S5.Q0 on the second scan (word 1).
        for filename, raw, expected in (("kontaktplan.json", 3, (1, 1)), ("funktionsplan.json", 3, (1, 1)),
                                        ("schrittkette.json", 1, (0, 1))):
            with self.subTest(graph=filename):
                data = json.loads((EXAMPLES / filename).read_bytes())
                data["addresses"] = list(ADDRESSES)
                runtime = decode_project(json.dumps(data).encode("utf-8"))
                runtime.set_mode("RUN")
                for now, out in enumerate(expected):
                    self.assertEqual(runtime.scan(inputs(raw, False), now_ns=now), {5: out, 6: 0, 9: 0})
                data["program"] = SOURCE
                with self.assertRaises(ValidationError) as caught:
                    decode_project(json.dumps(data).encode("utf-8"))
                self.assertEqual(caught.exception.diagnostic["field"], "graph")


class PIDProfileTest(unittest.TestCase):
    def test_bench_transfer_and_live_admission_reject_before_job(self):
        plain = project("S9.Q0 := S5.I0;")
        mapping = {"S5.I0": "S3.I0", "S9.Q0": "S2.Q0"}
        self.assertEqual(prepare_transfer(plain, mapping)["program"], "S2.Q0 := S3.I0;")
        # Nur ein BOOL-Ausgang: nicht schon wegen QW oder mehrerer Ziele ablehnen.
        boolean_only = DECL + SCALE + call() + "S9.Q0 := Regler.VALID;\n"
        simulator = project(boolean_only)
        self.assertTrue(build_runtime(simulator).uses_locals)
        with self.assertRaises(ValidationError):
            inspect_project(simulator)
        with self.assertRaises(ValidationError):
            prepare_transfer(simulator, mapping)
        wired = boolean_only.replace("S5.IW", "S3.IW").replace("S9.I0", "S3.I0").replace("S9.Q0", "S2.Q0")
        bench = Mock(spec=Bench)  # Kein Konstruktor, Worker, Gerät oder Listener.
        bench.lock = Mock()
        with self.assertRaises(ValidationError):
            compile_bench_program(wired)
        with self.assertRaises(ValidationError):
            Bench.program(bench, wired, "offline", True)
        self.assertEqual(bench.mock_calls, [])
        self.assertEqual(bench.lock.mock_calls, [])

    def test_dp_v1_loader_and_cli_reject_before_bus_open(self):
        pid_file = json.dumps({"version": 1, **project()}).encode("utf-8")
        for flags in ([], ["--enable-outputs"]):
            with self.subTest(flags=flags), redirect_stderr(io.StringIO()) as stderr:
                with patch.object(Path, "is_char_device", return_value=True), \
                     patch.object(Path, "is_file", return_value=True), \
                     patch.object(Path, "open", side_effect=lambda _: io.BytesIO(pid_file)), \
                     patch.object(dp_runner.signal, "signal", side_effect=AssertionError("keine Signalinstallation")), \
                     patch.object(dp_runner, "open_bus", side_effect=AssertionError("kein Bus")) as open_bus:
                    with self.assertRaisesRegex(ValueError, r"\bVAR\b"):
                        dp_runner.load_project(Path("/offline-project.json"))
                    with self.assertRaises(SystemExit) as caught:
                        dp_runner.main(["/offline-project.json", "--port", "/offline-port", *flags])
                    open_bus.assert_not_called()
                self.assertNotEqual(caught.exception.code, 0)
                self.assertRegex(stderr.getvalue(), r"\bVAR\b")

    def test_direct_dp_runner_only_reaches_mock_zero_phase_no_scan(self):
        for enable_outputs in (False, True):
            with self.subTest(enable_outputs=enable_outputs):
                bus = Mock()
                bus.poll.return_value = None
                runtime = build_runtime(project())
                now = 0.0

                def pause(_):
                    nonlocal now
                    now += 0.25

                with patch.object(runtime, "scan") as scan:
                    code, message = dp_runner.run(bus, runtime, ADDRESSES, 1.0, enable_outputs=enable_outputs,
                                                  clock=lambda: now, pause=pause)
                self.assertNotEqual(code, 0)
                self.assertRegex(message, r"\bVAR\b")
                scan.assert_not_called()
                self.assertEqual(bus.mock_calls[0][0], "discard_pending")
                self.assertTrue(bus.poll.call_args_list)
                for args, kwargs in bus.poll.call_args_list:
                    self.assertEqual(args, ({5: 0, 6: 0, 9: 0},))
                    self.assertEqual(kwargs, {})
                self.assertEqual(runtime.mode, "STOP")


if __name__ == "__main__":
    unittest.main()
