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
        self.runtime.set_program(" \n\t")
        self.runtime.set_input(5, 0, True)
        self.runtime.set_mode("RUN")
        self.runtime.tick()
        self.assertEqual(self.outputs(), [0, 0])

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
            ("S5.Q0 := TRUE OR FALSE;", "';'"),
            ("S5.Q0 := __import__('os');", "Station"),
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
