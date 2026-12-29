"""HTTP contract for the simulator's offline runner preview, entirely in memory."""

import builtins
from contextlib import ExitStack
from hashlib import sha256
from http.client import parse_headers
import io
import json
import os
from pathlib import Path
import socket
import subprocess
import unittest
from unittest.mock import patch

from dp_profile import ProfileScan
import dp_runner
import profile_map
from live_service import LiveHandler
from sentinel.projects.project_store import build_runtime
import runner_preview
from runtime import Runtime
from tests.services.test_engineering import MemoryHandler


ROUTE = "/api/runner-preview"
PROFILE = "/api/profile-check"
USAGE = "/api/profile-usage"
MAPPING = "/api/profile-map-preview"
ORIGINAL = "/api/profile-map-original"
PROBE = "/api/profile-map-probe"
HOST = "192.0.2.1:8080"
MAX_BYTES = 1024 * 1024
EXAMPLE = (Path(__file__).resolve().parents[2] / "examples") / "et200l-runner.map.json"
EXPECTED = {
    "target": {"version": 1, "addresses": [5, 9], "program": "S9.Q5 := S9.I3;\n"},
    "channels": [
        {"symbol": "Start", "source": "S5.I0", "target": "S9.I3"},
        {"symbol": "Lampe", "source": "S5.Q0", "target": "S9.Q5"},
    ],
    "starts_on": [],
    "multi_station": True,
}


