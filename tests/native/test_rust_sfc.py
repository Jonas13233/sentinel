"""SFC-V5: echte Rust-Vorberechnung, danach vollständige Simulator-Scans."""

from types import SimpleNamespace
import unittest
from unittest.mock import patch

from benchmarks.bench_rust_sfc import compare, direct, ring
from sentinel.projects.project_store import build_runtime, load_project, project_of
from runtime import Runtime, ScanError
from sentinel.native.rust_scan import LIBRARY, RustScan
from sentinel.languages.sfc import StepTable
from tests.languages import test_sfc as fixture


@unittest.skipUnless(LIBRARY.is_file(), "Optionalen Rust-Kern zuerst lokal bauen.")
class NativeSFC(unittest.TestCase):
    def setUp(self):
        self.backend = RustScan()

    def test_only_checked_private_templates_are_reused(self):
        addresses, graph = ring(32, 125)
        core = Runtime(addresses)
        core.set_graph(graph, symbols=[])
        candidate = self.backend.compile_sfc(core._instructions, addresses)
        with patch.object(core, "_native_outputs", wraps=core._native_outputs) as check:
            self.assertTrue(core.enable_rust_scan(SimpleNamespace(compile_sfc=lambda *_: candidate)))
            self.assertEqual(check.call_count, 32)
            # Even a backend retaining and damaging all its own data cannot
            # change a checked row. Calling the candidate also returns a copy.
            frame = dict.fromkeys(addresses, 65535)
            candidate(1, frame)[0].clear()
            self.assertEqual(candidate(1, frame)[0][0], 1)
            for row in candidate.rows.values():
                row[-1].clear()
            candidate.rows.clear()
            core.set_mode("RUN")
            for i in range(66):
                result = core.scan(frame, now_ns=i)
                self.assertEqual(tuple(result), addresses)
                self.assertEqual(result[addresses[i % 32]], 1 << (i % 16))
                result.clear()
                self.assertEqual(sum(q for _, _, q in core.station_words()), 1 << (i % 16))
                if i == 0:
                    frozen = core.capture_state()
            self.assertEqual(check.call_count, 32)
            self.assertEqual(core._sfc_cursor, (3, 2))
            self.assertEqual(frozen.render()["sfc"], {"active": 2, "executed": 1})
            self.assertEqual(frozen.render()["stations"][0]["outputs"], 1)

    def test_malformed_static_row_or_table_never_replaces_valid_binding(self):
        core = load_project(fixture.EXAMPLE)
        self.assertTrue(core.enable_rust_scan(self.backend))
        original = core._native_scan
        candidate = self.backend.compile_sfc(core._instructions, core.addresses)
        row = candidate.rows[1]
        self.assertEqual(row, (5, 1, 3, 2, {5: 0}))
        for invalid in (None, row[:-1], list(row), (5.0, *row[1:]), (5, True, *row[2:]),
                        (5, 1, 3.0, 2, {5: 0}), (5, 1, 3, 2.0, {5: 0}),
                        (6, *row[1:]), (5, 2, *row[2:]), (5, 1, 2, 3, {5: 0}),
                        (5, 1, 3, 4711, {5: 0}), (*row[:4], {5: 1}), (*row[:4], {}),
                        (*row[:4], {5: False}), (*row[:4], {5.0: 0}), (*row[:4], {5: 65536})):
            with self.subTest(row=invalid):
                bad = StepTable({**candidate.rows, 1: invalid})
                with self.assertRaises(ValueError):
                    core.enable_rust_scan(SimpleNamespace(compile_sfc=lambda *_: bad))
                self.assertIs(core._native_scan, original)
        rest = {k: v for k, v in candidate.rows.items() if k != 1}
        for rows in (None, rest, {True: row, **rest}, {7: row, **rest}, {**candidate.rows, 6: row}):
            with self.subTest(keys=rows), self.assertRaises(ValueError):
                core.enable_rust_scan(SimpleNamespace(compile_sfc=lambda *_: StepTable(rows)))
            self.assertIs(core._native_scan, original)
        self.assertEqual((core.mode, core._scan_seq), ("STOP", 0))

    def test_binding_interrupted_at_final_copy_and_old_plan_rejected(self):
        core = load_project(fixture.EXAMPLE)
        original = core._native_outputs
        calls = []

        def interrupt(image):
            outputs = original(image)
            calls.append(outputs)
            if len(calls) == 4:
                core.set_mode("STOP")
            return outputs

        with patch.object(core, "_native_outputs", interrupt), self.assertRaisesRegex(ValueError, "Kernwahl"):
            core.enable_rust_scan(self.backend)
        self.assertFalse(core.native_scan_bound)
        self.assertTrue(core.enable_rust_scan(self.backend))
        table = core._native_scan
        project = fixture.example()
        core.set_graph(project["graph"], symbols=project["symbols"])
        self.assertFalse(core.native_scan_bound)
        core._native_scan = table  # Same graph, different plan identity.
        core.set_mode("RUN")
        with self.assertRaisesRegex(ScanError, "SFC-Tabelle"):
            core.scan({5: 1}, now_ns=0)
        self.assertEqual((core.mode, core._scan_seq, core._sfc_cursor), ("STOP", 0, (1, None)))

    def test_stop_restart_during_bound_scan_never_commits(self):
        core = load_project(fixture.EXAMPLE)
        self.assertTrue(core.enable_rust_scan(self.backend))
        core.set_mode("RUN")
        core.scan({5: 1}, now_ns=0)

        def finish():
            core.set_mode("STOP")
            core.set_mode("RUN")
            return 1.0

        with patch("runtime.perf_counter") as clock:
            clock.side_effect = lambda: 0.0 if clock.call_count == 1 else finish()
            with self.assertRaisesRegex(ScanError, "STOP-Generation"):
                core.scan({5: 2}, now_ns=1)
        self.assertEqual((core.mode, core._scan_seq, core._sfc_cursor), ("STOP", 1, (1, None)))
        self.assertEqual(core.station_words(), ((5, 1, 0),))

    def test_dynamic_adapter_cannot_change_transition_or_action(self):
        for target, output in ((3, 0), (4711, 0), (2.0, 0), (2, 1), (2, False), (2, 0)):
            with self.subTest(target=target, output=output):
                core = load_project(fixture.EXAMPLE)
                calls = []

                def evaluate(active, inputs):
                    calls.append(active)
                    inputs.clear()
                    return {5: output}, target

                self.assertTrue(core.enable_rust_scan(SimpleNamespace(compile_sfc=lambda *_: evaluate)))
                core.set_mode("RUN")
                if type(target) is int and target == 2 and type(output) is int and output == 0:
                    self.assertEqual(core.scan({5: 1}, now_ns=0), {5: 0})
                    self.assertEqual(core.station_words(), ((5, 1, 0),))
                    self.assertEqual(core._sfc_cursor, (2, 1))
                else:
                    with self.assertRaises(ScanError):
                        core.scan({5: 1}, now_ns=0)
                    self.assertEqual((core.mode, core._scan_seq), ("STOP", 0))
                    self.assertEqual(core.station_words(), ((5, 0, 0),))
                self.assertEqual(calls, [1])

    def test_single_idle_step_rejects_boolean_instead_of_one(self):
        core = build_runtime(fixture.sfc([fixture.step(1, "Warten", 0, 0, initial=True)], []))
        for value in (True, 1.0, None, -1, 1 << 48):
            with self.subTest(value=value), patch.object(self.backend, "_execute_sfc", return_value=value):
                with self.assertRaisesRegex(ValueError, "SFC-Plan"):
                    core.enable_rust_scan(self.backend)
                self.assertFalse(core.native_scan_bound)
        self.assertTrue(core.enable_rust_scan(self.backend))
        core.set_mode("RUN")
        self.assertEqual(core.scan({5: 65535}, now_ns=0), {5: 0})
        self.assertEqual(core._sfc_cursor, (1, 1))

    def test_example_both_branches_wait_reset_and_restart(self):
        for force in (False, True):
            core = load_project(fixture.EXAMPLE)
            backend = RustScan(force=force)
            execute = backend._execute_sfc
            calls = []

            def record(*args):
                self.assertEqual(core.mode, "STOP")
                calls.append(args)
                return execute(*args)

            backend._execute_sfc = record
            self.assertTrue(core.enable_rust_scan(backend))
            self.assertEqual(len(calls), 8)
            self.assertEqual(core.scan({5: 7}, now_ns=0), {5: 0})
            with patch("runtime.scan_sfc", side_effect=AssertionError):
                for choice in (1, 0):
                    branch = 3 - choice
                    route = 2 - choice
                    core.set_mode("RUN")
                    self.assertEqual(core._sfc_cursor, (1, None))
                    for i, (iw, qw, active, executed) in enumerate([
                        (choice | 6, 0, branch, 1), (0, route, branch, branch),
                        (2, route, 4, branch), (4, 4, 1, 4), (choice, 0, branch, 1),
                    ]):
                        result = core.scan({5: iw}, now_ns=i)
                        self.assertEqual(result, {5: qw})
                        result[5] = 65535
                        self.assertEqual(core.state()["sfc"], {"active": active, "executed": executed})
                        self.assertEqual(core.station_words(), ((5, iw, qw),))
                    core.set_mode("STOP")
                    self.assertEqual(core._sfc_cursor, (1, None))
                    self.assertEqual(core.station_words(), ((5, choice, 0),))
            self.assertEqual(len(calls), 8)
            self.assertEqual(project_of(core), fixture.example())

    def test_zero_and_highest_id_bit_and_station_mixed_alias_reverse_order(self):
        graph = fixture.sfc([
            fixture.step(65535, "A", 0, 0, initial=True, action="S0.Q0"),
            fixture.step(17, "B", 1, 0, action="S125.Q15"),
            fixture.step(1, "C", 2, 0, action="S125.Q15")], [
                fixture.edge(65535, 1, "Wahl", True), fixture.edge(65535, 17, "S125.I15"),
                fixture.edge(17, 1, "S0.I0", True)],
            addresses=(125, 0), symbols=[fixture.symbol("Wahl", "I", 15, 125)])
        for first in (0x7fff, 0x8000):
            core = build_runtime(graph)
            self.assertTrue(core.enable_rust_scan(self.backend))
            core.set_mode("RUN")
            self.assertEqual(core.scan({0: 0, 125: first}, now_ns=0), {0: 1, 125: 0})
            target = 17 if first == 32768 else 1
            self.assertEqual(core._sfc_cursor, (target, 65535))
            for i, low in enumerate((1, 0, 1), 1):
                self.assertEqual(core.scan({0: low, 125: 0}, now_ns=i), {0: 0, 125: 32768})
                self.assertEqual(core._sfc_cursor, (target if i == 1 else 1, target if i <= 2 else 1))

    def test_maximum_both_directions_and_dynamic_ffi(self):
        addresses, graph = ring(32, 125)
        self.assertEqual(len(graph["transitions"]), 64)
        graph["steps"].reverse()
        graph["transitions"].reverse()
        ffi = SimpleNamespace(compile_sfc=lambda p, a: direct(p, a, self.backend._execute_sfc))
        cores = []
        for backend in (None, ffi, self.backend):
            core = Runtime(addresses)
            core.set_graph(graph, symbols=[])
            if backend:
                self.assertTrue(core.enable_rust_scan(backend))
            core.set_mode("RUN")
            cores.append(core)
        for i in range(256):
            word = (65535 if i < 32 else 0) if i < 64 else i * 251
            frame = dict.fromkeys(reversed(addresses), word)
            results = [(c.scan(frame, now_ns=i), c._sfc_cursor) for c in cores]
            self.assertEqual(results, [results[0]] * 3)
            if i < 64:
                current = (i if i < 32 else -i) % 32
                self.assertEqual(results[0][1][1], current + 1)
                self.assertEqual(sum(results[0][0].values()), 1 << (current % 16))

    def test_all_input_words_and_all_64_edges_with_restarts(self):
        addresses, graph = ring(32, 1)
        a, b = Runtime(addresses), Runtime(addresses)
        for core in (a, b):
            core.set_graph(graph, symbols=[])
        self.assertTrue(b.enable_rust_scan(self.backend))
        visited = set()
        for i in range(65536):
            if i % 8192 == 0:
                for core in (a, b):
                    core.set_mode("STOP")
                    self.assertEqual(core._sfc_cursor, (1, None))
                    self.assertEqual(core.station_words()[0][2], 0)
                    core.set_mode("RUN")
            # Bijektion: in der zweiten Hälfte die Parität umkehren, sonst
            # sehen die Schritte 1 und 17 in diesem Ring I0 immer nur aus.
            frame = {0: (331 * (i ^ (i >> 15))) & 65535}
            self.assertEqual(a.scan(frame, now_ns=i), b.scan(frame, now_ns=i))
            self.assertEqual(a._sfc_cursor, b._sfc_cursor)
            visited.add(b._sfc_cursor)
        self.assertEqual(visited, {(e["to"], e["from"]) for e in graph["transitions"]})
        for core in (a, b):
            core.set_mode("STOP")

    def test_no_partial_table_on_disagreement_or_interrupted_binding(self):
        for case in ("target", "mask", "empty", "station", "error", "stop", "replace"):
            core = load_project(fixture.EXAMPLE)
            backend = RustScan()
            execute = backend._execute_sfc

            def intercept(*args):
                result = execute(*args)
                if args[0] == 4 and args[-1]:
                    if case == "stop":
                        core.set_mode("STOP")
                    elif case == "replace":
                        core.set_graph(fixture.sfc()["graph"], symbols=[])
                    else:
                        return {"target": result ^ 2, "mask": result ^ (1 << 16), "empty": result ^ (4 << 16),
                                "station": result ^ (1 << 32), "error": 0}[case]
                return result

            backend._execute_sfc = intercept
            with self.assertRaisesRegex(ValueError, "SFC-Plan|SFC-Aktion|Kernwahl"):
                core.enable_rust_scan(backend)
            self.assertIsNone(core._native_scan)
            self.assertEqual(core._sfc_cursor, (1, None))
            self.assertEqual(core.mode, "STOP")

    def test_stop_during_lookup_even_with_run_discards_scan(self):
        for failure in ("stop", "restart", "exception"):
            core = load_project(fixture.EXAMPLE)

            def bind(plan, addresses):
                table = self.backend.compile_sfc(plan, addresses)

                def interrupted(active, inputs):
                    image, following = table(active, inputs)
                    if active == 2:
                        self.assertEqual((image, following), ({5: 1}, 4))
                        if failure == "exception":
                            raise ValueError("kein Ergebnis")
                        core.set_mode("STOP")
                        if failure == "restart":
                            core.set_mode("RUN")
                    return image, following

                return interrupted

            self.assertTrue(core.enable_rust_scan(SimpleNamespace(compile_sfc=bind)))
            core.set_mode("RUN")
            core.scan({5: 1}, now_ns=0)
            with patch("runtime.scan_sfc", side_effect=AssertionError) as fallback, self.assertRaises(ScanError):
                core.scan({5: 2}, now_ns=1)
            fallback.assert_not_called()
            self.assertEqual(core.mode, "STOP")
            self.assertEqual(core.station_words(), ((5, 1, 0),))
            self.assertEqual(core._scan_seq, 1)
            self.assertEqual(core._sfc_cursor, (1, None))

    def test_clock_limits_invalid_inputs_and_old_backend(self):
        core = load_project(fixture.EXAMPLE)
        for old in (object(), RustScan()):
            if isinstance(old, RustScan):
                old._execute_sfc = None
                with self.assertRaisesRegex(ValueError, "neu bauen"):
                    compare(1, 1, old)
            self.assertTrue(core.enable_rust_scan(self.backend))
            self.assertFalse(core.enable_rust_scan(old))
            self.assertIsNone(core._native_scan)
        self.assertTrue(core.enable_rust_scan(self.backend))
        for image, stamp in (({}, 2**64), ({5: True}, 2**64), ({5: 65536}, 2**64), ({5: 2}, 1)):
            core.set_mode("RUN")
            core.scan({5: 1}, now_ns=2**64-1)
            self.assertEqual(core.scan({5: 2}, now_ns=2**64), {5: 1})
            self.assertEqual(core._sfc_cursor, (4, 2))
            with self.assertRaises(ScanError):
                core.scan(image, now_ns=stamp)
            self.assertEqual(core._sfc_cursor, (1, None))
            self.assertEqual(core.station_words(), ((5, 2, 0),))
            self.assertEqual(core.mode, "STOP")

    def test_project_install_atomic_rejection_stamp_and_replacement(self):
        t = fixture.SFCHandlerTest()
        t.setUp()
        self.addCleanup(t.doCleanups)
        t.server.rust_backend = self.backend
        project = fixture.example()
        original = t.snapshot()
        with patch.object(self.backend, "_execute_sfc", return_value=0):
            t.request("/api/project", {**project, "expected": fixture.V1}, status=400)
        self.assertEqual(t.snapshot(), original)
        saved = t.request("/api/project", {**project, "expected": fixture.V1})
        core = t.server.runtime
        self.assertIsNotNone(core._native_scan)
        self.assertEqual(project_of(load_project(t.server.project)), project)
        t.request("/api/mode", {"mode": "RUN", "expected": project, "run_epoch": saved["run_epoch"]})
        core._clock_ns = lambda: 10
        core.scan({5: 1}, now_ns=10)
        state = t.request("/api/state")
        self.assertEqual(state["sfc_scan"], {"scan_seq": 1, "age_ms": 0})
        self.assertEqual(state["sfc"], {"executed": 1, "active": 2})
        t.request("/api/mode", {"mode": "STOP"})
        t.request("/api/project", {**fixture.V3, "expected": project})
        self.assertIsNone(t.server.runtime._sfc_cursor)
        self.assertNotIn("sfc", t.request("/api/state"))
