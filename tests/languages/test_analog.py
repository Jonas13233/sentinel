"""Offline-Vertrag für die Wortskalierung im ST-Simulatorprofil."""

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
from sentinel.languages.st_library import preview_library


ADDRESSES = (5, 6, 9)
DECL = "VAR\n    Messung : STD.SCALE_U16;\nEND_VAR\n"
PINS = ("IN := S5.IW", "RAW_MIN := 1000", "RAW_MAX := 5000", "OUT_MIN := 0", "OUT_MAX := 10000")
CALL = "Messung(" + ", ".join(PINS) + ");\n"
WORD = "S6.QW := Messung.VALUE;\n"
FLAG = "S9.Q0 := Messung.VALID;\n"
SOURCE = DECL + CALL + WORD + FLAG
LAMP = dict(name="Lampe", address=6, port="Q", bit=15)


def project(source=SOURCE, **extra):
    return dict(addresses=list(ADDRESSES), program=source, **extra)


def image(raw):
    return {5: raw, 6: 0, 9: 0}


def observed(runtime, address, port):
    return next(s[port] for s in runtime.state()["stations"] if s["address"] == address)


def observations(raw, value, valid, name="MESSUNG"):
    return {f"{name}.RAW": raw, f"{name}.VALUE": value, f"{name}.VALID": valid}


