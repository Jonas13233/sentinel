"""Offline-Vertrag für FUP: Projektdatei, Simulator und HTTP-Handler ohne Socket."""

from copy import deepcopy
from email.message import Message
from io import BytesIO
import json
from pathlib import Path
import signal
from tempfile import TemporaryDirectory
from threading import Lock
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

from sentinel.projects.bench_transfer import inspect_project
from dp_runner import load_project as load_dp_project
from sentinel.projects.project_store import build_runtime, load_project, save_project
from runtime import ScanError, ValidationError
from server import Handler
from sentinel.languages.st_library import preview_library


EXAMPLE = Path(__file__).resolve().parents[2] / "examples" / "funktionsplan.json"
LIMIT = 65536


def symbol(name, port, bit, address=5):
    return {"name": name, "address": address, "port": port, "bit": bit}


def node(number, kind, x, y, *operand):
    block = {"id": number, "type": kind, "x": x, "y": y}
    if operand:
        block["operand"], = operand
    return block


def wire(source, target, pin=0):
    return {"from": source, "to": target, "pin": pin}


def fup(nodes=None, wires=None, *, addresses=(5,), symbols=()):
    if nodes is None:
        nodes = [node(1, "IN", 0, 0, "S5.I0"), node(2, "OUT", 1, 0, "S5.Q0")]
    if wires is None:
        wires = [wire(1, 2)]
    return {"addresses": list(addresses), "program": "", "symbols": list(symbols),
            "graph": {"language": "FUP", "nodes": nodes, "wires": wires}}


V1 = {"addresses": [5], "program": "S5.Q0 := S5.I0;"}
V2 = {"addresses": [5], "program": "Lampe := Start;",
      "symbols": [symbol("Start", "I", 0), symbol("Lampe", "Q", 0)]}
V3 = {"addresses": [5], "program": "", "symbols": [], "graph": {
    "language": "KOP", "rungs": [{"coil": "S5.Q0", "sections": [
        {"branches": [[{"operand": "S5.I0", "negated": False}]]}]}],
}}
IN = ("graph", "nodes", 0)
OUT = ("graph", "nodes", 1)
WIRE = ("graph", "wires", 0)


def replace_at(project, path, value):
    draft = deepcopy(project)
    parent = draft
    for key in path[:-1]:
        parent = parent[key]
    parent[path[-1]] = value
    return draft


def compact(project, version=4):
    return json.dumps({"version": version, **project}, ensure_ascii=False,
                      separators=(",", ":")).encode("utf-8")


def project_at_size(size):
    # Symbolnamen dürfen bis zu 64 ASCII-Zeichen als Operand benutzt werden.
    # Mit Namen in dieser Länge und eindeutigen Signalen passt der Grenzfall
    # auch bei nur zwei Blöcken und einer Leitung in ein gültiges Schema.
    addresses = range(5, 25)
    symbols = [symbol(f"A{address:02}{port}{bit:02}", port, bit, address)
               for address in addresses for port in ("I", "Q") for bit in range(16)]
    draft = fup(addresses=addresses, symbols=symbols)
    remaining = size - len(compact(draft))
    for entry in symbols:
        count = min(remaining, 64 - len(entry["name"]))
        entry["name"] += "X" * count
        remaining -= count
        if not remaining:
            break
    if remaining:
        raise AssertionError(f"Testprojekt kann {size} Bytes nicht darstellen")
    return draft


def duplicate_key(raw, key):
    token = f'"{key}":'.encode("ascii")
    return raw.replace(token, token + b" null, " + token, 1)


class FUPAssertions(unittest.TestCase):
    def assert_profile(self, state, project):
        self.assertEqual([station["address"] for station in state["stations"]], project["addresses"])
        self.assertEqual(state["program"], project["program"])
        for field in ("symbols", "graph"):
            if field in project:
                self.assertEqual(state[field], project[field])
            else:
                self.assertNotIn(field, state)

    def assert_graph_diagnostic(self, diagnostic, location=None):
        self.assertEqual(diagnostic["field"], "graph")
        message = diagnostic["message"]
        self.assertIsInstance(message, str)
        self.assertTrue(message.strip())
        if location:
            self.assertRegex(message, location)

    def assert_graph_rejected(self, draft, location=None):
        with self.assertRaises(ValidationError) as error:
            build_runtime(draft)
        self.assert_graph_diagnostic(error.exception.diagnostic, location)


