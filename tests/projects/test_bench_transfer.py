"""Vertrag der Prüfstandsvorschau, ohne Sockets, Serverprozess oder Hardware."""

from copy import deepcopy
import json
from threading import Lock
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from sentinel.projects.bench_transfer import inspect_project, prepare_transfer
from sentinel.projects.project_store import MAX_FILE_BYTES, build_runtime, project_of
from runtime import compile_bench_program
from tests.services.test_engineering import MemoryHandler


V1 = {"addresses": [9, 7, 5], "program": "S5.Q9 := S7.I3 AND NOT S7.I12;"}
V1_CHANNELS = [
    {"source": "S5.Q9", "name": None},
    {"source": "S7.I3", "name": None},
    {"source": "S7.I12", "name": None},
]
# Absichtlich weder in Projekt- noch in Bitreihenfolge zugeordnet.
V1_MAPPING = {"S7.I12": "S3.I0", "S7.I3": "S3.I1", "S5.Q9": "S2.Q0"}
V2 = {
    "addresses": [31, 17, 9],
    "program": ("(* S17.I5 ist nur ein Kommentar. *)\n"
                "rELAY := nOt (startBUTTON AND S31.I15) XOR (sTaRtBuTtOn AND NOT S031.I15);"),
    "symbols": [
        {"name": "FeedbackContact", "address": 31, "port": "I", "bit": 15},
        {"name": "UnusedInput", "address": 17, "port": "I", "bit": 5},
        {"name": "StartButton", "address": 17, "port": "I", "bit": 4},
        {"name": "UnusedOutput", "address": 9, "port": "Q", "bit": 2},
        {"name": "Relay", "address": 9, "port": "Q", "bit": 14},
    ],
}
V2_CHANNELS = [
    {"source": "S9.Q14", "name": "Relay"},
    {"source": "S17.I4", "name": "StartButton"},
    {"source": "S31.I15", "name": "FeedbackContact"},
]
V2_MAPPING = {"S17.I4": "S3.I0", "S31.I15": "S3.I1", "S9.Q14": "S2.Q0"}

SAMPLES = ((False, False), (True, False), (False, True), (True, True))
UNSUPPORTED = (
    ("(* keine Zuweisung *)", "Genau eine zustandslose Ausgangszuweisung erforderlich"),
    ("S5.Q9 := S7.I3; S5.Q9 := FALSE;", "Genau eine zustandslose Ausgangszuweisung erforderlich"),
    ("VAR Scratch : BOOL; END_VAR S5.Q9 := S7.I3;",
     "VAR und Funktionsbausteine sind bei der Übertragung nicht erlaubt"),
    ("VAR Edge : R_TRIG; END_VAR Edge(CLK := S7.I3); S5.Q9 := Edge.Q;",
     "VAR und Funktionsbausteine sind bei der Übertragung nicht erlaubt"),
    ("S5.Q9 := S7.I3 AND S7.I12 OR (FALSE AND S9.I0);", "höchstens zwei verwendete Eingänge"),
)


def mapped(channels, mapping):
    return [{**channel, "target": mapping[channel["source"]]} for channel in channels]


def truth_rows(commands):
    return [dict(switch=switch, feedback=feedback, command=command)
            for (switch, feedback), command in zip(SAMPLES, commands)]


