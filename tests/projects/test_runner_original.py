"""Offline-Erzeugung einer Runner-Map aus getrennten Originaldateien."""

from hashlib import sha256
import json
from pathlib import Path
import stat
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import runner_preview


EXAMPLES = Path(__file__).resolve().parents[2] / "examples"


def encoded(value):
    return json.dumps(value, ensure_ascii=False).encode("utf-8")


class RunnerOriginalTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.directory = self.root / "privater Export"
        self.directory.mkdir(mode=0o700)
        self.directory.chmod(0o700)
        self.target = self.directory / "runner.map.json"
        self.project = self.root / "original.json"
        self.plan = self.root / "bus.json"
        self.links = self.root / "links.json"
        self.reference = (EXAMPLES / "et200l-runner.map.json").read_bytes()
        self.map_doc = json.loads(self.reference)
        self.sources = {
            self.project: (EXAMPLES / "symbolik.json").read_bytes(),
            self.plan: (EXAMPLES / "et200l-runner.bus.json").read_bytes(),
            self.links: (EXAMPLES / "et200l-runner.links.json").read_bytes(),
        }
        for path, raw in self.sources.items():
            path.write_bytes(raw)
        self.expected_sha = sha256(self.sources[self.project]).hexdigest()

    def export(self, expected_sha=None, *, directory=None):
        return runner_preview.from_original(
            self.project, self.expected_sha if expected_sha is None else expected_sha,
            self.plan, self.links, self.directory if directory is None else directory,
        )

    def assert_rejected_source(self, path, raw):
        path.write_bytes(raw)
        try:
            # Geänderte Projektdateien mit ihrem eigenen Hash prüfen, nicht am Sollhash scheitern lassen.
            expected_sha = sha256(raw).hexdigest() if path == self.project else self.expected_sha
            with self.assertRaises(ValueError):
                self.export(expected_sha)
            self.assertEqual(list(self.directory.iterdir()), [])
        finally:
            path.write_bytes(self.sources[path])

    def test_examples_round_trip_and_exact_export_hash(self):
        self.assertEqual(json.loads(self.sources[self.plan]), self.map_doc["plan"])
        report, map_sha = self.export()
        raw = self.target.read_bytes()
        self.assertEqual(report, runner_preview.preview(self.reference))
        self.assertEqual(runner_preview.preview(raw), report)
        self.assertEqual(json.loads(raw), self.map_doc)
        self.assertEqual(map_sha, sha256(raw).hexdigest())
        self.assertRegex(map_sha, r"\A[0-9a-f]{64}\Z")
        self.assertEqual(stat.S_IMODE(self.target.stat().st_mode), 0o600)
        self.assertEqual(list(self.directory.iterdir()), [self.target])
        for path, original in self.sources.items():
            self.assertEqual(path.read_bytes(), original)

    def test_sha_must_match_exact_original_bytes_and_use_lowercase_hex(self):
        for invalid in ("", self.expected_sha[:-1], self.expected_sha.upper(),
                        self.expected_sha + "\n", "g" * 64, "0" * 64):
            with self.subTest(expected_sha=invalid), self.assertRaises(ValueError):
                self.export(invalid)
            self.assertEqual(list(self.directory.iterdir()), [])
        self.project.write_bytes(self.sources[self.project] + b"\n")
        with self.assertRaises(ValueError):
            self.export()
        self.assertEqual(list(self.directory.iterdir()), [])
        report, _ = self.export(sha256(self.project.read_bytes()).hexdigest())
        self.assertEqual(report, runner_preview.preview(self.reference))

    def test_rejects_old_projects_incompatible_plan_and_stateful_st(self):
        plan = self.map_doc["plan"]
        cases = (
            ("V1-ST", self.project, encoded(dict(version=1, addresses=[5], program="S5.Q0 := S5.I0;"))),
            ("KOP", self.project, (EXAMPLES / "kontaktplan.json").read_bytes()),
            ("TON", self.project, (EXAMPLES / "einschaltzeit.json").read_bytes()),
            ("plan V1", self.plan, encoded({**plan, "version": 1})),
            ("wrong master", self.plan, encoded({**plan, "master": 3})),
        )
        for label, path, raw in cases:
            with self.subTest(case=label):
                self.assert_rejected_source(path, raw)

    def test_rejects_duplicate_json_keys_in_all_three_inputs(self):
        for path, key in ((self.project, b'"version": 2'), (self.plan, b'"master": 2'),
                          (self.links, b'"bit": 3')):
            with self.subTest(input=path.name):
                raw = self.sources[path]
                self.assertIn(key, raw)
                self.assert_rejected_source(path, raw.replace(key, key + b", " + key, 1))

    def test_rejects_invalid_bindings(self):
        start, lamp = self.map_doc["links"]
        cases = {
            "not a list": {"links": [start, lamp]},
            "missing input": [lamp],
            "missing output": [start],
            "duplicate symbol at another target": [start, lamp, {**start, "bit": 4}],
            "unknown station": [{**start, "stationId": 99}, lamp],
            "wrong direction": [{**start, "port": "Q"}, lamp],
            "wrong symbol spelling": [{**start, "symbol": "start"}, lamp],
            "out of range": [{**start, "bit": 16}, lamp],
        }
        for label, bindings in cases.items():
            with self.subTest(case=label):
                self.assert_rejected_source(self.links, encoded(bindings))

    def test_requires_existing_private_directory(self):
        missing = self.root / "missing"
        with self.assertRaises((ValueError, OSError)):
            self.export(directory=missing)
        self.assertFalse(missing.exists())
        self.directory.chmod(0o750)
        with self.assertRaises((ValueError, OSError)):
            self.export()
        self.assertEqual(list(self.directory.iterdir()), [])

    def compare(self, raw, **kwargs):
        return runner_preview.compare_original(
            raw, self.project, self.expected_sha, self.plan, self.links, **kwargs)

    def test_comparison_preserves_all_parts_not_just_compiled_target(self):
        with patch("project_versions._export_new", side_effect=AssertionError("Kein Export")):
            for change, expected in (
                ("format", (True, True, True, True)),
                ("space", (False, True, True, True)),
                ("logic", (False, True, True, False)),
                ("station-id", (True, False, False, True)),
                ("unused-id", (True, False, True, True)),
                ("station-order", (True, False, True, False)),
                ("link-order", (True, True, False, True)),
                ("output", (True, True, False, False)),
            ):
                with self.subTest(change=change):
                    doc = json.loads(self.reference)
                    stations = doc["plan"]["stations"]
                    if change == "space":
                        doc["project"]["program"] += " "
                    elif change == "logic":
                        doc["project"]["program"] = "Lampe := NOT Start;"
                    elif change == "station-id":
                        stations[1]["id"] = 42
                        for link in doc["links"]:
                            link["stationId"] = 42
                    elif change == "unused-id":
                        stations[0]["id"] = 42
                    elif change == "station-order":
                        stations.reverse()
                    elif change == "link-order":
                        doc["links"].reverse()
                    elif change == "output":
                        doc["links"][1]["bit"] = 15
                    raw = json.dumps(doc, sort_keys=True).encode()
                    self.assertEqual(self.compare(raw), expected)
        self.assertEqual(list(self.directory.iterdir()), [])

    def test_comparison_checks_both_maps_and_installed_target(self):
        limit = runner_preview.MAX_MAP_BYTES
        self.assertTrue(all(self.compare(self.reference.ljust(limit, b" "))))
        for raw in (self.reference.ljust(limit + 1, b" "), self.reference.replace(b'"bit": 3', b'"bit": 3.0'),
                    self.reference.replace(b'"master": 2', b'"master": 2, "master": 2')):
            with self.assertRaises(ValueError):
                self.compare(raw)
        with self.assertRaisesRegex(ValueError, "V1-Ziel"):
            self.compare(self.reference, installed_target=b"{}")
        self.links.write_bytes(b"[]")
        with self.assertRaisesRegex(ValueError, "Zuordnung.*fehlt"):
            self.compare(self.reference)
        self.assertEqual(list(self.directory.iterdir()), [])

    def test_refuses_directory_replaced_after_preview(self):
        original = self.root / "vorher"
        preview = runner_preview.preview

        def replace(raw):
            report = preview(raw)
            self.directory.rename(original)
            self.directory.mkdir(mode=0o700)
            return report

        with patch.object(runner_preview, "preview", replace):
            with self.assertRaisesRegex(ValueError, "Zielordner.*ausgetauscht"):
                self.export()
        for directory in (original, self.directory):
            self.assertEqual(list(directory.iterdir()), [])

    def test_existing_destination_is_not_replaced(self):
        for symlink in (False, True):
            with self.subTest(symlink=symlink):
                if symlink:
                    self.target.symlink_to(self.project)
                else:
                    self.target.write_bytes(b"bereits vorhanden\n")
                before = self.target.read_bytes()
                with self.assertRaises((ValueError, OSError)):
                    self.export()
                self.assertEqual(self.target.is_symlink(), symlink)
                self.assertEqual(self.target.read_bytes(), before)
                self.assertEqual(list(self.directory.iterdir()), [self.target])
                self.target.unlink()