class FUPProjectTest(FUPAssertions):
    def test_example_all_masks_independent_of_node_and_wire_order(self):
        expected = fup([
            node(1, "IN", 0, 1, "Wahl"), node(2, "IN", 0, 0, "Links"),
            node(3, "IN", 0, 3, "Rechts"), node(4, "NOT", 1, 2),
            node(5, "AND", 2, 0), node(6, "AND", 2, 3), node(7, "OR", 3, 1),
            node(8, "OUT", 4, 1, "Lampe"),
        ], [wire(1, 4), wire(1, 5), wire(2, 5, 1), wire(4, 6), wire(3, 6, 1),
            wire(5, 7), wire(6, 7, 1), wire(7, 8)], symbols=[
            symbol("Wahl", "I", 0), symbol("Links", "I", 1),
            symbol("Rechts", "I", 2), symbol("Lampe", "Q", 0),
        ])
        self.assertEqual(json.loads(EXAMPLE.read_bytes()), {"version": 4, **expected})
        cases = [("Datei", expected, load_project(EXAMPLE))]
        for reverse in (("nodes",), ("wires",), ("nodes", "wires")):
            project = deepcopy(expected)
            for field in reverse:
                project["graph"][field].reverse()
            cases.append((reverse, project, build_runtime(project)))
        for case, project, runtime in cases:
            self.assert_profile(runtime.state(), project)
            self.assertEqual(runtime.mode, "STOP")
            self.assertEqual(runtime.scan({5: 7}, now_ns=0), {5: 0})
            runtime.set_mode("RUN")
            for mask in range(8):
                with self.subTest(order=case, mask=mask):
                    self.assertEqual(runtime.scan({5: mask}, now_ns=mask + 1),
                                     {5: int(mask in (3, 4, 6, 7))})
            runtime.set_mode("STOP")
            self.assertEqual(runtime.state()["stations"], [{"address": 5, "inputs": 7, "outputs": 0}])
            self.assertEqual(runtime.scan({5: 3}, now_ns=9), {5: 0})
            runtime.set_mode("RUN")
            self.assertEqual(runtime.scan({5: 3}, now_ns=10), {5: 1})

    def test_scan_fault_clears_all_outputs_requires_run_to_restart(self):
        draft = fup([node(1, "IN", 0, 0, "S5.I0"), node(2, "OUT", 1, 0, "S5.Q0"),
                     node(3, "OUT", 1, 1, "S6.Q15")], [wire(1, 2), wire(1, 3)], addresses=(5, 6))
        runtime = build_runtime(draft)
        runtime.set_mode("RUN")
        self.assertEqual(runtime.scan({5: 1, 6: 0}, now_ns=0), {5: 1, 6: 0x8000})
        with self.assertRaises(ScanError):
            runtime.scan({5: 1}, now_ns=1)  # Station fehlt im vollständigen Eingangsabbild.
        fault = runtime.state()
        self.assertEqual(fault["mode"], "STOP")
        self.assertTrue(fault["scan_error"])
        self.assertEqual(fault["stations"], [{"address": 5, "inputs": 1, "outputs": 0},
                                             {"address": 6, "inputs": 0, "outputs": 0}])
        self.assert_profile(fault, draft)
        self.assertEqual(runtime.scan({5: 1, 6: 0}, now_ns=2), {5: 0, 6: 0})
        runtime.set_mode("RUN")
        self.assertEqual(runtime.scan({5: 1, 6: 0}, now_ns=3), {5: 1, 6: 0x8000})

    def test_exact_address_id_grid_boundaries_case_and_independent_snapshots(self):
        longest = "A" * 64
        draft = fup([node(1, "IN", 0, 15, longest.lower()), node(65535, "OUT", 15, 0, "lAmPe"),
                     node(610, "IN", 14, 14, "s125.i15"), node(52, "OUT", 15, 15, "s0.q0")],
                    [wire(610, 52), wire(1, 65535)], addresses=(0, 125),
                    symbols=[symbol(longest, "I", 0, 0), symbol("Lampe", "Q", 15, 125)])
        original = deepcopy(draft)
        runtime = build_runtime(draft)
        self.assertEqual(draft, original)
        draft["graph"]["nodes"][0]["operand"] = "S0.I15"
        draft["graph"]["wires"].clear()
        draft["addresses"].reverse()
        draft["symbols"][1]["bit"] = 1
        snapshot = runtime.state()
        snapshot["graph"]["nodes"][1]["x"] = 10
        snapshot["graph"]["wires"][0]["from"] = 65535
        snapshot["symbols"][0]["bit"] = 7
        self.assert_profile(runtime.state(), original)
        runtime.set_mode("RUN")
        self.assertEqual(runtime.scan({0: 1, 125: 0}), {0: 0, 125: 0x8000})
        self.assertEqual(runtime.scan({0: 0, 125: 0x8000}), {0: 1, 125: 0})

    @unittest.skipUnless(hasattr(signal, "setitimer"), "Test benötigt einen lokalen POSIX-Timer")
    def test_maximum_complete_dag_does_not_expand_shared_paths(self):
        # Mit 64 Blöcken sind bei einem IN und einem OUT höchstens 125 Leitungen
        # in einem vollständigen DAG möglich. Der erste AND/OR bezieht beide
        # Pins aus demselben IN; danach wachsen die Pfadzahlen wie Fibonacci.
        def deadline(_signum, _frame):
            raise AssertionError("FUP-DAG mit 64 Blöcken wurde nicht rechtzeitig ausgewertet")

        for kind, demanding_value in (("OR", 0), ("AND", 1)):
            with self.subTest(kind=kind):
                nodes = [node(1, "IN", 0, 0, "S5.I0")]
                nodes.extend(node(i, kind, (i - 1) % 16, (i - 1) // 16) for i in range(2, 64))
                nodes.append(node(64, "OUT", 15, 3, "S5.Q0"))
                wires = [link for i in range(2, 64)
                         for link in (wire(i - 1, i), wire(max(1, i - 2), i, 1))] + [wire(63, 64)]
                self.assertEqual((len(nodes), len(wires)), (64, 125))
                previous = signal.signal(signal.SIGALRM, deadline)
                try:
                    signal.setitimer(signal.ITIMER_REAL, 5)
                    runtime = build_runtime(fup(nodes[::-1], wires[::-1]))
                    runtime.set_mode("RUN")
                    for i, mask in enumerate((demanding_value, 1 - demanding_value, demanding_value)):
                        self.assertEqual(runtime.scan({5: mask}, now_ns=i), {5: mask})
                finally:
                    signal.setitimer(signal.ITIMER_REAL, 0)
                    signal.signal(signal.SIGALRM, previous)
                # Ein 65. Block mit eindeutiger Position, elektrisch gültig eingeschleift.
                oversize = fup(nodes + [node(65, "NOT", 0, 4)],
                               wires[:-1] + [wire(63, 65), wire(65, 64)])
                self.assert_graph_rejected(oversize)
        self.assert_graph_rejected(fup(wires=[wire(1, 2)] * 129))

    def test_exact_schema_and_operand_fields(self):
        base = fup()
        for path, value in (
            (("graph",), None), (("graph",), {"language": "FUP", "nodes": base["graph"]["nodes"]}),
            (("graph",), {**base["graph"], "source": V1["program"]}),
            (("graph", "language"), "fup"), (("graph", "language"), "ST"),
            (("graph", "nodes"), []), (("graph", "nodes"), {}), (("graph", "wires"), {}),
            (IN, "IN"), (IN, node(1, "IN", 0, 0)), (OUT, node(2, "OUT", 1, 0)),
            (OUT, {**node(2, "OUT", 1, 0, "S5.Q0"), "text": "Fremdtext"}),
            (WIRE, {"from": 1, "to": 2}), (WIRE, {**wire(1, 2), "label": "Fremdtext"}),
            ((*IN, "type"), "in"), ((*IN, "type"), "XOR"), ((*OUT, "type"), False),
        ):
            with self.subTest(path=path, value=value):
                self.assert_graph_rejected(replace_at(base, path, value))
        for kind in ("NOT", "AND", "OR"):
            with self.subTest(kind=kind):
                links = [wire(1, 3), wire(3, 2)]
                if kind != "NOT":
                    links.append(wire(1, 3, 1))
                self.assert_graph_rejected(fup(base["graph"]["nodes"] +
                    [node(3, kind, 2, 0, "S5.I0")], links))
        for value in (" ", "(* ST *)", V1["program"], None, False):
            with self.subTest(program=value), self.assertRaises(ValueError):
                build_runtime({**base, "program": value})
        for key in ("addresses", "symbols", "program"):
            with self.subTest(missing=key), self.assertRaises(ValueError):
                build_runtime({k: v for k, v in base.items() if k != key})
        for key, value in (("version", 4), ("expected", V1), ("run_epoch", "0" * 32)):
            with self.subTest(extra=key), self.assertRaises(ValueError):
                build_runtime({**base, key: value})

    def test_id_coordinates_and_pins_are_exact_integers_and_bounded(self):
        for path, lowest, highest in (
            ((*IN, "id"), 1, 65535), ((*IN, "x"), 0, 15), ((*OUT, "y"), 0, 15),
            ((*WIRE, "from"), 1, 65535), ((*WIRE, "to"), 1, 65535), ((*WIRE, "pin"), 0, 0),
        ):
            valid_value = fup()
            for field in path:
                valid_value = valid_value[field]
            for value in (True, False, float(valid_value), str(valid_value), None, lowest - 1, highest + 1):
                with self.subTest(path=path, value=value):
                    self.assert_graph_rejected(replace_at(fup(), path, value))
        for value in (1, 2, 65535):
            with self.subTest(pin=value):
                self.assert_graph_rejected(replace_at(fup(), (*WIRE, "pin"), value))

    def test_rejects_bad_operands_and_duplicate_physical_outputs(self):
        base = fup(symbols=V2["symbols"])
        for operand in ("", "S05.I0", "S5.I00", "S5.I16", "S126.I0", "S6.I0", "S5.Q0", "Lampe",
                        "Unbekannt", "ſtart", "Start ", "S5.I0 OR TRUE", "x" * 65, 1, None):
            with self.subTest(input_operand=operand):
                self.assert_graph_rejected(replace_at(base, (*IN, "operand"), operand), r"\b1\b")
        for operand in ("", "S5.I0", "Start", "S5.Q16", "S6.Q0", "S5.Q00", "S5.Q0 := TRUE;", None):
            with self.subTest(output_operand=operand):
                self.assert_graph_rejected(replace_at(base, (*OUT, "operand"), operand), r"\b2\b")
        for first, second in (("Lampe", "S5.Q0"), ("S5.Q0", "s5.q0"), ("Lampe", "LAMPE")):
            with self.subTest(first=first, second=second):
                self.assert_graph_rejected(fup([node(1, "IN", 0, 0, "Start"),
                    node(2, "OUT", 1, 0, first), node(341, "OUT", 1, 1, second)],
                    [wire(1, 2), wire(1, 341)], symbols=V2["symbols"]), r"\b341\b")
        alias = "Z" * 65
        with self.assertRaises(ValueError):
            build_runtime(fup([node(1, "IN", 0, 0, alias), node(2, "OUT", 1, 0, "S5.Q0")],
                              symbols=[symbol(alias, "I", 0)]))

    def test_invalid_edges_and_dag_errors(self):
        nodes = fup()["graph"]["nodes"]
        not_block = node(314, "NOT", 2, 0)
        and_block = node(315, "AND", 3, 0)
        pin_one = r"\b(?:eingangs?-?)?(?:pin|eingang)\D*1\b"
        distinct_input = node(316, "IN", 4, 0, "S5.I1")
        for label, blocks, wires, location in (
            ("doppelte ID", nodes + [node(1, "IN", 2, 0, "S5.I1")], [wire(1, 2)], r"\b1\b"),
            ("doppelte Zelle", nodes + [node(321, "OUT", 1, 0, "S5.Q1")], [wire(1, 2), wire(1, 321)], None),
            ("unbekannte Quelle", nodes, [wire(42, 2)], None),
            ("unbekanntes Ziel", nodes, [wire(1, 2), wire(1, 42)], None),
            ("OUT als Quelle", nodes + [node(321, "OUT", 2, 0, "S5.Q1")], [wire(1, 2), wire(2, 321)], None),
            ("IN als Ziel", nodes + [distinct_input], [wire(1, 2), wire(316, 1)], None),
            ("NOT-Pin 1", nodes + [not_block], [wire(1, 314, 1), wire(1, 314), wire(314, 2)],
             rf"(?i)\b314\b.*{pin_one}|{pin_one}.*\b314\b|\bleitung\D*1\b"),
            ("AND-Pin 2", nodes + [and_block],
             [wire(1, 315), wire(1, 315, 1), wire(1, 315, 2), wire(315, 2)], None),
            ("gleiche Leitung zweimal", nodes, [wire(1, 2), wire(1, 2)], None),
            ("zwei Treiber", nodes + [distinct_input], [wire(1, 2), wire(316, 2)], None),
            ("Selbstverbindung", nodes + [and_block], [wire(1, 315), wire(315, 315, 1), wire(315, 2)], None),
            ("Zyklus mit Verbindung zum OUT", nodes + [not_block, and_block],
             [wire(1, 315), wire(314, 315, 1), wire(315, 314), wire(315, 2)], None),
            ("Zyklus im getrennten Teilgraphen", nodes + [not_block, node(315, "NOT", 3, 0)],
             [wire(1, 2), wire(314, 315), wire(315, 314)], None),
        ):
            with self.subTest(label=label):
                self.assert_graph_rejected(fup(blocks, wires), location)

    def test_incomplete_acyclic_projects_remain_non_executable_on_server(self):
        base = fup()
        only_input = fup([node(1, "IN", 0, 0, "S5.I0")], [])
        only_output = fup([node(2, "OUT", 1, 0, "S5.Q0")], [])
        unused_subgraph = fup(base["graph"]["nodes"] + [node(314, "NOT", 2, 0)], [wire(1, 2), wire(1, 314)])
        missing_pin_one = fup(base["graph"]["nodes"] + [node(314, "OR", 2, 0)], [wire(1, 314), wire(314, 2)])
        pin_one = r"\b(?:eingangs?-?)?(?:pin|eingang)\D*1\b"
        for draft, location in ((only_input, None), (only_output, r"\b2\b"),
                                (unused_subgraph, r"\b314\b"),
                                (missing_pin_one, rf"(?i)\b314\b.*{pin_one}|{pin_one}.*\b314\b")):
            with self.subTest(graph=draft["graph"]):
                self.assert_graph_rejected(draft, location)

    def test_file_shape_language_versions_duplicates_and_integer_spellings(self):
        base = fup()
        with TemporaryDirectory() as folder:
            path = Path(folder) / "project.json"
            runtime = build_runtime(base)
            runtime.set_mode("RUN")
            self.assertEqual(runtime.scan({5: 1}), {5: 1})
            save_project(path, runtime)
            raw = path.read_bytes()
            self.assertEqual(json.loads(raw), {"version": 4, **base})
            self.assertEqual(len(raw), len(compact(base)))
            restored = load_project(path)
            self.assert_profile(restored.state(), base)
            self.assertEqual(restored.mode, "STOP")
            self.assertEqual(restored.state()["stations"], [{"address": 5, "inputs": 0, "outputs": 0}])
            for variant in (compact(V1, 4), compact(V2, 4), compact(V3, 4),
                            compact(base, 1), compact(base, 2), compact(base, 3), compact(base, 5),
                            compact(base, True), json.dumps(base).encode(),
                            compact({**base, "program": V1["program"]}), compact({**base, "source": ""}),
                            compact(replace_at(base, ("graph", "language"), "KOP"))):
                with self.subTest(raw=variant), self.assertRaises(ValueError):
                    path.write_bytes(variant)
                    load_project(path)
            for key, good in (("version", 4), ("id", 1), ("x", 0), ("y", 0),
                              ("from", 1), ("to", 2), ("pin", 0)):
                token = f'"{key}":{good}'.encode()
                for suffix in (b".0", b"e0"):
                    with self.subTest(key=key, suffix=suffix), self.assertRaises(ValueError):
                        altered = compact(base).replace(token, token + suffix, 1)
                        self.assertNotEqual(altered, compact(base))
                        path.write_bytes(altered)
                        load_project(path)
            for key in ("version", "addresses", "symbols", "program", "graph", "language",
                        "nodes", "wires", "id", "type", "x", "y", "operand", "from", "to", "pin"):
                with self.subTest(duplicate=key), self.assertRaises(ValueError):
                    raw_duplicate = duplicate_key(compact(base), key)
                    self.assertNotEqual(raw_duplicate, compact(base))
                    self.assertEqual(json.loads(raw_duplicate), {"version": 4, **base})
                    path.write_bytes(raw_duplicate)
                    load_project(path)

    def test_compact_file_exact_byte_limit_and_atomic_rejection_above_limit(self):
        exact, over = project_at_size(LIMIT), project_at_size(LIMIT + 1)
        self.assertEqual(len(compact(exact)), LIMIT)
        self.assertEqual(len(compact(over)), LIMIT + 1)
        with TemporaryDirectory() as folder:
            path = Path(folder) / "project.json"
            save_project(path, build_runtime(exact))
            original = path.read_bytes()
            self.assertEqual(len(original), LIMIT)
            self.assertTrue(original.endswith(b"}"))
            self.assert_profile(load_project(path).state(), exact)
            with self.assertRaisesRegex(ValueError, r"64\s*KiB|65536"):
                save_project(path, build_runtime(over))
            self.assertEqual(path.read_bytes(), original)
            self.assertEqual(list(path.parent.iterdir()), [path])
            path.write_bytes(compact(over))
            with self.assertRaises(ValueError):
                load_project(path)


class MemoryHandler(Handler):
    """Die öffentlichen HTTP-Methoden direkt mit Speicherpuffern aufrufen."""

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


class FUPHandlerTest(FUPAssertions):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.server = SimpleNamespace(server_address=("127.0.0.1", 8080), server_port=8080, lock=Lock(),
                                      project=Path(folder.name) / "project.json", runtime=build_runtime(V1),
                                      run_epoch=uuid4().hex)
        save_project(self.server.project, self.server.runtime)

    def request(self, path, data=None, *, status=200):
        code, result = MemoryHandler(self.server, path, data).response
        self.assertEqual(code, status, result)
        return result

    def assert_refused(self, path, data):
        code, result = MemoryHandler(self.server, path, data).response
        self.assertIn(code, range(400, 500), result)

    def snapshot(self):
        return self.server.runtime, self.request("/api/state"), self.server.project.read_bytes()

    def assert_epoch(self, state):
        epoch = state["run_epoch"]
        self.assertIsInstance(epoch, str)
        self.assertRegex(epoch, r"\A[0-9a-f]{32}\Z")
        return epoch

    def test_validate_is_read_only_in_stop_and_run_and_diagnoses_malformed_graph(self):
        base = fup()
        path = "/api/validate"
        self.request("/api/project", {**base, "expected": V1})
        for mode in ("STOP", "RUN"):
            with self.subTest(mode=mode):
                state = self.request("/api/state")
                if mode == "RUN":
                    self.request("/api/mode", {"mode": mode, "expected": base, "run_epoch": self.assert_epoch(state)})
                before = self.snapshot()
                self.assertEqual(self.request(path, base), {"valid": True, "diagnostics": []})
                for draft in (replace_at(base, (*WIRE, "pin"), 1),
                              replace_at(base, ("graph", "wires"), []),
                              replace_at(base, (*OUT, "operand"), "Unbekannt"),
                              fup([node(1, "IN", 0, 0, "S5.I0")], [])):
                    self.assertIs((result := self.request(path, draft))["valid"], False)
                    self.assert_graph_diagnostic(result["diagnostics"][0])
                raw = json.dumps(base).encode()
                for key in ("graph", "language", "nodes", "wires", "id", "operand", "from", "pin"):
                    with self.subTest(key=key):
                        invalid = duplicate_key(raw, key)
                        self.assertNotEqual(invalid, raw)
                        self.assertEqual(json.loads(invalid), base)
                        result = self.request(path, invalid)
                        self.assertIs(result["valid"], False)
                        self.assert_graph_diagnostic(result["diagnostics"][0])
                self.assertEqual(self.snapshot(), before)

    def test_api_project_is_atomic_and_refuses_incomplete_or_oversized_graph(self):
        base = fup()
        new = replace_at(base, (*OUT, "operand"), "S5.Q1")
        self.request("/api/project", {**base, "expected": V1})
        before = self.snapshot()
        for draft in (replace_at(new, (*WIRE, "pin"), 1), replace_at(new, ("graph", "wires"), []),
                      {**new, "version": 4}, {**new, "program": V1["program"]},
                      {k: v for k, v in new.items() if k != "symbols"},
                      project_at_size(LIMIT + 1)):
            with self.subTest(graph=draft["graph"]):
                self.assertIs(self.request("/api/validate", draft)["valid"], False)
                self.assert_refused("/api/project", {**draft, "expected": base})
                self.assertEqual(self.snapshot(), before)
        raw = json.dumps({**new, "expected": base}).encode()
        self.assert_refused("/api/project", duplicate_key(raw, "pin"))
        self.assertEqual(self.snapshot(), before)
        with patch("server.save_project", side_effect=OSError("Test")):
            self.request("/api/project", {**new, "expected": base}, status=503)
        self.assertEqual(self.snapshot(), before)
        self.assert_profile(self.request("/api/project", {**new, "expected": base}), new)
        self.assert_profile(load_project(self.server.project).state(), new)

    def test_complete_expected_detects_layout_only_conflict_and_strict_types(self):
        base = fup()
        self.request("/api/project", {**base, "expected": V1})
        moved = replace_at(base, (*OUT, "x"), 15)
        state = self.request("/api/project", {**moved, "expected": base})
        epoch = self.assert_epoch(state)
        before = self.snapshot()
        self.assert_profile(state, moved)
        self.assertEqual(json.loads(before[2]), {"version": 4, **moved})
        own_draft = replace_at(moved, (*OUT, "y"), 1)
        incomplete = ({k: v for k, v in moved.items() if k != omit} for omit in moved)
        for expected in (base, V3, None, *incomplete, {**moved, "version": 4},
                         {**moved, "run_epoch": epoch}, replace_at(moved, (*OUT, "x"), 15.0),
                         replace_at(moved, (*WIRE, "pin"), False),
                         replace_at(moved, ("graph", "nodes"), moved["graph"]["nodes"][::-1])):
            with self.subTest(expected=expected):
                self.request("/api/project", {**own_draft, "expected": expected}, status=409)
                self.request("/api/mode", {"mode": "RUN", "expected": expected, "run_epoch": epoch}, status=409)
                self.assertEqual(self.snapshot(), before)
        self.assert_refused("/api/project", own_draft)
        self.assert_refused("/api/mode", {"mode": "RUN", "run_epoch": epoch})
        self.assertEqual(self.snapshot(), before)
        self.assert_profile(self.request("/api/project", {**own_draft, "expected": moved}), own_draft)

    def test_run_epoch_and_stop_even_for_delayed_run_while_already_stopped(self):
        base = fup()
        old_epoch = self.assert_epoch(self.request("/api/state"))
        self.request("/api/input", {"address": 5, "bit": 0, "value": True})
        saved = self.request("/api/project", {**base, "expected": V1})
        epoch = self.assert_epoch(saved)
        self.assertNotEqual(epoch, old_epoch)
        self.assertEqual(saved["stations"], [{"address": 5, "inputs": 1, "outputs": 0}])
        self.assertNotIn("run_epoch", self.server.runtime.state())
        before = self.snapshot()
        run = {"mode": "RUN", "expected": base}
        self.assert_refused("/api/mode", run)
        for invalid in (old_epoch, None, True, 123, [], "", "0" * 31, "0" * 33, "A" * 32):
            with self.subTest(epoch=invalid):
                self.assert_refused("/api/mode", {**run, "run_epoch": invalid})
                self.assertEqual(self.snapshot(), before)
        stale = {**run, "run_epoch": epoch}
        stopped = self.request("/api/mode", {"mode": "STOP", "run_epoch": old_epoch})
        stop_epoch = self.assert_epoch(stopped)
        self.assertNotIn(stop_epoch, (old_epoch, epoch))
        self.assertEqual(stopped["mode"], "STOP")
        self.request("/api/mode", stale, status=409)
        self.assertEqual(self.request("/api/state"), stopped)
        fresh = {**run, "run_epoch": stop_epoch}
        running = self.request("/api/mode", fresh)
        self.assertEqual(running["mode"], "RUN")
        self.assertEqual(self.assert_epoch(running), stop_epoch)
        self.server.runtime.tick()
        self.assertEqual(self.request("/api/state")["stations"][0]["outputs"], 1)
        before = self.snapshot()
        self.assert_refused("/api/project", {**V3, "expected": base})
        self.assertEqual(self.snapshot(), before)
        stopped_again = self.request("/api/mode", {"mode": "STOP"})
        self.assertEqual(stopped_again["mode"], "STOP")
        self.assertEqual(stopped_again["stations"][0]["outputs"], 0)
        self.assertNotEqual(self.assert_epoch(stopped_again), stop_epoch)
        self.request("/api/mode", fresh, status=409)
        self.assertEqual(self.request("/api/state"), stopped_again)

    def test_v1_through_v4_switch_only_via_full_project(self):
        current = V1
        base = fup()
        transitions = ((2, V2), (3, V3), (4, base), (2, V2),
                       (4, base), (3, V3), (4, base), (1, V1), (4, base), (1, V1))
        for version, project in transitions:
            with self.subTest(old=current, new_version=version):
                epoch = self.assert_epoch(self.request("/api/state"))
                before = self.snapshot()
                if current is base:
                    self.assert_refused("/api/program", {"program": V1["program"], "expected": base})
                    with self.assertRaises(ValidationError):
                        self.server.runtime.set_program(V1["program"])
                    self.assert_refused("/api/project", {**V1, "expected": base})
                    self.assertEqual(self.snapshot(), before)
                state = self.request("/api/project", {"symbols": [], **project, "expected": current})
                fresh_epoch = self.assert_epoch(state)
                self.assertNotEqual(fresh_epoch, epoch)
                self.assertEqual(state["mode"], "STOP")
                self.assert_profile(state, project)
                self.assertEqual(json.loads(self.server.project.read_bytes()), {"version": version, **project})
                restored = load_project(self.server.project)
                self.assert_profile(restored.state(), project)
                self.assertEqual(restored.mode, "STOP")
                self.request("/api/mode", {"mode": "RUN", "expected": project, "run_epoch": fresh_epoch})
                self.assertEqual(self.server.runtime.scan({5: 1}), {5: 1})
                self.request("/api/mode", {"mode": "STOP"})
                current = project

    def test_fup_rejected_by_dp_bench_and_library_profiles(self):
        base = fup()
        self.request("/api/project", {**base, "expected": V1})
        before = self.snapshot()
        with self.assertRaises(ValueError):
            load_dp_project(self.server.project)  # Nur Dateiprüfung, kein Port.
        with self.assertRaises(ValueError):
            inspect_project(base)
        self.assertTrue(self.request("/api/bench-preview", {"project": V1})["channels"])
        self.assert_refused("/api/bench-preview", {"project": base})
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
