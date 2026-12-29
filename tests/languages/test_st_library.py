"""Offline-Vertrag für ST-Bibliotheken, Snapshots und Simulator-Vorschau."""

from copy import deepcopy
from hashlib import sha256
from io import BytesIO, open as io_open
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Lock
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from sentinel.projects.bench_transfer import inspect_project, prepare_transfer
from dp_runner import load_project as load_dp_project
from sentinel.projects.project_store import build_runtime, load_project, project_of, save_project
from runtime import compile_bench_program
from sentinel.native.rust_scan import LIBRARY, RustScan
from server import Handler
from sentinel.languages.st_library import preview_library


ROOT = Path(__file__).resolve().parents[2]
LIMIT = 65536
HEADER = "(* SENTINEL LIBRARY Grund 1.0.0 *)\n"
FREI = """\
FUNCTION Grund_Frei_V1_0_0 : BOOL
VAR_INPUT Start : BOOL; Sperre : BOOL; END_VAR
Grund_Frei_V1_0_0 := Start AND NOT Sperre;
END_FUNCTION
"""
MERKER = """\
FUNCTION_BLOCK Grund_Merker_V1_0_0
VAR_INPUT Setzen : BOOL; Loeschen : BOOL; END_VAR
VAR_OUTPUT Aktiv : BOOL; END_VAR
Aktiv := Grund_Frei_V1_0_0(Start := Aktiv OR Setzen, Sperre := Loeschen);
END_FUNCTION_BLOCK
"""
SOURCE = HEADER + FREI + MERKER
EXPORTS = ["GRUND_FREI_V1_0_0", "GRUND_MERKER_V1_0_0"]
SYMBOLS = [
    {"name": "Taste", "address": 9, "port": "I", "bit": 2},
    {"name": "ResetTaste", "address": 9, "port": "I", "bit": 3},
    {"name": "Lampe", "address": 9, "port": "Q", "bit": 1},
]
EMPTY = {"addresses": [5], "program": ""}
PLAIN = {**EMPTY, "program": "S5.Q0 := S5.I0;"}
INSTANCE = "VAR Speicher : Grund_Merker_V1_0_0; END_VAR\n"
DIRECT = {**EMPTY, "program": INSTANCE + "Speicher(Setzen := S5.I0, Loeschen := S5.I1);\n"
          "S5.Q0 := Speicher.Aktiv;\n"}
SYMBOLIC = {"addresses": [9], "symbols": SYMBOLS,
            "program": INSTANCE + "Speicher(Setzen := Taste, Loeschen := ResetTaste);\n"
            "Lampe := Speicher.Aktiv;\n"}


def success(program, *, name="Grund", version="1.0.0", exports=tuple(EXPORTS)):
    return {"valid": True, "name": name, "version": version,
            "exports": list(exports), "program": program}


class LibraryAssertions(unittest.TestCase):
    def assert_failure(self, result, scope, field):
        self.assertIs(result["valid"], False, result)
        self.assertEqual(result["scope"], scope)
        self.assertNotIn("program", result)
        self.assertIsInstance(result["diagnostics"], list)
        self.assertTrue(result["diagnostics"])
        matched = []
        for diag in result["diagnostics"]:
            self.assertIn(diag["field"], {"program", "symbols", "addresses", "project"})
            self.assertIsInstance(diag["message"], str)
            self.assertTrue(diag["message"].strip())
            for key in ("line", "column"):
                if key in diag:
                    self.assertIs(type(diag[key]), int)
                    self.assertGreaterEqual(diag[key], 1)
            if diag["field"] == field:
                matched.append(diag)
        self.assertTrue(matched, result)
        return matched[0]


