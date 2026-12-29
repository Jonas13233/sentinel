"""Offline-Vertrag für ausführbare KOP-Projekte (Datei, Simulator, Handler)."""

from concurrent.futures import Future
from contextlib import contextmanager
from copy import deepcopy
from email.message import Message
from io import BytesIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Lock, Thread, current_thread
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

from sentinel.projects.bench_transfer import inspect_project
from dp_runner import load_project as load_dp_project
from sentinel.projects.project_store import build_runtime, load_project, save_project
from runtime import Runtime, ValidationError
from server import Handler
from sentinel.languages.st_library import preview_library


EXAMPLE = Path(__file__).resolve().parents[2] / "examples" / "kontaktplan.json"
LIMIT = 64 * 1024
V1 = {"addresses": [5], "program": "S5.Q0 := S5.I0;"}
V2 = {"addresses": [5], "program": "Lampe := Start;", "symbols": [
    {"name": "Start", "address": 5, "port": "I", "bit": 0},
    {"name": "Lampe", "address": 5, "port": "Q", "bit": 0},
]}
RUNG = ("graph", "rungs", 0)
SECTION = (*RUNG, "sections", 0)
BRANCH = (*SECTION, "branches", 0)
CONTACT = (*BRANCH, 0)


def contact(operand="S5.I0", negated=False):
    return {"operand": operand, "negated": negated}


def section(*branches):
    return {"branches": [list(branch) for branch in branches]}


def rung(coil="S5.Q0", *sections):
    return {"coil": coil, "sections": list(sections) or [section([contact()])]}


def kop(*rungs, addresses=(5,), symbols=()):
    return {"addresses": list(addresses), "symbols": list(symbols), "program": "",
            "graph": {"language": "KOP", "rungs": list(rungs) or [rung()]}}


def replace_at(project, path, value):
    draft = deepcopy(project)
    parent = draft
    for key in path[:-1]:
        parent = parent[key]
    parent[path[-1]] = value
    return draft


def full_section(operand="S5.I0"):
    return section(*([contact(operand) for _ in range(8)] for _ in range(8)))


def oversized_project():
    # Alle graphischen Grenzen werden eingehalten, selbst kompaktes JSON ist >64 KiB.
    alias = "E" * 64
    return kop(*(rung(f"S5.Q{bit}", full_section(alias)) for bit in range(16)),
               symbols=[{"name": alias, "address": 5, "port": "I", "bit": 0}])


class KOPAssertions(unittest.TestCase):
    def assert_profile(self, state, project):
        self.assertEqual([station["address"] for station in state["stations"]], project["addresses"])
        self.assertEqual(state["program"], project["program"])
        for field in ("symbols", "graph"):
            if field in project:
                self.assertEqual(state[field], project[field])
            else:
                self.assertNotIn(field, state)

    def assert_location(self, diagnostic, *locations):
        self.assertEqual(diagnostic["field"], "graph")
        message = diagnostic["message"]
        self.assertIsInstance(message, str)
        self.assertTrue(message.strip())
        for kind, number in zip(("Netzwerk", "Abschnitt", "Zweig", "Kontakt"), locations):
            self.assertRegex(message, rf"\b{kind}\s+{number}\b")

    def assert_graph_rejected(self, project, *locations):
        with self.assertRaises(ValidationError) as error:
            build_runtime(project)
        self.assert_location(error.exception.diagnostic, *locations)


