"""Offline-Vertrag für eigene BOOL-Funktionen und Funktionsbausteine."""

from contextlib import redirect_stderr
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import dp_runner
from sentinel.projects.bench_transfer import inspect_project, prepare_transfer
from sentinel.projects.project_store import build_runtime, load_project, project_of, save_project
from runtime import Runtime, ScanError, ValidationError, compile_bench_program


FREIGABE = """\
FuNcTiOn Freigabe : BOOL
VAR_INPUT Start : BOOL; Sperre : BOOL; END_VAR
Freigabe := Start AND NOT Sperre;
END_FUNCTION
"""
MERKER = """\
FUNCTION_BLOCK MerkerFB
VAR_INPUT Setzen : BOOL; Loeschen : BOOL; END_VAR
VAR_OUTPUT Aktiv : BOOL; END_VAR
VAR Gemerkt : BOOL; END_VAR
Gemerkt := Freigabe(Start := Gemerkt OR Setzen, Sperre := Loeschen);
Aktiv := Gemerkt;
END_FUNCTION_BLOCK
"""
DEFINITIONS = FREIGABE + MERKER
INSTANCE = "VAR A : MerkerFB; END_VAR\n"
CALL = "A(Setzen := TRUE, Loeschen := FALSE);\n"
MAIN_CALL = "S5.Q0 := Freigabe(Start := TRUE, Sperre := FALSE);\n"
START = dict(name="Start", address=5, port="I", bit=6)
LAMP = dict(name="Lamp", address=5, port="Q", bit=8)


def passthrough(name, expression="Flag"):
    return (f"FUNCTION {name} : BOOL\nVAR_INPUT Flag : BOOL; END_VAR\n"
            f"{name} := {expression};\nEND_FUNCTION\n")