class LibraryExamplesTest(unittest.TestCase):
    def test_examples_embed_exact_library_source_in_both_project_versions(self):
        source = (ROOT / "libraries/Grund_1_0_0.st").read_bytes().decode("utf-8")
        lf = source.replace("\r\n", "\n").replace("\r", "\n")
        self.assertTrue(lf.startswith(HEADER))
        prefix = lf if lf.endswith("\n") else lf + "\n"
        for version, filename, address, start, reset, lamp in (
            (1, "bibliothek-direkt.json", 5, 1, 2, 1),
            (2, "bibliothek-symbolisch.json", 9, 4, 8, 2),
        ):
            with self.subTest(version=version):
                project = json.loads((ROOT / "examples" / filename).read_text(encoding="utf-8"))
                self.assertEqual(project.pop("version"), version)
                self.assertEqual(project["addresses"], [address])
                if version == 2:
                    self.assertCountEqual(project["symbols"], SYMBOLS)
                else:
                    self.assertNotIn("symbols", project)
                program = project["program"]
                self.assertTrue(program.startswith(prefix))
                main = program[len(prefix):]
                self.assertTrue(main.strip())
                self.assertEqual(preview_library(source, {**project, "program": main}), success(program))
                runtime = build_runtime(project)
                runtime.set_mode("RUN")
                for now, (inputs, outputs) in enumerate(((0, 0), (start, lamp), (0, lamp), (reset, 0))):
                    self.assertEqual(runtime.scan({address: inputs}, now_ns=now), {address: outputs})

    def test_saved_v1_and_v2_do_not_need_the_library_and_start_stopped(self):
        for version, draft, address, start, reset, lamp in (
            (1, DIRECT, 5, 1, 2, 1), (2, SYMBOLIC, 9, 4, 8, 2)
        ):
            with self.subTest(version=version), TemporaryDirectory() as dirname:
                library = Path(dirname) / "Grund_1_0_0.st"
                library.write_bytes(SOURCE.encode("utf-8"))
                path = Path(dirname) / "project.json"
                result = preview_library(library.read_text(encoding="utf-8"), draft)
                self.assertEqual(result, success(SOURCE + draft["program"]))
                project = {**draft, "program": result["program"]}
                runtime = build_runtime(project)
                runtime.set_mode("RUN")
                scans = ((0, 0), (start, lamp), (0, lamp), (reset, 0),
                         (start | reset, 0), (start, lamp), (0, lamp))
                for now, (inputs, outputs) in enumerate(scans):
                    self.assertEqual(runtime.scan({address: inputs}, now_ns=now), {address: outputs})
                self.assertIs(runtime.state()["locals"]["SPEICHER.AKTIV"], True)
                save_project(path, runtime)
                library.unlink()
                self.assertEqual(json.loads(path.read_text(encoding="utf-8")), {"version": version, **project})

                # Weder beim Reload noch beim Scan darf das Repo als Bibliotheksquelle dienen.
                def open_snapshot(requested, *args, **kwargs):
                    self.assertEqual(Path(requested), path)
                    return io_open(requested, *args, **kwargs)

                forbidden = AssertionError("Nur der gespeicherte Snapshot darf geöffnet werden")
                with (patch("io.open", side_effect=open_snapshot),
                      patch("builtins.open", side_effect=open_snapshot),
                      patch("os.open", side_effect=forbidden)):
                    restored = load_project(path)
                    self.assertEqual(project_of(restored), project)
                    state = restored.state()
                    self.assertEqual(state["mode"], "STOP")
                    station, = state["stations"]
                    self.assertEqual((station["inputs"], station["outputs"]), (0, 0))
                    self.assertIs(state["locals"]["SPEICHER.AKTIV"], False)
                    restored.set_mode("RUN")
                    self.assertEqual(restored.scan({address: 0}, now_ns=0), {address: 0})
                    self.assertEqual(restored.scan({address: start}, now_ns=1), {address: lamp})
                    restored.set_mode("STOP")
                    self.assertEqual(restored.state()["stations"][0]["outputs"], 0)
                    self.assertIs(restored.state()["locals"]["SPEICHER.AKTIV"], False)
                    self.assertEqual(restored.scan({address: start}, now_ns=2), {address: 0})
                    restored.set_mode("RUN")
                    self.assertEqual(restored.scan({address: 0}, now_ns=0), {address: 0})


