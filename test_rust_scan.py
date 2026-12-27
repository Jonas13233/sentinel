"""Offline: nur lokal gebaute Bibliothek, keine echten Listener oder Geräte."""

from contextlib import redirect_stderr, redirect_stdout
from http.server import ThreadingHTTPServer
import gc
import io
import json
from pathlib import Path
import random
import tempfile
import unittest
from unittest.mock import patch
import weakref

from project_store import build_runtime, decode_project, project_of, save_project
from retain_store import restore_checkpoint, save_checkpoint
from runtime import Runtime, ScanError
import rust_scan
import server
import test_retain_service as fixture
from test_retain_service import MemoryHandler, PROGRAM


SOURCE = "\n".join(f"S5.Q{i} := (S5.I{i} AND NOT S6.I{i}) OR (S6.I{(i+1) % 16} XOR S5.I{15-i});"
                   for i in range(16))


class SelectionTests(unittest.TestCase):
    def test_incomplete_library_fails_before_bind(self):
        symbols = ("sentinel_bool_scan_v1", "sentinel_bool_scan_v2",
                   "sentinel_flow_scan_v1", "sentinel_pou_scan_v1", "sentinel_blocks_scan_v1")
        with patch("rust_scan.ctypes.CDLL") as load, patch.object(server, "Simulator") as simulator:
            load.return_value.mock_add_spec(symbols)
            with redirect_stderr(io.StringIO()) as errors, self.assertRaises(SystemExit) as exc:
                server.main(["--rust-scan"])
            self.assertEqual(exc.exception.code, 1)
            self.assertIn("neu bauen", errors.getvalue())
            simulator.assert_not_called()

    def test_complete_previous_library_keeps_existing_selection(self):
        symbols = ("sentinel_bool_scan_v1", "sentinel_bool_scan_v2", "sentinel_flow_scan_v1",
                   "sentinel_pou_scan_v1", "sentinel_blocks_scan_v1", "sentinel_analog_scan_v1")
        with patch("rust_scan.ctypes.CDLL") as load:
            load.return_value.mock_add_spec(symbols)
            with self.assertWarnsRegex(RuntimeWarning, "Mischprogramme"):
                backend = rust_scan.RustScan(force=True)
        for extra, expected in (("", True), ("T : TON;", False)):
            core = Runtime((5,))
            core.set_program(f"VAR M : STD.SCALE_U16; {extra} END_VAR "
                             "M(IN := S5.IW, RAW_MIN := 0, RAW_MAX := 10, OUT_MIN := 0, OUT_MAX := 100); "
                             + ("T(IN := M.VALID, PT := T#1s);" if extra else ""))
            self.assertIs(core.enable_rust_scan(backend), expected)
        load.return_value.sentinel_analog_scan_v1.assert_not_called()

    def test_missing_library_does_not_bind_or_downgrade(self):
        with patch("rust_scan.ctypes.CDLL", side_effect=OSError()), patch.object(server, "Simulator") as simulator:
            with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as exc:
                server.main(["--rust-scan"])
            self.assertEqual(exc.exception.code, 1)
            simulator.assert_not_called()

    def test_default_does_not_try_to_load_native_code(self):
        with (patch("rust_scan.ctypes.CDLL", side_effect=AssertionError) as load,
              patch.object(server, "Simulator") as simulator, patch("server.signal.signal"),
              redirect_stdout(io.StringIO())):
            server.main([])
            load.assert_not_called()
            self.assertIsNone(simulator.call_args.kwargs.get("rust_backend"))


