"""Offline-Vertrag für KOP-/FUP-Stromfluss und lokale ST-Werte aus Simulatorzyklen."""

from copy import deepcopy
from email.message import Message
from io import BytesIO
import json
from threading import Lock
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from dp_runner import load_project as load_dp_project
from sentinel.projects.project_store import _encode_project, load_project, project_of
from runtime import Runtime, ScanError
from server import Handler


ST = {"addresses": [5], "program": "S5.Q0 := S5.I0;"}
START = 4_000_000_000


def project(language, **graph):
    return {"addresses": [5], "symbols": [], "program": "",
            "graph": {"language": language, **graph}}


def contact(bit, negated=False):
    return {"operand": f"S5.I{bit}", "negated": negated}


def section(*branches):
    return {"branches": list(branches)}


def rung(bit, *sections):
    return {"coil": f"S5.Q{bit}", "sections": list(sections)}


def kop():
    return project("KOP", rungs=[
        rung(0, section([contact(0), contact(1), contact(4)], [contact(2, True)]),
             section([contact(3, True), contact(4)], [contact(5)])),
        rung(1, section([contact(1, True), contact(4)])),
    ])


def node(number, kind, x, y, operand=None):
    block = {"id": number, "type": kind, "x": x, "y": y}
    if operand is not None:
        block["operand"] = operand
    return block


def wire(source, target, pin=0):
    return {"from": source, "to": target, "pin": pin}


def fup():
    return project("FUP", nodes=[
        node(91, "OUT", 3, 0, "S5.Q0"), node(14, "NOT", 1, 1),
        node(3, "IN", 0, 1, "S5.I15"), node(65535, "OUT", 2, 1, "S5.Q15"),
        node(90, "AND", 1, 0), node(7, "IN", 0, 0, "S5.I0"), node(51, "OR", 2, 0),
    ], wires=[wire(51, 91), wire(14, 65535), wire(14, 51, 1), wire(3, 90, 1),
              wire(7, 14), wire(90, 51), wire(7, 90)])


def clocked(draft, clock):
    runtime = Runtime(draft["addresses"], clock_ns=clock)
    runtime.set_graph(draft["graph"], symbols=draft["symbols"])
    return runtime


def path_values(flow, *branches):
    return {"flow": flow, "branches": [[{"value": value, "flow": passing}
                                       for value, passing in branch] for branch in branches]}


def rung_values(coil, *sections):
    return {"coil": coil, "sections": list(sections)}


def node_values(ids, values):
    return [{"id": number, "value": value} for number, value in zip(ids, values, strict=True)]


class MemoryHandler(Handler):
    """Echte do_GET-/do_POST-Methoden ohne Listener, Socket oder Taktthread."""

    def __init__(self, server, path, data):
        self.server = server
        self.path = path
        self.connection = Mock()
        self.headers = Message()
        self.headers["Host"] = "127.0.0.1:8080"
        if data is None:
            self.do_GET()
        else:
            body = json.dumps(data).encode()
            self.headers["Content-Type"] = "application/json"
            self.headers["Content-Length"] = str(len(body))
            self.rfile = BytesIO(body)
            self.do_POST()

    def send(self, code, body, mime="application/json"):
        self.response = code, body