class KOPProjectTest(KOPAssertions):
    def test_example_all_input_combinations_stop_and_persistence(self):
        expected = kop(rung("Lampe", section([contact("Start")]),
                           section([contact("Freigabe")], [contact("Hand")]),
                           section([contact("Sperre", True)])),
                       symbols=[V2["symbols"][0],
                                {"name": "Freigabe", "address": 5, "port": "I", "bit": 1},
                                {"name": "Hand", "address": 5, "port": "I", "bit": 2},
                                {"name": "Sperre", "address": 5, "port": "I", "bit": 3},
                                V2["symbols"][1]])
        self.assertEqual(json.loads(EXAMPLE.read_text(encoding="utf-8")), {"version": 3, **expected})
        runtime = load_project(EXAMPLE)
        self.assert_profile(runtime.state(), expected)
        self.assertEqual(runtime.mode, "STOP")
        self.assertEqual(runtime.scan({5: 3}, now_ns=0), {5: 0})
        runtime.set_mode("RUN")
        for mask in range(16):
            with self.subTest(inputs=mask):
                start, permit, hand, lockout = (bool(mask & (1 << bit)) for bit in range(4))
                wanted = int(start and (permit or hand) and not lockout)
                self.assertEqual(runtime.scan({5: mask}, now_ns=mask + 1), {5: wanted})
        self.assertEqual(runtime.scan({5: 3}, now_ns=17), {5: 1})
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "kop.json"
            save_project(path, runtime)
            self.assertEqual(json.loads(path.read_text(encoding="utf-8")), {"version": 3, **expected})
            restored = load_project(path)
            self.assert_profile(restored.state(), expected)
            self.assertEqual(restored.mode, "STOP")
            self.assertEqual(restored.state()["stations"], [{"address": 5, "inputs": 0, "outputs": 0}])
        runtime.set_mode("STOP")
        self.assertEqual(runtime.state()["stations"], [{"address": 5, "inputs": 3, "outputs": 0}])
        self.assertEqual(runtime.scan({5: 5}, now_ns=18), {5: 0})
        runtime.set_mode("RUN")
        self.assertEqual(runtime.scan({5: 5}, now_ns=19), {5: 1})

    def test_address_endpoints_branch_series_aliases_and_independent_snapshots(self):
        longest = "A" * 64
        project = kop(rung("lAmPe", section([contact(longest.lower()), contact("s125.i15")],
                                             [contact("S0.I0", True)])),
                      rung("s0.q0", section([contact("S125.I0")])), addresses=(0, 125), symbols=[
                          {"name": longest, "address": 125, "port": "I", "bit": 0},
                          {"name": "Lampe", "address": 125, "port": "Q", "bit": 15},
                      ])
        original = deepcopy(project)
        runtime = build_runtime(project)
        self.assertEqual(project, original)
        self.assert_profile(runtime.state(), original)
        project["graph"]["rungs"][0]["coil"] = "S0.Q15"
        snapshot = runtime.state()
        snapshot["graph"]["rungs"][0]["sections"][0]["branches"][0][0]["operand"] = "S0.I15"
        snapshot["symbols"][0]["bit"] = 15
        self.assert_profile(runtime.state(), original)
        runtime.set_mode("RUN")
        for now, (inputs, outputs) in enumerate((
            ({0: 1, 125: 1}, {0: 1, 125: 0}),
            ({0: 1, 125: 32768}, {0: 0, 125: 0}),
            ({0: 1, 125: 32769}, {0: 1, 125: 32768}),
            ({0: 0, 125: 0}, {0: 0, 125: 32768}),
        )):
            self.assertEqual(runtime.scan(inputs, now_ns=now), outputs)

    def test_rejects_bad_operands_and_coils_including_duplicate_physical_coil(self):
        for operand in ("S05.I0", "S5.I00", "S5.I16", "S126.I0", "S6.I0", "S5.Q0", "Lampe",
                        "Unbekannt", "ſtart", "Start ", "TRUE", "S5.I0 OR TRUE", "x" * 65, 1, None):
            with self.subTest(operand=operand):
                self.assert_graph_rejected(kop(rung("Lampe", section([contact(operand)])),
                                               symbols=V2["symbols"]), 1, 1, 1, 1)
        for coil in ("S5.I0", "Start", "S5.Q16", "S6.Q0", "S5.Q00", "S5.Q0 := TRUE;", None):
            with self.subTest(coil=coil):
                self.assert_graph_rejected(kop(rung(coil), symbols=V2["symbols"]), 1)
        for first, second in (("Lampe", "S5.Q0"), ("S5.Q0", "s5.q0"), ("Lampe", "LAMPE")):
            with self.subTest(first=first, second=second):
                self.assert_graph_rejected(kop(rung(first), rung(second), symbols=V2["symbols"]), 2)
        too_long = "A" * 65
        with self.assertRaises(ValueError):
            build_runtime(kop(rung("S5.Q0", section([contact(too_long)])),
                              symbols=[{"name": too_long, "address": 5, "port": "I", "bit": 0}]))
        for addresses, symbols in (([5, 5], []), ([2], []), ([True], []),
                                   ([5], [{**V2["symbols"][0], "address": 6}]),
                                   ([5], [*V2["symbols"], {**V2["symbols"][0], "name": "sTART", "bit": 1}])):
            with self.subTest(addresses=addresses, symbols=symbols), self.assertRaises(ValueError):
                build_runtime(kop(addresses=addresses, symbols=symbols))

    def test_exact_graph_schema_boolean_contacts_and_no_empty_groups(self):
        for path, value, locations in (
            (("graph",), None, ()),
            (("graph",), {"language": "ST", "rungs": []}, ()),
            (("graph",), {**kop()["graph"], "source": V1["program"]}, ()),
            (("graph", "rungs"), [], ()),
            (RUNG, {**rung(), "comment": "Fremdtext"}, (1,)),
            (RUNG, {"sections": rung()["sections"]}, (1,)),
            ((*RUNG, "sections"), [], (1,)),
            (SECTION, {"branches": [], "coil": "S5.Q0"}, (1, 1)),
            ((*SECTION, "branches"), [], (1, 1)),
            ((*SECTION, "branches"), [contact()], (1, 1, 1)),
            (BRANCH, [], (1, 1, 1)),
            (CONTACT, "S5.I0", (1, 1, 1, 1)),
            (CONTACT, {"operand": "S5.I0"}, (1, 1, 1, 1)),
            (CONTACT, {**contact(), "text": "S5.I1"}, (1, 1, 1, 1)),
            *(((*CONTACT, "negated"), value, (1, 1, 1, 1)) for value in (0, 1, "false", None)),
        ):
            with self.subTest(path=path, value=value):
                self.assert_graph_rejected(replace_at(kop(), path, value), *locations)
        for value in (" ", "\r\n", "(* Kommentar *)", V1["program"], None, False):
            with self.subTest(program=value), self.assertRaises(ValueError):
                build_runtime({**kop(), "program": value})
        for field in ("addresses", "symbols", "program"):
            with self.subTest(missing=field), self.assertRaises(ValueError):
                build_runtime({key: value for key, value in kop().items() if key != field})
        for key, value in (("version", 3), ("source", V1["program"]), ("run_epoch", "0" * 32)):
            with self.subTest(extra=key), self.assertRaises(ValueError):
                build_runtime({**kop(), key: value})

    def test_inclusive_graph_limits_and_one_over(self):
        for project, output in (
            (kop(*(rung(f"S5.Q{i}") for i in range(16))), 0xFFFF),
            (kop(rung("S5.Q0", *(section([contact()]) for _ in range(16)))), 1),
            (kop(rung("S5.Q0", full_section()), rung("S5.Q1", full_section())), 3),
        ):
            with self.subTest(output=output, graph=project["graph"]):
                runtime = build_runtime(project)
                self.assert_profile(runtime.state(), project)
                runtime.set_mode("RUN")
                self.assertEqual(runtime.scan({5: 1}), {5: output})
        for project, locations in (
            (kop(*(rung(f"S5.Q{i}") for i in range(16)), rung("S6.Q0"), addresses=(5, 6)), ()),
            (kop(rung("S5.Q0", *(section([contact()]) for _ in range(17)))), (1,)),
            (kop(rung("S5.Q0", section(*([contact()] for _ in range(9))))), (1, 1)),
            (kop(rung("S5.Q0", section([contact()] * 9))), (1, 1, 1)),
            (kop(rung("S5.Q0", full_section(), section([contact()]))), (1,)),
        ):
            with self.subTest(locations=locations):
                self.assert_graph_rejected(project, *locations)

    def test_legacy_set_program_cannot_replace_kop_in_stop(self):
        project = kop(rung("Lampe", section([contact("Start")])), symbols=V2["symbols"])
        runtime = build_runtime(project)
        self.assertEqual(runtime.mode, "STOP")
        runtime.set_input(5, 0, True)
        before = runtime.state()
        for text in ("", V1["program"]):
            for kwargs in ({}, {"symbols": []}):
                with self.subTest(text=text, kwargs=kwargs):
                    with self.assertRaises(ValidationError) as error:
                        runtime.set_program(text, **kwargs)
                    self.assertEqual(error.exception.diagnostic["field"], "program")
                    self.assertEqual(runtime.state(), before)
        runtime.set_mode("RUN")
        self.assertEqual(runtime.scan({5: 1}, now_ns=0), {5: 1})

    def test_v3_canonical_file_limit_without_trailing_lf(self):
        long_alias, short_alias = "E" * 64, "Kurzer"
        base_operand = "S5.I0"
        base = kop(*(rung(f"S5.Q{bit}", full_section()) for bit in range(16)), symbols=[
            {"name": alias, "address": 5, "port": "I", "bit": bit}
            for bit, alias in enumerate((long_alias, short_alias))
        ])

        def compact(project):
            return json.dumps({"version": 3, **project}, ensure_ascii=False,
                              separators=(",", ":")).encode("utf-8")

        def project_at_size(size):
            project = deepcopy(base)
            # Die langen Aliase füllen 59 Bytes je Kontakt, die kurzen eines.
            long_count, short_count = divmod(size - len(compact(base)),
                                             len(long_alias) - len(base_operand))
            self.assertEqual(len(short_alias) - len(base_operand), 1)
            contacts = (item for network in project["graph"]["rungs"]
                        for group in network["sections"] for branch in group["branches"]
                        for item in branch)
            for alias, count in ((long_alias, long_count), (short_alias, short_count)):
                for _ in range(count):
                    next(contacts)["operand"] = alias
            self.assertEqual(len(compact(project)), size)
            return project

        exact = project_at_size(65536)
        over = project_at_size(65537)
        oversized_runtime = build_runtime(over)
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "kop.json"
            save_project(path, build_runtime(exact))
            original = path.read_bytes()
            self.assertEqual(len(original), 65536)
            self.assertTrue(original.endswith(b"}"))
            self.assert_profile(load_project(path).state(), exact)
            with self.assertRaisesRegex(ValueError, r"64\s*KiB|65536"):
                save_project(path, oversized_runtime)
            self.assertEqual(path.read_bytes(), original)
            path.write_bytes(compact(over))
            with self.assertRaisesRegex(ValueError, r"zu groß|64\s*KiB|65536"):
                load_project(path)

    def test_file_shape_versions_and_64_kib_limit(self):
        project = kop()
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "kop.json"
            save_project(path, build_runtime(project))
            original = path.read_bytes()
            self.assertEqual(json.loads(original), {"version": 3, **project})
            with self.assertRaises(ValueError):
                save_project(path, build_runtime(oversized_project()))
            self.assertEqual(path.read_bytes(), original)
            self.assertEqual(list(path.parent.iterdir()), [path])
            padded = original.ljust(LIMIT, b" ")
            path.write_bytes(padded)
            self.assert_profile(load_project(path).state(), project)
            path.write_bytes(padded + b" ")
            with self.assertRaises(ValueError):
                load_project(path)
            for versioned in ({"version": 3, **V1}, {"version": 3, **V2},
                              {"version": 3, **project, "program": V1["program"]},
                              {"version": 3, **project, "source": V1["program"]},
                              {"version": 3, **project, "run_epoch": "0" * 32},
                              {"version": 3.0, **project},
                              {"version": 1, **project}, {"version": 2, **project}, project):
                with self.subTest(versioned=versioned):
                    path.write_text(json.dumps(versioned), encoding="utf-8")
                    with self.assertRaises(ValueError):
                        load_project(path)