class STPouTest(unittest.TestCase):
    def assert_outputs(self, runtime, *, a, b=None):
        visible = runtime.state()["locals"]
        self.assertIs(visible["A.AKTIV"], a)
        if b is not None:
            self.assertIs(visible["B.AKTIV"], b)

    def assert_rejected(self, source, *, symbols=None):
        runtime = Runtime((5,))
        runtime.set_program("S5.Q0 := S5.I0;")
        before = runtime.state()
        with self.assertRaises(ValidationError) as error:
            runtime.set_program(source, symbols=symbols or [])
        self.assertEqual(runtime.state(), before)
        diagnostic = error.exception.diagnostic
        lines = source.split("\n")
        self.assertEqual(diagnostic["field"], "program")
        self.assertIs(type(diagnostic["line"]), int)
        self.assertIs(type(diagnostic["column"]), int)
        self.assertTrue(1 <= diagnostic["line"] <= len(lines), diagnostic)
        self.assertTrue(1 <= diagnostic["column"] <= len(lines[diagnostic["line"] - 1]) + 1,
                        diagnostic)
        self.assertTrue(diagnostic["message"])
        return diagnostic

    def test_two_instances_observe_old_and_new_values_and_reset_on_stop_or_error(self):
        source = DEFINITIONS + """\
VAR A : MerkerFB; B : merkerfb; END_VAR
S5.Q2 := a.aktiv;
S5.Q3 := B.Aktiv;
A(Setzen := S5.I0, Loeschen := S5.I1);
b(LOESCHEN := S5.I3, setzen := S5.I2);
S5.Q0 := A.Aktiv;
S5.Q1 := b.aKtIv;
"""
        runtime = Runtime((5,))
        runtime.set_program(source)
        self.assertTrue(runtime.uses_locals)
        self.assert_outputs(runtime, a=False, b=False)
        runtime.set_mode("RUN")
        for now, (inputs, outputs) in enumerate(((0, 0), (1, 1), (0, 5), (4, 7),
                                                (3, 14), (8, 8), (5, 3))):
            with self.subTest(scan=now):
                self.assertEqual(runtime.scan({5: inputs}, now_ns=now), {5: outputs})
                self.assert_outputs(runtime, a=bool(outputs & 1), b=bool(outputs & 2))

        runtime.set_mode("STOP")
        self.assert_outputs(runtime, a=False, b=False)
        self.assertEqual(runtime.scan({5: 5}, now_ns=7), {5: 0})
        self.assert_outputs(runtime, a=False, b=False)
        runtime.set_mode("RUN")
        self.assertEqual(runtime.scan({5: 0}, now_ns=0), {5: 0})
        self.assertEqual(runtime.scan({5: 5}, now_ns=1), {5: 3})
        with self.assertRaises(ScanError):
            runtime.scan({5: 65536}, now_ns=2)
        state = runtime.state()
        self.assertEqual(state["mode"], "STOP")
        self.assertTrue(state["scan_error"])
        self.assertEqual(state["stations"][0]["outputs"], 0)
        self.assert_outputs(runtime, a=False, b=False)
        runtime.set_mode("RUN")
        self.assertEqual(runtime.scan({5: 0}, now_ns=0), {5: 0})

    def test_function_frames_are_fresh_for_repeated_and_nested_calls_without_main_var(self):
        source = """\
FUNCTION Probe : BOOL
VAR_INPUT SetFlag : BOOL; END_VAR
VAR Scratch : BOOL; Prior : BOOL; END_VAR
Prior := Scratch;
Scratch := SetFlag;
Probe := Prior XOR Scratch;
END_FUNCTION
S5.Q0 := probe(SetFlag := TRUE);
S5.Q1 := Probe(SetFlag := FALSE);
S5.Q2 := Probe(SetFlag := NOT Probe(SetFlag := S5.I0));
"""
        runtime = Runtime((5,))
        runtime.set_program(source)
        self.assertTrue(runtime.uses_locals)
        runtime.set_mode("RUN")
        for now, (inputs, outputs) in enumerate(((0, 5), (1, 1), (1, 1), (0, 5))):
            with self.subTest(scan=now):
                self.assertEqual(runtime.scan({5: inputs}, now_ns=now), {5: outputs})

    def test_existing_retain_and_standard_fb_can_use_a_function_in_a_pin(self):
        source = FREIGABE + """\
VAR RETAIN Saved : BOOL; END_VAR
VAR Edge : R_TRIG; END_VAR
Edge(CLK := Freigabe(Sperre := S5.I1, Start := S5.I0));
Saved := Saved XOR Edge.Q;
S5.Q0 := Saved;
S5.Q1 := Edge.Q;
"""
        runtime = Runtime((5,))
        runtime.set_program(source)
        runtime.set_mode("RUN")
        for now, (inputs, outputs) in enumerate(((1, 3), (1, 1), (3, 1), (1, 2), (0, 0), (1, 3))):
            with self.subTest(scan=now):
                self.assertEqual(runtime.scan({5: inputs}, now_ns=now), {5: outputs})
        runtime.set_mode("STOP")
        self.assertEqual(runtime.retained_values(), {"SAVED": True})
        self.assertIs(runtime.state()["locals"]["EDGE.Q"], False)
        runtime.set_mode("RUN")
        self.assertEqual(runtime.scan({5: 1}, now_ns=0), {5: 2})

    def test_function_pins_in_mixed_blocks_and_scan_error_preserves_retain_only(self):
        source = DEFINITIONS + """\
VAR RETAIN Saved : BOOL; END_VAR
VAR Delay : TON; Edge : R_TRIG; A : MerkerFB; END_VAR
Delay(IN := Freigabe(Start := S5.I0, Sperre := S5.I1), PT := T#10ms);
Edge(CLK := Freigabe(Start := Delay.Q, Sperre := S5.I2));
A(Setzen := Edge.Q, Loeschen := FALSE);
Saved := Saved OR A.Aktiv;
S5.Q0 := Delay.Q;
S5.Q1 := Edge.Q;
S5.Q2 := A.Aktiv;
S5.Q3 := Saved;
"""
        runtime = build_runtime(dict(addresses=[5], program=source))
        runtime.set_mode("RUN")
        for ms, inputs, outputs in ((0, 3, 0), (1, 1, 0), (10, 1, 0), (11, 5, 1), (12, 1, 15)):
            with self.subTest(ms=ms):
                self.assertEqual(runtime.scan({5: inputs}, now_ns=ms * 1_000_000), {5: outputs})

        with self.assertRaises(ScanError) as error:
            runtime.scan({5: 65536}, now_ns=13_000_000)
        state = runtime.state()
        self.assertEqual(state["mode"], "STOP")
        self.assertEqual(state["scan_error"], str(error.exception))
        self.assertEqual(state["stations"][0]["outputs"], 0)
        self.assert_outputs(runtime, a=False)
        self.assertIs(state["locals"]["DELAY.Q"], False)
        self.assertEqual(state["locals"]["DELAY.ET"], 0)
        self.assertIs(state["locals"]["EDGE.Q"], False)
        self.assertEqual(runtime.retained_values(), {"SAVED": True})

        runtime.set_mode("RUN")
        self.assertNotIn("scan_error", runtime.state())
        self.assertEqual(runtime.scan({5: 0}, now_ns=0), {5: 8})

    def test_v1_and_v2_roundtrip_source_without_instance_state_or_run_mode(self):
        # In V2 ist Start zugleich Aufruferalias und lokaler Funktionspin. In der
        # Funktion muss der Pin gelten, auch wenn Start am Bus bereits aus ist.
        for version, project, inputs, outputs in (
            (1, dict(addresses=[5], program=DEFINITIONS + INSTANCE +
                     "A(Setzen := S5.I0, Loeschen := FALSE); S5.Q0 := A.Aktiv;"), 1, 1),
            (2, dict(addresses=[5], symbols=[START, LAMP], program=DEFINITIONS + INSTANCE +
                     "A(Setzen := start, Loeschen := FALSE); lamp := A.Aktiv;"), 64, 256),
        ):
            with self.subTest(version=version), TemporaryDirectory() as dirname:
                path = Path(dirname) / "project.json"
                runtime = build_runtime(project)
                runtime.set_mode("RUN")
                self.assertEqual(runtime.scan({5: inputs}, now_ns=0), {5: outputs})
                self.assertEqual(runtime.scan({5: 0}, now_ns=1), {5: outputs})
                save_project(path, runtime)
                self.assertEqual(json.loads(path.read_text(encoding="utf-8")), {"version": version, **project})
                restored = load_project(path)
                self.assertEqual(project_of(restored), project)
                self.assertTrue(restored.uses_locals)
                self.assertEqual(restored.state()["mode"], "STOP")
                self.assert_outputs(restored, a=False)
                restored.set_mode("RUN")
                self.assertEqual(restored.scan({5: 0}, now_ns=0), {5: 0})
                self.assertEqual(restored.scan({5: inputs}, now_ns=1), {5: outputs})

    def test_invalid_named_pins_in_functions_and_instances(self):
        for prefix, invocation, pair in (
            (FREIGABE, "S5.Q0 := Freigabe({});\n", ("Start", "Sperre")),
            (DEFINITIONS + INSTANCE, "A({});\nS5.Q0 := A.Aktiv;\n", ("Setzen", "Loeschen")),
        ):
            first, second = pair
            good = f"{first} := TRUE, {second} := FALSE"
            for label, args in (
                ("missing", f"{first} := TRUE"),
                ("duplicate", f"{good}, {first.lower()} := FALSE"),
                ("unknown", f"{good}, Extra := FALSE"),
                ("positional", "TRUE, FALSE"),
                ("non-BOOL", f"{first} := 1, {second} := FALSE"),
            ):
                with self.subTest(pins=pair, case=label):
                    self.assert_rejected(prefix + invocation.format(args))

    def test_definition_scope_cannot_access_callers_io_or_locals(self):
        # Same real aliases are accepted in the main program by the round-trip test.
        for label, expression, write in (
            ("physical read", "S5.I0", False), ("physical write", "S5.Q0", True),
            ("alias read", "Start", False), ("alias write", "Lamp", True),
            ("main local read", "MainFlag", False), ("main local write", "MainFlag", True),
        ):
            function = passthrough("Helper", expression if not write else "Flag")
            block = MERKER.replace("Aktiv := Gemerkt;", f"Aktiv := {expression};") if not write else MERKER
            if write:
                function = function.replace("END_FUNCTION", f"{expression} := Flag;\nEND_FUNCTION")
                block = block.replace("END_FUNCTION_BLOCK", f"{expression} := Setzen;\nEND_FUNCTION_BLOCK")
            for kind, source in (
                ("function", function + "VAR MainFlag : BOOL; END_VAR\nS5.Q0 := Helper(Flag := TRUE);"),
                ("FB", FREIGABE + block + INSTANCE.replace("END_VAR", "MainFlag : BOOL; END_VAR") + CALL),
            ):
                with self.subTest(kind=kind, case=label):
                    self.assert_rejected(source, symbols=[START, LAMP])

    def test_invalid_declarations_namespaces_and_state_access(self):
        cases = {
            "return type": FREIGABE.replace("Freigabe : BOOL", "Freigabe : INT") + MAIN_CALL,
            "pin type": FREIGABE.replace("Sperre : BOOL", "Sperre : INT") + MAIN_CALL,
            "missing result assignment": FREIGABE.replace("Freigabe := Start AND NOT Sperre;",
                "Scratch := Start AND NOT Sperre;").replace("END_VAR", "END_VAR\nVAR Scratch : BOOL; END_VAR")
                + MAIN_CALL,
            "one name per declaration": FREIGABE.replace("Start : BOOL; Sperre : BOOL;", "Start, Sperre : BOOL;")
                + MAIN_CALL,
            "ASCII names": FREIGABE.replace("Freigabe", "Freigäbe") + MAIN_CALL.replace("Freigabe", "Freigäbe"),
            "case-insensitive duplicate": FREIGABE + FREIGABE.lower() + MAIN_CALL,
            "definition after main": "S5.Q0 := FALSE;\n" + FREIGABE,
            "definition after VAR": "VAR M : BOOL; END_VAR\n" + FREIGABE + MAIN_CALL,
            "pin shadows global helper": FREIGABE + passthrough("Helper").replace(
                "Flag : BOOL;", "Flag : BOOL; freiGaBe : BOOL;") +
                "S5.Q0 := Helper(Flag := TRUE, freiGaBe := FALSE);",
            "FB output is read-only": DEFINITIONS + INSTANCE + CALL + "a.Aktiv := TRUE;",
            "FB state is private": DEFINITIONS + INSTANCE + CALL + "S5.Q0 := a.Gemerkt;",
            "FB input not a published output": DEFINITIONS + INSTANCE + CALL + "S5.Q0 := a.Setzen;",
            "second call for same instance": DEFINITIONS + INSTANCE + CALL + CALL.lower(),
            "FB not a function": DEFINITIONS + INSTANCE + "S5.Q0 := " + CALL,
            "function not an instance type": FREIGABE + "VAR A : Freigabe; END_VAR\n" + MAIN_CALL,
            "no standard FB instance in a definition": FREIGABE + MERKER.replace("Gemerkt : BOOL;",
                "Gemerkt : BOOL; Nested : R_TRIG;") + INSTANCE + CALL,
            "no custom FB instance in a definition": DEFINITIONS + MERKER.replace("MerkerFB", "Wrapper").replace(
                "Gemerkt : BOOL;", "Gemerkt : BOOL; Nested : MerkerFB;") + INSTANCE.replace("MerkerFB", "Wrapper")
                + CALL,
            "no RETAIN in FB": FREIGABE + MERKER.replace("VAR Gemerkt", "VAR RETAIN Gemerkt") + INSTANCE + CALL,
            "no RETAIN in function": FREIGABE.replace("END_VAR", "END_VAR\nVAR RETAIN Tmp : BOOL; END_VAR")
                + MAIN_CALL,
            "no retained FB instance": DEFINITIONS + INSTANCE.replace("VAR A", "VAR RETAIN A") + CALL,
            "no loop": FREIGABE.replace("Freigabe :=", "WHILE TRUE DO Freigabe :=").replace(
                "END_FUNCTION", "END_WHILE;\nEND_FUNCTION") + MAIN_CALL,
        }
        for label, source in cases.items():
            with self.subTest(case=label):
                self.assert_rejected(source)

    def test_custom_fb_type_reference_requires_ascii(self):
        definitions = DEFINITIONS.replace("MerkerFB", "SS")
        declaration = "VAR A : {}; END_VAR\n"
        body = CALL + "S5.Q0 := A.Aktiv;\n"
        runtime = Runtime((5,))
        runtime.set_program(definitions + declaration.format("SS") + body)
        runtime.set_mode("RUN")
        self.assertEqual(runtime.scan({5: 0}, now_ns=0), {5: 1})

        diagnostic = self.assert_rejected(definitions + declaration.format("ß") + body)
        self.assertEqual((diagnostic["line"], diagnostic["column"]),
                         (definitions.count("\n") + 1, len("VAR A : ") + 1))

    def test_definition_count_function_depth_and_recursion(self):
        def independent(count):
            block = ("FUNCTION_BLOCK PassBlock\nVAR_INPUT Flag : BOOL; END_VAR\n"
                     "VAR_OUTPUT Done : BOOL; END_VAR\nDone := Flag;\nEND_FUNCTION_BLOCK\n")
            return ("".join(passthrough(f"Fn{i}") for i in range(count - 1)) + block +
                    "VAR W : PassBlock; END_VAR\nW(Flag := TRUE);\n" +
                    "".join(f"S5.Q0 := Fn{i}(Flag := W.Done);\n" for i in range(count - 1)))

        def chain(count):
            return (passthrough("Fn0") + "".join(
                passthrough(f"Fn{i}", f"Fn{i - 1}(Flag := Flag)") for i in range(1, count)) +
                f"S5.Q0 := Fn{count - 1}(Flag := TRUE);")

        for label, valid, invalid in (("count", independent(32), independent(33)),
                                      ("depth", chain(8), chain(9))):
            with self.subTest(limit=label):
                runtime = build_runtime(dict(addresses=[5], program=valid))
                runtime.set_mode("RUN")
                self.assertEqual(runtime.scan({5: 0}, now_ns=0), {5: 1})
                self.assert_rejected(invalid)
        for graph in (passthrough("Fn0", "Fn0(Flag := Flag)"),
                      passthrough("Fn0", "Fn1(Flag := Flag)") + passthrough("Fn1", "Fn0(Flag := Flag)")):
            with self.subTest(graph=graph):
                self.assert_rejected(graph + "S5.Q0 := Fn0(Flag := TRUE);")

    def test_instance_limit_counts_both_kinds_and_main_bool_limit_still_applies(self):
        def instances(count):
            declarations = "\n".join(f"A{i} : {'MerkerFB' if i % 2 == 0 else 'R_TRIG'};" for i in range(count))
            calls = "\n".join(f"A{i}({'Setzen := TRUE, Loeschen := FALSE' if i % 2 == 0 else 'CLK := TRUE'});"
                              for i in range(count))
            return DEFINITIONS + f"VAR\n{declarations}\nEND_VAR\n{calls}\nS5.Q0 := A62.Aktiv AND A63.Q;"

        def slots(count):
            declarations = "\n".join(f"M{i} : BOOL;" for i in range(count))
            return FREIGABE + f"VAR\n{declarations}\nEND_VAR\nM255 := TRUE;\n" + MAIN_CALL.replace(
                "Start := TRUE", "Start := M255")

        for label, valid, invalid in (("instances", instances(64), instances(65)), ("slots", slots(256), slots(257))):
            with self.subTest(limit=label):
                runtime = build_runtime(dict(addresses=[5], program=valid))
                runtime.set_mode("RUN")
                self.assertEqual(runtime.scan({5: 0}, now_ns=0), {5: 1})
                self.assert_rejected(invalid)

    def test_function_frame_limit_includes_implicit_result(self):
        def source(extra=""):
            # Ergebnis + Eingabepin + 254 VAR-Zellen = 256 BOOL-Slots.
            cells = "".join(f"M{i} : BOOL;\n" for i in range(253))
            return ("FUNCTION Frame : BOOL\nVAR_INPUT Flag : BOOL; END_VAR\nVAR\n"
                    + cells + "M253 : BOOL := TRUE;\n" + extra + "END_VAR\n"
                    "Frame := Flag AND M253;\nEND_FUNCTION\nS5.Q0 := Frame(Flag := S5.I0);")

        runtime = build_runtime(dict(addresses=[5], program=source()))
        runtime.set_mode("RUN")
        self.assertEqual(runtime.scan({5: 1}, now_ns=0), {5: 1})
        self.assertEqual(runtime.scan({5: 0}, now_ns=1), {5: 0})
        invalid = source("M254 : BOOL;\n")
        diagnostic = self.assert_rejected(invalid)
        self.assertEqual(diagnostic["message"],
                         "Höchstens 256 BOOL-Speicherplätze pro Definition erlaubt; gefunden: 'M254'")
        self.assertEqual(diagnostic["line"], invalid[:invalid.index("M254")].count("\n") + 1)
        self.assertEqual(diagnostic["column"], 1)

    def test_scan_budget_accepts_65536_transitive_steps_and_rejects_65537(self):
        # Pro Aufruf: 7 Schritte für Hauptzuweisung, Argument, Aufruf, 2 Frame-Slots,
        # Pinbindung und Ergebnis; im Körper 60 * 2 + 1 für Anweisungen und Ausdrücke.
        # 512 Hauptzuweisungen à 128 Schritte, ohne die Funktionskörper zu expandieren.
        definition = ("FUNCTION FixedWork : BOOL\nVAR_INPUT Flag : BOOL; END_VAR\n"
                      + "FixedWork := Flag;\n" * 59 + "FixedWork := NOT Flag;\nEND_FUNCTION\n")
        call = "S5.Q0 := FixedWork(Flag := S5.I0);\n"
        prefix = definition + call * 511
        runtime = build_runtime(dict(addresses=[5], program=prefix + call))
        runtime.set_mode("RUN")
        self.assertEqual(runtime.scan({5: 0}, now_ns=0), {5: 1})

        over_limit = call.replace(":= FixedWork", ":= NOT FixedWork", 1)
        diagnostic = self.assert_rejected(prefix + over_limit)
        self.assertEqual(diagnostic["message"],
                         "Programm zu komplex (höchstens 65536 Schritte); gefunden: ';'")
        self.assertEqual(diagnostic["line"], prefix.count("\n") + 1)
        self.assertEqual(diagnostic["column"], over_limit.index(";") + 1)

    def test_scan_budget_counts_repeated_small_function_invocations(self):
        # 12.500 Blätter und 15.625 Aufrufe insgesamt: einfache Anweisungen,
        # aber die transitive Arbeit mit Argumenten und Frames ist zu groß.
        graph = passthrough("K0") + "".join(
            passthrough(f"K{i}", " XOR ".join([f"K{i - 1}(Flag := Flag)"] * fanout))
            for i, fanout in enumerate((5, 5, 5, 5, 5, 4), 1))
        build_runtime(dict(addresses=[5], program=graph + "S5.Q0 := K1(Flag := TRUE);"))
        self.assert_rejected(graph + "S5.Q0 := K6(Flag := TRUE);")

    def test_scan_budget_counts_transitive_calls_in_arguments_and_across_instances(self):
        # Vier Verzweigungen mit je fünf Aufrufen ergeben 625 Blattaufrufe;
        # 625 * 64 Zuweisungen mit je mindestens zwei Schritten liegen schon
        # ohne Frames und Pins über 65536. Quelltext und Funktionstiefe bleiben klein.
        leaf = ("FUNCTION F0 : BOOL\nVAR_INPUT Flag : BOOL; END_VAR\nVAR Work : BOOL; END_VAR\n"
                "Work := Flag;\n" + "Work := NOT Work;\n" * 64 + "F0 := Work;\nEND_FUNCTION\n")
        graph = leaf + "".join(passthrough(f"F{i}", " XOR ".join([f"F{i - 1}(Flag := Flag)"] * 5))
                               for i in range(1, 5)) + passthrough("Use")

        def via_argument(level):
            return graph + f"S5.Q0 := Use(Flag := F{level}(Flag := TRUE));"

        counter = (graph + "FUNCTION_BLOCK Worker\nVAR_INPUT Flag : BOOL; END_VAR\n"
                   "VAR_OUTPUT Done : BOOL; END_VAR\nDone := F3(Flag := Flag);\nEND_FUNCTION_BLOCK\n")

        def via_instances(count):
            declarations = "\n".join(f"W{i} : Worker;" for i in range(count))
            calls = "\n".join(f"W{i}(Flag := TRUE);" for i in range(count))
            return counter + f"VAR\n{declarations}\nEND_VAR\n{calls}\nS5.Q0 := W0.Done;"

        for label, valid, invalid in (("argument", via_argument(1), via_argument(4)),
                                      ("instances", via_instances(1), via_instances(5))):
            with self.subTest(cost=label):
                # Nur übersetzen, auch die zulässigen Kontrollen nicht teuer ausführen.
                build_runtime(dict(addresses=[5], program=valid))
                self.assert_rejected(invalid)


