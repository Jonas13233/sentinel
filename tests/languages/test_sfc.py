"""Offline-Vertrag für SFC: Projektdatei, Simulator, API-Handler ohne Sockets."""

from copy import deepcopy
from email.message import Message
from io import BytesIO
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
from runtime import Runtime, ScanError, ValidationError
from server import Handler
from sentinel.languages.st_library import preview_library


EXAMPLE = Path(__file__).resolve().parents[2] / "examples" / "schrittkette.json"
LIMIT = 65536
FIRST = ("graph", "steps", 0)
SECOND = ("graph", "steps", 1)
EDGE = ("graph", "transitions", 0)


def symbol(name, port, bit, address=5):
    return {"name": name, "address": address, "port": port, "bit": bit}


def step(number, name, x, y, *, initial=False, action=None):
    return {"id": number, "name": name, "x": x, "y": y, "initial": initial, "action": action}


def edge(source, target, operand="S5.I0", negated=False):
    return {"from": source, "to": target, "operand": operand, "negated": negated}


def sfc(steps=None, transitions=None, *, addresses=(5,), symbols=()):
    if steps is None:
        steps = [step(1, "Start", 1, 0, initial=True), step(2, "Aktiv", 1, 1, action="S5.Q0")]
    if transitions is None:
        transitions = [edge(1, 2)]
    return {"addresses": list(addresses), "program": "", "symbols": list(symbols),
            "graph": {"language": "SFC", "steps": steps, "transitions": transitions}}


def example():
    return sfc([
        step(1, "Start", 1, 0, initial=True), step(2, "Linksweg", 0, 1, action="Links"),
        step(3, "Rechtsweg", 2, 1, action="Rechts"), step(4, "Ende", 1, 2, action="Fertig"),
    ], [edge(1, 2, "Wahl"), edge(1, 3, "Wahl", True), edge(2, 4, "Weiter"),
        edge(3, 4, "Weiter"), edge(4, 1, "Reset")], symbols=[
        symbol("Wahl", "I", 0), symbol("Weiter", "I", 1), symbol("Reset", "I", 2),
        symbol("Links", "Q", 0), symbol("Rechts", "Q", 1), symbol("Fertig", "Q", 2),
    ])


V1 = {"addresses": [5], "program": "S5.Q0 := S5.I0;"}
V2 = {"addresses": [5], "program": "Lampe := Taster;",
      "symbols": [symbol("Taster", "I", 0), symbol("Lampe", "Q", 0)]}
V3 = {"addresses": [5], "program": "", "symbols": [], "graph": {
    "language": "KOP", "rungs": [{"coil": "S5.Q0", "sections": [
        {"branches": [[{"operand": "S5.I0", "negated": False}]]}]}],
}}
V4 = {"addresses": [5], "program": "", "symbols": [], "graph": {
    "language": "FUP", "nodes": [{"id": 1, "type": "IN", "x": 0, "y": 0, "operand": "S5.I0"},
                                 {"id": 2, "type": "OUT", "x": 1, "y": 0, "operand": "S5.Q0"}],
    "wires": [{"from": 1, "to": 2, "pin": 0}],
}}


def replace_at(project, path, value):
    draft = deepcopy(project)
    parent = draft
    for key in path[:-1]:
        parent = parent[key]
    parent[path[-1]] = value
    return draft


def compact(project, version=5):
    return json.dumps({"version": version, **project}, ensure_ascii=False,
                      separators=(",", ":")).encode("utf-8")


def duplicate_key(raw, key):
    token = f'"{key}":'.encode("ascii")
    changed = raw.replace(token, token + b"null," + token, 1)
    if changed == raw:
        raise AssertionError(f"Kein JSON-Schlüssel {key!r} in Testdaten")
    return changed


def project_at_size(size):
    addresses = range(5, 25)
    symbols = [symbol(f"A{address:02}{port}{bit:02}", port, bit, address)
               for address in addresses for port in ("I", "Q") for bit in range(16)]
    draft = sfc(addresses=addresses, symbols=symbols)
    remaining = size - len(compact(draft))
    for entry in symbols:
        count = min(remaining, 64 - len(entry["name"]))
        entry["name"] += "X" * count
        remaining -= count
        if not remaining:
            return draft
    raise AssertionError(f"Testprojekt kann {size} Bytes nicht darstellen")


def incomplete_cases():
    base = example()
    return {
        "kein Initialschritt": replace_at(base, (*FIRST, "initial"), False),
        "unerreichbarer Schritt": replace_at(base, ("graph", "transitions"), [edge(1, 2)]),
        "unbekanntes Ziel": replace_at(base, (*EDGE, "to"), 42),
        "unbekannte Aktion": replace_at(base, (*SECOND, "action"), "Unbekannt"),
        "unbekannter Eingang": replace_at(base, (*EDGE, "operand"), "Unbekannt"),
        "Alternativen nicht komplementär": replace_at(base, (*EDGE, "negated"), True),
    }