class AnalogTest(unittest.TestCase):
    def assert_scale(self, runtime, raw, value, valid, name="MESSUNG"):
        visible = runtime.state()["locals"]
        for key, expected in observations(raw, value, valid, name).items():
            self.assertIs(type(visible[key]), type(expected), key)
            self.assertEqual(visible[key], expected, key)

    def assert_rejected(self, source, *, symbols=(), line=None, column=None):
        # Eine fehlgeschlagene Übersetzung darf den alten Entwurf nicht ändern.
        runtime = Runtime(ADDRESSES)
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
        if line is not None:
            self.assertEqual(row, line, diagnostic)
        if column is not None:
            self.assertEqual(col, column, diagnostic)

    def test_exact_v1_example(self):
        path = (Path(__file__).resolve().parents[2] / "examples") / "analogwert.json"
        raw = path.read_bytes()
        self.assertEqual(json.loads(raw), {"version": 1, **project()})
        runtime = decode_project(raw)
        self.assertTrue(runtime.uses_locals)
        self.assertEqual(runtime.mode, "STOP")
        self.assertEqual(runtime.state()["locals"], observations(0, 0, False))
        runtime.set_mode("RUN")
        self.assertEqual(runtime.scan(image(3000), now_ns=0), {5: 0, 6: 5000, 9: 1})
        self.assert_scale(runtime, 3000, 5000, True)

    def test_scan_ranges_round_half_up_and_invalidate_without_scan_error(self):
        for limits, samples in (
            ((1000, 5000, 0, 10000), ((1000, 0), (1001, 3), (3000, 5000), (999, None),
                                      (4999, 9998), (5000, 10000), (5001, None), (65535, None))),
            ((10, 20, 4, 9), ((10, 4), (11, 5), (15, 7), (19, 9), (20, 9))),
            ((10, 20, 9, 4), ((10, 9), (11, 9), (15, 7), (19, 5), (20, 4))),
            ((100, 103, 10, 12), ((101, 11), (102, 11))),
            ((0, 65535, 65535, 65535), ((0, 65535), (32768, 65535), (65535, 65535))),
            ((0, 65535, 65535, 0), ((0, 65535), (1, 65534), (65534, 1), (65535, 0))),
        ):
            with self.subTest(limits=limits):
                raw_min, raw_max, out_min, out_max = limits
                # Absichtlich andere Pin-Reihenfolge und Schreibweise als im Beispiel.
                source = DECL.lower() + (
                    f"mEsSuNg(out_max := {out_max}, raw_max := {raw_max}, in := s5.iw, "
                    f"out_min := {out_min:05d}, raw_min := {raw_min});\n"
                    "s6.qw := messung.value;\ns9.q0 := messung.valid;\n"
                )
                runtime = build_runtime(project(source))
                runtime.set_mode("RUN")
                for now, (raw, expected) in enumerate(samples):
                    with self.subTest(raw=raw):
                        valid = expected is not None
                        value = expected if valid else 0
                        self.assertEqual(runtime.scan(image(raw), now_ns=now), {5: 0, 6: value, 9: int(valid)})
                        self.assert_scale(runtime, raw, value, valid)
                        self.assertEqual(runtime.mode, "RUN")
                        self.assertIsNone(runtime.scan_error)

    def test_tick_reads_held_zero_and_bit_changes_from_same_image_as_bools(self):
        source = SOURCE.replace("1000, RAW_MAX := 5000", "0, RAW_MAX := 65535").replace("10000);", "65535);")
        source += "S9.Q1 := Messung.VALID AND (S5.I0 XOR NOT S5.I15);\n"
        runtime = Runtime(ADDRESSES, clock_ns=lambda: 17)
        runtime.set_program(source, symbols=[dict(name="High", address=5, port="I", bit=15)])
        runtime.set_mode("RUN")
        for raw, flags in ((0, 3), (1, 1)):
            runtime.set_input(5, 0, bool(raw & 1))
            runtime.tick()
            self.assert_scale(runtime, raw, raw, True)
            self.assertEqual(observed(runtime, 6, "outputs"), raw)
            self.assertEqual(observed(runtime, 9, "outputs"), flags)
        runtime.set_mode("STOP")
        self.assertTrue(runtime.apply_input_recipe(image(1), {"High": True}))
        runtime.set_mode("RUN")
        for _ in range(2):  # Ohne weiteres Setzen bleibt das volle Eingangswort stehen.
            runtime.tick()
            self.assert_scale(runtime, 32769, 32769, True)
            self.assertEqual(observed(runtime, 6, "outputs"), 32769)
            self.assertEqual(observed(runtime, 9, "outputs"), 3)

    def test_two_instances_and_separate_input_output_words_of_same_station(self):
        source = DECL.replace("END_VAR", "    Zweite : STD.SCALE_U16;\nEND_VAR") + CALL + WORD
        source += ("Zweite(IN := S6.IW, RAW_MIN := 0, RAW_MAX := 65535, OUT_MIN := 65535, OUT_MAX := 0);\n"
                   "S5.QW := Zweite.VALUE;\n"
                   "S9.Q0 := Messung.VALID AND Zweite.VALID AND S5.I0 AND S6.I15;\n")
        runtime = build_runtime(project(source))
        runtime.set_mode("RUN")
        self.assertEqual(runtime.scan({5: 3001, 6: 65535, 9: 0}, now_ns=1), {5: 0, 6: 5003, 9: 1})
        self.assert_scale(runtime, 3001, 5003, True)
        self.assert_scale(runtime, 65535, 0, True, "ZWEITE")
        self.assertEqual(runtime.scan(image(999), now_ns=2), {5: 65535, 6: 0, 9: 0})
        self.assert_scale(runtime, 999, 0, False)
        self.assert_scale(runtime, 0, 65535, True, "ZWEITE")

    def test_stop_and_bad_complete_images_clear_word_and_observations(self):
        runtime = build_runtime(project())
        for bad in (None, {5: 3000, 6: 0}, {5: 3000, 6: 0, 10: 0}, {**image(3000), 10: 0},
                    image(-1), image(65536), image(True), {**image(3000), 9: 0.0}):
            with self.subTest(bad=bad):
                runtime.set_mode("RUN")
                runtime.scan(image(4000), now_ns=0)
                self.assert_scale(runtime, 4000, 7500, True)
                if bad is None:
                    runtime.set_mode("STOP")
                    self.assertIsNone(runtime.scan_error)
                else:
                    with self.assertRaises(ScanError):
                        runtime.scan(bad, now_ns=1)
                    self.assertEqual(runtime.scan_error_code, "INPUT")
                self.assertEqual(runtime.mode, "STOP")
                self.assertEqual(observed(runtime, 5, "inputs"), 4000)
                self.assertEqual(observed(runtime, 6, "outputs"), 0)
                self.assertEqual(observed(runtime, 9, "outputs"), 0)
                self.assert_scale(runtime, 0, 0, False)
                self.assertEqual(runtime.scan(image(3000), now_ns=2), image(0))
                self.assert_scale(runtime, 0, 0, False)

    def test_late_fault_or_stop_run_does_not_commit_pending_word_or_retain(self):
        source = "VAR RETAIN Saved : BOOL; END_VAR\n" + SOURCE + "Saved := Saved XOR Messung.VALID;\n"
        for reentrant in (False, True):
            with self.subTest(reentrant=reentrant):
                runtime = build_runtime(project(source))
                runtime.set_mode("RUN")
                runtime.scan(image(3000), now_ns=0)
                before = runtime.state()
                self.assertEqual(runtime.retained_values(), {"SAVED": True})
                failure = OSError("synthetischer Fehler nach Auswertung")

                def at_scan_end():
                    self.assertEqual(runtime.state(), before)
                    if not reentrant:
                        raise failure
                    runtime.set_mode("STOP")
                    runtime.set_mode("RUN")
                    return 20.25

                readings = iter((lambda: 20.0, at_scan_end))
                with patch("runtime.perf_counter", side_effect=lambda: next(readings)()) as counter:
                    with self.assertRaises(ScanError) as caught:
                        runtime.scan(image(4000), now_ns=1)
                    self.assertEqual(counter.call_count, 2)
                if reentrant:
                    self.assertEqual(runtime.scan_error_code, "MODE")
                else:
                    self.assertIs(caught.exception.__cause__, failure)
                self.assertEqual(runtime.mode, "STOP")
                self.assertEqual(runtime.retained_values(), {"SAVED": True})
                self.assertEqual(observed(runtime, 5, "inputs"), 3000)
                self.assertEqual(observed(runtime, 6, "outputs"), 0)
                self.assertEqual(observed(runtime, 9, "outputs"), 0)
                self.assert_scale(runtime, 0, 0, False)
                runtime.set_mode("RUN")
                self.assertIsNone(runtime.scan_error)
                self.assertEqual(runtime.scan(image(5000), now_ns=0), {5: 0, 6: 10000, 9: 1})
                self.assertEqual(runtime.retained_values(), {"SAVED": False})

    def test_exactly_one_call_and_all_five_named_pins(self):
        self.assert_rejected(DECL + "S9.Q0 := FALSE;\n", line=2)
        self.assert_rejected(DECL + CALL + CALL.lower() + WORD, line=5)
        for index, pin in enumerate(PINS):
            for pins in (PINS[:index] + PINS[index + 1:], PINS + (pin.lower(),)):
                with self.subTest(pins=pins):
                    self.assert_rejected(DECL + "Messung(" + ", ".join(pins) + ");\n" + WORD, line=4)
        for args in ("", "S5.IW, 1000, 5000, 0, 10000", ", ".join(PINS + ("Extra := 0",)),
                     ", ".join(PINS) + ",", ", ".join(PINS).replace("OUT_MIN", "OUT_MİN")):
            with self.subTest(args=args):
                self.assert_rejected(DECL + f"Messung({args});\n" + WORD, line=4)

    def test_pin_types_stations_and_bounds_have_positioned_diagnostics(self):
        alias = dict(name="Sensor", address=5, port="I", bit=0)
        for bad in ("Sensor", "S5.I0", "S5.QW", "S7.IW", "(S5.IW)", "0", "TRUE", "S5.IW AND TRUE"):
            with self.subTest(input=bad):
                self.assert_rejected(SOURCE.replace("S5.IW", bad), symbols=[alias], line=4)
        # Every bound has the same literal and uint16 contract, regardless of curve direction.
        for pin in PINS[1:]:
            name = pin.split()[0]
            for bad in ("65536", "-1", "+1", "1.0", "16#10", "TRUE", "Sensor", "０", "9" * 5000):
                with self.subTest(pin=name, value=bad[:16]):
                    self.assert_rejected(SOURCE.replace(pin, f"{name} := {bad}"), symbols=[alias], line=4)
        for bad in ("1000", "999"):
            self.assert_rejected(SOURCE.replace("RAW_MAX := 5000", f"RAW_MAX := {bad}"), line=4)
        for bad in ("ſTD.SCALE_U16", "STD.ſCALE_U16", "STD．SCALE_U16", "SCALE_U16"):
            self.assert_rejected(SOURCE.replace("STD.SCALE_U16", bad), line=2)
        for newline in ("\n", "\r\n", "\r"):
            self.assert_rejected(SOURCE.replace("S5.IW", "S7.IW").replace("\n", newline),
                                 line=4, column=CALL.index("S5.IW") + 1)

    def test_only_direct_word_assignment_and_only_after_call(self):
        for statement in (
            "S6.QW := Messung.VALUE;", "S9.Q0 := NOT Messung.VALID;",
            "Edge(CLK := Messung.VALID);",
        ):
            with self.subTest(early=statement):
                extra = "    Edge : R_TRIG;\n" if statement.startswith("Edge") else ""
                decl = DECL.replace("END_VAR", extra + "END_VAR")
                self.assert_rejected(decl + statement + "\n" + CALL, line=decl.count("\n") + 1)
        for statement in (
            "S9.Q0 := Messung.VALUE;", "S9.Q0 := Messung.RAW;", "S9.Q0 := S5.IW;",
            "S6.QW := Messung.VALID;", "S6.QW := Messung.RAW;", "S6.QW := S5.IW;", "S6.QW := 10;",
            "S6.QW := Messung.VALUE + 1;", "S6.QW := NOT Messung.VALUE;", "S6.QW := Messung.VALUE OR TRUE;",
            "S7.QW := Messung.VALUE;", "S6.IW := Messung.VALUE;", "S6.QW := Unbekannt.VALUE;",
            "Messung.VALUE := TRUE;", "Messung.VALID := TRUE;", "Messung.RAW := TRUE;",
            "Lampe := Messung.VALUE;",
        ):
            with self.subTest(statement=statement):
                self.assert_rejected(DECL + CALL + statement, symbols=[LAMP], line=5)

    def test_qw_writer_excludes_all_other_writers_for_same_station(self):
        for other in ("S6.Q0 := TRUE;\n", "Lampe := FALSE;\n", "S6.qw := Messung.VALUE;\n"):
            for first, second in ((WORD, other), (other, WORD)):
                with self.subTest(first=first, second=second):
                    self.assert_rejected(DECL + CALL + first + second, symbols=[LAMP], line=6)
        # Ohne Wortschreiber bleibt die letzte BOOL-Zuweisung pro Bit wirksam.
        runtime = build_runtime(project(SOURCE + "S9.Q0 := FALSE; S9.Q1 := TRUE;"))
        runtime.set_mode("RUN")
        self.assertEqual(runtime.scan(image(3000), now_ns=0), {5: 0, 6: 5000, 9: 2})

    def test_retained_and_pou_declarations_cannot_create_scalers(self):
        for prefix in ("VAR RETAIN", "VAR_TEMP", "VAR_GLOBAL"):
            self.assert_rejected(SOURCE.replace("VAR\n", prefix + "\n", 1))
        for head, body, end, sections in (
            ("FUNCTION F : BOOL", "F := TRUE;", "END_FUNCTION", ("VAR", "VAR_INPUT")),
            ("FUNCTION_BLOCK F", "Flag := TRUE;", "END_FUNCTION_BLOCK", ("VAR", "VAR_INPUT", "VAR_OUTPUT")),
        ):
            for section in sections:
                with self.subTest(head=head, section=section):
                    source = f"{head}\n{section}\n    Nested : STD.SCALE_U16;\nEND_VAR\n{body}\n{end}\n"
                    self.assert_rejected(source + SOURCE, line=3)
        function = "FUNCTION F : BOOL\nF := Messung.VALID;\nEND_FUNCTION\n"
        self.assert_rejected(function + SOURCE, line=2)
        library = ("(* SENTINEL LIBRARY Werk 1.0.0 *)\nFUNCTION_BLOCK Werk_F_V1_0_0\n"
                   "VAR Nested : STD.SCALE_U16; END_VAR\nEND_FUNCTION_BLOCK\n")
        result = preview_library(library, project())
        self.assertIs(result["valid"], False)
        self.assertEqual(result["scope"], "library")
        self.assertEqual(result["diagnostics"][0]["line"], 3)

    def test_old_local_struct_symbol_and_custom_block_names_still_work(self):
        source = ("FUNCTION_BLOCK SCALE_U16\nVAR_INPUT STD : BOOL; END_VAR\n"
                  "VAR_OUTPUT VALUE : BOOL; VALID : BOOL; END_VAR\n"
                  "VALUE := STD; VALID := NOT STD;\nEND_FUNCTION_BLOCK\n")
        source += DECL.replace("END_VAR", "    Alt : SCALE_U16;\n    STD : STRUCT\n"
                               "        VALUE : BOOL; VALID : BOOL;\n    END_STRUCT;\nEND_VAR")
        source += CALL + WORD + ("STD.VALUE := Messung.VALID; STD.VALID := NOT STD.VALUE;\n"
                                 "Alt(STD := STD.VALUE AND NOT STD.VALID);\n"
                                 "S9.Q0 := Alt.VALUE; S9.Q1 := Alt.VALID;\n")
        runtime = build_runtime(project(source))
        runtime.set_mode("RUN")
        for now, (raw, flags) in enumerate(((3000, 1), (999, 2))):
            self.assertEqual(runtime.scan(image(raw), now_ns=now)[9], flags)
            self.assertIs(runtime.state()["locals"]["ALT.VALUE"], flags == 1)
        names = ("STD", "SCALE_U16", "VALUE", "VALID")
        symbols = [dict(name=name, address=5, port="I" if index < 2 else "Q", bit=index)
                   for index, name in enumerate(names)]
        legacy = build_runtime(project("VALUE := STD; VALID := SCALE_U16;", symbols=symbols))
        legacy.set_mode("RUN")
        self.assertEqual(legacy.scan(image(3), now_ns=0), {5: 12, 6: 0, 9: 0})
        self.assertFalse(legacy.uses_locals)

        # Auch STD ohne Punkt darf als eigener FB-Typ verwendet werden.
        local_std = ("FUNCTION_BLOCK STD\nVAR_INPUT Flag : BOOL; END_VAR\n"
                     "VAR_OUTPUT VALUE : BOOL; END_VAR\nVALUE := Flag;\nEND_FUNCTION_BLOCK\n"
                     + DECL.replace("END_VAR", "    Alt : STD;\nEND_VAR")
                     + CALL + "Alt(Flag := Messung.VALID);\nS9.Q0 := Alt.VALUE;\n")
        runtime = build_runtime(project(local_std + WORD))
        runtime.set_mode("RUN")
        self.assertEqual(runtime.scan(image(3000), now_ns=0), {5: 0, 6: 5000, 9: 1})
        self.assert_rejected(local_std + "S6.QW := Alt.VALUE;")

    def test_analog_uses_shared_fb_slots_and_preserves_expression_and_source_limits(self):
        custom = ("FUNCTION_BLOCK Custom\nVAR_INPUT Flag : BOOL; END_VAR\n"
                  "VAR_OUTPUT Done : BOOL; END_VAR\nDone := Flag;\nEND_FUNCTION_BLOCK\n")
        declarations = "".join(f"    E{i} : R_TRIG;\n" for i in range(62)) + "    A : Custom;\n"
        calls = "".join(f"E{i}(CLK := TRUE);\n" for i in range(62)) + "A(Flag := Messung.VALID);\n"
        valid = custom + DECL.replace("END_VAR", declarations + "END_VAR") + CALL + calls + WORD + FLAG
        runtime = build_runtime(project(valid))
        runtime.set_mode("RUN")
        self.assertEqual(runtime.scan(image(3000), now_ns=0), {5: 0, 6: 5000, 9: 1})
        self.assertIs(runtime.state()["locals"]["A.DONE"], True)
        for extra, call in (("E62 : R_TRIG;", "E62(CLK := TRUE);"),
                            ("Zweite : STD.SCALE_U16;", CALL.replace("Messung", "Zweite"))):
            with self.subTest(extra=extra):
                self.assert_rejected(valid.replace("END_VAR\nMessung(", extra + "\nEND_VAR\nMessung(") + call)
        for expression, excessive in (
            ("NOT " + " XOR ".join(["Messung.VALID"] * 128), "NOT "),
            ("(" * 32 + "Messung.VALID" + ")" * 32, "NOT "),
        ):
            with self.subTest(expression=expression[:32]):
                valid = SOURCE.replace("S9.Q0 := Messung.VALID;", f"S9.Q0 := {expression};")
                build_runtime(project(valid))
                self.assert_rejected(valid.replace(":= " + expression, ":= " + excessive + expression))
        build_runtime(project(SOURCE.ljust(65536)))
        with self.assertRaises(ValidationError) as caught:
            build_runtime(project(SOURCE.ljust(65537)))
        self.assertEqual(caught.exception.diagnostic["field"], "program")

    def test_analog_program_remains_subject_to_transitive_scan_budget(self):
        # 128 Schritte je Hauptzuweisung: 512 füllen das unveränderte Budget
        # bereits ohne die Skalierung. Die gemischten Anweisungen teilen es sich.
        definition = ("FUNCTION Work : BOOL\nVAR_INPUT Flag : BOOL; END_VAR\n"
                      + "Work := Flag;\n" * 59 + "Work := NOT Flag;\nEND_FUNCTION\n")
        assign = "S9.Q1 := Work(Flag := S5.I0);\n"
        build_runtime(project(definition + assign * 512))
        build_runtime(project(definition + SOURCE + assign * 511))
        self.assert_rejected(definition + SOURCE + assign * 512)

    def test_v1_v2_roundtrip_resets_run_state_and_preserves_source_and_symbols(self):
        for version, definition in (
            (1, project()),
            (2, project(SOURCE.replace("S9.Q0 :=", "Alarm :="),
                        symbols=[dict(name="Alarm", address=9, port="Q", bit=0)])),
        ):
            with self.subTest(version=version):
                runtime = build_runtime(definition)
                runtime.set_mode("RUN")
                runtime.scan(image(5000), now_ns=0)
                encoded = _encode_project(runtime)  # Dieselbe Kodierung wie save_project, ohne Dateizugriff.
                self.assertEqual(json.loads(encoded), {"version": version, **definition})
                restored = decode_project(encoded)
                self.assertEqual(project_of(restored), definition)
                self.assertEqual(restored.mode, "STOP")
                self.assertEqual(restored.retained_values(), {})
                self.assert_scale(restored, 0, 0, False)
                self.assertEqual(restored.scan(image(5000), now_ns=0), image(0))
                restored.set_mode("RUN")
                self.assertEqual(restored.scan(image(5000), now_ns=0), {5: 0, 6: 10000, 9: 1})