class MemoryHandler(Handler):
    """Öffentliche Handler-Methoden ohne Listener, Socket oder laufenden Takt."""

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


class KOPHandlerTest(KOPAssertions):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / "project.json"
        self.server = SimpleNamespace(server_address=("127.0.0.1", 8080), server_port=8080,
                                      lock=Lock(), project=path, runtime=build_runtime(V1),
                                      run_epoch=uuid4().hex)
        save_project(path, self.server.runtime)

    def request(self, path, data=None, *, status=200):
        code, result = MemoryHandler(self.server, path, data).response
        self.assertEqual(code, status, result)
        return result

    def assert_refused(self, path, data):
        # Die Spezifikation verlangt Ablehnung, nicht einen bestimmten 4xx-Code.
        code, response = MemoryHandler(self.server, path, data).response
        self.assertIn(code, range(400, 500), response)

    def snapshot(self):
        return self.server.runtime, self.request("/api/state"), self.server.project.read_bytes()

    def assert_run_epoch(self, state):
        epoch = state["run_epoch"]
        self.assertIsInstance(epoch, str)
        self.assertRegex(epoch, r"\A[0-9a-f]{32}\Z")
        return epoch

    def test_validation_is_read_only_and_reports_precise_graph_error(self):
        project = kop(rung(), rung("S5.Q1", section([contact()]),
                                  section([contact()], [contact(), contact("S5.I1")])))
        location = ("graph", "rungs", 1, "sections", 1, "branches", 1, 1, "negated")
        broken = replace_at(project, location, 1)
        for mode in ("STOP", "RUN"):
            with self.subTest(mode=mode):
                self.request("/api/mode", {"mode": mode})
                before = self.snapshot()
                self.assertEqual(self.request("/api/validate", project), {"valid": True, "diagnostics": []})
                result = self.request("/api/validate", broken)
                self.assertIs(result["valid"], False)
                self.assertTrue(result["diagnostics"])
                self.assert_location(result["diagnostics"][0], 2, 2, 2, 2)
                self.assertEqual(self.snapshot(), before)

    def test_validate_reports_duplicate_graph_fields_in_raw_json(self):
        project = kop()
        body = json.dumps(project).encode("utf-8")
        before = self.snapshot()
        for key in ("graph", "language", "rungs", "coil", "sections", "branches", "operand", "negated"):
            with self.subTest(key=key):
                token = f'"{key}":'.encode("utf-8")
                self.assertEqual(body.count(token), 1)
                raw = body.replace(token, token + b" null, " + token, 1)
                self.assertEqual(json.loads(raw), project)  # Last-wins würde es akzeptieren.
                result = self.request("/api/validate", raw)
                self.assertIs(result["valid"], False)
                self.assertTrue(result["diagnostics"])
                self.assert_location(result["diagnostics"][0])
                self.assertEqual(self.snapshot(), before)

    def test_run_requires_complete_exact_expected_and_legacy_program_cannot_change_kop(self):
        project = kop()
        initial_epoch = self.assert_run_epoch(self.request("/api/state"))
        inputs = self.request("/api/input", {"address": 5, "bit": 0, "value": True})
        self.assertEqual(self.assert_run_epoch(inputs), initial_epoch)
        # Der spätere Vergleich des gesamten RUN-Stands enthält auch das Probenalter.
        build = Runtime.from_graph
        with patch.object(Runtime, "from_graph", side_effect=lambda **kw: build(**kw, clock_ns=lambda: 0)):
            state = self.request("/api/project", {**project, "expected": V1})
        epoch = self.assert_run_epoch(state)
        self.assertNotEqual(epoch, initial_epoch)
        self.assert_profile(state, project)
        self.assertEqual(state["mode"], "STOP")
        self.assertEqual(state["stations"][0]["inputs"], 1)
        self.assertNotIn("run_epoch", self.server.runtime.state())
        self.assertEqual(json.loads(self.server.project.read_bytes()), {"version": 3, **project})
        before = self.snapshot()
        self.assertEqual(self.assert_run_epoch(before[1]), epoch)
        for draft in (None, "", V1, {**project, "version": 3}, {**project, "run_epoch": epoch},
                      replace_at(project, (*CONTACT, "negated"), 0),
                      replace_at(project, (*RUNG, "coil"), "S5.Q1"),
                      *({key: value for key, value in project.items() if key != omit} for omit in project)):
            with self.subTest(expected=draft):
                self.request("/api/mode", {"mode": "RUN", "expected": draft, "run_epoch": epoch}, status=409)
                self.request("/api/project", {**project, "expected": draft}, status=409)
                self.assertEqual(self.snapshot(), before)
        self.request("/api/mode", {"mode": "RUN", "run_epoch": epoch}, status=409)
        self.assert_refused("/api/project", project)  # Kein expected.
        for expected in ("", V1, project):
            for program in ("", V1["program"]):
                self.assert_refused("/api/program", {"program": program, "expected": expected})
        self.assertEqual(self.snapshot(), before)

        running_state = self.request("/api/mode", {"mode": "RUN", "expected": project, "run_epoch": epoch})
        self.assertEqual(running_state["mode"], "RUN")
        self.assertEqual(self.assert_run_epoch(running_state), epoch)
        self.server.runtime.tick()
        self.assertEqual(self.request("/api/state")["stations"][0]["outputs"], 1)
        running = self.snapshot()
        self.assertEqual(running[1]["observation"]["age_ms"], 0)
        self.assert_refused("/api/project", {**kop(rung("S5.Q1")), "expected": project})
        self.assertEqual(self.snapshot(), running)
        self.assertEqual(self.request("/api/mode", {"mode": "STOP"})["stations"][0]["outputs"], 0)

    def test_v3_run_rejects_missing_invalid_and_replaced_epoch(self):
        project = kop()
        old_epoch = self.assert_run_epoch(self.request("/api/state"))
        state = self.request("/api/project", {**project, "expected": V1})
        self.assertNotEqual(self.assert_run_epoch(state), old_epoch)
        before = self.snapshot()
        run = {"mode": "RUN", "expected": project}
        self.assert_refused("/api/mode", run)
        self.assertEqual(self.snapshot(), before)
        for invalid in (None, True, 123, [], "", "0" * 31, "0" * 33, "A" * 32, "g" * 32):
            with self.subTest(run_epoch=invalid):
                self.assert_refused("/api/mode", {**run, "run_epoch": invalid})
                self.assertEqual(self.snapshot(), before)
        self.request("/api/mode", {**run, "run_epoch": old_epoch}, status=409)
        self.assertEqual(self.snapshot(), before)

    def test_delayed_v3_run_cannot_overtake_confirmed_stop_even_in_stop(self):
        project = kop()
        old_epoch = self.assert_run_epoch(self.request("/api/state"))
        self.request("/api/project", {**project, "expected": V1})
        self.request("/api/input", {"address": 5, "bit": 0, "value": True})
        visible = self.request("/api/state")
        self.assertEqual(visible["mode"], "STOP")
        delayed_run = {"mode": "RUN", "expected": project, "run_epoch": self.assert_run_epoch(visible)}

        # Bereits STOP: Auch mit veralteter Epoch muss STOP bestätigt werden und rotieren.
        stopped = self.request("/api/mode", {"mode": "STOP", "run_epoch": old_epoch})
        self.assertEqual(stopped["mode"], "STOP")
        stop_epoch = self.assert_run_epoch(stopped)
        self.assertNotEqual(stop_epoch, delayed_run["run_epoch"])
        self.assertNotEqual(stop_epoch, old_epoch)
        self.assertEqual(stopped["stations"][0]["outputs"], 0)
        before = self.snapshot()
        self.request("/api/mode", delayed_run, status=409)
        self.assertEqual(self.snapshot(), before)

        visible = self.request("/api/state")
        fresh_epoch = self.assert_run_epoch(visible)
        self.assertEqual(fresh_epoch, stop_epoch)
        explicit_run = {**delayed_run, "run_epoch": fresh_epoch}
        self.assertEqual(self.request("/api/mode", explicit_run)["mode"], "RUN")
        self.server.runtime.tick()
        self.assertEqual(self.request("/api/state")["stations"][0]["outputs"], 1)
        stopped_again = self.request("/api/mode", {"mode": "STOP"})
        self.assertEqual(stopped_again["mode"], "STOP")
        self.assertNotEqual(self.assert_run_epoch(stopped_again), stop_epoch)
        self.assertEqual(stopped_again["stations"][0]["outputs"], 0)
        before = self.snapshot()
        self.request("/api/mode", explicit_run, status=409)
        self.assertEqual(self.snapshot(), before)

    @contextmanager
    def delay_mode_post_before_lock(self, payload):
        """Hält einen echten POST an, bevor er den Server-Lock erwirbt."""
        at_lock, proceed = Event(), Event()
        lock = self.server.lock
        reply = Future()
        timeout = 5

        def post():
            try:
                reply.set_result(MemoryHandler(self.server, "/api/mode", payload).response)
            except BaseException as exc:
                reply.set_exception(exc)

        worker = Thread(target=post, name=f"delayed-{payload['mode']}", daemon=True)

        class Gate:
            def __enter__(self):
                if current_thread() is worker:
                    at_lock.set()
                    if not proceed.wait(timeout):
                        raise AssertionError(f"{worker.name} nicht freigegeben")
                if not lock.acquire(timeout=timeout):
                    raise AssertionError("Server-Lock nicht verfügbar")
                return self

            def __exit__(self, *_):
                lock.release()

        with patch.object(self.server, "lock", Gate()):
            worker.start()
            try:
                self.assertTrue(at_lock.wait(timeout), f"{worker.name} nicht vor dem Server-Lock")
                yield reply
            finally:
                proceed.set()
                worker.join(timeout=timeout)
                self.assertFalse(worker.is_alive(), f"{worker.name} nicht beendet")

    def test_concurrent_stop_before_run_rejects_stale_run(self):
        project = kop()
        self.request("/api/project", {**project, "expected": V1})
        visible = self.request("/api/input", {"address": 5, "bit": 0, "value": True})
        self.assertEqual(visible["mode"], "STOP")
        epoch = self.assert_run_epoch(visible)
        run = {"mode": "RUN", "expected": project, "run_epoch": epoch}

        with self.delay_mode_post_before_lock(run) as delayed:
            stopped = self.request("/api/mode", {"mode": "STOP"})
        code, result = delayed.result(timeout=0)
        self.assertEqual(code, 409, result)
        self.assertEqual(stopped["mode"], "STOP")
        self.assertNotEqual(self.assert_run_epoch(stopped), epoch)
        self.assertEqual(stopped["stations"], [{"address": 5, "inputs": 1, "outputs": 0}])
        self.assertEqual(self.request("/api/state"), stopped)

    def test_concurrent_run_before_stop_clears_live_outputs(self):
        project = kop()
        self.request("/api/project", {**project, "expected": V1})
        visible = self.request("/api/input", {"address": 5, "bit": 0, "value": True})
        epoch = self.assert_run_epoch(visible)
        run = {"mode": "RUN", "expected": project, "run_epoch": epoch}

        with self.delay_mode_post_before_lock({"mode": "STOP"}) as delayed:
            running = self.request("/api/mode", run)
            self.assertEqual(running["mode"], "RUN")
            self.assertEqual(self.assert_run_epoch(running), epoch)
            self.server.runtime.tick()
            self.assertEqual(self.request("/api/state")["stations"][0]["outputs"], 1)
        code, stopped = delayed.result(timeout=0)
        self.assertEqual(code, 200, stopped)
        self.assertEqual(stopped["mode"], "STOP")
        self.assertNotEqual(self.assert_run_epoch(stopped), epoch)
        self.assertEqual(stopped["stations"], [{"address": 5, "inputs": 1, "outputs": 0}])
        self.assertEqual(self.request("/api/state"), stopped)

    def test_atomic_rejection_conflict_and_save_failure_then_valid_update(self):
        current = kop()
        self.request("/api/project", {**current, "expected": V1})
        draft = kop(rung("S6.Q1"), rung("S5.Q2"), addresses=(5, 6), symbols=V2["symbols"])
        broken = replace_at(draft, ("graph", "rungs", 1, "coil"), "S5.I0")
        before = self.snapshot()
        for invalid in (broken, {**draft, "program": V1["program"]}, {**draft, "note": "Fremdtext"},
                        {**draft, "version": 3}, {key: value for key, value in draft.items() if key != "symbols"}):
            self.assertIs(self.request("/api/validate", invalid)["valid"], False)
            self.request("/api/project", {**invalid, "expected": current}, status=400)
            self.assertEqual(self.snapshot(), before)
        with patch("server.save_project", side_effect=OSError("Test")):
            self.request("/api/project", {**draft, "expected": current}, status=503)
        self.assertEqual(self.snapshot(), before)
        self.assert_profile(self.request("/api/project", {**draft, "expected": current}), draft)
        self.request("/api/project", {**current, "expected": current}, status=409)
        self.assert_profile(load_project(self.server.project).state(), draft)

    def test_oversize_is_rejected_by_both_validate_and_project(self):
        draft = oversized_project()
        self.assertGreater(len(json.dumps(draft, separators=(",", ":")).encode("utf-8")), LIMIT)
        before = self.snapshot()
        preview = self.request("/api/validate", draft)
        self.assertIs(preview["valid"], False)
        self.assertRegex(preview["diagnostics"][0]["message"], r"64\s*KiB|65536")
        self.request("/api/project", {**draft, "expected": V1}, status=400)
        self.assertEqual(self.snapshot(), before)

    def test_only_full_project_request_can_switch_from_kop_to_st_v1_or_v2(self):
        old = V1
        project = kop(rung("Lampe", section([contact("Start")])), symbols=V2["symbols"])
        for version, target in ((2, V2), (1, V1)):
            with self.subTest(st_version=version):
                migrated = self.request("/api/project", {**project, "expected": old})
                self.assert_profile(migrated, project)
                before = self.snapshot()
                self.assert_refused("/api/program", {"program": target["program"], "expected": project})
                self.assert_refused("/api/project", {"program": target["program"], "expected": project})
                self.request("/api/project", {**V1, "expected": project}, status=409)
                self.request("/api/project", {"symbols": [], **target, "expected": old}, status=409)
                self.assertEqual(self.snapshot(), before)
                state = self.request("/api/project", {"symbols": [], **target, "expected": project})
                self.assertIsNot(self.server.runtime, before[0])
                runtime_before = {key: value for key, value in before[1].items() if key != "run_epoch"}
                self.assertEqual(before[0].state(), runtime_before)
                self.assert_profile(state, target)
                self.assertEqual(json.loads(self.server.project.read_bytes()), {"version": version, **target})
                self.assert_profile(load_project(self.server.project).state(), target)
                run = {"mode": "RUN", "expected": target} if version == 2 else {"mode": "RUN"}
                st_epoch = self.assert_run_epoch(state)
                self.assertEqual(self.request("/api/mode", {**run, "run_epoch": st_epoch})["mode"], "RUN")
                self.assertEqual(self.server.runtime.scan({5: 1}), {5: 1})
                self.request("/api/mode", {"mode": "STOP"})
                stopped = self.snapshot()
                self.request("/api/mode", {**run, "run_epoch": st_epoch}, status=409)
                self.assertEqual(self.snapshot(), stopped)
                self.assertEqual(self.request("/api/mode", run)["mode"], "RUN")
                self.assertEqual(self.server.runtime.scan({5: 1}), {5: 1})
                self.request("/api/mode", {"mode": "STOP"})
                old = target

    def test_kop_project_not_accepted_by_dp_or_st_only_previews(self):
        project = kop()
        self.request("/api/project", {**project, "expected": V1})
        before = self.snapshot()
        with self.assertRaises(ValueError):
            load_dp_project(self.server.project)  # Nur Dateiprüfung, kein Bus/Port.
        with self.assertRaises(ValueError):
            inspect_project(project)
        self.assertTrue(self.request("/api/bench-preview", {"project": V1})["channels"])
        self.assert_refused("/api/bench-preview", {"project": project})
        source = ("(* SENTINEL LIBRARY Grund 1.0.0 *)\nFUNCTION Grund_Frei_V1_0_0 : BOOL\n"
                  "VAR_INPUT Freigabe : BOOL; END_VAR\nGrund_Frei_V1_0_0 := Freigabe;\nEND_FUNCTION\n")
        self.assertIs(preview_library(source, project)["valid"], False)
        self.assertIs(self.request("/api/library-preview", {"source": source, "project": V1})["valid"], True)
        code, result = MemoryHandler(self.server, "/api/library-preview",
                                     {"source": source, "project": project}).response
        if code == 200:
            self.assertIs(result["valid"], False)
        else:
            self.assertIn(code, range(400, 500), result)
        self.assertEqual(self.snapshot(), before)


if __name__ == "__main__":
    unittest.main()