class SFCAssertions(unittest.TestCase):
    def assert_profile(self, state, project):
        self.assertEqual([station["address"] for station in state["stations"]], project["addresses"])
        self.assertEqual(state["program"], project["program"])
        for field in ("symbols", "graph"):
            if field in project:
                self.assertEqual(state[field], project[field])
            else:
                self.assertNotIn(field, state)
        self.assertNotIn("version", state)
        self.assertNotIn("stop_generation", state)
        self.assertEqual("sfc" in state, project.get("graph", {}).get("language") == "SFC")

    def assert_position(self, runtime, *, active, executed):
        position = runtime.state()["sfc"]
        self.assertEqual(position, {"active": active, "executed": executed})
        self.assertIs(type(position["active"]), int)
        self.assertIs(type(position["executed"]), type(executed))

    def assert_graph_diagnostic(self, diagnostic):
        self.assertEqual(diagnostic["field"], "graph")
        self.assertIsInstance(diagnostic["message"], str)
        self.assertTrue(diagnostic["message"].strip())

    def assert_graph_rejected(self, draft):
        with self.assertRaises(ValidationError) as error:
            build_runtime(draft)
        self.assert_graph_diagnostic(error.exception.diagnostic)


class SFCScanTest(SFCAssertions):
    def test_example_both_branches_wait_converge_and_loop_in_every_order(self):
        expected = example()
        self.assertEqual(json.loads(EXAMPLE.read_bytes()), {"version": 5, **expected})
        orders = ((), ("steps",), ("transitions",), ("steps", "transitions"))
        for choice, branch, route_output in ((1, 2, 1), (0, 3, 2)):
            for reverse in orders:
                with self.subTest(wahl=choice, reverse=reverse):
                    project = deepcopy(expected)
                    for group in reverse:
                        project["graph"][group].reverse()
                    runtime = build_runtime(project) if reverse else load_project(EXAMPLE)
                    self.assert_profile(runtime.state(), project)
                    self.assertEqual(runtime.mode, "STOP")
                    self.assertEqual(runtime.scan({5: 7}, now_ns=0), {5: 0})
                    self.assert_position(runtime, active=1, executed=None)
                    runtime.set_mode("RUN")
                    opposite = 1 - choice
                    scans = [  # Eingänge, Ausgangsmaske, nächster Schritt, ausgeführter Schritt
                        (choice | 6, 0, branch, 1),   # Weiter und Reset liegen bereits an.
                        (opposite, route_output, branch, branch),
                        (opposite, route_output, branch, branch),
                        (opposite | 6, route_output, 4, branch),
                        (3, 4, 4, 4), (0, 4, 4, 4),
                        (7, 4, 1, 4),               # Ende bleibt im Übergangsscan ausgewertet.
                        (opposite | 2, 0, 5 - branch, 1),
                        (opposite | 2, 3 - route_output, 4, 5 - branch),
                    ]
                    for now, (mask, outputs, active, executed) in enumerate(scans, 1):
                        with self.subTest(scan=now):
                            self.assertEqual(runtime.scan({5: mask}, now_ns=now), {5: outputs})
                            self.assert_position(runtime, active=active, executed=executed)
                            self.assertEqual(runtime.state()["stations"], [
                                {"address": 5, "inputs": mask, "outputs": outputs}])

    def test_terminal_step_holds_repeated_run_does_not_reset_stop_does(self):
        base = sfc(transitions=[edge(1, 2, negated=True)])
        runtime = build_runtime(base)
        runtime.set_mode("RUN")
        for now, (mask, outputs, active, executed) in enumerate([
            (1, 0, 1, 1), (0, 0, 2, 1), (0, 1, 2, 2), (1, 1, 2, 2), (0, 1, 2, 2),
        ]):
            if now == 2:
                runtime.set_mode("RUN")  # Vor dem ersten Scan des Folgeschritts, nicht danach.
                self.assert_position(runtime, active=2, executed=1)
            self.assertEqual(runtime.scan({5: mask}, now_ns=now), {5: outputs})
            self.assert_position(runtime, active=active, executed=executed)
        runtime.set_mode("STOP")
        self.assertEqual(runtime.state()["stations"], [{"address": 5, "inputs": 0, "outputs": 0}])
        self.assert_position(runtime, active=1, executed=None)
        self.assertEqual(runtime.scan({5: 0}, now_ns=10), {5: 0})
        self.assert_position(runtime, active=1, executed=None)
        runtime.set_mode("RUN")
        self.assertEqual(runtime.scan({5: 0}, now_ns=0), {5: 0})
        self.assert_position(runtime, active=2, executed=1)
        self.assertEqual(runtime.scan({5: 0}, now_ns=1), {5: 1})

    def test_resolved_operands_id_grid_boundaries_and_same_output_in_two_steps(self):
        name = "_" + "a" * 31
        alias = "Z" * 64
        project = sfc([step(65535, name, 15, 15, initial=True, action="lAmPe"),
                       step(1, "Aktiv", 0, 0, action="s125.q15"), step(8, "Aus", 0, 15)],
                      [edge(65535, 1, alias.lower()), edge(65535, 8, "s0.i0", True),
                       edge(1, 8, "s125.i15")], addresses=(0, 125),
                      symbols=[symbol(alias, "I", 0, 0), symbol("Lampe", "Q", 15, 125)])
        original = deepcopy(project)
        runtime = build_runtime(project)
        self.assertEqual(project, original)
        project["addresses"].reverse()
        project["graph"]["transitions"][0]["operand"] = "S0.I15"
        project["graph"]["steps"].clear()
        snapshot = runtime.state()
        snapshot["symbols"][0]["bit"] = 7
        snapshot["graph"]["steps"][0]["action"] = None
        snapshot["graph"]["transitions"].clear()
        snapshot["sfc"]["active"] = 8
        self.assertEqual(project_of(runtime), original)
        self.assert_position(runtime, active=65535, executed=None)
        for selector, branch in ((1, 1), (0, 8)):
            runtime.set_mode("STOP")
            runtime.set_mode("RUN")
            self.assertEqual(runtime.scan({0: selector, 125: 0x8000}, now_ns=1), {0: 0, 125: 0x8000})
            self.assert_position(runtime, active=branch, executed=65535)
            self.assertEqual(runtime.scan({0: selector, 125: 0x8000}, now_ns=2),
                             {0: 0, 125: 0x8000 if branch == 1 else 0})
            self.assert_position(runtime, active=8, executed=branch)
            self.assertEqual(runtime.scan({0: 0, 125: 0}, now_ns=3), {0: 0, 125: 0})

    def test_failure_after_prepared_transition_discards_step_and_io(self):
        for interruption in ("Zeitmessfehler", "STOP und RUN"):
            with self.subTest(interruption=interruption):
                project = {**example(), "addresses": [5, 6]}
                runtime = build_runtime(project)
                runtime.set_mode("RUN")
                runtime.scan({5: 1, 6: 0}, now_ns=100)
                self.assertEqual(runtime.scan({5: 1, 6: 0}, now_ns=101), {5: 1, 6: 0})
                self.assert_position(runtime, active=2, executed=2)
                before = runtime.state()
                seen = []
                failure = OSError("synthetischer Zeitmessfehler")

                def measure():
                    seen.append(runtime.state())
                    if len(seen) == 1:
                        return 20.0
                    # Der zweite Aufruf folgt auf die Auswertung von Aktion und Übergang 2 -> 4.
                    if interruption == "Zeitmessfehler":
                        raise failure
                    runtime.set_mode("STOP")
                    seen.append(runtime.state())
                    runtime.set_mode("RUN")
                    return 20.125

                with patch("runtime.perf_counter", side_effect=measure):
                    with self.assertRaises(ScanError) as caught:
                        runtime.scan({5: 3, 6: 42}, now_ns=102)
                self.assertEqual(seen[:2], [before, before])
                if interruption == "Zeitmessfehler":
                    self.assertIs(caught.exception.__cause__, failure)
                else:
                    self.assertEqual(seen[2]["sfc"], {"active": 1, "executed": None})
                    self.assertEqual(seen[2]["stations"][0]["outputs"], 0)
                    self.assertIsInstance(caught.exception.__cause__, ValueError)
                state = runtime.state()
                self.assertEqual(state["mode"], "STOP")
                self.assertEqual(state["scan_error"], str(caught.exception))
                self.assertEqual(state["cycle_ms"], before["cycle_ms"])
                self.assertEqual(state["stations"], [{"address": 5, "inputs": 1, "outputs": 0},
                                                     {"address": 6, "inputs": 0, "outputs": 0}])
                self.assert_position(runtime, active=1, executed=None)
                self.assertEqual(runtime.scan({5: 3, 6: 42}, now_ns=103), {5: 0, 6: 0})
                self.assert_position(runtime, active=1, executed=None)
                runtime.set_mode("RUN")
                self.assertNotIn("scan_error", runtime.state())
                self.assertEqual(runtime.scan({5: 2, 6: 42}, now_ns=0), {5: 0, 6: 0})
                self.assert_position(runtime, active=3, executed=1)