@unittest.skipUnless(rust_scan.LIBRARY.is_file(), "Optionalen Rust-Kern zuerst lokal bauen.")
class NativeScanTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.auto = rust_scan.RustScan()
        cls.native = rust_scan.RustScan(force=True)

    def test_every_input_word_full_scan(self):
        reference, rust = Runtime([5, 6]), Runtime([5, 6])
        for core in (reference, rust):
            core.set_program(SOURCE)
        self.assertTrue(rust.enable_rust_scan(self.auto))
        for core in (reference, rust):
            core.set_mode("RUN")
        for value in range(65536):
            image = {6: (value * 379 + 501) & 65535, 5: value}
            self.assertEqual(rust.scan(image, now_ns=value), reference.scan(image, now_ns=value))
        rust.set_mode("STOP")
        with patch.object(rust, "_native_scan", side_effect=AssertionError):
            self.assertEqual(rust.scan(image), {5: 0, 6: 0})

    def test_mask_order_repeated_writes_symbols_and_empty(self):
        symbols = [dict(name="Start", address=5, port="I", bit=0),
                   dict(name="Licht", address=5, port="Q", bit=15)]
        core = Runtime([5])
        for source, expected in (("", 0), ("Licht := TRUE; S5.Q15 := FALSE;", 0),
                                 ("Licht := Start;", 32768),
                                 ("Licht := TRUE XOR FALSE AND FALSE;", 32768)):
            core.set_program(source, symbols=symbols)
            self.assertTrue(core.enable_rust_scan(self.native))
            core.set_mode("RUN")
            with patch("runtime._evaluate", side_effect=AssertionError("Python-Fallback")):
                self.assertEqual(core.scan({5: 1}), {5: expected})
            core.set_mode("STOP")

    def test_seeded_generated_programs_include_125_addresses(self):
        rng = random.Random(631)
        for size in (1, 2, 8, 32, 125):
            stations = rng.sample([a for a in range(126) if a != 2], size)
            def operand(direction):
                return f"S{rng.choice(stations)}.{direction}{rng.randrange(16)}"
            lines = []
            for _ in range(64):
                args = [rng.choice([operand("I"), "NOT " + operand("I"), "TRUE", "FALSE"]) for _ in range(4)]
                lines.append(f'{operand("Q")} := {args[0]} OR ({args[1]} XOR {args[2]}) AND NOT {args[3]};')
            a, b = Runtime(stations), Runtime(stations)
            for core in (a, b):
                core.set_program("\n".join(lines))
            self.assertTrue(b.enable_rust_scan(self.native))
            a.set_mode("RUN")
            b.set_mode("RUN")
            for _ in range(100):
                image = {s: rng.randrange(65536) for s in reversed(stations)}
                self.assertEqual(a.scan(image), b.scan(image))

    def test_input_time_and_stop_generation_remain_authoritative(self):
        for fault in ("missing", "extra", "type", "clock", "stop", "abi"):
            with self.subTest(fault=fault):
                core = Runtime([5, 6])
                core.set_program(SOURCE)
                backend = rust_scan.RustScan()
                original = backend._execute
                armed = False

                def execute(*args):
                    result = original(*args)
                    if armed:
                        if fault == "stop":
                            core.set_mode("STOP")
                            core.set_mode("RUN")
                        if fault == "abi":
                            return 2
                    return result

                backend._execute = execute
                self.assertTrue(core.enable_rust_scan(backend))
                core.set_mode("RUN")
                self.assertEqual(core.scan({5: 65535, 6: 0}, now_ns=5)[5], 65535)
                armed = True
                bad = {"missing": {5: 1}, "extra": {5: 1, 6: 0, 9: 1}, "type": {5: True, 6: 0}}
                with self.assertRaises(ScanError):
                    core.scan(bad.get(fault, {5: 1, 6: 0}), now_ns=4 if fault == "clock" else 6)
                self.assertEqual(core.mode, "STOP")
                self.assertTrue(all(not row["outputs"] for row in core.state()["stations"]))

    def test_reentrant_compile_cannot_restore_previous_program(self):
        core = Runtime([5])
        core.set_program("S5.Q0 := TRUE;")
        previous = self.native.compile

        def replace(instructions, addresses):
            core.set_program("S5.Q0 := FALSE;")
            return previous(instructions, addresses)

        with patch.object(self.native, "compile", side_effect=replace), self.assertRaises(ValueError):
            core.enable_rust_scan(self.native)
        core.set_mode("RUN")
        self.assertEqual(core.scan({5: 1}), {5: 0})

    def test_dispatch_boundary_and_library_lifetime(self):
        backend = rust_scan.RustScan()
        ref = weakref.ref(backend)
        for n in (1, 2, 8, 32, 125):
            addresses = [a for a in range(126) if a != 2][:n]
            core = Runtime(addresses)
            # Zwei Schritte je Zuweisung: Eingang und Schreiben.
            threshold = (32 + 3 * n + 1) // 2
            for count, native in ((threshold - 1, False), (threshold, True)):
                core.set_program("S0.Q15 := S0.I0;" * count)
                self.assertEqual(core.enable_rust_scan(backend), native)
        del backend
        gc.collect()
        self.assertIsNone(ref())
        core.set_mode("RUN")
        self.assertEqual(core.scan(dict.fromkeys(addresses, 1))[0], 32768)

    def test_no_stale_code_after_change_small_program_or_graph(self):
        core = Runtime([5, 6])
        self.assertFalse(core.enable_rust_scan(self.auto))
        core.set_program(SOURCE)
        self.assertTrue(core.enable_rust_scan(self.auto))
        core.set_mode("RUN")
        with self.assertRaises(ValueError):
            core.enable_rust_scan(self.native)
        core.set_mode("STOP")
        with self.assertRaises(ValueError):
            core.set_program("S5.Q0 := ;")
        self.assertIsNotNone(core._native_scan)
        core.set_program(PROGRAM)
        self.assertFalse(core.enable_rust_scan(self.auto))
        self.assertIsNone(core._native_scan)
        graph = json.loads((Path(__file__).parent / "examples/kontaktplan.json").read_bytes())
        core.set_program(SOURCE)
        self.assertTrue(core.enable_rust_scan(self.auto))
        core.set_graph(graph["graph"], symbols=graph["symbols"])
        self.assertFalse(core.enable_rust_scan(self.auto))
        self.assertIsNone(core._native_scan)

    def test_struct_source_order_and_retain_restart(self):
        source = """VAR RETAIN
            DB1 : STRUCT Gesetzt : BOOL; Alt : BOOL; END_STRUCT;
        END_VAR
        VAR Flanke : BOOL; END_VAR
        DB1.Alt := DB1.Gesetzt;
        DB1.Gesetzt := (Start OR DB1.Gesetzt) AND NOT S5.I1;
        Flanke := DB1.Gesetzt AND NOT DB1.Alt;
        S6.Q0 := Flanke;
        S6.Q15 := DB1.Gesetzt;
        """ + "S5.Q0 := FALSE;\n" * 24
        project = dict(addresses=[6, 5], program=source,
                       symbols=[dict(name="Start", address=5, port="I", bit=0)])
        reference, rust = build_runtime(project), build_runtime(project)
        self.assertTrue(rust.enable_rust_scan(self.auto))
        self.assertTrue(rust.uses_locals)
        with self.assertRaises(ValueError):
            rust.stateless_assignments()
        for core in (reference, rust):
            core.set_mode("RUN")
        for word, expected in ((0, 0), (1, 32769), (1, 32768), (0, 32768), (3, 0), (1, 32769)):
            image = {5: word, 6: 0}
            target = reference.scan(image)
            self.assertEqual(target[6], expected)
            with patch("runtime._scan_locals", side_effect=AssertionError):
                self.assertEqual(rust.scan(image), target)
            self.assertEqual(rust.state()["locals"], reference.state()["locals"])
        rust.set_mode("STOP")
        self.assertFalse(rust.state()["locals"]["FLANKE"])
        self.assertEqual(rust.retained_values(), {"DB1.GESETZT": True, "DB1.ALT": False})
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "p.json"
            save_project(path, rust)
            save_checkpoint(path, rust)
            warm = decode_project(path.read_bytes())
            self.assertTrue(warm.enable_rust_scan(self.auto))
            restore_checkpoint(path, warm)
            self.assertEqual(warm.retained_values(), rust.retained_values())
            self.assertEqual(warm.scan({5: 0, 6: 0}), {5: 0, 6: 0})
            warm.set_mode("RUN")
            self.assertEqual(warm.scan({5: 0, 6: 0}), {5: 0, 6: 32768})

    def test_retain_commit_is_not_the_ffi_return(self):
        for fault in ("stop", "abi"):
            backend = rust_scan.RustScan(force=True)
            core = Runtime([5])
            core.set_program("VAR RETAIN M : BOOL; END_VAR M := S5.I0; S5.Q0 := M;")
            execute = backend._execute_memory

            def interrupt(*args):
                rc = execute(*args)
                if armed:
                    if fault == "abi":
                        return 2
                    core.set_mode("STOP")
                    core.set_mode("RUN")
                return rc

            backend._execute_memory = interrupt
            self.assertTrue(core.enable_rust_scan(backend))
            core.set_mode("RUN")
            armed = False
            self.assertEqual(core.scan({5: 1}), {5: 1})
            armed = True
            with self.assertRaises(ScanError):
                core.scan({5: 0})
            self.assertEqual(core.mode, "STOP")
            self.assertEqual(core.retained_values(), {"M": True})
            self.assertEqual(core.station_words(), ((5, 1, 0),))

    def test_full_memory_image_and_feedback(self):
        source = ("VAR RETAIN\n" + "".join(f"M{i}: BOOL;\n" for i in range(256)) + "END_VAR\n"
                  + "".join(f"M{i} := M{(i-1)%256} XOR S5.I{i%16};\n" for i in range(256))
                  + "S5.Q15 := M255;")
        a, b = Runtime([5]), Runtime([5])
        for core in (a, b):
            core.set_program(source)
        self.assertTrue(b.enable_rust_scan(self.auto))
        for core in (a, b):
            core.set_mode("RUN")
        for i in range(256):
            image = {5: i * 251}
            self.assertEqual(a.scan(image), b.scan(image))
            self.assertEqual(a.retained_values(), b.retained_values())

    def test_small_analog_programs_and_sfc_stay_in_python(self):
        for name in ("analogwert", "regler", "schrittkette"):
            path = Path(__file__).parent / "examples" / (name + ".json")
            core = decode_project(path.read_bytes())
            self.assertFalse(core.enable_rust_scan(self.auto))
            self.assertIsNone(core._native_scan)
            self.assertEqual(core.enable_rust_scan(self.native), name != "schrittkette")

    def test_simulator_installs_at_start_and_rebinds_after_replacement(self):
        with (tempfile.TemporaryDirectory() as tmp,
              patch.object(ThreadingHTTPServer, "__init__", autospec=True, side_effect=fixture.RetainServiceTest.mock_bind),
              patch.object(ThreadingHTTPServer, "server_close", autospec=True)):
            path = Path(tmp) / "p.json"
            save_project(path, build_runtime({"addresses": [5, 6], "program": SOURCE}))
            with server.Simulator(project=path, rust_backend=self.auto) as sim:
                self.assertIsNotNone(sim.runtime._native_scan)
                def mode(**fields):
                    return MemoryHandler(sim, "/api/mode", fields).response

                def start_data():
                    state = MemoryHandler(sim, "/api/state", None).response[1]
                    return dict(mode="RUN", expected=project_of(sim.runtime), run_epoch=state["run_epoch"])

                stale = start_data()
                self.assertEqual(mode(mode="RUN")[0], 409)
                self.assertEqual(mode(mode="RUN", expected=stale["expected"])[0], 409)
                self.assertEqual(mode(mode="RUN", run_epoch=stale["run_epoch"])[0], 409)
                self.assertEqual(mode(**stale)[0], 200)
                self.assertEqual(mode(mode="STOP")[0], 200)
                self.assertEqual(mode(**stale)[0], 409)
                for source, expected in ((PROGRAM, False), (SOURCE, True), ("S5.Q0 := TRUE;", False)):
                    status, _ = MemoryHandler(sim, "/api/program",
                                              dict(expected=project_of(sim.runtime), program=source)).response
                    self.assertEqual(status, 200)
                    self.assertEqual(mode(**stale)[0], 409)
                    self.assertEqual(mode(**start_data())[0], 200)
                    self.assertEqual(mode(mode="STOP")[0], 200)
                    self.assertEqual(sim.runtime.mode, "STOP")
                    self.assertEqual(sim.runtime._native_scan is not None, expected)
