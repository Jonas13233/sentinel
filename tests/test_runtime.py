import unittest

from runtime import Runtime


class RuntimeTest(unittest.TestCase):
    def setUp(self):
        self.runtime = Runtime()

    def outputs(self):
        return [station["outputs"] for station in self.runtime.state()["stations"]]

    def test_initial_state_and_independent_snapshot(self):
        expected = {
            "mode": "STOP",
            "cycle_ms": 0.0,
            "program": "S5.Q0 := S5.I0;",
            "stations": [
                {"address": 5, "inputs": 0, "outputs": 0},
                {"address": 6, "inputs": 0, "outputs": 0},
            ],
        }
        snapshot = self.runtime.state()
        self.assertEqual(snapshot, expected)
        snapshot["mode"] = "RUN"
        snapshot["stations"][0]["inputs"] = 65535
        self.assertEqual(self.runtime.state(), expected)

    def test_start_program_and_stop_clear_outputs_immediately(self):
        self.runtime.set_input(5, 0, True)
        self.runtime.tick()
        self.assertEqual(self.outputs(), [0, 0])
        self.runtime.set_mode("RUN")
        self.assertEqual(self.outputs(), [0, 0])
        self.runtime.tick()
        self.assertEqual(self.outputs(), [1, 0])
        self.runtime.set_mode("STOP")
        self.assertEqual(self.outputs(), [0, 0])
        self.assertEqual(self.runtime.state()["stations"][0]["inputs"], 1)
        self.runtime.tick()
        self.assertEqual(self.outputs(), [0, 0])
        self.runtime.set_mode("RUN")
        self.runtime.tick()
        self.assertEqual(self.outputs(), [1, 0])
        self.runtime.set_input(5, 0, False)
        self.runtime.tick()
        self.assertEqual(self.outputs(), [0, 0])
        cycle_ms = self.runtime.state()["cycle_ms"]
        self.assertIsInstance(cycle_ms, (int, float))
        self.assertGreaterEqual(cycle_ms, 0)

    def test_custom_addresses_and_first_station_start_program(self):
        addresses = [125, 0, 3]
        runtime = Runtime(addresses)
        addresses.reverse()
        self.assertEqual(runtime.state()["program"], "S125.Q0 := S125.I0;")
        runtime.set_input(125, 0, True)
        runtime.set_mode("RUN")
        runtime.tick()
        self.assertEqual(runtime.state()["stations"], [
            {"address": 125, "inputs": 1, "outputs": 1},
            {"address": 0, "inputs": 0, "outputs": 0},
            {"address": 3, "inputs": 0, "outputs": 0},
        ])
        runtime.set_mode("STOP")
        with self.assertRaisesRegex(ValueError, "Stationsadresse"):
            runtime.set_input(5, 0, True)
        for program in ("S5.Q0 := TRUE;", "S0.Q15 := S2.I0;"):
            with self.subTest(program=program):
                with self.assertRaisesRegex(ValueError, "nicht konfiguriert"):
                    runtime.set_program(program)
        runtime.set_program("s0.q15 := s125.i0;")
        runtime.set_mode("RUN")
        runtime.tick()
        self.assertEqual([s["outputs"] for s in runtime.state()["stations"]], [0, 0x8000, 0])

    def test_invalid_address_configurations(self):
        for addresses, message in (
            ((), "Mindestens eine"), ((6, 6), "doppelt"), ((2,), "Master 2"),
            ((-1,), "0 bis 125"), ((126,), "0 bis 125"), ((True,), "int"),
            ((5.0,), "int"), ("56", "int"), (None, "iterierbar"),
        ):
            with self.subTest(addresses=addresses):
                with self.assertRaisesRegex(ValueError, message):
                    Runtime(addresses=addresses)
        self.assertEqual(Runtime(addresses=(0,)).state()["program"], "S0.Q0 := S0.I0;")

    def test_cross_station_constants_negation_and_last_assignment(self):
        program = (
            "s5.q15 := s6.i15; S5.Q0 := TRUE; S5.Q0 := FALSE;\n"
            "S6.Q15 := NoT S5.I1; S6.Q0 := NOT FALSE; S6.Q1 := NOT TRUE;"
        )
        self.runtime.set_program(program)
        self.assertEqual(self.runtime.state()["program"], program)
        self.runtime.set_input(6, 15, True)
        self.runtime.set_mode("RUN")
        self.runtime.tick()
        self.assertEqual(self.outputs(), [0x8000, 0x8001])
        self.runtime.set_input(5, 1, True)
        self.runtime.set_input(6, 15, False)
        self.runtime.tick()
        self.assertEqual(self.outputs(), [0, 1])

    def test_empty_program(self):
        self.runtime.set_program(" \n\t(* nur ein Kommentar *)")
        self.runtime.set_input(5, 0, True)
        self.runtime.set_mode("RUN")
        self.runtime.tick()
        self.assertEqual(self.outputs(), [0, 0])

    def test_boolean_precedence_parentheses_and_comments(self):
        self.runtime.set_program(
            "(* ; :=\nbeliebiger Text *) s5.q0 := TRUE oR TRUE xOr TRUE;\n"
            "S5.Q1 := TRUE XOR TRUE aNd FALSE;"
            "S5.Q2 := NOT TRUE AND FALSE;"
            "S5.Q3 := (TRUE OR TRUE) XOR TRUE;"
            "S5.Q4 := NOT NOT TRUE;"
            "S6.Q15 := NOT (S5.I0 (* inline *) AND S6.I15) XOR S5.I1;(* Ende *)"
        )
        self.runtime.set_mode("RUN")
        self.runtime.tick()
        self.assertEqual(self.outputs(), [0x13, 0x8000])
        self.runtime.set_input(5, 0, True)
        self.runtime.set_input(6, 15, True)
        self.runtime.tick()
        self.assertEqual(self.outputs(), [0x13, 0])
        self.runtime.set_input(5, 1, True)
        self.runtime.tick()
        self.assertEqual(self.outputs(), [0x13, 0x8000])

    def test_expression_and_program_limits(self):
        for expression in ("(" * 32 + "TRUE" + ")" * 32,
                           "NOT " + " XOR ".join(["FALSE"] * 128)):
            self.runtime.set_program(f"S5.Q0 := {expression};")
            self.runtime.set_mode("RUN")
            self.runtime.tick()
            self.assertEqual(self.outputs(), [1, 0])
            self.runtime.set_mode("STOP")
        before = self.runtime.state()
        for program, message in (
            ("S5.Q0 := " + "(" * 33 + "TRUE" + ")" * 33 + ";", "verschachtelt"),
            ("S5.Q0 := " + "NOT " * 33 + "TRUE;", "verschachtelt"),
            ("S5.Q0 := " + " OR ".join(["TRUE"] * 129) + ";", "zu komplex"),
            (" " * 65537, "Programm zu lang"),
        ):
            with self.subTest(message=message):
                with self.assertRaisesRegex(ValueError, message):
                    self.runtime.set_program(program)
                self.assertEqual(self.runtime.state(), before)

    def test_invalid_programs_are_atomic(self):
        self.runtime.set_input(5, 0, True)
        before = self.runtime.state()
        cases = [
            (None, "Text"),
            ("S7.Q0 := TRUE;", "Station"),
            ("S5.Q0 := S7.I0;", "Station"),
            ("S5.I0 := TRUE;", "Q0 bis Q15"),
            ("S5.Q16 := TRUE;", "Q0 bis Q15"),
            ("S5.Q0 := S6.Q0;", "I0 bis I15"),
            ("S5.Q0 := S6.I16;", "I0 bis I15"),
            ("S5.Q0 = TRUE;", "':='"),
            ("S5.Q0 := TRUE", "';'"),
            ("S5.Q0 := TRUE OR ;", "Boolescher Ausdruck"),
            ("S5.Q0 := (TRUE OR FALSE;", r"'\)' erwartet"),
            ("S5.Q0 := TRUE FALSE;", "';'"),
            ("S5.Q0 := __import__('os');", "Boolescher Ausdruck"),
            ("S5.Q0 := TRUE;\n  (* offen", "Zeile 2, Spalte 3: Kommentar nicht geschlossen"),
            ("S5.Q0 := FALSE;\n  S6.Q16 := TRUE;", "Zeile 2, Spalte 6"),
        ]
        for program, message in cases:
            with self.subTest(program=program):
                with self.assertRaisesRegex(ValueError, message):
                    self.runtime.set_program(program)
                self.assertEqual(self.runtime.state(), before)
        self.runtime.set_mode("RUN")
        self.runtime.tick()
        self.assertEqual(self.outputs(), [1, 0])

    def test_invalid_mode_input_and_run_program_change_are_atomic(self):
        self.runtime.set_input(5, 0, True)
        self.runtime.set_mode("RUN")
        self.runtime.tick()
        before = self.runtime.state()
        for mode in ("run", "", None, 1):
            with self.subTest(mode=mode):
                with self.assertRaisesRegex(ValueError, "Modus"):
                    self.runtime.set_mode(mode)
                self.assertEqual(self.runtime.state(), before)
        for args in ((7, 0, True), (5.0, 0, False), (5, -1, True),
                     (5, 16, True), (5, True, True), (5, 0.0, True), (5, 0, 0)):
            with self.subTest(args=args):
                with self.assertRaises(ValueError):
                    self.runtime.set_input(*args)
                self.assertEqual(self.runtime.state(), before)
        with self.assertRaisesRegex(ValueError, "STOP"):
            self.runtime.set_program("S5.Q0 := FALSE;")
        self.assertEqual(self.runtime.state(), before)
        self.runtime.tick()
        self.assertEqual(self.outputs(), [1, 0])


if __name__ == "__main__":
    unittest.main()