class SFCProjectTest(SFCAssertions):
    def test_exact_schema_and_types(self):
        base = sfc()
        graph = base["graph"]
        for path, value in ((("graph",), None), (("graph", "language"), "sfc"),
                            (("graph", "language"), "KOP"), (("graph", "steps"), {}),
                            (("graph", "transitions"), {}), (FIRST, []), (EDGE, "Übergang")):
            with self.subTest(path=path, value=value):
                self.assert_graph_rejected(replace_at(base, path, value))
        for path, obj in (((), base), (("graph",), graph), (FIRST, graph["steps"][0]),
                          (EDGE, graph["transitions"][0])):
            for key in obj:
                with self.subTest(path=path, missing=key):
                    remainder = {k: v for k, v in obj.items() if k != key}
                    if not path and key == "graph":
                        # Ohne Graph ist die API-Hülle weiterhin ein leeres ST-Projekt.
                        self.assertNotIn("sfc", build_runtime(remainder).state())
                    else:
                        draft = replace_at(base, path, remainder) if path else remainder
                        with self.assertRaises(ValueError):
                            build_runtime(draft)
            for field in ("sfc", "retain", "timer"):
                with self.subTest(path=path, extra=field):
                    extra = {**obj, field: None}
                    self.assert_graph_rejected(replace_at(base, path, extra) if path else extra)
        for field, value in (("program", " "), ("program", V1["program"]), ("program", False),
                             ("program", None), ("version", 5), ("expected", base), ("run_epoch", "0" * 32)):
            with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                build_runtime({**base, field: value})
        for path, low, high in (((*FIRST, "id"), 1, 65535), ((*EDGE, "from"), 1, 65535),
                                ((*EDGE, "to"), 1, 65535), ((*FIRST, "x"), 0, 15), ((*FIRST, "y"), 0, 15)):
            for value in (True, False, float(low), str(low), None, low - 1, high + 1):
                with self.subTest(path=path, value=value):
                    self.assert_graph_rejected(replace_at(base, path, value))
        for path in ((*FIRST, "initial"), (*EDGE, "negated")):
            for value in (0, 1, "true", None):
                with self.subTest(path=path, value=value):
                    self.assert_graph_rejected(replace_at(base, path, value))
        for name in ("", "_" * 33, "1Start", "A-B", "A B", "Ä", "Sſ", "Start\n", True, None, "sTArT"):
            with self.subTest(name=name):
                self.assert_graph_rejected(replace_at(base, (*SECOND, "name"), name))

    def test_operands_are_single_configured_input_or_output_channels(self):
        base = sfc(symbols=V2["symbols"])
        for operand in ("", "S05.I0", "S5.I00", "S5.I16", "S126.I0", "S6.I0", "S5.Q0", "Lampe",
                        "Unbekannt", "Taſter", "Taster ", "NOT S5.I0", "S5.I0 OR TRUE", "x" * 65, 1, None):
            with self.subTest(operand=operand):
                self.assert_graph_rejected(replace_at(base, (*EDGE, "operand"), operand))
        for action in ("", "S5.I0", "Taster", "S5.Q16", "S6.Q0", "S5.Q00", "S5.Q0 := TRUE;",
                       "S5.Q0,S5.Q1", "Lampe ", False, []):
            with self.subTest(action=action):
                self.assert_graph_rejected(replace_at(base, (*SECOND, "action"), action))

    def test_rejects_bad_links_initial_flags_and_duplicate_ids_or_cells(self):
        base = example()
        cases = {**incomplete_cases(),
                 "zwei Initialschritte": replace_at(base, (*SECOND, "initial"), True),
                 "identische ID": replace_at(base, (*SECOND, "id"), 1),
                 "identische Rasterzelle": replace_at(base, SECOND, step(2, "Linksweg", 1, 0)),
                 "unbekannte Quelle": replace_at(base, (*EDGE, "from"), 42),
                 "Selbstübergang": replace_at(base, (*EDGE, "to"), 1),
                 "gleiches Kantenpaar": replace_at(base, ("graph", "transitions", 1, "to"), 2),
                 "verschiedene aufgelöste Eingänge": replace_at(base, (*EDGE, "operand"), "S5.I1"),
                 "drei Kanten von Start": replace_at(base, ("graph", "transitions"),
                                                      base["graph"]["transitions"] + [edge(1, 4, "Wahl")])}
        for label, draft in cases.items():
            with self.subTest(invalid=label):
                self.assert_graph_rejected(draft)

    def test_step_and_transition_count_boundaries(self):
        terminal = build_runtime(sfc([step(1, "Start", 15, 15, initial=True, action="S5.Q15")], []))
        terminal.set_mode("RUN")
        self.assertEqual(terminal.scan({5: 0}, now_ns=0), {5: 0x8000})
        self.assert_position(terminal, active=1, executed=1)
        self.assert_graph_rejected(sfc([], []))
        steps = [step(i, f"Schritt_{i}", (i - 1) % 16, (i - 1) // 16, initial=i == 1)
                 for i in range(1, 33)]
        links = [link for i in range(1, 33)
                 for link in (edge(i, i % 32 + 1), edge(i, (i - 2) % 32 + 1, negated=True))]
        self.assertEqual((len(steps), len(links)), (32, 64))
        runtime = build_runtime(sfc(steps, links))
        runtime.set_mode("RUN")
        for now in range(64):
            self.assertEqual(runtime.scan({5: 1}, now_ns=now), {5: 0})
            self.assert_position(runtime, active=(now + 1) % 32 + 1, executed=now % 32 + 1)
        self.assert_graph_rejected(sfc(steps, links + [edge(1, 3)]))
        self.assert_graph_rejected(sfc(steps + [step(33, "Schritt_33", 0, 2)],
                                       [edge(i, i + 1) for i in range(1, 33)]))

    def test_v5_roundtrip_saves_source_only_and_rejects_wrong_editions_or_duplicate_keys(self):
        base = sfc()
        with TemporaryDirectory() as folder:
            path = Path(folder) / "project.json"
            runtime = build_runtime(base)
            runtime.set_mode("RUN")
            runtime.scan({5: 1}, now_ns=0)
            self.assertEqual(runtime.scan({5: 1}, now_ns=1), {5: 1})
            self.assert_position(runtime, active=2, executed=2)
            self.assertEqual(project_of(runtime), base)
            save_project(path, runtime)
            raw = path.read_bytes()
            self.assertEqual(json.loads(raw), {"version": 5, **base})
            self.assertEqual(len(raw), len(compact(base)))
            restored = load_project(path)
            self.assert_profile(restored.state(), base)
            self.assertEqual(restored.mode, "STOP")
            self.assertEqual(restored.state()["stations"], [{"address": 5, "inputs": 0, "outputs": 0}])
            self.assert_position(restored, active=1, executed=None)
            bad = [compact(base, version) for version in (1, 2, 3, 4, 6, True, 5.0, "5")]
            bad += [compact(other) for other in (V1, V2, V3, V4, {**base, "sfc": runtime.state()["sfc"]})]
            bad += [compact({k: v for k, v in base.items() if k != omit}) for omit in base]
            bad.append(json.dumps(base).encode())
            for key, value in (("version", 5), ("id", 1), ("from", 1), ("to", 2), ("x", 1), ("y", 0)):
                token = f'"{key}":{value}'.encode()
                for suffix in (b".0", b"e0"):
                    altered = compact(base).replace(token, token + suffix, 1)
                    self.assertNotEqual(altered, compact(base))
                    bad.append(altered)
            for variant in bad:
                with self.subTest(encoded=variant), self.assertRaises(ValueError):
                    path.write_bytes(variant)
                    load_project(path)
            for key in ("version", "addresses", "program", "symbols", "graph", "language", "steps",
                        "transitions", "id", "name", "x", "y", "initial", "action", "from", "to", "operand", "negated"):
                with self.subTest(duplicate=key), self.assertRaises(ValueError):
                    variant = duplicate_key(compact(base), key)
                    self.assertEqual(json.loads(variant), {"version": 5, **base})
                    path.write_bytes(variant)
                    load_project(path)

    def test_compact_file_64_kib_exactly_and_atomic_rejection_above_limit(self):
        exact, over = project_at_size(LIMIT), project_at_size(LIMIT + 1)
        self.assertEqual((len(compact(exact)), len(compact(over))), (LIMIT, LIMIT + 1))
        with TemporaryDirectory() as folder:
            path = Path(folder) / "project.json"
            save_project(path, build_runtime(exact))
            original = path.read_bytes()
            self.assertEqual(len(original), LIMIT)
            self.assertEqual(project_of(load_project(path)), exact)
            with self.assertRaises(ValueError):
                save_project(path, build_runtime(over))
            self.assertEqual(path.read_bytes(), original)
            self.assertEqual(list(path.parent.iterdir()), [path])
            path.write_bytes(compact(over))
            with self.assertRaises(ValueError):
                load_project(path)


class MemoryHandler(Handler):
    """Die HTTP-Handler-Methoden direkt mit Speicherpuffern aufrufen."""

    def __init__(self, server, path, data):
        self.server = server
        self.path = path
        self.connection = Mock()
        self.headers = Message()
        self.headers["Host"] = f"127.0.0.1:{server.server_port}"
        if data is None:
            self.do_GET()
        else:
            body = data if isinstance(data, bytes) else json.dumps(data).encode("utf-8")
            self.headers["Content-Type"] = "application/json"
            self.headers["Content-Length"] = str(len(body))
            self.rfile = BytesIO(body)
            self.do_POST()

    def send(self, code, body, mime="application/json"):
        self.response = code, body


class SFCHandlerTest(SFCAssertions):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.server = SimpleNamespace(server_address=("127.0.0.1", 8080), server_port=8080, lock=Lock(),
                                      project=Path(folder.name) / "project.json", runtime=build_runtime(V1))
        save_project(self.server.project, self.server.runtime)

    def request(self, path, data=None, *, status=200):
        code, result = MemoryHandler(self.server, path, data).response
        self.assertEqual(code, status, result)
        return result

    def assert_refused(self, path, data):
        code, result = MemoryHandler(self.server, path, data).response
        self.assertIn(code, range(400, 500), result)
        return result

    def snapshot(self):
        return self.server.runtime, self.request("/api/state"), self.server.project.read_bytes()

    def epoch(self, state):
        token = state["run_epoch"]
        self.assertIsInstance(token, str)
        self.assertRegex(token, r"\A[0-9a-f]{32}\Z")
        return token

    def test_get_stamp_belongs_to_executed_step_not_current_inputs(self):
        project = example()
        clock = Mock(return_value=0)
        runtime = Runtime([5], clock_ns=clock)
        runtime.set_graph(project["graph"], symbols=project["symbols"])
        self.server.runtime = runtime
        self.assertNotIn("sfc_scan", self.request("/api/state"))
        runtime.set_mode("RUN")
        self.assertNotIn("sfc_scan", self.request("/api/state"))
        for n, (active, executed, outputs) in enumerate([(2, 1, 0), (4, 2, 1), (4, 4, 4)], 1):
            start = n * 50_000_000
            self.assertEqual(runtime.scan({5: 3}, now_ns=start), {5: outputs})
            clock.return_value = start + 1
            state = self.request("/api/state")
            self.assertEqual(state["sfc_scan"], {"scan_seq": n, "age_ms": 1})
            self.assertEqual(state["sfc"], {"active": active, "executed": executed})
            self.assertNotIn("local_scan", state)
            self.assertIsNone(runtime.local_scan())
            self.assertNotIn("sfc_scan", runtime.state())
            self.assertEqual(project_of(runtime), project)
        response = self.request("/api/input", {"address": 5, "bit": 2, "value": True})
        self.assertNotIn("sfc_scan", response)
        clock.return_value = start + 1_500_000_000
        old = self.request("/api/state")
        self.assertEqual(old["sfc_scan"], {"scan_seq": 3, "age_ms": 1500})
        self.assertEqual(old["stations"], [{"address": 5, "inputs": 7, "outputs": 4}])
        self.assertEqual(old["sfc"], state["sfc"])
        clock.return_value -= 1
        self.assertNotIn("sfc_scan", self.request("/api/state"))
        runtime.set_mode("STOP")
        self.assertNotIn("sfc_scan", self.request("/api/state"))
        runtime.set_mode("RUN")
        self.assertNotIn("sfc_scan", self.request("/api/state"))
        runtime.scan({5: 0}, now_ns=0)
        clock.return_value = 0
        self.assertEqual(self.request("/api/state")["sfc_scan"], {"scan_seq": 4, "age_ms": 0})

    def test_validation_is_read_only_even_in_run_and_has_no_version_or_new_api(self):
        base = example()
        build = Runtime.from_graph
        with patch.object(Runtime, "from_graph", side_effect=lambda **kw: build(**kw, clock_ns=lambda: 0)):
            token = self.epoch(self.request("/api/project", {**base, "expected": V1}))
        for mode in ("STOP", "RUN"):
            with self.subTest(mode=mode):
                if mode == "RUN":
                    self.request("/api/mode", {"mode": "RUN", "expected": base, "run_epoch": token})
                    self.server.runtime.scan({5: 1}, now_ns=0)
                before = self.snapshot()
                if mode == "RUN":
                    self.assertEqual(before[1]["sfc_scan"], {"scan_seq": 1, "age_ms": 0})
                self.assertEqual(self.request("/api/validate", base), {"valid": True, "diagnostics": []})
                for label, draft in incomplete_cases().items():
                    with self.subTest(draft=label):
                        result = self.request("/api/validate", draft)
                        self.assertIs(result["valid"], False)
                        self.assert_graph_diagnostic(result["diagnostics"][0])
                raw = json.dumps(base, separators=(",", ":")).encode()
                for key in ("graph", "language", "steps", "transitions", "id", "action", "from", "negated"):
                    with self.subTest(duplicate=key):
                        duplicate = duplicate_key(raw, key)
                        self.assertEqual(json.loads(duplicate), base)
                        result = self.request("/api/validate", duplicate)
                        self.assertIs(result["valid"], False)
                        self.assert_graph_diagnostic(result["diagnostics"][0])
                self.assertIs(self.request("/api/validate", {**base, "version": 5})["valid"], False)
                self.request("/api/sfc", status=404)
                self.request("/api/sfc", base, status=404)
                self.assertEqual(self.snapshot(), before)

    def test_save_is_atomic_rejects_invalid_drafts_and_preserves_simulated_inputs(self):
        base = sfc()
        self.request("/api/project", {**base, "expected": V1})
        self.request("/api/input", {"address": 5, "bit": 0, "value": True})
        before = self.snapshot()
        draft = replace_at(base, (*SECOND, "action"), "S5.Q1")
        too_big = project_at_size(LIMIT + 1)
        for invalid in (*incomplete_cases().values(), {**draft, "version": 5}, {**draft, "sfc": None},
                        {**draft, "program": V1["program"]}, {k: v for k, v in draft.items() if k != "symbols"},
                        too_big):
            with self.subTest(invalid=list(invalid), steps=len(invalid["graph"]["steps"])):
                self.assertIs(self.request("/api/validate", invalid)["valid"], False)
                self.assert_refused("/api/project", {**invalid, "expected": base})
                self.assertEqual(self.snapshot(), before)
        raw = json.dumps({**draft, "expected": base}, separators=(",", ":")).encode()
        self.assert_refused("/api/project", duplicate_key(raw, "action"))
        with patch("server.save_project", side_effect=OSError("synthetischer Schreibfehler")):
            self.request("/api/project", {**draft, "expected": base}, status=503)
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(self.request("/api/validate", project_at_size(LIMIT)), {"valid": True, "diagnostics": []})
        state = self.request("/api/project", {**draft, "expected": base})
        self.assert_profile(state, draft)
        self.assertEqual(state["mode"], "STOP")
        self.assertEqual(state["sfc"], {"active": 1, "executed": None})
        self.assertEqual(state["stations"], [{"address": 5, "inputs": 1, "outputs": 0}])
        self.assertEqual(json.loads(self.server.project.read_bytes()), {"version": 5, **draft})
        self.assertEqual(project_of(load_project(self.server.project)), draft)

    def test_expected_compares_complete_profile_for_save_and_start(self):
        base = example()
        self.request("/api/project", {**base, "expected": V1})
        moved = replace_at(base, (*SECOND, "x"), 15)
        token = self.epoch(self.request("/api/project", {**moved, "expected": base}))
        before = self.snapshot()
        next_draft = replace_at(moved, (*SECOND, "action"), "S5.Q0")
        incomplete = ({k: v for k, v in moved.items() if k != omit} for omit in moved)
        for expected in (base, V4, None, *incomplete, {**moved, "version": 5},
                         {**moved, "sfc": before[1]["sfc"]}, {**moved, "run_epoch": token},
                         {**moved, "addresses": [6]}, {**moved, "program": "\r\n"},
                         replace_at(moved, ("symbols", 0, "bit"), 1),
                         replace_at(moved, (*SECOND, "x"), 15.0),
                         replace_at(moved, (*FIRST, "initial"), 1),
                         replace_at(moved, (*EDGE, "negated"), 0),
                         replace_at(moved, ("graph", "steps"), moved["graph"]["steps"][::-1]),
                         replace_at(moved, ("graph", "transitions"), moved["graph"]["transitions"][::-1])):
            with self.subTest(expected=expected):
                self.request("/api/project", {**next_draft, "expected": expected}, status=409)
                self.request("/api/mode", {"mode": "RUN", "expected": expected, "run_epoch": token}, status=409)
                self.assertEqual(self.snapshot(), before)
        self.assert_refused("/api/project", next_draft)
        self.assert_refused("/api/mode", {"mode": "RUN", "run_epoch": token})
        self.assert_refused("/api/mode", {"mode": "RUN", "expected": moved})
        self.assertEqual(self.snapshot(), before)
        self.assert_profile(self.request("/api/project", {**next_draft, "expected": moved}), next_draft)

    def test_epoch_rejects_delayed_run_immediately_after_scan_error_before_state_read(self):
        base = example()
        token = self.epoch(self.request("/api/project", {**base, "expected": V1}))
        start = {"mode": "RUN", "expected": base, "run_epoch": token}
        self.assertEqual(self.epoch(self.request("/api/mode", start)), token)
        runtime = self.server.runtime
        self.assertEqual(runtime.scan({5: 1}, now_ns=0), {5: 0})
        self.assertEqual(runtime.scan({5: 1}, now_ns=1), {5: 1})
        with self.assertRaises(ScanError):
            runtime.scan({}, now_ns=2)  # Kein vollständiges Eingangsabbild.
        self.request("/api/mode", start, status=409)  # Erste Handler-Anfrage nach dem Fehler; kein GET davor.
        fault = self.request("/api/state")
        fresh = self.epoch(fault)
        self.assertNotEqual(fresh, token)
        self.assertEqual(fault["mode"], "STOP")
        self.assertEqual(fault["sfc"], {"active": 1, "executed": None})
        self.assertTrue(fault["scan_error"])
        self.assertEqual(fault["stations"], [{"address": 5, "inputs": 1, "outputs": 0}])
        self.assertEqual(runtime.scan({5: 2}, now_ns=3), {5: 0})
        self.assertEqual(self.request("/api/state")["mode"], "STOP")
        self.request("/api/mode", start, status=409)
        running = self.request("/api/mode", {**start, "run_epoch": fresh})
        self.assertEqual(self.epoch(running), fresh)
        self.assertEqual(running["mode"], "RUN")
        self.assertNotIn("scan_error", running)
        self.assertEqual(running["sfc"], {"active": 1, "executed": None})
        self.assertEqual(runtime.scan({5: 2}, now_ns=0), {5: 0})
        self.assert_position(runtime, active=3, executed=1)

    def test_first_state_read_after_scan_error_already_advertises_fresh_epoch(self):
        base = sfc()
        original = self.epoch(self.request("/api/project", {**base, "expected": V1}))
        start = {"mode": "RUN", "expected": base, "run_epoch": original}
        self.request("/api/mode", start)
        with self.assertRaises(ScanError):
            self.server.runtime.scan({})
        state = self.request("/api/state")  # Vor jedem weiteren RUN-Vergleich.
        fresh = self.epoch(state)
        self.assertNotEqual(fresh, original)
        self.assertEqual(state["mode"], "STOP")
        self.assertEqual(self.request("/api/state"), state)
        self.assertEqual(self.request("/api/mode", {**start, "run_epoch": fresh})["mode"], "RUN")

    def test_epoch_changes_on_identical_replacement_and_every_stop(self):
        base = sfc()
        token = self.epoch(self.request("/api/project", {**base, "expected": V1}))
        original = self.server.runtime
        start = {"mode": "RUN", "expected": base, "run_epoch": token}
        state = self.request("/api/project", {**base, "expected": base})
        self.assertIsNot(self.server.runtime, original)
        self.assertEqual(self.server.runtime.stop_generation, original.stop_generation)
        self.assertNotEqual(self.epoch(state), token)
        self.request("/api/mode", start, status=409)
        self.assertEqual(self.request("/api/state"), state)
        for _ in range(2):
            stale = {**start, "run_epoch": self.epoch(state)}
            stopped = self.request("/api/mode", {"mode": "STOP", "run_epoch": token})
            self.assertEqual(stopped["mode"], "STOP")
            self.assertNotEqual(self.epoch(stopped), stale["run_epoch"])
            self.request("/api/mode", stale, status=409)
            self.assertEqual(self.request("/api/state"), stopped)
            state = stopped

    def test_st_client_without_epoch_still_allowed_but_old_explicit_epoch_is_refused(self):
        current = V1
        for project in (V1, V2):
            with self.subTest(symbols="symbols" in project):
                token = self.epoch(self.request("/api/project", {**project, "expected": current}))
                legacy = {"mode": "RUN", "expected": project} if "symbols" in project else {"mode": "RUN"}
                self.request("/api/mode", legacy)
                with self.assertRaises(ScanError):
                    self.server.runtime.scan({})
                self.request("/api/mode", {**legacy, "run_epoch": token}, status=409)
                self.assertEqual(self.request("/api/mode", legacy)["mode"], "RUN")
                self.request("/api/mode", {"mode": "STOP"})
                current = project

    def test_language_switch_only_via_full_project_and_live_position_is_sfc_only(self):
        base = sfc()
        current = V1
        for version, project in ((5, base), (2, V2), (5, base), (3, V3), (5, base), (4, V4), (5, base), (1, V1)):
            with self.subTest(old=current.get("graph", {}).get("language", "ST"), version=version):
                before = self.snapshot()
                if current is base:
                    self.assert_refused("/api/program", {"program": V1["program"], "expected": base})
                    self.assert_refused("/api/project", {**V1, "expected": base})
                    with self.assertRaises(ValidationError):
                        self.server.runtime.set_program(V1["program"])
                    self.assertEqual(self.snapshot(), before)
                state = self.request("/api/project", {"symbols": [], **project, "expected": current})
                self.assert_profile(state, project)
                self.assertNotEqual(self.epoch(state), self.epoch(before[1]))
                self.assertEqual(state["mode"], "STOP")
                self.assertEqual(json.loads(self.server.project.read_bytes()), {"version": version, **project})
                self.assert_profile(load_project(self.server.project).state(), project)
                start = {"mode": "RUN", "expected": project, "run_epoch": self.epoch(state)}
                self.request("/api/mode", start)
                runtime = self.server.runtime
                if version == 5:
                    self.assertEqual(runtime.scan({5: 1}, now_ns=0), {5: 0})
                    self.assertEqual(self.request("/api/mode", start)["sfc"], {"active": 2, "executed": 1})
                self.assertEqual(runtime.scan({5: 1}, now_ns=1), {5: 1})
                self.assert_profile(self.request("/api/state"), project)
                self.assert_refused("/api/project", {**base, "expected": project})
                stopped = self.request("/api/mode", {"mode": "STOP"})
                self.assertEqual(stopped["stations"][0]["outputs"], 0)
                if version == 5:
                    self.assertEqual(stopped["sfc"], {"active": 1, "executed": None})
                self.assertEqual(project_of(runtime), project)
                current = project

    def test_sfc_is_rejected_by_real_io_profiles_and_st_library(self):
        base = sfc()
        addresses, dp_runtime = load_dp_project(self.server.project)
        self.assertEqual(addresses, tuple(V1["addresses"]))
        self.assertEqual(project_of(dp_runtime), V1)
        self.request("/api/project", {**base, "expected": V1})
        before = self.snapshot()
        with self.assertRaises(ValueError):
            load_dp_project(self.server.project)  # Nur Dateileser; kein Feldbus/Port.
        with self.assertRaises(ValueError):
            inspect_project(base)
        mapping = {"S5.I0": "S3.I0", "S5.Q0": "S2.Q0"}
        with self.assertRaises(ValueError):
            prepare_transfer(base, mapping)
        self.assertTrue(self.request("/api/bench-preview", {"project": V1, "mapping": mapping})["truth"])
        self.assert_refused("/api/bench-preview", {"project": base})
        self.assert_refused("/api/bench-preview", {"project": base, "mapping": mapping})
        source = ("(* SENTINEL LIBRARY Grund 1.0.0 *)\nFUNCTION Grund_Frei_V1_0_0 : BOOL\n"
                  "VAR_INPUT Freigabe : BOOL; END_VAR\nGrund_Frei_V1_0_0 := Freigabe;\nEND_FUNCTION\n")
        self.assertIs(preview_library(source, base)["valid"], False)
        self.assertIs(self.request("/api/library-preview", {"source": source, "project": V1})["valid"], True)
        code, result = MemoryHandler(self.server, "/api/library-preview", {"source": source, "project": base}).response
        if code == 200:
            self.assertIs(result["valid"], False)
        else:
            self.assertIn(code, range(400, 500), result)
        self.assertEqual(self.snapshot(), before)


if __name__ == "__main__":
    unittest.main()
