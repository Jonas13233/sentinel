import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from sentinel.projects.project_store import MAX_FILE_BYTES, build_runtime, decode_project, load_project, project_of, save_project
from runtime import Runtime, ValidationError


class ProjectFiles(unittest.TestCase):
    def test_decode_and_load_accept_exact_byte_limit(self):
        raw = b'{\r\n  "program": "S9.Q15 := S5.I0;",\r\n  "addresses": [5, 9], "version": 1\r\n}\r\n'
        raw = raw.ljust(MAX_FILE_BYTES, b" ")
        expected = {"addresses": [5, 9], "program": "S9.Q15 := S5.I0;"}
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "p.json"
            path.write_bytes(raw)
            self.assertEqual(project_of(decode_project(raw)), expected)
            self.assertEqual(project_of(load_project(path)), expected)
            self.assertEqual(path.read_bytes(), raw)

    def test_decode_and_load_report_same_validation_errors(self):
        cases = (
            (b"", json.JSONDecodeError, "Expecting value"),
            (b"\xff", UnicodeDecodeError, "invalid start byte"),
            (b"\xff" + b" " * MAX_FILE_BYTES, ValueError, "Projektdatei zu groß."),
            (b'{"version":true}', ValueError, "Unbekannte Projektversion."),
            (b'{"version":2,"program":"","addresses":[5],"symbols":[]}', ValueError,
             "Projektversion 2 benötigt addresses, program und nichtleere symbols."),
            (b'{"version":5,"graph":{"language":"SFC","language":"SFC"}}', ValidationError,
             "SFC-Graph: Doppelter JSON-Schlüssel (language)."),
        )
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "p.json"
            for raw, error, message in cases:
                with self.subTest(error=error, message=message):
                    path.write_bytes(raw)
                    with self.assertRaises(error) as direct:
                        decode_project(raw)
                    with self.assertRaises(error) as loaded:
                        load_project(path)
                    self.assertIs(type(direct.exception), error)
                    self.assertIs(type(loaded.exception), error)
                    self.assertIn(message, str(direct.exception))
                    self.assertEqual(str(loaded.exception), str(direct.exception))

    def test_graph_loading_does_not_compile_demo_st(self):
        examples = Path(__file__).resolve().parents[2] / "examples"
        with patch.object(Runtime, "set_program", side_effect=AssertionError):
            for name in ("kontaktplan", "funktionsplan", "schrittkette"):
                raw = (examples / (name + ".json")).read_bytes()
                runtime = decode_project(raw)
                self.assertEqual((runtime.mode, runtime.stop_generation), ("STOP", 0))
                self.assertTrue(runtime.confirms_words(scans=0))
                self.assertEqual({"version": json.loads(raw)["version"], **project_of(runtime)}, json.loads(raw))
        self.assertEqual(Runtime([5]).program_text, "S5.Q0 := S5.I0;")

    def test_load_falls_back_to_demo_only_without_existing_path(self):
        demo = project_of(Runtime())
        with tempfile.TemporaryDirectory() as tmp:
            missing = Path(tmp) / "missing.json"
            for path in (None, "", missing):
                with self.subTest(path=path):
                    self.assertEqual(project_of(load_project(path)), demo)

    def test_roundtrip_starts_stopped_with_zero_inputs_outputs(self):
        project = {"addresses": [5, 9], "program": "S9.Q15 := S5.I0;"}
        r = build_runtime(project)
        r.set_input(5, 0, True)
        r.set_mode("RUN")
        r.tick()
        self.assertEqual(r.state()["stations"][-1]["outputs"], 1 << 15)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "p.json"
            save_project(path, r)
            self.assertEqual(json.loads(path.read_text()), {"version": 1, **project})
            after = load_project(path)
            self.assertEqual(project_of(after), project)
            self.assertEqual(after.state()["mode"], "STOP")
            self.assertTrue(all(not s["inputs"] and not s["outputs"] for s in after.state()["stations"]))
            before = path.read_bytes()
            with patch("sentinel.projects.project_store.os.replace", side_effect=OSError("disk")):
                with self.assertRaises(OSError):
                    save_project(path, build_runtime({"addresses": [6], "program": ""}))
            self.assertEqual(path.read_bytes(), before)
            self.assertEqual(list(path.parent.iterdir()), [path])

    def test_bad_project_never_runs(self):
        for project in ({"addresses": [5, 5], "program": ""},
                        {"addresses": [2], "program": ""},
                        {"addresses": [5], "program": "S6.Q0 := TRUE;"},
                        {"addresses": [True], "program": ""}):
            with self.subTest(project=project), self.assertRaises(ValueError):
                build_runtime(project)
