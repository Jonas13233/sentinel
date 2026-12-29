"""Offline-Regressionen für Scan und verdrahtetes ST-Profil, ohne Bus."""

import unittest
from types import MappingProxyType
from unittest.mock import Mock, patch

import runtime as core
from runtime import Runtime, ScanError, ValidationError, compile_bench_program


def images(runtime):
    stations = runtime.state()["stations"]
    return ([station["inputs"] for station in stations],
            [station["outputs"] for station in stations])


class ScanTest(unittest.TestCase):
    def test_exact_images_in_configuration_order_and_no_reference_leaks(self):
        runtime = Runtime((6, 5, 0))
        runtime.set_program("S5.Q15 := S6.I15; S6.Q0 := TRUE; S6.Q0 := S0.I0;")
        runtime.set_mode("RUN")
        sample = {0: 1, 5: 0, 6: 65535}
        result = runtime.scan(MappingProxyType(sample), now_ns=0)
        self.assertIs(type(result), dict)
        self.assertEqual(list(result.items()), [(6, 1), (5, 32768), (0, 0)])
        self.assertEqual(images(runtime), ([65535, 0, 1], [1, 32768, 0]))

        sample[6] = 0
        result.clear()
        snapshot = runtime.state()
        snapshot["stations"][0]["outputs"] = 0
        self.assertEqual(images(runtime), ([65535, 0, 1], [1, 32768, 0]))
        second_sample = {0: 0, 5: 1, 6: 0}
        second = runtime.scan(second_sample, now_ns=1)
        third = runtime.scan(second_sample, now_ns=1)
        self.assertIsNot(second, third)
        self.assertEqual(list(second.items()), [(6, 0), (5, 0), (0, 0)])
        second[6] = 65535
        self.assertEqual(third, {6: 0, 5: 0, 0: 0})
        self.assertEqual(images(runtime), ([0, 1, 0], [0, 0, 0]))

    def test_confirm_new_stop_accepts_stop_ticks_and_retains_last_nonzero_inputs(self):
        for run in (False, True):
            core = Runtime((1, 5))
            core.set_mode("STOP")
            if run:
                core.set_mode("RUN")
            held = {5: 65535, 1: 1}
            core.scan(held, now_ns=5)
            self.assertFalse(core.confirms_stop((1, 5), 1))
            core.set_mode("STOP")
            self.assertTrue(core.confirms_stop((1, 5), 1, inputs=held))
            for addresses, generation in (((1, 5), 0), ((1, 5), True), ((True, 5), 1), ((5, 1), 1)):
                self.assertFalse(core.confirms_stop(addresses, generation))
            self.assertFalse(core.confirms_stop((1, 5), 1, inputs={1: 0, 5: 0}))
            for field in ("_last_scan_ns", "_observation", "_observation_clock_ns"):
                with patch.object(core, field, 0):
                    self.assertFalse(core.confirms_stop((1, 5), 1))
            for outputs in ({1: 0}, {1: 0, 5: 0, 6: 0}, {1: 0, 5: False}, {True: 0, 5: 0}, {1: 0, 5: 1}):
                with patch.object(core, "_outputs", outputs):
                    self.assertFalse(core.confirms_stop((1, 5), 1))
            core.set_mode("RUN")
            self.assertFalse(core.confirms_stop((1, 5), 1))

    def test_confirm_unused_private_core_before_and_after_first_run_switch(self):
        for fault in ("iw", "qw", "bool", "missing", "extra", "scan", "stop-tick", "restart",
                      "clock", "observation", "age", "generation", "error", "code", "sequence"):
            with self.subTest(fault=fault):
                core = Runtime((1, 5))
                self.assertTrue(core.confirms_start((1, 5)))
                self.assertFalse(core.confirms_start((5, 1)))
                self.assertFalse(core.confirms_start((True, 5)))
                self.assertFalse(core.confirms_start((1, 5), running=0))
                if fault == "stop-tick":
                    core.scan({1: 0, 5: 0}, now_ns=0)
                elif fault == "restart":
                    core.set_mode("STOP")
                core.set_mode("RUN")
                self.assertFalse(core.confirms_start((1, 5)))
                if fault not in ("stop-tick", "restart"):
                    self.assertTrue(core.confirms_start((1, 5), running=True))
                if fault == "iw":
                    core._inputs[5] = 1
                elif fault == "qw":
                    core._outputs[1] = 1
                elif fault == "bool":
                    core._outputs[1] = False
                elif fault == "missing":
                    del core._inputs[5]
                elif fault == "extra":
                    core._outputs[2] = 0
                elif fault == "scan":
                    core.scan({1: 0, 5: 0}, now_ns=0)
                elif fault == "clock":
                    core._last_scan_ns = 0
                elif fault == "observation":
                    core._observation = ()
                elif fault == "age":
                    core._observation_clock_ns = 0
                elif fault == "generation":
                    core._stop_generation = False
                elif fault == "error":
                    core._scan_error = "intern"
                elif fault == "code":
                    core._scan_error_code = "INPUT"
                elif fault == "sequence":
                    core._scan_seq = False
                self.assertFalse(core.confirms_start((1, 5), running=True))

    def test_stop_tick_allowed_in_simulator_but_not_in_private_scan_proof(self):
        for before in (False, True):
            core = Runtime((5,))
            if before:
                core.scan({5: 1}, now_ns=0)
            core.set_mode("RUN")
            self.assertEqual(core.scan({5: 1}, now_ns=1), {5: 1})
            self.assertEqual(core.confirms_words(inputs={5: 1}, outputs={5: 1}, scans=1), not before)
            core.set_mode("STOP")
            self.assertEqual(core.confirms_words(inputs={5: 1}, scans=1), not before)
            self.assertEqual(core.scan({5: 1}, now_ns=2), {5: 0})
            self.assertTrue(core.confirms_words(inputs={5: 1}))
            self.assertFalse(core.confirms_words(inputs={5: 1}, scans=1))
            self.assertEqual((core._scan_seq, core.stop_generation), (1, 1))
            core.set_mode("RUN")
            self.assertEqual(core.scan({5: 1}, now_ns=3), {5: 1})
            self.assertEqual(core._scan_seq, 2)

    def test_bad_samples_trip_before_evaluation_even_for_unused_station(self):
        class IntSubclass(int):
            pass

        cases = (
            ("missing unused", {1: 0}),
            ("extra", {1: 0, 6: 0, 7: 0}),
            ("wrong station, same size", {1: 0, 7: 0}),
            ("bool address equal to 1", {True: 0, 6: 0}),
            ("float address equal to 1", {1.0: 0, 6: 0}),
            ("int subclass address", {IntSubclass(1): 0, 6: 0}),
            ("bool word", {1: 0, 6: False}),
            ("negative word", {1: 0, 6: -1}),
            ("oversized word", {1: 0, 6: 65536}),
            ("float word", {1: 0, 6: 0.0}),
            ("int subclass word", {1: 0, 6: IntSubclass(0)}),
            ("not a mapping", [(1, 0), (6, 0)]),
        )
        for name, bad in cases:
            with self.subTest(name=name):
                runtime = Runtime((1, 6))
                runtime.set_mode("RUN")
                runtime.scan({1: 1, 6: 42}, now_ns=1)
                with patch("runtime._evaluate") as evaluate:
                    with self.assertRaises(ScanError) as caught:
                        runtime.scan(bad, now_ns=2)
                    evaluate.assert_not_called()
                self.assertIsInstance(caught.exception, RuntimeError)
                self.assertIsNotNone(caught.exception.__cause__)
                self.assertEqual(runtime.state()["mode"], "STOP")
                self.assertTrue(runtime.state()["scan_error"])
                self.assertEqual(images(runtime), ([1, 42], [0, 0]))

    def test_success_only_publication_and_copy_before_evaluation(self):
        runtime = Runtime()
        runtime.set_program("S5.Q0 := S5.I0; S6.Q1 := S6.I0;")
        runtime.set_mode("RUN")
        runtime.scan({5: 1, 6: 0}, now_ns=0)
        before = runtime.state()
        sample = {5: 0, 6: 1}
        evaluate = core._evaluate

        def observe(steps, inputs):
            self.assertEqual(runtime.state(), before)
            sample.update({5: 1, 6: 0})
            return evaluate(steps, inputs)

        with patch("runtime._evaluate", side_effect=observe) as evaluator:
            self.assertEqual(runtime.scan(sample, now_ns=1), {5: 0, 6: 2})
            self.assertEqual(evaluator.call_count, 2)
        self.assertEqual(images(runtime), ([0, 1], [0, 2]))

    def test_late_evaluation_failure_discards_the_whole_new_image(self):
        runtime = Runtime()
        runtime.set_program("S5.Q0 := S5.I0; S6.Q1 := S6.I0;")
        runtime.set_mode("RUN")
        runtime.scan({5: 0, 6: 1}, now_ns=0)
        before = runtime.state()
        failure = LookupError("synthetischer Evaluatorfehler")
        calls = []

        def fail_second(steps, inputs):
            self.assertEqual(runtime.state(), before)
            calls.append(steps)
            if len(calls) == 1:
                return True  # Erste Zuweisung ist bereits berechnet, aber nicht publiziert.
            raise failure

        with patch("runtime._evaluate", side_effect=fail_second):
            with self.assertRaises(ScanError) as caught:
                runtime.scan({5: 1, 6: 0}, now_ns=1)
        self.assertEqual(len(calls), 2)
        self.assertIs(caught.exception.__cause__, failure)
        self.assertEqual(runtime.state()["mode"], "STOP")
        self.assertEqual(images(runtime), ([0, 1], [0, 0]))

    def test_perf_counter_failures_stop_without_publishing_new_image(self):
        for phase in ("start", "end"):
            with self.subTest(phase=phase):
                runtime = Runtime()
                runtime.set_mode("RUN")
                with patch("runtime.perf_counter", side_effect=[10.0, 10.125]):
                    runtime.scan({5: 1, 6: 0}, now_ns=0)
                self.assertEqual(images(runtime), ([1, 0], [1, 0]))
                failure = OSError(f"synthetischer Messfehler ({phase})")
                readings = [failure] if phase == "start" else [20.0, failure]

                with patch("runtime.perf_counter", side_effect=readings) as counter:
                    with patch("runtime._evaluate", wraps=core._evaluate) as evaluate:
                        with self.assertRaises(ScanError) as caught:
                            runtime.scan({5: 0, 6: 42}, now_ns=1)
                self.assertEqual(counter.call_count, len(readings))
                self.assertEqual(evaluate.call_count, int(phase == "end"))
                self.assertIs(caught.exception.__cause__, failure)
                state = runtime.state()
                self.assertEqual(state["mode"], "STOP")
                self.assertEqual(state["scan_error"], str(caught.exception))
                self.assertEqual(state["cycle_ms"], 125.0)
                self.assertEqual(images(runtime), ([1, 0], [0, 0]))

    def test_reentrant_mode_changes_before_commit_discard_scan(self):
        for phase in ("clock", "timer start", "evaluation", "timer end"):
            for initial, commands in (
                ("RUN", ("STOP",)),
                ("RUN", ("STOP", "RUN")),
                ("STOP", ("STOP",)),
                ("STOP", ("RUN",)),
            ):
                if phase == "evaluation" and initial == "STOP":
                    continue  # In STOP gibt es keine Auswertung.
                with self.subTest(phase=phase, initial=initial, commands=commands):
                    def change_mode():
                        for command in commands:
                            runtime.set_mode(command)

                    def clock():
                        if phase == "clock":
                            change_mode()
                        return 101

                    def measure(reading):
                        if (phase, reading) in (("timer start", 20.0), ("timer end", 20.25)):
                            change_mode()
                        return reading

                    def evaluate(steps, inputs):
                        if phase == "evaluation":
                            change_mode()
                        return True

                    runtime = Runtime(clock_ns=clock)
                    runtime.set_mode("RUN")
                    with patch("runtime.perf_counter", side_effect=[10.0, 10.125]):
                        runtime.scan({5: 1, 6: 0}, now_ns=100)
                    runtime.set_mode(initial)
                    with patch("runtime.perf_counter", side_effect=map(measure, (20.0, 20.25))):
                        with patch("runtime._evaluate", side_effect=evaluate):
                            with self.assertRaisesRegex(ScanError, "Modus oder STOP-Generation") as caught:
                                runtime.scan({5: 0, 6: 42})

                    self.assertEqual(runtime.mode, "STOP")
                    self.assertEqual(images(runtime), ([1, 0], [0, 0]))
                    state = runtime.state()
                    self.assertEqual(state["cycle_ms"], 125.0)
                    self.assertEqual(state["scan_error"], str(caught.exception))
                    runtime.set_mode("RUN")
                    self.assertEqual(runtime.scan({5: 1, 6: 0}, now_ns=0), {5: 1, 6: 0})

    def test_read_only_mode_and_stop_generation_between_start_and_first_scan(self):
        runtime = Runtime()
        with patch.object(runtime, "state") as state:
            self.assertEqual(runtime.mode, "STOP")
            self.assertEqual(runtime.stop_generation, 0)
            runtime.set_mode("STOP")
            self.assertEqual(runtime.stop_generation, 1)
            runtime.set_mode("STOP")
            self.assertEqual(runtime.stop_generation, 2)
            runtime.set_mode("RUN")
            self.assertEqual(runtime.mode, "RUN")
            at_start = runtime.stop_generation
            self.assertEqual(at_start, 2)
            # Ein STOP vor dem ersten Scan bleibt auch nach erneutem RUN erkennbar.
            runtime.set_mode("STOP")
            self.assertEqual(runtime.mode, "STOP")
            runtime.set_mode("RUN")
            self.assertEqual(runtime.mode, "RUN")
            self.assertEqual(runtime.stop_generation, at_start + 1)
            with self.assertRaises(AttributeError):
                runtime.mode = "STOP"
            with self.assertRaises(AttributeError):
                runtime.stop_generation = 0
            state.assert_not_called()
        self.assertNotIn("stop_generation", runtime.state())

    def test_stop_reset_and_fault_visible_until_successful_project_or_explicit_run(self):
        runtime = Runtime()
        ordinary_keys = {"mode", "cycle_ms", "program", "stations"}
        self.assertEqual(set(runtime.state()), ordinary_keys)
        runtime.set_mode("RUN")
        runtime.scan({5: 1, 6: 0}, now_ns=100)
        runtime.set_mode("STOP")
        self.assertEqual(images(runtime), ([1, 0], [0, 0]))
        self.assertEqual(runtime.scan({5: 1, 6: 0}, now_ns=1000), {5: 0, 6: 0})
        runtime.set_mode("RUN")
        self.assertEqual(runtime.scan({5: 1, 6: 0}, now_ns=2), {5: 1, 6: 0})
        with self.assertRaises(ScanError):
            runtime.scan({5: 0}, now_ns=3)
        fault_state = runtime.state()
        self.assertEqual(set(fault_state), ordinary_keys | {"scan_error"})

        for command, args in ((runtime.set_mode, ("run",)),
                              (runtime.set_input, (5, 0, 1)),
                              (runtime.set_program, ("S5.I0 := TRUE;",))):
            with self.subTest(command=command.__name__):
                with self.assertRaises(ValueError):
                    command(*args)
                self.assertEqual(runtime.state(), fault_state)
        runtime.set_mode("STOP")
        self.assertEqual(runtime.scan({5: 1, 6: 2}, now_ns=0), {5: 0, 6: 0})
        self.assertEqual(runtime.state()["mode"], "STOP")
        self.assertEqual(runtime.state()["scan_error"], fault_state["scan_error"])
        runtime.set_mode("RUN")
        self.assertEqual(set(runtime.state()), ordinary_keys)
        self.assertEqual(images(runtime), ([1, 2], [0, 0]))
        self.assertEqual(runtime.scan({5: 1, 6: 2}, now_ns=0), {5: 1, 6: 0})

        with self.assertRaises(ScanError):
            runtime.scan({5: 1, 6: -1}, now_ns=1)
        runtime.set_program("S5.Q1 := S5.I0;")
        self.assertEqual(set(runtime.state()), ordinary_keys)
        self.assertEqual(runtime.state()["mode"], "STOP")
        self.assertEqual(runtime.scan({5: 1, 6: 2}, now_ns=0), {5: 0, 6: 0})

    def test_clock_forward_equal_backwards_and_explicit_time_without_clock(self):
        clock = Mock(side_effect=[10, 11, 11, 9])
        runtime = Runtime(clock_ns=clock)
        runtime.set_mode("RUN")
        for count in (1, 2, 3):
            self.assertEqual(runtime.scan({5: 1, 6: 0}), {5: 1, 6: 0})
            self.assertEqual(clock.call_count, count)
        # Explizite Zeit teilt die RUN-Zeitbasis, ruft jedoch die Uhr nicht auf.
        self.assertEqual(runtime.scan({5: 1, 6: 0}, now_ns=12), {5: 1, 6: 0})
        self.assertEqual(clock.call_count, 3)
        # RUN in einem bereits laufenden RUN darf kein Rücksetzen der Zeitbasis sein.
        runtime.set_mode("RUN")
        with self.assertRaises(ScanError) as caught:
            runtime.scan({5: 0, 6: 1})
        self.assertIsNotNone(caught.exception.__cause__)
        self.assertEqual(clock.call_count, 4)
        self.assertEqual(runtime.state()["mode"], "STOP")
        self.assertEqual(images(runtime), ([1, 0], [0, 0]))

    def test_invalid_times_and_clock_failure(self):
        class IntSubclass(int):
            pass

        for bad in (False, True, -1, 1.0, "1", IntSubclass(1)):
            with self.subTest(bad=bad):
                clock = Mock(return_value=4)
                runtime = Runtime(clock_ns=clock)
                runtime.set_mode("RUN")
                runtime.scan({5: 1, 6: 0}, now_ns=0)
                with self.assertRaises(ScanError):
                    runtime.scan({5: 0, 6: 1}, now_ns=bad)
                clock.assert_not_called()
                self.assertEqual(runtime.state()["mode"], "STOP")
                self.assertEqual(images(runtime), ([1, 0], [0, 0]))

        for bad in (None, False, -1, 4.0):
            with self.subTest(clock_value=bad):
                clock = Mock(return_value=bad)
                runtime = Runtime(clock_ns=clock)
                with self.assertRaises(ScanError):
                    runtime.scan({5: 0, 6: 1})
                clock.assert_called_once_with()
                self.assertEqual(images(runtime), ([0, 0], [0, 0]))

        failure = OSError("synthetischer Uhrfehler")
        runtime = Runtime(clock_ns=Mock(side_effect=failure))
        runtime.set_mode("RUN")
        runtime.scan({5: 1, 6: 0}, now_ns=0)
        with self.assertRaises(ScanError) as caught:
            runtime.scan({5: 0, 6: 1})
        self.assertIs(caught.exception.__cause__, failure)
        self.assertEqual(runtime.state()["mode"], "STOP")
        self.assertEqual(images(runtime), ([1, 0], [0, 0]))

    def test_clock_read_at_scan_start_and_tick_uses_same_core_and_separate_timer(self):
        clock = Mock(return_value=7)
        runtime = Runtime(clock_ns=clock)
        runtime.set_mode("RUN")

        class Sample(dict):
            def __getitem__(self, address):
                clock.assert_called_once_with()
                return super().__getitem__(address)

            def items(self):
                clock.assert_called_once_with()
                return super().items()

        self.assertEqual(runtime.scan(Sample({5: 1, 6: 0})), {5: 1, 6: 0})
        clock.reset_mock()
        runtime.set_input(5, 0, True)
        evaluate = core._evaluate

        def evaluate_after_clock_read(steps, inputs):
            clock.assert_called_once_with()
            return evaluate(steps, inputs)

        with patch("runtime._evaluate", side_effect=evaluate_after_clock_read):
            with patch("runtime.perf_counter", side_effect=[10.0, 10.125]):
                self.assertIsNone(runtime.tick())
        self.assertEqual(runtime.state()["cycle_ms"], 125.0)
        self.assertEqual(images(runtime), ([1, 0], [1, 0]))
        # Ein direkter Scan sieht dieselbe Zeitbasis wie der vorherige tick().
        with self.assertRaises(ScanError):
            runtime.scan({5: 0, 6: 0}, now_ns=6)
        clock.assert_called_once_with()
        self.assertEqual(images(runtime), ([1, 0], [0, 0]))

    def test_tick_records_failure_and_keeps_simulator_stopped(self):
        clock = Mock(side_effect=[10, 9, 20, 1])
        runtime = Runtime(clock_ns=clock)
        runtime.set_input(5, 0, True)
        runtime.set_mode("RUN")
        self.assertIsNone(runtime.tick())
        self.assertEqual(images(runtime), ([1, 0], [1, 0]))
        self.assertIsNone(runtime.tick())
        state = runtime.state()
        self.assertEqual(state["mode"], "STOP")
        self.assertTrue(state["scan_error"])
        self.assertEqual(images(runtime), ([1, 0], [0, 0]))
        self.assertIsNone(runtime.tick())
        self.assertEqual(runtime.state()["scan_error"], state["scan_error"])
        self.assertEqual(images(runtime), ([1, 0], [0, 0]))
        runtime.set_mode("RUN")
        self.assertNotIn("scan_error", runtime.state())
        self.assertIsNone(runtime.tick())
        self.assertEqual(images(runtime), ([1, 0], [1, 0]))