class BenchTransferTest(unittest.TestCase):
    def assert_preview(self, preview, channels, commands):
        self.assertEqual(set(preview), {"program", "channels", "truth", "starts_on"})
        self.assertEqual(preview["channels"], channels)
        self.assertEqual(preview["truth"], truth_rows(commands))
        self.assertIs(preview["starts_on"], commands[0])
        evaluate = compile_bench_program(preview["program"])
        for sample, (row, command) in enumerate(zip(preview["truth"], commands)):
            with self.subTest(sample=sample):
                self.assertIs(row["switch"], SAMPLES[sample][0])
                self.assertIs(row["feedback"], SAMPLES[sample][1])
                self.assertIs(row["command"], command)
                self.assertIs(evaluate(sample), command)

    def test_v1_v2_used_physical_channels_and_explicit_mapping(self):
        for project, channels, mapping, commands in (
            (V1, V1_CHANNELS, V1_MAPPING, (False, False, True, False)),
            (V2, V2_CHANNELS, V2_MAPPING, (True, False, True, False)),
        ):
            with self.subTest(version=2 if "symbols" in project else 1):
                draft, assignments = deepcopy(project), dict(mapping)
                self.assertEqual(inspect_project(draft), channels)
                self.assert_preview(prepare_transfer(draft, assignments), mapped(channels, mapping), commands)
                self.assertEqual(draft, project)
                self.assertEqual(assignments, mapping)

    def test_operator_precedence_grouping_and_negation(self):
        mapping = {"S5.Q9": "S2.Q0", "S7.I3": "S3.I0", "S7.I12": "S3.I1"}
        for expression, commands in (
            ("S7.I3 OR S7.I12 AND FALSE", (False, True, False, True)),
            ("(S7.I3 OR S7.I12) AND FALSE", (False, False, False, False)),
            ("S7.I3 AND (S7.I12 OR TRUE)", (False, True, False, True)),
            ("S7.I3 OR TRUE XOR S7.I12", (True, True, False, True)),
            ("S7.I3 XOR TRUE AND S7.I12", (False, True, True, False)),
            ("NOT (S7.I3 OR S7.I12)", (True, False, False, False)),
            ("NOT NOT S7.I3 AND S7.I12", (False, False, False, True)),
        ):
            with self.subTest(expression=expression):
                draft = {**V1, "program": f"S5.Q9 := {expression};"}
                self.assert_preview(prepare_transfer(draft, mapping), mapped(V1_CHANNELS, mapping), commands)

    def test_zero_and_one_used_inputs_still_give_four_rows_and_starts_on(self):
        for expression, channels, mapping, commands in (
            ("TRUE", V1_CHANNELS[:1], {"S5.Q9": "S2.Q0"}, (True,) * 4),
            ("FALSE", V1_CHANNELS[:1], {"S5.Q9": "S2.Q0"}, (False,) * 4),
            ("NOT S7.I3", V1_CHANNELS[:2], {"S5.Q9": "S2.Q0", "S7.I3": "S3.I1"},
             (True, True, False, False)),
        ):
            with self.subTest(expression=expression):
                draft = {**V1, "program": f"S5.Q9 := {expression};"}
                self.assertEqual(inspect_project(draft), channels)
                self.assert_preview(prepare_transfer(draft, mapping), mapped(channels, mapping), commands)

    def test_mapping_requires_all_and_only_used_physical_channels(self):
        for mapping in (
            None,
            list(V2_MAPPING.items()),
            {"S9.Q14": "S2.Q0", "S17.I4": "S3.I0"},
            {**V2_MAPPING, "S17.I5": "S3.I0"},
            {"Relay": "S2.Q0", "StartButton": "S3.I0", "FeedbackContact": "S3.I1"},
        ):
            with self.subTest(mapping=mapping), self.assertRaisesRegex(ValueError, "genau alle verwendeten"):
                prepare_transfer(V2, mapping)

    def test_mapping_rejects_wrong_direction_unwired_targets_and_duplicates(self):
        for source, target in (
            ("S17.I4", "S2.Q0"),
            ("S9.Q14", "S3.I0"),
            ("S9.Q14", "S2.Q1"),
            ("S17.I4", "S3.I2"),
            ("S17.I4", "S4.I0"),
            ("S17.I4", ["S3.I0"]),
        ):
            with self.subTest(source=source, target=target):
                with self.assertRaisesRegex(ValueError, "Ungültiges Prüfstandsziel"):
                    prepare_transfer(V2, {**V2_MAPPING, source: target})
        with self.assertRaisesRegex(ValueError, "mehrfach belegt"):
            prepare_transfer(V2, {**V2_MAPPING, "S31.I15": "S3.I0"})

    def test_rejects_projects_outside_stateless_single_assignment_profile(self):
        for text, message in UNSUPPORTED:
            with self.subTest(text=text):
                draft = {**V1, "program": text}
                build_runtime(draft)  # Gültiger Simulatorentwurf, aber nicht transferierbar.
                with self.assertRaisesRegex(ValueError, message):
                    inspect_project(draft)
                with self.assertRaisesRegex(ValueError, message):
                    prepare_transfer(draft, V1_MAPPING)

    def test_parser_and_saved_project_size_limits(self):
        base = {**V1, "program": V1["program"] + "(**)"}
        overhead = len((json.dumps({"version": 1, **base}, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))
        pairs, padding = divmod(MAX_FILE_BYTES - overhead, 2)
        comment = "é" * pairs + "a" * padding
        self.assert_preview(prepare_transfer({**V1, "program": V1["program"] + f"(*{comment}*)"}, V1_MAPPING),
                            mapped(V1_CHANNELS, V1_MAPPING), (False, False, True, False))
        for text, message in (
            (" " * 65537, "Programm zu lang"),
            ("S5.Q9 := " + "(" * 33 + "S7.I3" + ")" * 33 + ";", "zu tief verschachtelt"),
            ("S5.Q9 := " + " OR ".join(["S7.I3"] * 129) + ";", "Ausdruck zu komplex"),
            (V1["program"] + f"(*{comment}a*)", "Projektdatei überschreitet 64 KiB"),
        ):
            with self.subTest(limit=message):
                with self.assertRaisesRegex(ValueError, message):
                    inspect_project({**V1, "program": text})
                with self.assertRaisesRegex(ValueError, message):
                    prepare_transfer({**V1, "program": text}, V1_MAPPING)


class BenchPreviewHTTPTest(unittest.TestCase):
    def setUp(self):
        live = build_runtime({"addresses": [4], "program": (
            "VAR Flag : BOOL; END_VAR Flag := S4.I2; S4.Q5 := Flag;"
        )})
        self.server = SimpleNamespace(server_address=("192.0.2.1", 8080), server_port=8080,
                                      runtime=live, lock=Lock(), project=object())

    def _post(self, payload=None, *, raw=None, headers=None, path="/api/bench-preview", handler_class=MemoryHandler):
        body = json.dumps(payload).encode("utf-8") if raw is None else raw
        fields = {"Host": "192.0.2.1:8080", "Content-Type": "application/json",
                  "Content-Length": str(len(body)), **(headers or {})}
        head = f"POST {path} HTTP/1.1\r\n" + "".join(f"{k}: {v}\r\n" for k, v in fields.items())
        return handler_class(head.encode("ascii") + b"\r\n" + body, ("192.0.2.2", 10000), self.server)

    def post(self, *args, **kwargs):
        handler = self._post(*args, **kwargs)
        head, _, response = handler.wfile.getvalue().partition(b"\r\n\r\n")
        return int(head.split()[1]), json.loads(response)

    def assert_bad_post(self, message, *args, **kwargs):
        status, response = self.post(*args, **kwargs)
        self.assertEqual(status, 400, response)
        self.assertEqual(set(response), {"error"})
        self.assertIsInstance(response["error"], str)
        self.assertTrue(response["error"])
        if message is not None:
            self.assertIn(message, response["error"])

    def test_inspection_and_transfer_in_stop_and_run_are_read_only(self):
        runtime, path = self.server.runtime, self.server.project
        wire_program = "S2.Q0 := S3.I1 AND NOT S3.I0;"
        with patch("server.save_project") as save:
            for mode in ("STOP", "RUN"):
                with self.subTest(mode=mode):
                    runtime.set_mode(mode)
                    outputs = runtime.scan({4: 4}, now_ns=123)
                    self.assertEqual(outputs, {4: 32 if mode == "RUN" else 0})
                    before, generation = runtime.state(), runtime.stop_generation
                    self.assertEqual(self.post({"project": V1}), (200, {"channels": V1_CHANNELS}))
                    self.assertEqual(self.post({"project": V1, "mapping": V1_MAPPING}), (200, {
                        "program": wire_program, "channels": mapped(V1_CHANNELS, V1_MAPPING),
                        "truth": truth_rows((False, False, True, False)), "starts_on": False,
                    }))
                    self.assertEqual(self.post({"project": V2}), (200, {"channels": V2_CHANNELS}))
                    status, result = self.post({"project": V2, "mapping": V2_MAPPING})
                    self.assertEqual(status, 200, result)
                    self.assertEqual(result["channels"], mapped(V2_CHANNELS, V2_MAPPING))
                    self.assertEqual(result["truth"], truth_rows((True, False, True, False)))
                    self.assertIs(result["starts_on"], True)
                    self.assert_bad_post("Ungültiges Prüfstandsziel", {
                        "project": V1, "mapping": {**V1_MAPPING, "S5.Q9": "S2.Q1"},
                    })
                    self.assertIs(self.server.runtime, runtime)
                    self.assertIs(self.server.project, path)
                    self.assertEqual(runtime.state(), before)
                    self.assertEqual(runtime.stop_generation, generation)
            save.assert_not_called()

    def test_preview_write_failure_does_not_send_a_second_response(self):
        for error in (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, TimeoutError, OSError):
            for write_number in (1, 2):
                with self.subTest(error=error.__name__, write_number=write_number):
                    # Fail once (headers or body), then permit any attempted retry.
                    write = Mock(side_effect=[None] * (write_number - 1) + [error(), None, None])

                    class FailingWriterHandler(MemoryHandler):
                        protocol_version = "HTTP/1.1"

                        def setup(self):
                            super().setup()
                            self.wfile = SimpleNamespace(write=write, flush=lambda: None)

                        def do_POST(self):
                            self.closed_before_write = self.close_connection
                            super().do_POST()
                            self.closed_after_write = self.close_connection

                    handler = self._post({"project": V1}, handler_class=FailingWriterHandler)
                    self.assertFalse(handler.closed_before_write)
                    self.assertTrue(handler.closed_after_write)
                    self.assertEqual(write.call_count, write_number, write.call_args_list)
                    self.assertTrue(write.call_args_list[0].args[0].startswith(b"HTTP/1.1 200 "))

    def test_project_save_failure_still_returns_503(self):
        runtime = self.server.runtime
        for error in (PermissionError, TimeoutError):
            with self.subTest(error=error.__name__):
                with patch("server.save_project", side_effect=error) as save:
                    status, response = self.post({"program": "S4.Q5 := S4.I2;", "expected": project_of(runtime)},
                                                 path="/api/program")
                save.assert_called_once()
                self.assertEqual((status, response), (503, {"error": "Projekt konnte nicht gespeichert werden."}))
                self.assertIs(self.server.runtime, runtime)

    def test_body_read_timeout_is_not_reported_as_save_failure(self):
        class ReadTimeoutHandler(MemoryHandler):
            def setup(self):
                super().setup()
                self.rfile = SimpleNamespace(readline=self.rfile.readline, read=Mock(side_effect=TimeoutError))

        runtime = self.server.runtime
        with patch("server.save_project") as save:
            self.assert_bad_post("Zeitüberschreitung beim Lesen der Anfrage",
                                 {"program": "S4.Q5 := S4.I2;", "expected": project_of(runtime)},
                                 path="/api/program", handler_class=ReadTimeoutHandler)
        save.assert_not_called()
        self.assertIs(self.server.runtime, runtime)

    def test_rejects_duplicate_json_keys_at_every_object_level(self):
        project = json.dumps(V1, separators=(",", ":")).encode("ascii")
        mapping = json.dumps(V1_MAPPING, separators=(",", ":")).encode("ascii")
        for raw in (
            b'{"project":' + project + b',"project":' + project + b'}',
            b'{"project":' + project[:-1] + b',"program":"S5.Q9 := TRUE;"}}',
            b'{"project":' + project + b',"mapping":' + mapping[:-1] + b',"S7\\u002eI3":"S3.I1"}}',
            b'{"project":' + json.dumps(V2).replace('"bit": 15', '"bit": 15, "bit": 15').encode("ascii") + b'}',
        ):
            with self.subTest(raw=raw):
                self.assert_bad_post("Doppelter JSON-Schlüssel", raw=raw)

    def test_rejects_bad_envelopes_and_unsupported_projects(self):
        for payload in ([], {"mapping": V1_MAPPING}, {"project": V1, "extra": True}):
            with self.subTest(payload=payload):
                self.assert_bad_post("benötigt project und optional mapping", payload)
        self.assert_bad_post("genau alle verwendeten", {"project": V1, "mapping": None})
        for text, message in UNSUPPORTED:
            with self.subTest(text=text):
                self.assert_bad_post(message, {"project": {**V1, "program": text}})

    def test_checks_http_size_and_complete_json_body(self):
        valid = json.dumps({"project": V1}).encode("ascii")
        limit = 1024 * 1024
        at_limit = valid.ljust(limit, b" ")
        self.assertEqual(self.post(raw=at_limit), (200, {"channels": V1_CHANNELS}))
        self.assert_bad_post("Ungültige Anfragegröße", raw=at_limit + b" ")
        self.assert_bad_post("Ungültige Anfragegröße", raw=b"")
        self.assert_bad_post("Unvollständige JSON-Anfrage", raw=valid,
                             headers={"Content-Length": str(len(valid) + 1)})
        self.assert_bad_post("JSON erforderlich", raw=valid, headers={"Content-Type": "text/plain"})
        self.assert_bad_post(None, raw=b'{"project":{},}')


if __name__ == "__main__":
    unittest.main()