class AnalogProfileTest(unittest.TestCase):
    def test_bench_transfer_and_live_admission_reject_before_job(self):
        plain = project("S9.Q0 := S5.I0;")
        mapping = {"S5.I0": "S3.I0", "S9.Q0": "S2.Q0"}
        self.assertEqual(prepare_transfer(plain, mapping)["program"], "S2.Q0 := S3.I0;")
        # Auch mit einem zulässigen verdrahteten BOOL-Ziel bleibt die Instanz gesperrt.
        simulator = project(DECL + CALL + FLAG)
        self.assertTrue(build_runtime(simulator).uses_locals)
        with self.assertRaises(ValidationError):
            inspect_project(simulator)
        with self.assertRaises(ValidationError):
            prepare_transfer(simulator, mapping)
        wired = (DECL + CALL + FLAG).replace("S5.IW", "S3.IW").replace("S9.Q0", "S2.Q0")
        for source in (wired, "S2.QW := S3.IW;", "S2.Q0 := S3.IW;"):
            with self.subTest(source=source):
                with self.assertRaises(ValidationError):
                    compile_bench_program(source)
                bench = Mock(spec=Bench)  # Kein Bench-Konstruktor und kein Worker.
                bench.lock = Mock()
                with self.assertRaises(ValidationError):
                    Bench.program(bench, source, "offline", True)
                self.assertEqual(bench.mock_calls, [])

    def test_dp_cli_rejects_v1_project_before_opening_bus(self):
        # Alles im RAM, einschließlich Projektdatei und Gerätepfadprüfung.
        for enable_args in ([], ["--enable-outputs"]):
            with self.subTest(enable_args=enable_args), redirect_stderr(io.StringIO()) as stderr:
                payload = json.dumps({"version": 1, **project()}).encode("utf-8")
                with patch.object(Path, "is_char_device", return_value=True), \
                     patch.object(Path, "is_file", return_value=True), \
                     patch.object(Path, "open", side_effect=lambda _: io.BytesIO(payload)), \
                     patch.object(dp_runner, "open_bus", side_effect=AssertionError("kein Bus")) as open_bus:
                    with self.assertRaisesRegex(ValueError, r"\bVAR\b"):
                        dp_runner.load_project(Path("/offline-project.json"))
                    with self.assertRaises(SystemExit) as caught:
                        dp_runner.main(["/offline-project.json", "--port", "/offline-port", *enable_args])
                    open_bus.assert_not_called()
                self.assertNotEqual(caught.exception.code, 0)
                self.assertRegex(stderr.getvalue(), r"\bVAR\b")

    def test_direct_dp_runner_never_starts_active_poll_or_scan(self):
        for enabled in (False, True):
            with self.subTest(enable_outputs=enabled):
                bus = Mock()
                bus.poll.return_value = None
                runtime = build_runtime(project())
                now = 0.0

                def pause(_):
                    nonlocal now
                    now += 0.25

                with patch.object(runtime, "scan") as scan:
                    code, message = dp_runner.run(bus, runtime, ADDRESSES, 1.0, enable_outputs=enabled,
                                                  clock=lambda: now, pause=pause)
                    scan.assert_not_called()
                self.assertNotEqual(code, 0)
                self.assertRegex(message, r"\bVAR\b")
                # Die bestehende Nullphase ist zulässig, aber nur nach discard_pending.
                self.assertEqual(bus.mock_calls[0][0], "discard_pending")
                self.assertTrue(bus.poll.call_args_list)
                for args, kwargs in bus.poll.call_args_list:
                    self.assertEqual(args, (image(0),))
                    self.assertEqual(kwargs, {})
                self.assertEqual(runtime.mode, "STOP")


if __name__ == "__main__":
    unittest.main()