class CompileBudgetTest(unittest.TestCase):
    def test_maximum_source_with_dense_v1_and_v2_programs(self):
        for assignment, symbols in (
            ("S5.Q0:=TRUE;", []),
            ("Y:=X;", [dict(name="X", address=5, port="I", bit=0),
                       dict(name="Y", address=5, port="Q", bit=0)]),
        ):
            with self.subTest(assignment=assignment):
                runtime = Runtime()
                source = (assignment * (65536 // len(assignment))).ljust(65536)
                runtime.set_program(source, symbols=symbols)
                with self.assertRaises(ValidationError):
                    runtime.set_program(source + " ", symbols=symbols)
                self.assertEqual(runtime.state()["program"], source)
                runtime.set_mode("RUN")
                self.assertEqual(runtime.scan({5: 1, 6: 0}, now_ns=0), {5: 1, 6: 0})

    def test_expression_steps_and_depth_exact_boundaries(self):
        base = " XOR ".join(["FALSE"] * 128)
        pairs = (
            ("NOT " + base, "NOT NOT " + base, "Schritte"),  # 256 / 257 Schritte
            ("(" * 32 + "TRUE" + ")" * 32,
             "(" * 33 + "TRUE" + ")" * 33, "Ebenen"),
            ("NOT " * 32 + "TRUE", "NOT " * 33 + "TRUE", "Ebenen"),
        )
        for valid, invalid, diagnostic in pairs:
            with self.subTest(diagnostic=diagnostic):
                runtime = Runtime()
                runtime.set_program(f"S5.Q0 := {valid};")
                with self.assertRaisesRegex(ValidationError, diagnostic):
                    runtime.set_program(f"S5.Q0 := {invalid};")
                runtime.set_mode("RUN")
                self.assertEqual(runtime.scan({5: 0, 6: 0}, now_ns=0), {5: 1, 6: 0})

    def test_total_budget_counts_steps_and_assignments_and_compile_is_immutable(self):
        # Das reale Gesamtlimit ist mit gültigem 64-KiB-Text nicht erreichbar.
        # Ein abgesenktes Limit prüft die Schranke isoliert vom Textlimit.
        runtime = Runtime()
        with patch.object(core, "_MAX_PROGRAM_STEPS", 4):
            runtime.set_program("S5.Q0:=S5.I0;S5.Q1:=TRUE;")  # zwei Schritte + zwei Zuweisungen
            before = runtime.state()
            with self.assertRaisesRegex(ValidationError, "4 Schritte"):
                runtime.set_program("S5.Q0:=NOT S5.I0;S5.Q1:=TRUE;")
            with self.assertRaisesRegex(ValidationError, "4 Schritte"):
                runtime.set_program("S5.Q0:=S5.I0;S5.Q1:=TRUE;S5.Q2:=TRUE;")
            self.assertEqual(runtime.state(), before)
        instructions = runtime._instructions
        self.assertIs(type(instructions), tuple)
        self.assertIs(type(instructions[0]), tuple)
        self.assertIs(type(instructions[0][2]), tuple)
        self.assertIs(type(instructions[0][2][0]), tuple)


class BenchProfileTest(unittest.TestCase):
    def test_bench_matches_simulator_and_truth_tables_for_all_inputs(self):
        programs = (
            ("S3.I0", (False, True, False, True)),
            ("S3.I1", (False, False, True, True)),
            ("S3.I0 XOR S3.I1", (False, True, True, False)),
            ("NOT s3.i0 (* Kontakt *) AND S3.I1", (False, False, True, False)),
            ("NOT S3.I0 AND S3.I1 XOR S3.I0 OR S3.I1", (False, True, True, True)),
            ("NOT (S3.I0 OR S3.I1)", (True, False, False, False)),
            ("TRUE", (True, True, True, True)),
            ("FALSE", (False, False, False, False)),
        )
        for expression, expected in programs:
            with self.subTest(expression=expression):
                evaluate = compile_bench_program(f"s2.q0 := {expression};")
                runtime = Runtime((3, 4))
                runtime.set_program(f"S4.Q0 := {expression};")
                runtime.set_mode("RUN")
                for sample, value in enumerate(expected):
                    simulated = runtime.scan({3: sample, 4: 0}, now_ns=sample)
                    self.assertEqual(simulated, {3: 0, 4: int(value)})
                    self.assertIs(evaluate(sample), value)
                    self.assertIs(evaluate(sample | 0xFFFC), value)

    def test_bench_keeps_strict_profile_and_source_limit(self):
        valid = "S2.Q0 := S3.I0;".ljust(4096)
        self.assertIs(compile_bench_program(valid)(1), True)
        programs = (
            "", "(* kein Programm *)", None, valid + " ",
            "S2.Q1 := TRUE;", "S3.Q0 := TRUE;", "S4.Q0 := TRUE;",
            "S2.I0 := TRUE;", "S2.Q0 := S2.I0;", "S2.Q0 := S4.I0;",
            "S2.Q0 := S3.I2;", "S2.Q0 := S3.Q0;", "S2.Q0 := S2.Q0;",
            "S2.Q0 := START;", "S2.Q0 := TRUE OR S3.I2;",
            "S2.Q0 := TRUE; S2.Q0 := FALSE;", "S2.Q0 := S3.I0",
            f"S2.Q0 := {'(' * 33}TRUE{')' * 33};",
            "S2.Q0 := " + " OR ".join(["TRUE"] * 129) + ";",
        )
        for index, program in enumerate(programs):
            with self.subTest(case=index):
                with self.assertRaises(ValueError):
                    compile_bench_program(program)


if __name__ == "__main__":
    unittest.main()