class FlowTest(unittest.TestCase):
    def start(self, draft, clock):
        runtime = clocked(draft, clock)
        self.assertNotIn("observation", runtime.state())
        runtime.set_mode("RUN")
        self.assertNotIn("observation", runtime.state())
        return runtime

    def server_for(self, runtime):
        return SimpleNamespace(server_address=("127.0.0.1", 8080), server_port=8080,
                               lock=Lock(), project=None, hardware_status=None, runtime=runtime)

    def request(self, server, path="/api/state", data=None, *, status=200):
        code, result = MemoryHandler(server, path, data).response
        self.assertEqual(code, status, result)
        return result

    def assert_sample(self, state, language, *, age=0, after=0, **signals):
        sample = state["observation"]
        sequence = sample["scan_seq"]
        self.assertIs(type(sequence), int)
        self.assertGreater(sequence, after)
        expected = {"language": language, "age_ms": age, "scan_seq": sequence, **signals}
        # JSON-Gleichheit unterscheidet BOOL, int und float auch tief im Graphen.
        self.assertEqual(json.dumps(sample, sort_keys=True), json.dumps(expected, sort_keys=True))
        return sequence

    def test_kop_series_parallel_openers_and_new_supply_per_rung(self):
        t, f = True, False
        tt, tf, ft, ff = (t, t), (t, f), (f, t), (f, f)
        cases = (
            (0b010001, 3, [rung_values(t, path_values(t, [tt, ff, tf], [ft]),
                                       path_values(t, [ft, tt], [ff])),
                            rung_values(t, path_values(t, [ft, tt]))]),
            (0b110100, 2, [rung_values(f, path_values(f, [ff, ff, tf], [tf]),
                                       path_values(f, [ff, tf], [tf])),
                            rung_values(t, path_values(t, [ft, tt]))]),
            (0b111111, 1, [rung_values(t, path_values(t, [tt, tt, tt], [tf]),
                                       path_values(t, [tf, tf], [tt])),
                            rung_values(f, path_values(f, [tf, tf]))]),
        )
        runtime = self.start(kop(), lambda: START)
        seq = 0
        for mask, output, rungs in cases:
            with self.subTest(mask=mask):
                # Identische Zeitstempel zweier erfolgreicher Scans sind zulässig.
                self.assertEqual(runtime.scan({5: mask}), {5: output})
                state = runtime.state()
                self.assertEqual(state["stations"], [{"address": 5, "inputs": mask, "outputs": output}])
                seq = self.assert_sample(state, "KOP", after=seq, rungs=rungs)

    def test_fup_bool_values_in_original_node_order_with_fanout_and_outputs(self):
        draft = fup()
        runtime = self.start(draft, lambda: START)
        ids = (91, 14, 3, 65535, 90, 7, 51)
        seq = 0
        for mask, output, values in (
            (0x8001, 1, (True, False, True, False, True, True, True)),
            (1, 0, (False, False, False, False, False, True, False)),
            (0, 0x8001, (True, True, False, True, False, False, True)),
        ):
            with self.subTest(mask=mask):
                self.assertEqual(runtime.scan({5: mask}), {5: output})
                state = runtime.state()
                self.assertEqual(state["graph"], draft["graph"])
                self.assertEqual(state["stations"], [{"address": 5, "inputs": mask, "outputs": output}])
                seq = self.assert_sample(state, "FUP", after=seq, nodes=node_values(ids, values))

    def test_poll_and_set_input_keep_the_last_sample_and_return_independent_copies(self):
        for draft, mask, output in ((kop(), 17, 3), (fup(), 0x8001, 1)):
            language = draft["graph"]["language"]
            with self.subTest(language=language):
                clock = Mock(return_value=START)
                runtime = self.start(draft, clock)
                server = self.server_for(runtime)
                self.assertNotIn("observation", self.request(server))
                post = self.request(server, "/api/input", {"address": 5, "bit": 0, "value": True})
                self.assertNotIn("observation", post)
                self.assertNotIn("observation", self.request(server))
                self.assertEqual(runtime.scan({5: mask}), {5: output})
                first = self.request(server)
                observation = deepcopy(first["observation"])
                epoch = first["run_epoch"]
                bit, value = (2, True) if language == "KOP" else (0, False)
                new_input = mask ^ (1 << bit)
                clock.return_value += 1
                with patch.object(runtime, "scan", wraps=runtime.scan) as scan:
                    post = self.request(server, "/api/input", {"address": 5, "bit": bit, "value": value})
                    polled = self.request(server)
                    scan.assert_not_called()
                self.assertEqual(post["run_epoch"], epoch)
                self.assertEqual(post["stations"], [{"address": 5, "inputs": new_input, "outputs": output}])
                self.assertEqual(polled["stations"], post["stations"])
                expected = {**observation, "age_ms": 1}
                if "observation" in post:
                    self.assertEqual(post["observation"], expected)
                self.assertEqual(polled["observation"], expected)
                for state in (first, runtime.state()):
                    sample = state["observation"]
                    if language == "KOP":
                        sample["rungs"][0]["sections"][0]["branches"][0][0]["value"] = False
                        sample["rungs"][1]["sections"].clear()
                    else:
                        sample["nodes"][0]["value"] = False
                        sample["nodes"].pop()
                    sample["scan_seq"] = -1
                    state["graph"].clear()
                self.assertEqual(runtime.state()["observation"], expected)
                polled = self.request(server)
                self.assertEqual(polled["observation"], expected)
                self.assertEqual(polled["graph"], draft["graph"])
                self.assertEqual(polled["run_epoch"], epoch)
                next_output = 2 if language == "KOP" else 0x8001
                self.assertEqual(runtime.scan({5: new_input}), {5: next_output})
                new = self.request(server)
                self.assertEqual(new["run_epoch"], epoch)
                self.assertGreater(new["observation"]["scan_seq"], expected["scan_seq"])
                self.assertEqual(new["observation"]["age_ms"], 0)

    def test_age_uses_the_scan_clock_and_rounds_up_without_a_second_scan_clock_read(self):
        for draft in (kop(), fup()):
            for explicit in (False, True):
                with self.subTest(language=draft["graph"]["language"], explicit=explicit):
                    clock = Mock(return_value=START)
                    runtime = self.start(draft, clock)
                    clock.reset_mock()
                    runtime.scan({5: 1}, **({"now_ns": START} if explicit else {}))
                    self.assertEqual(clock.call_count, 0 if explicit else 1)
                    first = runtime.state()["observation"]
                    for delta_ns, age in ((0, 0), (1, 1), (999_999, 1), (1_000_000, 1),
                                          (1_000_001, 2), (1_499_000_000, 1499),
                                          (1_499_000_001, 1500), (1_500_000_000, 1500)):
                        with self.subTest(delta_ns=delta_ns):
                            clock.return_value = START + delta_ns
                            current = runtime.state()["observation"]
                            self.assertIs(type(current["age_ms"]), int)
                            self.assertEqual(current, {**first, "age_ms": age})

    def test_unusable_state_clock_hides_sample_but_preserves_run_and_image(self):
        for draft, output in ((kop(), 3), (fup(), 0)):
            language = draft["graph"]["language"]
            for reading in (START - 1, -1, True, float(START), None, OSError("Uhr fehlt")):
                with self.subTest(language=language, reading=reading):
                    clock = Mock(return_value=START)
                    runtime = self.start(draft, clock)
                    runtime.scan({5: 17}, now_ns=START)
                    expected = runtime.state()
                    seq = expected.pop("observation")["scan_seq"]
                    if isinstance(reading, Exception):
                        clock.side_effect = reading
                    else:
                        clock.return_value = reading
                    self.assertEqual(runtime.state(), expected)
                    clock.side_effect = None
                    clock.return_value = START + 1
                    runtime.scan({5: 1})
                    self.assertGreater(runtime.state()["observation"]["scan_seq"], seq)
            with self.subTest(language=language, clock="nicht vorhanden"):
                runtime = self.start(draft, None)
                self.assertEqual(runtime.scan({5: 17}, now_ns=START), {5: output})
                state = runtime.state()
                self.assertEqual(state["mode"], "RUN")
                self.assertEqual(state["stations"], [{"address": 5, "inputs": 17, "outputs": output}])
                self.assertNotIn("scan_error", state)
                self.assertNotIn("observation", state)

    def test_stop_and_scan_errors_discard_prepared_observation_and_new_io(self):
        for draft in (kop(), fup()):
            for fault in ("STOP", "late timer", "STOP/RUN before commit", "backwards scan time"):
                with self.subTest(language=draft["graph"]["language"], fault=fault):
                    clock = Mock(return_value=START)
                    runtime = self.start(draft, clock)
                    server = self.server_for(runtime)
                    runtime.scan({5: 17})
                    before = self.request(server)
                    prior = before["observation"]["scan_seq"]
                    if fault == "STOP":
                        self.request(server, "/api/mode", {"mode": "STOP"})
                    elif fault == "backwards scan time":
                        with self.assertRaises(ScanError):
                            runtime.scan({5: 0}, now_ns=START - 1)
                    else:
                        def finish():
                            self.assertEqual(runtime.state(), {key: value for key, value in before.items()
                                                              if key != "run_epoch"})
                            if fault == "late timer":
                                raise OSError("Zeitmessung nach Auswertung fehlgeschlagen")
                            runtime.set_mode("STOP")
                            runtime.set_mode("RUN")
                            return 2.0

                        with patch("runtime.perf_counter") as timer:
                            def measure():
                                return 1.0 if timer.call_count == 1 else finish()

                            timer.side_effect = measure
                            with self.assertRaises(ScanError) as caught:
                                runtime.scan({5: 0}, now_ns=START + 1)
                        self.assertEqual(timer.call_count, 2)
                        self.assertIsInstance(caught.exception.__cause__,
                                              OSError if fault == "late timer" else ValueError)
                    stopped = self.request(server)
                    self.assertEqual(stopped["mode"], "STOP")
                    self.assertNotEqual(stopped["run_epoch"], before["run_epoch"])
                    self.assertEqual(stopped["stations"], [{"address": 5, "inputs": 17, "outputs": 0}])
                    self.assertEqual(stopped["cycle_ms"], before["cycle_ms"])
                    self.assertEqual("scan_error" in stopped, fault != "STOP")
                    self.assertNotIn("observation", stopped)
                    self.assertEqual(runtime.scan({5: 0}, now_ns=START + 2), {5: 0})
                    self.assertNotIn("observation", self.request(server))
                    running = self.request(server, "/api/mode", {"mode": "RUN", "expected": draft,
                                                                  "run_epoch": stopped["run_epoch"]})
                    self.assertNotIn("observation", running)
                    self.assertNotIn("scan_error", running)
                    runtime.scan({5: 17})
                    self.assertGreater(self.request(server)["observation"]["scan_seq"], prior)

    def test_project_identity_expected_persistence_and_preview_do_not_take_live_data(self):
        clock = Mock(return_value=START)
        previous = kop()
        server = self.server_for(self.start(previous, clock))
        # Auch eine inhaltlich identische Neuanlage muss ihre eigene RUN-Epoche haben.
        for replacement, stored_version in ((fup(), 3), (fup(), 4)):
            server.runtime.scan({5: 17})
            live = self.request(server)
            self.assertIn("observation", live)
            self.assertEqual(project_of(server.runtime), previous)
            raw = _encode_project(server.runtime)
            self.assertEqual(json.loads(raw), {"version": stored_version, **previous})
            file = SimpleNamespace(exists=lambda: True, is_file=lambda: True,
                                   stat=lambda: SimpleNamespace(st_size=len(raw)),
                                   open=lambda _mode: BytesIO(raw))
            restored = load_project(file)
            self.assertEqual(project_of(restored), previous)
            self.assertEqual(restored.mode, "STOP")
            self.assertNotIn("observation", restored.state())
            with self.assertRaisesRegex(ValueError, "Simulator"):
                load_dp_project(file)
            preview = self.request(server, "/api/bench-preview", {"project": ST})
            self.assertTrue(preview["channels"])
            self.assertNotIn("observation", preview)
            self.request(server, "/api/bench-preview", {"project": previous}, status=400)
            self.assertNotIn("observation", self.request(server, "/api/hardware"))
            self.assertEqual(self.request(server), live)
            stopped = self.request(server, "/api/mode", {"mode": "STOP"})
            polluted = {**previous, "observation": live["observation"]}
            self.request(server, "/api/mode", {"mode": "RUN", "expected": polluted,
                                              "run_epoch": stopped["run_epoch"]}, status=409)
            self.request(server, "/api/project", {**replacement, "expected": polluted}, status=409)
            self.request(server, "/api/project", {**replacement, "expected": previous,
                                                  "observation": live["observation"]}, status=400)
            original = server.runtime
            build = Runtime.from_graph
            with patch.object(Runtime, "from_graph", side_effect=lambda **kw: build(**kw, clock_ns=clock)):
                replaced = self.request(server, "/api/project", {**replacement, "expected": previous})
            self.assertIsNot(server.runtime, original)
            self.assertEqual(replaced["mode"], "STOP")
            self.assertEqual(replaced["graph"], replacement["graph"])
            self.assertNotEqual(replaced["run_epoch"], stopped["run_epoch"])
            self.assertNotIn("observation", replaced)
            run = {"mode": "RUN", "expected": replacement}
            self.request(server, "/api/mode", {**run, "run_epoch": stopped["run_epoch"]}, status=409)
            fresh = self.request(server, "/api/mode", {**run, "run_epoch": replaced["run_epoch"]})
            self.assertEqual(fresh["mode"], "RUN")
            self.assertNotIn("observation", fresh)
            self.assertNotIn("observation", self.request(server))
            previous = replacement
        server.runtime.scan({5: 17})
        self.assertEqual(self.request(server)["observation"]["language"], "FUP")

    def test_inclusive_kop_and_fup_limits_keep_every_graph_position(self):
        max_parallel = section(*([contact(15)] * 8 for _ in range(8)))
        max_series = [section([contact(15)] * 4) for _ in range(16)]
        draft = project("KOP", rungs=[rung(0, max_parallel),
                                      *(rung(i, *max_series) for i in range(1, 16))])
        runtime = self.start(draft, lambda: START)
        self.assertEqual(runtime.scan({5: 0x8000}), {5: 0xFFFF})
        parallel = path_values(True, *([(True, True)] * 8 for _ in range(8)))
        row = path_values(True, [(True, True)] * 4)
        self.assert_sample(runtime.state(), "KOP", rungs=[rung_values(True, parallel),
                                                          *[rung_values(True, *([row] * 16)) for _ in range(15)]])
        # Bei 64 Blöcken sind mit einem IN und einem OUT bis zu 125 Leitungen gültig.
        nodes = [node(1, "IN", 0, 0, "S5.I0"),
                 *(node(i, "AND", (i - 1) % 16, (i - 1) // 16) for i in range(2, 64)),
                 node(64, "OUT", 15, 3, "S5.Q0")]
        wires = [link for i in range(2, 64)
                 for link in (wire(i - 1, i), wire(max(1, i - 2), i, 1))] + [wire(63, 64)]
        self.assertEqual((len(nodes), len(wires)), (64, 125))
        runtime = self.start(project("FUP", nodes=nodes[::-1], wires=wires[::-1]), lambda: START)
        self.assertEqual(runtime.scan({5: 1}), {5: 1})
        self.assert_sample(runtime.state(), "FUP", nodes=node_values(range(64, 0, -1), [True] * 64))

    def test_local_scan_is_get_only_and_not_current_input_or_post_state(self):
        clock = Mock(return_value=START)
        runtime = Runtime([5], clock_ns=clock)
        runtime.set_program("VAR M : BOOL; END_VAR M := S5.I0; S5.Q0 := M;")
        server = self.server_for(runtime)
        before = self.request(server)
        self.assertNotIn("local_scan", before)
        runtime.set_mode("RUN")
        self.assertNotIn("local_scan", self.request(server))
        runtime.scan({5: 1})
        clock.return_value += 1
        current = self.request(server)
        self.assertEqual(current["local_scan"], {"scan_seq": 1, "age_ms": 1})
        self.assertEqual(runtime.local_scan(), current["local_scan"])
        self.assertNotIn("sfc_scan", current)
        self.assertEqual(current["locals"], {"M": True})
        self.assertNotIn("local_scan", runtime.state())
        self.assertNotIn("local_scan", project_of(runtime))
        edited = self.request(server, "/api/input", {"address": 5, "bit": 0, "value": False})
        self.assertNotIn("local_scan", edited)
        clock.return_value = START + 1_499_000_001
        same = self.request(server)
        self.assertEqual(same["local_scan"], {"scan_seq": 1, "age_ms": 1500})
        self.assertEqual(same["locals"], {"M": True})
        self.assertEqual(same["stations"], [{"address": 5, "inputs": 0, "outputs": 1}])
        runtime.tick()
        second = self.request(server)
        self.assertEqual(second["local_scan"], {"scan_seq": 2, "age_ms": 0})
        self.assertEqual(second["locals"], {"M": False})
        self.assertEqual(second["run_epoch"], current["run_epoch"])
        with self.assertRaises(ScanError):
            runtime.scan({})
        failed = self.request(server)
        self.assertNotIn("local_scan", failed)
        self.assertNotEqual(failed["run_epoch"], second["run_epoch"])
        self.assertIn("scan_error", failed)

    def test_local_scan_no_guess_on_clock_error_stop_or_restart(self):
        clock = Mock(return_value=START)
        runtime = Runtime([5], clock_ns=clock)
        runtime.set_program("VAR RETAIN M : BOOL; END_VAR M := TRUE;")
        server = self.server_for(runtime)
        runtime.set_mode("RUN")
        runtime.scan({5: 0})
        clock.return_value = START + 2
        self.assertIn("local_scan", self.request(server))
        for invalid in (START + 1, START - 1, False, None, OSError("clock")):
            clock.side_effect = [invalid]
            state = self.request(server)
            self.assertEqual(state["mode"], "RUN")
            self.assertNotIn("local_scan", state)
            self.assertEqual(state["locals"], {"M": True})

        def stop():
            runtime.set_mode("STOP")
            return START + 10

        clock.side_effect = stop
        state = self.request(server)
        self.assertNotIn("local_scan", state)
        self.assertEqual(state["mode"], "STOP")
        self.assertEqual(state["locals"], {"M": True})
        runtime.set_mode("RUN")
        self.assertNotIn("local_scan", self.request(server))
        runtime.scan({5: 0}, now_ns=0)
        clock.side_effect = [0]
        self.assertEqual(self.request(server)["local_scan"], {"scan_seq": 2, "age_ms": 0})

    def test_st_and_sfc_do_not_publish_a_kop_fup_observation(self):
        runtime = Runtime([5], clock_ns=lambda: START)
        runtime.set_mode("RUN")
        self.assertEqual(runtime.scan({5: 1}), {5: 1})
        self.assertNotIn("observation", self.request(self.server_for(runtime)))
        draft = project("SFC", steps=[
            {"id": 10, "name": "Start", "x": 0, "y": 0, "initial": True, "action": None},
            {"id": 11, "name": "Aktiv", "x": 0, "y": 1, "initial": False, "action": "S5.Q0"},
        ], transitions=[{"from": source, "to": target, "operand": "S5.I0", "negated": negated}
                        for source, target, negated in ((10, 11, False), (11, 10, True))])
        runtime = self.start(draft, lambda: START)
        server = self.server_for(runtime)
        for output, executed in ((0, 10), (1, 11)):
            self.assertEqual(runtime.scan({5: 1}), {5: output})
            state = self.request(server)
            self.assertEqual(state["sfc"], {"active": 11, "executed": executed})
            self.assertNotIn("observation", state)


if __name__ == "__main__":
    unittest.main()
