import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from project_store import build_runtime, load_project, project_of, save_project


class ProjectFiles(unittest.TestCase):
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
            with patch("project_store.os.replace", side_effect=OSError("disk")):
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