class STPouProfileTest(unittest.TestCase):
    def test_function_only_program_is_simulator_only(self):
        definition = passthrough("Helper")
        plain = dict(addresses=[5], program="S5.Q0 := S5.I0;")
        extended = {**plain, "program": definition + "S5.Q0 := Helper(Flag := S5.I0);"}
        map_to_bench = {"S5.I0": "S3.I0", "S5.Q0": "S2.Q0"}
        bench_source = "S2.Q0 := S3.I0;"
        runtime = build_runtime(extended)
        self.assertTrue(runtime.uses_locals)
        self.assertEqual(prepare_transfer(plain, map_to_bench)["program"], bench_source)
        self.assertIs(compile_bench_program(bench_source)(1), True)
        with self.assertRaises(ValueError):
            compile_bench_program(definition + "S2.Q0 := Helper(Flag := S3.I0);")
        with self.assertRaises(ValueError):
            inspect_project(extended)
        with self.assertRaises(ValueError):
            prepare_transfer(extended, map_to_bench)

        with TemporaryDirectory() as dirname:
            path = Path(dirname) / "project.json"
            save_project(path, build_runtime(plain))
            self.assertEqual(dp_runner.load_project(path)[0], (5,))
            save_project(path, runtime)
            with self.assertRaisesRegex(ValueError, r"\bFUNCTION\b"):
                dp_runner.load_project(path)
            with (
                patch.object(Path, "is_char_device", return_value=True),
                patch.object(dp_runner, "open_bus", side_effect=AssertionError("Bus darf nicht geöffnet werden"))
                as open_bus,
                redirect_stderr(io.StringIO()) as stderr,
            ):
                with self.assertRaises(SystemExit) as exit_error:
                    dp_runner.main([str(path), "--port", "/not-a-real-port", "--enable-outputs"])
                self.assertNotEqual(exit_error.exception.code, 0)
                self.assertRegex(stderr.getvalue(), r"\bFUNCTION\b")
                open_bus.assert_not_called()

    def test_direct_dp_run_rejects_function_only_before_active_poll(self):
        project = dict(addresses=[5], program=passthrough("Helper") + "S5.Q0 := Helper(Flag := S5.I0);")

        class OfflineBus:
            def __init__(self):
                self.now = 0.0
                self.closing = False
                self.active_polls = []
                self.closing_polls = []

            def discard_pending(self):
                self.closing = True

            def poll(self, outputs, *, before_live_send=None):
                polls = self.closing_polls if self.closing else self.active_polls
                polls.append(dict(outputs))
                return 5, b"\x01\x00"

            def clock(self):
                return self.now

            def pause(self, _):
                self.now += 0.05

        for enabled in (False, True):
            with self.subTest(enable_outputs=enabled):
                bus = OfflineBus()
                runtime = build_runtime(project)
                code, message = dp_runner.run(bus, runtime, (5,), 1.0, enable_outputs=enabled,
                                              clock=bus.clock, pause=bus.pause)
                self.assertNotEqual(code, 0, message)
                self.assertRegex(message, r"\bFUNCTION\b")
                self.assertEqual(bus.active_polls, [])
                self.assertTrue(bus.closing_polls, "kein Nullpoll ausgeführt")
                for word in bus.closing_polls:
                    self.assertEqual(word, {5: 0})


if __name__ == "__main__":
    unittest.main()