class LibraryPreviewTest(LibraryAssertions):
    def test_normalizes_line_endings_without_trimming_source_or_draft(self):
        main = "\n  (* Entwurf *)\nS5.Q0 := TRUE;  \n\n"
        draft = {**PLAIN, "program": main.replace("\n", "\r")}
        core = HEADER + "(* UTF-8: Größe; VAR und FUNCTION im Kommentar *)\n" + FREI.rstrip("\n")
        original_draft = deepcopy(draft)
        for ending in ("", "\n", "\n\n  "):
            with self.subTest(ending=ending):
                lf = core + ending
                source = lf.replace("\n", "\r\n", 1).replace("END_VAR\n", "END_VAR\r")
                prefix = lf if lf.endswith("\n") else lf + "\n"
                self.assertEqual(preview_library(source, draft), success(prefix + main, exports=EXPORTS[:1]))
        self.assertEqual(draft, original_draft)

    def test_name_and_version_limits_and_case_insensitive_st_identifiers(self):
        name, version = "Abcd_0123456789X", "0.999.10"
        export = "aBCD_0123456789x_Frei_v0_999_10"
        source = f"(* SENTINEL LIBRARY {name} {version} *)\n" + FREI.replace("Grund_Frei_V1_0_0", export)
        program = f"S5.Q0 := {export.swapcase()}(start := S5.I0, sperre := S5.I1);"
        result = preview_library(source, {**EMPTY, "program": program})
        self.assertEqual(result, success(source + program, name=name, version=version, exports=[export.upper()]))
        runtime = build_runtime({**EMPTY, "program": result["program"]})
        runtime.set_mode("RUN")
        for sample, output in enumerate((0, 1, 0, 0)):
            self.assertEqual(runtime.scan({5: sample}, now_ns=sample), {5: output})

        for bad_name in ("5Grund", "_Grund", "Gründ", "Gr-und", "A" * 17):
            with self.subTest(name=bad_name):
                bad = (HEADER + FREI).replace("Grund", bad_name)
                self.assert_failure(preview_library(bad, EMPTY), "library", "program")
        for bad_version, suffix in (("01.0.0", "01_0_0"), ("1.00.0", "1_00_0"), ("1.0.01", "1_0_01"),
                                    ("1000.0.0", "1000_0_0"), ("1.1000.0", "1_1000_0"),
                                    ("1.0.1000", "1_0_1000"), ("-1.0.0", "1_0_0"),
                                    ("1.0", "1_0"), ("1.0.0.0", "1_0_0_0"), ("1.0.0-beta", "1_0_0_beta")):
            with self.subTest(version=bad_version):
                bad = HEADER.replace("1.0.0", bad_version) + FREI.replace("1_0_0", suffix)
                self.assert_failure(preview_library(bad, EMPTY), "library", "program")

    def test_header_export_names_and_pou_only(self):
        cases = {
            "missing header": FREI,
            "not first line": "\n" + SOURCE,
            "BOM": "\ufeff" + SOURCE,
            "prefix whitespace": " " + SOURCE,
            "suffix whitespace": SOURCE.replace("*)\n", "*) \n", 1),
            "internal whitespace": SOURCE.replace("LIBRARY Grund", "LIBRARY  Grund"),
            "header marker case": SOURCE.replace("SENTINEL", "Sentinel"),
            "definition on header line": SOURCE.replace("*)\n", "*) ", 1),
            "no definitions": HEADER + "(* FUNCTION only in a comment *)\n",
            "main statement": SOURCE + "S5.Q0 := TRUE;\n",
            "main VAR": SOURCE + "VAR Top : BOOL; END_VAR\n",
            "named program": SOURCE + "PROGRAM Main\nEND_PROGRAM\n",
            "invalid UTF-8 text": SOURCE + "(* \ud800 *)\n",
            "unexpected footer": SOURCE + "END_FUNCTION\n",
        }
        for export in ("Andere_Frei_V1_0_0", "GrundFrei_V1_0_0", "Grund__V1_0_0",
                       "Grund_Frei_V1_0_1", "Grund_Frei_V1_0_0_Ext", "Grund_Frei"):
            cases[export] = HEADER + FREI.replace("Grund_Frei_V1_0_0", export)
        for label, source in cases.items():
            with self.subTest(case=label):
                self.assert_failure(preview_library(source, EMPTY), "library", "program")

    def test_utf8_source_limit_counts_bytes_and_is_inclusive(self):
        blank = SOURCE + "(**)\n"
        pairs, remainder = divmod(LIMIT - len(blank.encode("utf-8")), 2)
        padding = "é" * pairs + "a" * remainder
        source = blank.replace("(**)", f"(*{padding}*)")
        self.assertEqual(len(source.encode("utf-8")), LIMIT)
        self.assertLess(len(source), LIMIT)
        # Die Quelle passt isoliert gerade noch, das Projekt mit JSON-Rahmen nicht mehr.
        self.assert_failure(preview_library(source, EMPTY), "project", "project")
        self.assert_failure(preview_library(source + " ", EMPTY), "library", "program")
        self.assert_failure(preview_library(source.replace("\n", "\r\n", 1), EMPTY), "library", "program")

    def test_combined_draft_obeys_persisted_v2_project_size_boundary(self):
        draft = {**SYMBOLIC, "program": "(**)\n" + SYMBOLIC["program"]}
        with TemporaryDirectory() as dirname:
            path = Path(dirname) / "project.json"
            save_project(path, build_runtime({**draft, "program": SOURCE + draft["program"]}))
            pairs, remainder = divmod(LIMIT - path.stat().st_size, 2)
            padding = "é" * pairs + "a" * remainder
            fits = {**draft, "program": draft["program"].replace("(**)", f"(*{padding}*)")}
            result = preview_library(SOURCE, fits)
            self.assertEqual(result, success(SOURCE + fits["program"]))
            save_project(path, build_runtime({**fits, "program": result["program"]}))
            self.assertEqual(path.stat().st_size, LIMIT)
            over = {**fits, "program": fits["program"].replace("*)", "a*)", 1)}
            self.assert_failure(preview_library(SOURCE, over), "project", "project")
        self.assert_failure(preview_library(SOURCE, {**EMPTY, "program": " " * LIMIT}),
                            "project", "program")

    def test_closed_dependencies_and_required_named_pins_inside_library(self):
        # Die fehlende Abhängigkeit ist im Entwurf vorhanden, aber nicht in der Bibliothek.
        cases = {
            "dependency in draft only": (HEADER + MERKER, {**DIRECT, "program": FREI + DIRECT["program"]}),
            "wrong function version": (SOURCE.replace("Aktiv := Grund_Frei_V1_0_0(",
                                                     "Aktiv := Grund_Frei_V1_0_1("), EMPTY),
            "missing pin": (SOURCE.replace(", Sperre := Loeschen", ""), EMPTY),
            "unknown pin": (SOURCE.replace("Sperre := Loeschen", "Fremd := Loeschen"), EMPTY),
            "duplicate pin": (SOURCE.replace("Sperre := Loeschen", "start := Loeschen"), EMPTY),
            "caller alias": (SOURCE.replace("Start AND NOT Sperre", "Taste"), SYMBOLIC),
            "physical input": (SOURCE.replace("Start AND NOT Sperre", "S5.I0"), DIRECT),
        }
        for label, (source, draft) in cases.items():
            with self.subTest(case=label):
                self.assert_failure(preview_library(source, draft), "library", "program")

    def test_checks_complete_draft_and_detects_conflicts(self):
        cases = (
            ("missing FB", HEADER + FREI, DIRECT, "program"),
            ("wrong FB version", SOURCE, {**DIRECT, "program": DIRECT["program"].replace("V1_0_0", "V1_0_1")}, "program"),
            ("missing pin", SOURCE, {**DIRECT, "program": DIRECT["program"].replace(", Loeschen := S5.I1", "")}, "program"),
            ("wrong pin", SOURCE, {**DIRECT, "program": DIRECT["program"].replace("Loeschen :=", "Fremd :=")}, "program"),
            ("duplicate address", SOURCE, {**DIRECT, "addresses": [5, 5]}, "addresses"),
            ("bad symbol", SOURCE, {**SYMBOLIC, "symbols": [{**SYMBOLS[0], "port": "X"}, *SYMBOLS[1:]]}, "symbols"),
            ("existing exported name", SOURCE, {**EMPTY, "program": FREI.lower()}, "program"),
            ("local uses exported name", SOURCE, {**EMPTY, "program": "VAR grund_frei_v1_0_0 : BOOL; END_VAR"}, "program"),
            ("duplicate inclusion", SOURCE, {**DIRECT, "program": SOURCE + DIRECT["program"]}, "program"),
        )
        for label, source, draft, field in cases:
            with self.subTest(case=label):
                self.assert_failure(preview_library(source, draft), "project", field)
        self.assert_failure(preview_library(SOURCE + FREI.lower(), EMPTY), "library", "program")

    def test_two_versions_can_coexist_without_rewriting_existing_calls(self):
        old = HEADER + FREI + "S5.Q0 := Grund_Frei_V1_0_0(Start := S5.I0, Sperre := FALSE);\n"
        new = (HEADER + FREI).replace("1.0.0", "1.1.0").replace("_V1_0_0", "_V1_1_0")
        new = new.replace("Start AND NOT Sperre", "NOT Start AND NOT Sperre")
        draft = {**EMPTY, "program": old + "S5.Q1 := Grund_Frei_V1_1_0(Start := S5.I0, Sperre := FALSE);"}
        result = preview_library(new, draft)
        self.assertEqual(result, success(new + draft["program"], version="1.1.0", exports=["GRUND_FREI_V1_1_0"]))
        runtime = build_runtime({**draft, "program": result["program"]})
        runtime.set_mode("RUN")
        self.assertEqual(runtime.scan({5: 0}, now_ns=0), {5: 2})
        self.assertEqual(runtime.scan({5: 1}, now_ns=1), {5: 1})

    def test_diagnostic_positions_refer_to_isolated_source_or_combined_project(self):
        bad = SOURCE.replace("Start AND NOT Sperre", "Start AND ")
        diag = self.assert_failure(preview_library(bad, PLAIN), "library", "program")
        self.assertEqual((diag["line"], diag["column"]), (4, len("Grund_Frei_V1_0_0 := Start AND ") + 1))
        main = "\n(* Größe *) S5.Q0 := ;"
        diag = self.assert_failure(preview_library(SOURCE, {**EMPTY, "program": main}), "project", "program")
        self.assertEqual((diag["line"], diag["column"]), (SOURCE.count("\n") + 2, len(main[1:])))

    def test_function_only_import_is_rejected_by_narrow_profiles(self):
        source = HEADER + FREI
        draft = {**EMPTY, "program": "S5.Q0 := Grund_Frei_V1_0_0(Start := S5.I0, Sperre := FALSE);"}
        result = preview_library(source, draft)
        self.assertEqual(result, success(source + draft["program"], exports=EXPORTS[:1]))
        extended = {**draft, "program": result["program"]}
        bench = "S2.Q0 := S3.I0;"
        mapping = {"S5.I0": "S3.I0", "S5.Q0": "S2.Q0"}
        self.assertEqual(prepare_transfer(PLAIN, mapping)["program"], bench)
        self.assertIs(compile_bench_program(bench)(1), True)
        with self.assertRaises(ValueError):
            compile_bench_program(source + draft["program"].replace("S5.Q0", "S2.Q0").replace("S5.I0", "S3.I0"))
        with self.assertRaises(ValueError):
            inspect_project(extended)
        with self.assertRaises(ValueError):
            prepare_transfer(extended, mapping)
        with TemporaryDirectory() as dirname:
            path = Path(dirname) / "project.json"
            save_project(path, build_runtime(PLAIN))
            self.assertEqual(load_dp_project(path)[0], (5,))
            save_project(path, build_runtime(extended))
            with self.assertRaises(ValueError):
                load_dp_project(path)