def encoded(document):
    return json.dumps(document, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


class MemoryLiveHandler(LiveHandler):
    # Use the same memory transport, but dispatch through the real live service.
    setup = MemoryHandler.setup
    finish = MemoryHandler.finish
    log_message = MemoryHandler.log_message


class GuardedServer:
    def __init__(self, address, **state):
        self.__dict__.update(server_address=(address, 8080), server_port=8080, **state)

    def __getattribute__(self, name):
        if name not in {"server_address", "server_port", "__dict__"}:
            raise AssertionError(f"Unexpected server access: {name}")
        return object.__getattribute__(self, name)

    def __setattr__(self, name, value):
        raise AssertionError(f"Unexpected server mutation: {name}")

    def __delattr__(self, name):
        raise AssertionError(f"Unexpected server mutation: {name}")


class RunnerPreviewServiceTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Read only the checked-in fixture, before any request is dispatched.
        cls.raw = EXAMPLE.read_bytes()
        cls.profile = EXAMPLE.with_name("mischprofil.shadow.json").read_text(encoding="utf-8")
        cls.inputs = ["S5:0000", "S6:0100", "S7:01000080"]

    def request(self, *, status, raw=None, path=ROUTE, method="POST", headers=None,
                extra_headers=(), address="192.0.2.1", server_state=None,
                handler_type=MemoryHandler, consumed=None, diagnostic=False):
        body = self.raw if raw is None else raw
        fields = {"Host": HOST, "Connection": "close", "Content-Type": "application/json",
                  "Content-Length": str(len(body)), **(headers or {})}
        head = (f"{method} {path} HTTP/1.1\r\n"
                + "".join(f"{key}: {value}\r\n" for key, value in (*fields.items(), *extra_headers)
                          if value is not None) + "\r\n").encode("utf-8")
        server = GuardedServer(address, **(server_state or {}))
        before = vars(server).copy()
        with ExitStack() as stack:
            for module, names in (
                (builtins, ("open",)), (io, ("open",)),
                (os, ("open", "stat", "unlink", "replace")),
                (socket, ("socket",)), (subprocess, ("Popen",)),
                (dp_runner, ("DPBus", "run")),
            ):
                for name in names:
                    stack.enter_context(patch.object(module, name, side_effect=AssertionError(
                        f"Unexpected I/O: {module.__name__}.{name}")))
            handler = handler_type(head + body, ("192.0.2.2", 10000), server)
        self.assertEqual(vars(server), before)
        if consumed is not None:
            self.assertEqual(handler.rfile.tell() - len(head), consumed)
        with handler.wfile as stream:
            stream.seek(0)
            line = stream.readline()
            self.assertTrue(line.startswith(b"HTTP/"), line)
            code = int(line.split()[1])
            self.assertIn(code, status if isinstance(status, tuple) else (status,), line)
            response_headers = parse_headers(stream)
            self.assertEqual(response_headers["Content-Type"], "application/json; charset=utf-8")
            self.assertEqual(response_headers["Cache-Control"], "no-store")
            response_body = stream.read()
            self.assertEqual(int(response_headers["Content-Length"]), len(response_body))
        value = json.loads(response_body)
        if code != 200:
            self.assertIsInstance(value, dict)
            self.assertIn(set(value), ({"error"}, {"error", "diagnostic"}) if diagnostic else ({"error"},))
            self.assertIsInstance(value["error"], str)
            self.assertTrue(value["error"].strip())
        return value

    def _original(self, *, program=None, edit=None, size=0):
        source = EXAMPLE.with_name("zeitzaehler.json").read_bytes()
        if program is not None:
            source = encoded(dict(json.loads(source), program=program))
        source = source.ljust(size)
        channels = json.loads(EXAMPLE.with_name("zeitzaehler.kanaele.json").read_bytes())
        channels["project_sha256"] = sha256(source).hexdigest()
        if edit is not None:
            edit(channels["links"])
        return dict(source=source.decode(), mapping=encoded(channels).ljust(size).decode())

    def test_original_pair_static_exact_bytes_and_no_scan_or_translation(self):
        for size in (0, 65536):
            data = self._original(size=size)
            with ExitStack() as stack:
                for obj, attr in ((Runtime, "scan"), (Runtime, "set_mode"), (Runtime, "enable_rust_scan"),
                                  (profile_map, "_verified"), (profile_map, "_translate"), (ProfileScan, "__init__")):
                    stack.enter_context(patch.object(obj, attr, side_effect=AssertionError(attr)))
                result = self.request(path=ORIGINAL, raw=encoded(data), status=200)
            self.assertEqual(result, dict(
                project_sha256=sha256(data["source"].encode()).hexdigest(),
                mapping_sha256=sha256(data["mapping"].encode()).hexdigest(),
                master=0, stations=[[5, 2, 2], [6, 2, 2], [7, 4, 0]],
                inputs=[["S7.I31", "S5.I0"], ["S5.I0", "S5.I1"], ["S6.I15", "S5.I2"]],
                outputs=[["S5.Q0", "S6.Q15"], ["S5.Q1", "S5.Q3"]]))
            self.request(path=MAPPING, raw=encoded(data), status=400, diagnostic=True)

    def test_original_pair_function_in_fb_pin_and_unused_alias(self):
        program = """FUNCTION Pruefen : BOOL
VAR_INPUT Aktiv : BOOL; END_VAR
Pruefen := Aktiv;
END_FUNCTION
FUNCTION_BLOCK Halten
VAR_INPUT Eingang : BOOL; END_VAR
VAR_OUTPUT Aktiv : BOOL; END_VAR
Aktiv := Eingang OR Aktiv;
END_FUNCTION_BLOCK
VAR Merker : Halten; END_VAR
Merker(Eingang := Pruefen(Aktiv := Start));
ZeitFertig := Merker.Aktiv;
"""
        def check(indices, status):
            def select(links):
                links[:] = [links[i] for i in indices]
            data = self._original(program=program, edit=select)
            return self.request(path=ORIGINAL, raw=encoded(data), status=status)

        result = check([3, 0], 200)
        self.assertEqual(result["inputs"], [["S7.I31", "S5.I0"]])
        self.assertEqual(result["outputs"], [["S5.Q0", "S6.Q15"]])
        self.assertIn("Start", check([3], 400)["error"])
        self.assertIn("Zaehlimpuls", check([0, 1, 3], 400)["error"])

    def test_original_pair_refuses_nonmatching_bindings_and_used_core(self):
        for edit in (lambda rows: rows.pop(2), lambda rows: rows[0].update(bit=32),
                     lambda rows: rows[4].update(address=7), lambda rows: rows[2].update(port="Q"),
                     lambda rows: rows[1].update(address=7, bit=31), lambda rows: rows.append(rows[0])):
            self.request(path=ORIGINAL, raw=encoded(self._original(edit=edit)), status=400)
        for program in ("VAR RETAIN M : BOOL; END_VAR ZeitFertig := Start;",
                        "ZeitFertig := Start; ZeitFertig := Reset;", "ZeitFertig := S5.I7;"):
            self.request(path=ORIGINAL, raw=encoded(self._original(program=program)), status=400, diagnostic=True)
        for name, value in (("_scan_seq", 1), ("_outputs", {5: 1}), ("_has_stop_scan", True)):
            def changed(core):
                used = channels(core)
                setattr(core, name, value)
                return used
            channels = Runtime.st_bool_channels
            with patch.object(Runtime, "st_bool_channels", changed):
                result = self.request(path=ORIGINAL, raw=encoded(self._original()), status=400)
            self.assertIn("STOP", result["error"])

    def test_original_pair_only_exact_simulator_post(self):
        data = self._original()
        raw = encoded(data)
        self.request(path=ORIGINAL, raw=raw, status=404, handler_type=MemoryLiveHandler,
                     headers={"Origin": "https://" + HOST}, consumed=0)
        self.request(path=ORIGINAL, raw=raw, method="GET", status=404, consumed=0)
        self.request(path=ORIGINAL + "?x", raw=raw, status=400, consumed=0)
        self.request(path=ORIGINAL, raw=raw, headers={"Origin": "null"}, status=403, consumed=0)
        for bad in (raw[:-1] + b',"mapping":"x"}', encoded(dict(data, path="x")), b"\xff",
                    encoded(dict(data, source=data["source"] + "\n")), encoded(dict(data, mapping=None)),
                    encoded(self._original(size=65537)), encoded(dict(data, mapping=data["mapping"].ljust(65537))),
                    b'{"source":"x","mapping":"\\ud800"}'):
            self.request(path=ORIGINAL, raw=bad, status=400)

    def test_symbolic_mapping_matches_cli_and_zero_scan_without_io(self):
        source = EXAMPLE.with_name("symbolik.json").read_bytes()
        mapping = EXAMPLE.with_name("mischprofil.kanaele.json").read_bytes()
        for program, zero in [("Start", 0), ("NOT Start", 32768)]:
            project = source.replace(b":= Start", b":= " + program.encode())
            channels = mapping.replace(profile_map._digest(source).encode(), profile_map._digest(project).encode())
            target, report, review = profile_map.preview(project, channels)
            body = encoded(dict(source=project.decode(), mapping=channels.decode()))
            answer = self.request(path=MAPPING, raw=body, status=200)
            words = [0, zero, None]
            digest = profile_map._digest(b"sentinel-profile-zero-v1\n" + review.encode() + b"\n" + encoded(words))
            self.assertEqual(answer, dict(target=target.decode(), review=review, at_zero=words, zero_sha256=digest))
            self.assertEqual("WARNUNG" in report, bool(zero))
            self.assertIn(f"S6.Q15 := {program.replace('Start', 'S7.I31')};", json.loads(answer["target"])["program"])

    def test_symbolic_mapping_two_outputs_and_missing_or_duplicate_writer(self):
        project = json.loads(EXAMPLE.with_name("symbolik.json").read_bytes())
        channels = json.loads(EXAMPLE.with_name("mischprofil.kanaele.json").read_bytes())
        project["symbols"].append(dict(name="Ruhe", address=5, port="Q", bit=1))
        channels["links"].append(dict(symbol="Ruhe", address=5, port="Q", bit=14))

        def request(program, status):
            source = encoded(dict(project, program=program))
            mapping = encoded(dict(channels, project_sha256=profile_map._digest(source)))
            body = encoded(dict(source=source.decode(), mapping=mapping.decode()))
            return self.request(path=MAPPING, raw=body, status=status)

        program = "Lampe := Start; Ruhe := NOT Start;"
        answer = request(program, 200)
        self.assertEqual(answer["at_zero"], [16384, 0, None])
        self.assertEqual(json.loads(answer["target"])["program"], "S6.Q15 := S7.I31;\nS5.Q14 := NOT S7.I31;\n")
        self.assertIn("mehrfach", request(program + " Lampe := TRUE;", 400)["error"])
        channels["links"].pop()
        self.assertIn("Ruhe", request(program, 400)["error"])

    def test_symbolic_mapping_refuses_invalid_or_stale_documents_and_foreign_routes(self):
        source = EXAMPLE.with_name("symbolik.json").read_bytes().decode()
        mapping = EXAMPLE.with_name("mischprofil.kanaele.json").read_bytes().decode()
        raw = encoded(dict(source=source, mapping=mapping))
        self.request(path=MAPPING, raw=raw, status=404, handler_type=MemoryLiveHandler,
                     headers={"Origin": "https://" + HOST}, consumed=0)
        self.request(path=MAPPING, raw=raw, method="GET", status=404, consumed=0)
        self.request(path=MAPPING + "?x", raw=raw, status=400, consumed=0)
        self.request(path=MAPPING, raw=raw, headers={"Origin": "null"}, status=403, consumed=0)
        for invalid in [self.raw, raw[:-1] + b',"source":""}', raw[:-1] + b',"path":"x"}',
                        encoded(dict(source=source + " ", mapping=mapping)),
                        encoded(dict(source=source, mapping=json.loads(mapping))),
                        encoded(dict(source=source, mapping=mapping.ljust(65537))),
                        raw.replace(b"31}", b"32}"), b"\xff", b'{"source":"x","mapping":"\\ud800"}']:
            self.request(path=MAPPING, raw=invalid, status=400, diagnostic=True)

    def _probe(self, source=None, mapping=None):
        source = source if source is not None else EXAMPLE.with_name("symbolik.json").read_bytes()
        mapping = mapping if mapping is not None else EXAMPLE.with_name("mischprofil.kanaele.json").read_bytes()
        data = dict(source=source.decode(), mapping=mapping.decode())
        review = self.request(path=MAPPING, raw=encoded(data), status=200)["review"]
        return dict(data, review=review, active=[])

    def test_symbol_probe_accepts_exact_cli_review_without_a_server_session(self):
        source = EXAMPLE.with_name("symbolik.json").read_bytes()
        mapping = EXAMPLE.with_name("mischprofil.kanaele.json").read_bytes()
        review = profile_map.preview(source, mapping)[2]
        data = dict(source=source.decode(), mapping=mapping.decode(), review=review, active=["Start"])
        reply = self.request(path=PROBE, raw=encoded(data), status=200)
        self.assertEqual(reply["stations"][1], [6, "0000", 32768])
        self.request(path=PROBE, raw=encoded(dict(data, mapping=data["mapping"] + " ")), status=400)

    def test_symbol_probe_reference_and_target_are_private_and_return_to_stop(self):
        data = self._probe()
        for active, word, hex_input in [([], 0, "00000000"), (["Start"], 32768, "00000080"), ([], 0, "00000000")]:
            data["active"] = active
            job = profile_map._verified(data["source"].encode(), data["mapping"].encode())
            with patch.object(profile_map, "_verified", return_value=job):
                reply = self.request(path=PROBE, raw=encoded(data), status=200)
            rows = [[5, "0000", 0], [6, "0000", word], [7, hex_input, None]]
            bound = b"sentinel-profile-probe-v1\n" + encoded([data["review"], active, rows])
            self.assertEqual(reply, {"stations": rows, "sample_sha256": profile_map._digest(bound)})
            self.assertEqual((job.runtime.mode, job.scan.mode), ("STOP", "STOP"))
            self.assertEqual(job.runtime.station_words(), ((5, int(bool(active)), 0),))

    def test_symbol_probe_all_combinations_different_stations_and_constant(self):
        data = self._probe()
        source, mapping = json.loads(data["source"]), json.loads(data["mapping"])
        source["addresses"].append(9)
        source["symbols"].extend([dict(name="Sperre", address=9, port="I", bit=15),
                                  dict(name="Ruhe", address=9, port="Q", bit=0)])
        source["program"] = "Lampe := Start AND NOT Sperre; Ruhe := NOT Start XOR Sperre;"
        mapping["links"].extend([dict(symbol="Sperre", address=5, port="I", bit=15),
                                 dict(symbol="Ruhe", address=5, port="Q", bit=3)])
        mapping["stations"].reverse()
        mapping["project_sha256"] = profile_map._digest(encoded(source))
        data = self._probe(encoded(source), encoded(mapping))
        for start in (False, True):
            for blocked in (False, True):
                data["active"] = (["Start"] if start else []) + (["Sperre"] if blocked else [])
                reply = self.request(path=PROBE, raw=encoded(data), status=200)
                self.assertEqual(reply["stations"], [
                    [7, "00000080" if start else "00000000", None],
                    [6, "0000", 32768 if start and not blocked else 0],
                    [5, "0080" if blocked else "0000", 8 if start == blocked else 0]])
        source["program"] = "Ruhe := TRUE;"
        mapping["links"] = mapping["links"][-1:]
        mapping["project_sha256"] = profile_map._digest(encoded(source))
        data = self._probe(encoded(source), encoded(mapping))
        self.assertEqual(self.request(path=PROBE, raw=encoded(data), status=200)["stations"][-1], [5, "0000", 8])
        self.request(path=PROBE, raw=encoded(dict(data, active=["Start"])), status=400)

    def test_symbol_probe_rejects_stale_unmapped_and_foreign_requests_before_scan(self):
        data = self._probe()
        raw = encoded(data)
        self.request(path=PROBE, raw=raw, status=404, handler_type=MemoryLiveHandler,
                     headers={"Origin": "https://" + HOST}, consumed=0)
        self.request(path=PROBE, raw=raw, method="GET", status=404, consumed=0)
        self.request(path=PROBE + "?x", raw=raw, status=400, consumed=0)
        self.request(path=PROBE, raw=raw, headers={"Origin": "null"}, status=403, consumed=0)
        with patch.object(Runtime, "scan", side_effect=AssertionError("unexpected scan")):
            for changes in [dict(mapping=data["mapping"] + " "), dict(source=data["source"] + "\n"),
                            dict(review=""), dict(inputs=[]), dict(active=["Lampe"]), dict(active=["start"]),
                            dict(active=["Start", "Start"]), dict(active=[False]), dict(active=[[]]),
                            dict(active="Start"), dict(active=["x"] * 257)]:
                self.request(path=PROBE, raw=encoded(dict(data, **changes)), status=400)
            self.request(path=PROBE, raw=raw[:-1] + b',"active":[]}', status=400)

    def test_symbol_probe_discards_failures_and_mismatch_and_stops_both(self):
        data = self._probe()
        for fault in ("source", "target", "input", "output", "stop"):
            job = profile_map._verified(data["source"].encode(), data["mapping"].encode())
            evaluate = job.scan.evaluate

            def faulty(*args, **kwargs):
                if fault == "target":
                    raise profile_map.ScanError("intern")
                inputs, outputs = evaluate(*args, **kwargs)
                if fault == "input":
                    inputs[7] = 1
                if fault == "output":
                    outputs[6] = 1
                if fault == "stop":
                    job.scan.stop()
                return inputs, outputs

            with self.subTest(fault=fault), ExitStack() as stack:
                stack.enter_context(patch.object(profile_map, "_verified", return_value=job))
                stack.enter_context(patch.object(job.scan, "evaluate", side_effect=faulty))
                if fault == "source":
                    stack.enter_context(patch.object(job.runtime, "scan", side_effect=profile_map.ScanError("intern")))
                answer = self.request(path=PROBE, raw=encoded(data), status=400)
                self.assertNotIn("intern", answer["error"])
                self.assertEqual((job.runtime.mode, job.scan.mode), ("STOP", "STOP"))

    def _private_requests(self, *, zero=False):
        data = self._probe()
        inputs = ["S5:0000", "S6:0000", "S7:00000000"] if zero else self.inputs
        return {PROFILE: encoded(dict(profile=self.profile, inputs=inputs)),
                MAPPING: encoded(dict(source=data["source"], mapping=data["mapping"])),
                PROBE: encoded(dict(data, active=[] if zero else ["Start"]))}

    def _rejected(self, path, raw):
        reply = self.request(path=path, raw=raw, status=400)
        self.assertEqual(reply, {"error": "Prüfabbild oder abschließender STOP nicht bestätigt. Kein Ergebnis."})

    def test_preview_incomplete_or_damaged_stop_never_releases_rows(self):
        stop = ProfileScan.stop
        for path, raw in self._private_requests().items():
            for fault in ("missing", "extra", "mode", "restart", "ended", "count", "generation",
                          "input", "output", "input_only", "extra_key", "duplicate", "exception"):
                def damaged(scan):
                    core = scan._core
                    if fault == "missing":
                        return
                    stop(scan)
                    if fault == "extra":
                        stop(scan)
                    elif fault == "mode":
                        core.set_mode("RUN")
                    elif fault == "restart":
                        core.set_mode("RUN")
                        core.set_mode("STOP")
                    elif fault == "ended":
                        scan._ended = False
                    elif fault == "count":
                        core._scan_seq = True
                    elif fault == "generation":
                        core._stop_generation = True
                    elif fault == "input":
                        core._inputs[5] ^= 1
                    elif fault == "output":
                        core._outputs[6] = 1
                    elif fault == "input_only":
                        core._outputs[7] = 1
                    elif fault == "extra_key":
                        core._inputs[99] = 0
                    elif fault == "duplicate":
                        rows = core.station_words()
                        core.station_words = lambda: (rows[0], rows[0], rows[2])
                    elif fault == "exception":
                        raise OSError("intern")

                with self.subTest(path=path, fault=fault), patch.object(ProfileScan, "stop", damaged):
                    self._rejected(path, raw)

    def test_preview_checks_each_held_and_returned_image_before_next_scan(self):
        evaluate = ProfileScan.evaluate
        for path, raw in self._private_requests().items():
            for index in range(2 if path == PROFILE else 1):
                for fault in ("restart", "extra", "input", "missing", "output", "bool", "hidden",
                              "oversize", "negative", "stale", "partial", "alias", "ended"):
                    attempts = []

                    def damaged(scan, replies, **options):
                        attempts.append(options["now_ns"])
                        if attempts[-1] != index:
                            return evaluate(scan, replies, **options)
                        if fault == "alias":
                            replies[5] = b"\x01\x00"
                        actual, result = evaluate(scan, replies, **options)
                        core = scan._core
                        if fault == "restart":
                            core.set_mode("STOP")
                            core.set_mode("RUN")
                        elif fault == "extra":
                            core._outputs[99] = 1
                        elif fault == "input":
                            core._inputs[5] = False
                        elif fault == "missing":
                            core._inputs = None
                        elif fault == "output":
                            core._outputs[6] ^= 2
                        elif fault == "bool":
                            result[5] = False
                        elif fault == "hidden":
                            result[7] = 0
                        elif fault in ("oversize", "negative"):
                            core._outputs[6] = result[6] = 65536 if fault == "oversize" else -1
                        elif fault == "stale":
                            actual[7] ^= 1
                        elif fault == "partial":
                            return (actual,)
                        elif fault == "ended":
                            scan._ended = True
                        return actual, result

                    with self.subTest(path=path, index=index, fault=fault), \
                            patch.object(ProfileScan, "evaluate", damaged):
                        self._rejected(path, raw)
                        self.assertEqual(attempts, list(range(index + 1)))

    def test_identical_zero_words_do_not_prove_a_scan(self):
        scan = Runtime.scan
        for path, raw in self._private_requests(zero=True).items():
            for position in range(1 if path == MAPPING else 2):
                for fault in ("skip", "double", "lost_inputs"):
                    calls = []

                    def damaged(core, *args, **kwargs):
                        calls.append(core)
                        if len(calls) == position + 1:
                            if fault == "skip":
                                return core._outputs.copy()
                            if fault == "double":
                                scan(core, *args, **kwargs)
                            if fault == "lost_inputs":
                                result = scan(core, *args, **kwargs)
                                core._inputs = None
                                return result
                        return scan(core, *args, **kwargs)

                    with self.subTest(path=path, position=position, fault=fault), patch.object(Runtime, "scan", damaged):
                        self._rejected(path, raw)
                        self.assertEqual(len(calls), position + 1)
                        self.assertTrue(all(c.mode == "STOP" for c in calls))

    def test_probe_source_damage_or_reset_error_always_stops_target(self):
        data = dict(self._probe(), active=["Start"])
        for fault in ("missing", "extra", "restart", "held", "alias", "unmapped", "bool", "stop_input",
                      "stop_output", "exception", "stop_before_run", "during_target"):
            job = profile_map._verified(data["source"].encode(), data["mapping"].encode())
            core, target = job.runtime, job.scan
            mode, scan, evaluate = core.set_mode, core.scan, target.evaluate
            calls = []

            def change(value, **options):
                if value == "STOP" and fault == "missing":
                    return
                if value == "RUN" and fault == "stop_before_run":
                    mode("STOP")
                mode(value, **options)
                if value == "STOP":
                    if fault == "extra":
                        mode("STOP")
                    elif fault == "stop_input":
                        core._inputs[5] ^= 1
                    elif fault == "stop_output":
                        core._outputs[5] = 1
                    elif fault == "exception":
                        raise RuntimeError("intern")

            def calculate(image, **options):
                calls.append("source")
                if fault == "alias":
                    image[5] |= 2
                result = scan(image, **options)
                if fault == "restart":
                    mode("STOP")
                    mode("RUN")
                elif fault == "held":
                    core._outputs[5] = 0
                elif fault == "unmapped":
                    core._outputs[5] = result[5] = 3
                elif fault == "bool":
                    result[5] = True
                return result

            def compare(*args, **kwargs):
                calls.append("target")
                if fault == "during_target":
                    core._outputs[5] = 0
                return evaluate(*args, **kwargs)

            with self.subTest(fault=fault), patch.object(profile_map, "_verified", return_value=job), \
                    patch.object(core, "set_mode", change), patch.object(core, "scan", calculate), \
                    patch.object(target, "evaluate", compare):
                self._rejected(PROBE, encoded(data))
                self.assertTrue(target.stopped_at_zero(0))
                if fault == "stop_before_run":
                    self.assertEqual(calls, [])
                if fault == "exception":
                    self.assertEqual(calls, ["source", "target"])

    def test_interrupt_in_either_private_stop_retries_only_reset(self):
        mode = Runtime.set_mode
        for path, raw in self._private_requests().items():
            for source in ([True, False] if path == PROBE else [False]):
                attempts = []

                def change(core, value, **options):
                    if value == "STOP":
                        first = core not in attempts
                        attempts.append(core)
                        if first and (core.addresses == (5,)) == source:
                            raise KeyboardInterrupt
                    mode(core, value, **options)

                with self.subTest(path=path, source=source), patch.object(Runtime, "set_mode", change):
                    with self.assertRaises(KeyboardInterrupt):
                        self.request(path=path, raw=raw, status=200)
                    self.assertEqual(len(attempts), 3 if path == PROBE else 2)
                    self.assertEqual(len(set(attempts)), 2 if path == PROBE else 1)
                    for core in attempts:
                        self.assertEqual((core.mode, core.stop_generation), ("STOP", 1))
                        self.assertTrue(core.confirms_words(scans=2 if path == PROFILE else 1))

    def test_static_profile_usage_without_scan_or_service_state(self):
        doc = json.loads(self.profile)
        with patch.object(Runtime, "set_mode", side_effect=AssertionError("mode")), \
                patch.object(Runtime, "scan", side_effect=AssertionError("scan")):
            result = self.request(path=USAGE, raw=encoded(doc), status=200)
            self.assertEqual(result, {"master": 0, "stations": [
                dict(address=5, ident=23, read_mask=0, write_mask=32768),
                dict(address=6, ident=23, read_mask=1, write_mask=1),
                dict(address=7, ident=21, read_mask=2147483649, write_mask=None)]})
            doc["program"] = ("(* S6.Q0 := S7.I0; *) s5.q00 := FALSE; "
                              "S5.Q1 := S7.I16 XOR S7.I16 OR (TRUE AND NOT S5.I15);")
            rows = self.request(path=USAGE, raw=encoded(doc), status=200)["stations"]
            self.assertEqual([(r["read_mask"], r["write_mask"]) for r in rows],
                             [(32768, 3), (0, 0), (65536, None)])

    def test_static_profile_usage_full_width_and_plan_order(self):
        doc = json.loads(self.profile)
        doc["stations"] = [{"address": i, "ident": 21 if i else 23} for i in reversed(range(32))]
        doc["master"] = 125
        doc["program"] = "".join(f"S0.Q{i} := S0.I{i};" for i in range(15))
        doc["program"] += "S0.Q15 := S0.I15 OR " + " OR ".join(f"S31.I{i}" for i in range(32)) + ";"
        rows = self.request(path=USAGE, raw=encoded(doc), status=200)["stations"]
        self.assertEqual([r["address"] for r in rows], list(reversed(range(32))))
        self.assertEqual(rows[0], dict(address=31, ident=21, read_mask=4294967295, write_mask=None))
        self.assertEqual(rows[-1], dict(address=0, ident=23, read_mask=65535, write_mask=65535))

    def test_usage_rejects_extras_and_partial_or_wrong_programs(self):
        raw = self.profile.encode()
        self.request(path=USAGE, raw=raw, status=404, handler_type=MemoryLiveHandler,
                     headers={"Origin": "https://" + HOST}, consumed=0)
        self.request(path=USAGE, raw=raw, method="GET", status=404, consumed=0)
        self.request(path=USAGE + "?x", raw=raw, status=400, consumed=0)
        self.request(path=USAGE, raw=raw, headers={"Origin": "null"}, status=403, consumed=0)
        for invalid in [self.raw, encoded(dict(profile=self.profile, inputs=self.inputs)),
                        raw + b" " * (65537 - len(raw)), raw.replace(b"S7.I31", b"S7.I32"),
                        raw.replace(b"S6.Q0", b"S5.Q15"), raw.replace(b"S6.Q0", b"S7.Q0")]:
            error = self.request(path=USAGE, raw=invalid, status=400, diagnostic=True)
            self.assertNotIn("stations", error)

    def test_profile_scan_no_server_state_or_io(self):
        payload = encoded(dict(profile=self.profile, inputs=self.inputs))
        value = self.request(path=PROFILE, raw=payload, status=200)
        self.assertEqual(value, {"master": 0, "stations": [
            dict(address=5, ident=23, input="0000", computed=32768, at_zero=0),
            dict(address=6, ident=23, input="0100", computed=1, at_zero=0),
            dict(address=7, ident=21, input="01000080", computed=None, at_zero=None)]})
        doc = json.loads(self.profile)
        doc["program"] = "S5.Q0 := NOT S7.I31;"
        payload = encoded(dict(profile=json.dumps(doc), inputs=list(reversed(self.inputs))))
        row = self.request(path=PROFILE, raw=payload, status=200)["stations"][0]
        self.assertEqual((row["computed"], row["at_zero"]), (0, 1))

    def test_direct_link_i31_q15_proof_and_second_writer_rejected(self):
        doc = json.loads(self.profile)
        line = "\nS6.Q15 := S7.I31;"
        samples = ["S5:0000", "S6:0000", "S7:00000080"]
        doc["program"] += line
        raw = encoded(dict(profile=encoded(doc).decode(), inputs=samples))
        value = self.request(path=PROFILE, raw=raw, status=200)
        self.assertEqual(value["stations"][1], dict(address=6, ident=23, input="0000", computed=32768, at_zero=0))
        doc["program"] += line
        raw = encoded(dict(profile=encoded(doc).decode(), inputs=samples))
        error = self.request(path=PROFILE, raw=raw, status=400, diagnostic=True)
        self.assertIn("nur ein Schreiber", error["error"])
        self.assertNotIn("stations", error)

    def test_profile_check_simulator_only_exact_post(self):
        raw = encoded(dict(profile=self.profile, inputs=self.inputs))
        self.request(path=PROFILE, raw=raw, status=404, handler_type=MemoryLiveHandler,
                     headers={"Origin": "https://" + HOST}, consumed=0)
        self.request(path=PROFILE, raw=raw, method="GET", status=404, consumed=0)
        self.request(path=PROFILE, raw=raw, status=403, headers={"Origin": "null"}, consumed=0)
        self.request(path=PROFILE + "?x", raw=raw, status=400, consumed=0)
        self.request(path=PROFILE, raw=raw, status=400, headers={"Content-Type": "text/plain"}, consumed=0)
        self.request(path=PROFILE, raw=raw, status=400, headers={"Content-Length": str(MAX_BYTES + 1)}, consumed=0)

    def test_profile_check_rejects_bad_inputs_and_invalid_plans_atomically(self):
        good = dict(profile=self.profile, inputs=self.inputs)
        for inputs in ([], self.inputs[:-1], ["S5:0000", "S5:0000", "S7:00000000"],
                       ["S5:0000", "S6:0100", "S7:0100"], self.inputs + ["S9:0000"],
                       [False, {}, None], "S7:01000080", [*self.inputs[:2], "S8:01000080"]):
            self.request(path=PROFILE, raw=encoded({**good, "inputs": inputs}), status=400)
        for raw in (encoded({**good, "run": True}), encoded(good).replace(b'"inputs":', b'"inputs":[],"inputs":'),
                    b"\xff", self.raw, encoded({**good, "profile": self.profile + " " * 65536}),
                    encoded({**good, "profile": self.profile.replace('"master": 0', '"master": 5')}),
                    encoded({**good, "profile": self.profile.replace('"master": 0', '"master": 5,"master": 0')})):
            self.request(path=PROFILE, raw=raw, status=400)
        bad = self.profile.replace("S5.Q15", "S7.Q15")
        data = self.request(path=PROFILE, raw=encoded({**good, "profile": bad}), status=400, diagnostic=True)
        self.assertEqual(data["diagnostic"]["line"], 1)

    def test_example_and_exact_utf8_document(self):
        self.assertEqual(self.request(status=200, consumed=len(self.raw)), EXPECTED)
        document = json.loads(self.raw)
        document["plan"]["stations"].pop(0)
        document["project"]["program"] = "(* Prüfung *)\r\nLampe := TRUE;"
        del document["links"][0]
        raw = b" \r\n" + encoded(document) + b"\t\n"
        expected = runner_preview.preview(raw)
        with patch.object(runner_preview, "parse_project_json", wraps=runner_preview.parse_project_json) as parse:
            self.assertEqual(self.request(status=200, raw=raw, consumed=len(raw)), expected)
        parse.assert_called_once_with(raw.decode("utf-8"))
        self.assertEqual(expected["starts_on"], ["S9.Q5"])
        self.assertIs(expected["multi_station"], False)

    def test_only_exact_post_on_simulator(self):
        self.request(status=404, method="GET", raw=b"", consumed=0)
        for path in (ROUTE + "?", ROUTE + "?format=json"):
            with self.subTest(path=path):
                self.request(status=400, path=path, consumed=0)
        for path in (ROUTE + "/", ROUTE + "-extra", "/api/Runner-Preview",
                     "/api/runner%2Dpreview", "/" + ROUTE,
                     "http://" + HOST + ROUTE):
            with self.subTest(path=path):
                self.request(status=(400, 404), path=path, consumed=0)
        for method in ("GET", "POST"):
            with self.subTest(service="live", method=method):
                self.request(status=404, method=method, handler_type=MemoryLiveHandler,
                             headers={"Origin": "https://" + HOST}, consumed=0)

    def test_host_and_origin_follow_simulator_local_policy(self):
        self.assertEqual(self.request(status=200, headers={"Origin": "http://" + HOST}), EXPECTED)
        self.assertEqual(self.request(status=200, address="127.0.0.1",
                                      headers={"Host": "localhost:8080", "Origin": "http://localhost:8080"}),
                         EXPECTED)
        for headers in ({"Host": None}, {"Host": "localhost:8080"}, {"Host": "192.0.2.1"},
                        {"Host": "192.0.2.1:8081"}, {"Origin": "null"},
                        {"Origin": "https://" + HOST}, {"Origin": "http://192.0.2.2:8080"}):
            with self.subTest(headers=headers):
                self.request(status=403, headers=headers, consumed=0)

    def test_size_limits_and_incomplete_body(self):
        self.assertEqual(self.request(status=200, headers={"Content-Length": str(len(self.raw)).zfill(8)}), EXPECTED)
        padded = self.raw.ljust(MAX_BYTES, b" ")
        self.assertEqual(self.request(status=200, raw=padded, consumed=MAX_BYTES), EXPECTED)
        self.request(status=400, raw=padded + b" ", consumed=0)
        self.request(status=400, raw=b"", consumed=0)
        self.request(status=400, raw=b"{", consumed=1)
        self.request(status=400, headers={"Content-Length": str(len(self.raw) + 1)}, consumed=len(self.raw))

    def test_invalid_framing_is_rejected_before_body_read(self):
        length = str(len(self.raw))
        for value in (None, "", "+" + length, "-1", length + ", " + length, length + ".0", "１"):
            with self.subTest(length=value):
                self.request(status=400, headers={"Content-Length": value}, consumed=0)
        for second in (length, str(len(self.raw) + 1)):
            with self.subTest(duplicate_length=second):
                self.request(status=400, extra_headers=(("content-length", second),), consumed=0)
        for value in ("chunked", "identity", ""):
            with self.subTest(transfer_encoding=value):
                self.request(status=400, headers={"Transfer-Encoding": value}, consumed=0)
        for value in (None, "text/plain", "application/json; charset=utf-16", "multipart/form-data"):
            with self.subTest(content_type=value):
                self.request(status=400, headers={"Content-Type": value}, consumed=0)

    def test_requires_an_unwrapped_utf8_json_document(self):
        for raw in (b"{", b"[]", b"{}", b"\xff", self.raw.decode("utf-8").encode("utf-16"),
                    self.raw + b"{}", encoded(self.raw.decode("utf-8")),
                    encoded({"document": json.loads(self.raw)}),
                    self.raw.replace(b'"version": 1,', b'"version": 1, "version": 1,', 1)):
            with self.subTest(prefix=raw[:48]):
                self.request(status=400, raw=raw)

    def test_invalid_mapping_and_combined_errors_never_return_partial_target(self):
        links = json.loads(self.raw)["links"]
        for path, value, diagnostic in (
            (("plan", "stations", 1, "address"), 5, False),
            (("links", 0, "stationId"), 99, False),
            (("links", 0, "port"), "Q", False),
            (("links",), links[:1], False),
            (("links",), [*links, links[0]], False),
            (("project", "program"), "Lampe := ;", True),
        ):
            with self.subTest(path=path):
                doc = json.loads(self.raw)
                parent = doc
                for key in path[:-1]:
                    parent = parent[key]
                parent[path[-1]] = value
                error = self.request(status=400, raw=encoded(doc), diagnostic=diagnostic)
                if "diagnostic" in error:
                    self.assertEqual(error["diagnostic"]["field"], "program")
                    self.assertEqual(error["diagnostic"]["line"], 1)
                    self.assertGreater(error["diagnostic"]["column"], 0)
        doc = json.loads(self.raw)
        doc["links"][1]["stationId"] = 999
        doc["project"]["program"] = "Lampe := ;"
        self.request(status=400, raw=encoded(doc), diagnostic=True)
        doc["plan"]["master"] = 99
        self.request(status=400, raw=encoded(doc))

    def test_running_simulator_is_not_read_locked_or_changed(self):
        runtime = build_runtime({"addresses": [42], "program": "S42.Q7 := S42.I1;"})
        runtime.set_mode("RUN")
        runtime.set_input(42, 1, True)
        runtime.tick()
        before = runtime.state()
        self.assertEqual(before["mode"], "RUN")
        self.assertEqual(before["stations"][0]["outputs"], 1 << 7)
        state = {"runtime": runtime, "lock": object(), "project": object(),
                 "hardware_status": object(), "run_epoch": "memory-only"}
        self.assertEqual(self.request(status=200, server_state=state), EXPECTED)
        self.assertEqual(runtime.state(), before)
        self.request(status=400, raw=b"{}", server_state=state)
        self.assertEqual(runtime.state(), before)


if __name__ == "__main__":
    unittest.main()