class MemoryHandler(Handler):
    def setup(self):
        self.rfile = BytesIO(self.request)
        self.wfile = BytesIO()
        self.connection = Mock()

    def finish(self):
        pass

    def log_message(self, _format, *args):
        pass


class LibraryHTTPTest(LibraryAssertions):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "project.json"
        self.project = {**DIRECT, "program": SOURCE + DIRECT["program"]}
        self.runtime = build_runtime(self.project)
        save_project(self.path, self.runtime)
        self.original = self.path.read_bytes()
        self.runtime.set_input(5, 0, True)
        self.server = SimpleNamespace(server_address=("127.0.0.1", 8080), server_port=8080,
                                      runtime=self.runtime, lock=Lock(), project=self.path)

    def post(self, path, data=None, *, raw=None):
        body = json.dumps(data).encode("utf-8") if raw is None else raw
        head = (f"POST {path} HTTP/1.1\r\nHost: 127.0.0.1:8080\r\n"
                f"Content-Type: application/json\r\nContent-Length: {len(body)}\r\n\r\n")
        handler = MemoryHandler(head.encode("ascii") + body, ("127.0.0.1", 41321), self.server)
        headers, _, response = handler.wfile.getvalue().partition(b"\r\n\r\n")
        self.assertIn(b"Content-Type: application/json", headers)
        return int(headers.split()[1]), json.loads(response)

    def assert_unchanged(self, before):
        self.assertIs(self.server.runtime, self.runtime)
        self.assertEqual(self.runtime.state(), before)
        self.assertEqual(project_of(self.runtime), self.project)
        self.assertEqual(self.path.read_bytes(), self.original)
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])

    def test_pinned_st_after_graphics(self):
        self._legacy_roundtrip(None)

    @unittest.skipUnless(LIBRARY.is_file(), "Optionalen Rust-Kern zuerst lokal bauen.")
    def test_pinned_st_after_graphics_native(self):
        self._legacy_roundtrip(RustScan(force=True))

    def _legacy_roundtrip(self, backend):
        # Dateien und Wortfolgen aus a53a1ce8aa278681bb2d8144e6639a3010dcb5e3
        # (vor dem ersten KOP-Commit). Kein Git-Zugriff im Test.
        cases = (
            ("direkt", "6034acfd2cd5c472f005df76eb196614d3788fbfab1df3ae5fda074200cf042c",
             5, (0, 1, 0, 3, 0, 1, 0, 2, 0, 1), (0, 1, 1, 0, 0, 1, 1, 0, 0, 1)),
            ("symbolisch", "fa0fb10907fa2f23d18a1ead1eaed38166bdae7adda851a030a4b874c74337e9",
             9, (0, 4, 0, 12, 0, 4, 0, 8, 0, 4), (0, 2, 2, 0, 0, 2, 2, 0, 0, 2)),
        )
        self.server.rust_backend = backend
        for graphic in ("kontaktplan", "funktionsplan", "schrittkette"):
            graph = project_of(load_project(ROOT / "examples" / f"{graphic}.json"))
            for name, digest, address, inputs, outputs in cases:
                with self.subTest(graphic=graphic, file=name):
                    raw = (ROOT / "examples" / f"bibliothek-{name}.json").read_bytes()
                    self.assertEqual(sha256(raw).hexdigest(), digest)
                    original = json.loads(raw)
                    draft = {key: value for key, value in original.items() if key != "version"}
                    current = project_of(self.server.runtime)
                    code, state = self.post("/api/project", {**graph, "expected": current})
                    self.assertEqual(code, 200, state)
                    old_epoch = state["run_epoch"]
                    self.assertEqual(self.post("/api/mode", {"mode": "RUN", "expected": graph,
                                                             "run_epoch": old_epoch})[0], 200)
                    self.server.runtime.scan({5: 1}, now_ns=0)
                    change = {"symbols": [], **draft, "expected": graph}
                    before = self.path.read_bytes()
                    self.assertEqual(self.post("/api/project", change)[0], 400)
                    self.assertEqual(self.path.read_bytes(), before)
                    self.assertEqual(self.post("/api/mode", {"mode": "STOP"})[0], 200)
                    code, state = self.post("/api/project", change)
                    self.assertEqual(code, 200, state)
                    self.assertEqual(state["mode"], "STOP")
                    self.assertTrue({"graph", "sfc", "observation"}.isdisjoint(state))
                    self.assertEqual(project_of(self.server.runtime), draft)
                    self.assertEqual(json.loads(self.path.read_bytes()), original)
                    start = {"mode": "RUN", "expected": draft, "run_epoch": old_epoch}
                    self.assertEqual(self.post("/api/mode", start)[0], 409)
                    self.assertEqual(self.post("/api/mode", {**start, "run_epoch": state["run_epoch"]})[0], 200)
                    self._assert_legacy_trace(address, inputs, outputs, backend)
                    restored = load_project(self.path)
                    self.assertEqual(project_of(restored), draft)
                    self.assertEqual(restored.station_words(), ((address, 0, 0),))
                    self.assertEqual(restored.mode, "STOP")
                    self.assertFalse(restored.state()["locals"]["SPEICHER.AKTIV"])
                    if backend:
                        self.assertTrue(restored.enable_rust_scan(backend))
                    self.server.runtime = restored
                    restored.set_mode("RUN")
                    self._assert_legacy_trace(address, inputs, outputs, backend)

    def _assert_legacy_trace(self, address, inputs, outputs, backend):
        core = self.server.runtime
        self.assertEqual(core._native_scan is not None, backend is not None)
        for i, word in enumerate(inputs):
            self.assertEqual(core.scan({address: word}, now_ns=i*1_000_000), {address: outputs[i]})
            self.assertIs(core.state()["locals"]["SPEICHER.AKTIV"], bool(outputs[i]))
        self.assertEqual(self.post("/api/mode", {"mode": "STOP"})[0], 200)
        self.assertEqual(core.station_words(), ((address, inputs[-1], 0),))
        self.assertFalse(core.state()["locals"]["SPEICHER.AKTIV"])
        core.set_mode("RUN")
        self.assertEqual(core.scan({address: 0}, now_ns=20_000_000), {address: 0})
        core.set_mode("STOP")

    def test_preview_in_stop_and_run_validates_without_file_or_runtime_effects(self):
        request = {"source": SOURCE, "project": SYMBOLIC}
        for mode in ("STOP", "RUN"):
            with self.subTest(mode=mode):
                self.runtime.set_mode(mode)
                self.runtime.tick()
                before = self.runtime.state()
                forbidden = AssertionError("Bibliotheksvorschau darf nicht auf Dateien zugreifen")
                with (patch("builtins.open", side_effect=forbidden) as builtin_open,
                      patch("io.open", side_effect=forbidden) as io_open,
                      patch("os.open", side_effect=forbidden) as os_open,
                      patch.object(Path, "stat", side_effect=forbidden) as stat,
                      patch("server.save_project", side_effect=forbidden) as save):
                    self.assertEqual(self.post("/api/library-preview", request),
                                     (200, success(SOURCE + SYMBOLIC["program"])))
                    self.assertIs(self.server.runtime, self.runtime)
                    self.assertEqual(self.runtime.state(), before)
                    for data, scope, field in (
                        ({**request, "source": SOURCE + "VAR MainFlag : BOOL; END_VAR"}, "library", "program"),
                        ({**request, "source": SOURCE + "(* \ud800 *)"}, "library", "program"),
                        ({**request, "project": {**SYMBOLIC, "addresses": [9, 9]}}, "project", "addresses"),
                        ({**request, "project": {**SYMBOLIC, "program": "Lampe := ;"}}, "project", "program"),
                    ):
                        status, result = self.post("/api/library-preview", data)
                        self.assertEqual(status, 200, result)
                        self.assert_failure(result, scope, field)
                        self.assertIs(self.server.runtime, self.runtime)
                        self.assertEqual(self.runtime.state(), before)
                    for spy in (builtin_open, io_open, os_open, stat, save):
                        spy.assert_not_called()
                self.assert_unchanged(before)

    def test_library_preview_rejects_malformed_http_payloads(self):
        before = self.runtime.state()
        request = {"source": SOURCE, "project": PLAIN}
        invalid = ([], None, {"project": PLAIN}, {"source": SOURCE},
                   {**request, "extra": True}, {**request, "source": 42}, {**request, "project": []},
                   {**request, "project": {"addresses": [5]}},
                   {**request, "project": {**PLAIN, "version": 1}})
        for data in invalid:
            with self.subTest(data=data):
                status, result = self.post("/api/library-preview", data)
                self.assertEqual(status, 400, result)
                self.assertTrue(result["error"])
        for raw in (b'{"source":', b'{"source":"\xff","project":{"addresses":[5],"program":""}}',
                    b'{"source":"","source":"","project":{"addresses":[5],"program":""}}'):
            with self.subTest(raw=raw):
                status, result = self.post("/api/library-preview", raw=raw)
                self.assertEqual(status, 400, result)
                self.assertTrue(result["error"])
        self.assert_unchanged(before)

    def test_direct_save_rejects_bad_type_version_and_pin_without_adopting_draft(self):
        before = self.runtime.state()
        for label, program in (
            ("missing versioned type", HEADER + FREI + DIRECT["program"]),
            ("wrong version", SOURCE + DIRECT["program"].replace("V1_0_0", "V1_0_1")),
            ("wrong pin", SOURCE + DIRECT["program"].replace("Loeschen :=", "Fremd :=")),
        ):
            with self.subTest(case=label), patch("server.save_project", wraps=save_project) as save:
                candidate = {**DIRECT, "program": program}
                status, validation = self.post("/api/validate", candidate)
                self.assertEqual(status, 200, validation)
                self.assertIs(validation["valid"], False)
                diagnostic, = validation["diagnostics"]
                self.assertEqual(diagnostic["field"], "program")
                self.assertTrue(diagnostic["message"].strip())
                for path, data in (("/api/project", candidate), ("/api/program", {"program": program})):
                    with self.subTest(path=path):
                        status, error = self.post(path, {**data, "expected": self.project})
                        self.assertEqual(status, 400, error)
                        self.assertIn(diagnostic["message"], error["error"])
                        save.assert_not_called()
                        self.assert_unchanged(before)


if __name__ == "__main__":
    unittest.main()
