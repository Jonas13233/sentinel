"""Offline-Regressionsvertrag für Simulatorrezepte: echte Handler, kein Listener."""

from contextlib import redirect_stderr
from copy import deepcopy
from http.client import parse_headers
from http.server import ThreadingHTTPServer
import io
from itertools import count
import json
import unittest
from unittest.mock import Mock, patch

from sentinel.projects.project_store import build_runtime, project_of, save_project
from runtime import Runtime
from server import Handler, Simulator, main


LOCAL = "127.0.0.1"
HOST = LOCAL + ":8080"
ORIGIN = "http://" + HOST
STATE = "/api/state"
RECIPE = "/api/recipe"
INPUT = "/api/input"
MODE = "/api/mode"
PROJECT = "/api/project"
MAX_BYTES = 1024 * 1024
V1 = {"addresses": [9, 5], "program": "S5.Q7 := S9.I3;"}
V2 = {"addresses": [9, 5], "program": (
    "VAR RETAIN\n    Gemerkt : BOOL;\nEND_VAR\n"
    "Gemerkt := Gemerkt OR Start;\nLampe := Gemerkt OR Freigabe;\n"
), "symbols": [
    {"name": "Start", "address": 9, "port": "I", "bit": 3},
    {"name": "Lampe", "address": 5, "port": "Q", "bit": 7},
    {"name": "Freigabe", "address": 5, "port": "I", "bit": 1},
    {"name": "Taster", "address": 9, "port": "I", "bit": 0},
]}
Q_ONLY = {"addresses": [9, 5], "program": "Lampe := TRUE;", "symbols": [V2["symbols"][1]]}
KOP = {**V2, "program": "", "graph": {"language": "KOP", "rungs": [
    {"coil": "Lampe", "sections": [{"branches": [[{"operand": "Start", "negated": False}]]}]},
]}}
VALUES = [{"name": "Start", "value": False}, {"name": "Freigabe", "value": True},
          {"name": "Taster", "value": False}]


def changed(document, path, value):
    draft = deepcopy(document)
    parent = draft
    for key in path[:-1]:
        parent = parent[key]
    parent[path[-1]] = value
    return draft


class MemoryHandler(Handler):
    def setup(self):
        self.rfile = io.BytesIO(self.request)
        self.wfile = io.BytesIO()
        self.connection = Mock()
        self.send_locks = []

    def send(self, *args, **kwargs):
        self.send_locks.append(self.server.lock.locked())
        return super().send(*args, **kwargs)

    def finish(self):
        pass

    def log_message(self, format, *args):
        pass


class RecipeIntegrationTest(unittest.TestCase):
    def setUp(self):
        self.scan_clock = Mock(side_effect=count(1_000_000, 50_000_000))
        self.load = self.start_patch(patch("server.load_project"))
        self.save = self.start_patch(patch("server.save_project", side_effect=lambda path, r: save_project(None, r)))
        self.start_patch(patch("socket.socket", side_effect=AssertionError("Socket verboten")))
        self.start_patch(patch.object(ThreadingHTTPServer, "server_close"))

    def start_patch(self, patcher):
        mock = patcher.start()
        self.addCleanup(patcher.stop)
        return mock

    def start(self, project=V2, **options):
        self.load.return_value = build_runtime(project)

        def no_listener(server, address, handler):
            self.assertIs(handler, Handler)
            server.server_address = address
            server.server_port = address[1]

        with patch.object(ThreadingHTTPServer, "__init__", autospec=True, side_effect=no_listener), \
             patch("server.threading.Thread") as thread:
            thread.return_value.ident = None
            self.server = Simulator(**options)
        self.addCleanup(self.server.server_close)
        self.server.runtime._clock_ns = self.scan_clock
        return self.server.runtime

    def api(self, path, *, status=200, data=None, body=None, headers=None, extra_headers=(), client=LOCAL):
        if data is not None:
            body = json.dumps(data).encode("utf-8")
        method = "GET" if body is None else "POST"
        fields = {"Host": HOST, "Connection": "close"}
        if body is not None:
            fields.update({"Content-Type": "application/json", "Content-Length": str(len(body))})
        fields.update(headers or {})
        parts = [f"{method} {path} HTTP/1.1"]
        parts.extend(f"{key}: {value}" for key, value in list(fields.items()) + list(extra_headers)
                     if value is not None)
        wire = ("\r\n".join(parts) + "\r\n\r\n").encode("ascii") + (body or b"")
        handler = MemoryHandler(wire, (client, 10000), self.server)
        self.assertEqual(handler.send_locks, [False])
        with handler.wfile as stream:
            stream.seek(0)
            code = int(stream.readline().split()[1])
            response_headers = parse_headers(stream)
            self.assertEqual(response_headers["Content-Type"], "application/json; charset=utf-8")
            self.assertEqual(response_headers["Cache-Control"], "no-store")
            response = json.loads(stream.read(int(response_headers["Content-Length"])))
            self.assertEqual(stream.read(), b"")
        self.assertIn(code, status if isinstance(status, tuple) else (status,), response)
        if code != 200:
            self.assertIsInstance(response["error"], str)
            self.assertNotIn("recipe_token", response)
        return response

    def recipe(self, data=None, *, status=200, body=None, path=RECIPE, **kwargs):
        kwargs.setdefault("headers", {"Origin": ORIGIN})
        response = self.api(path, status=status, data=data, body=body, **kwargs)
        self.assertNotIn("recipe_token", response)  # Nur GET bestätigt das nächste Rezept.
        return response

    def confirmation(self):
        state = self.api(STATE)
        self.assertRegex(state["recipe_token"], r"\A[0-9a-f]{32}\Z")
        self.assertRegex(state["run_epoch"], r"\A[0-9a-f]{32}\Z")
        return state

    @staticmethod
    def inputs(state):
        return [{"address": s["address"], "inputs": s["inputs"]} for s in state["stations"]]

    def request(self, state=None):
        if state is None:
            state = self.confirmation()
        inputs = self.inputs(state)
        expected = {"addresses": [row["address"] for row in inputs], "program": state["program"],
                    "symbols": state["symbols"]}
        return {"expected": expected, "run_epoch": state["run_epoch"], "recipe_token": state["recipe_token"],
                "inputs": inputs, "values": deepcopy(VALUES)}

    def running(self, epoch, expected=V2, *, status=200):
        response = self.api(MODE, data={"mode": "RUN", "expected": expected, "run_epoch": epoch}, status=status)
        self.assertNotIn("recipe_token", response)
        if status == 200:
            self.assertEqual(response["mode"], "RUN")
        return response

    def input(self, address, bit, value, *, status=200):
        response = self.api(INPUT, data={"address": address, "bit": bit, "value": value}, status=status)
        self.assertNotIn("recipe_token", response)
        return response

    def cycle(self):
        with patch.object(self.server._ready, "wait", return_value=True), \
             patch.object(self.server.done, "wait", side_effect=[False, True]):
            self.server.cycle()

    def test_atomically_exchanges_only_the_inputs_and_invalidates_delayed_run_even_for_noop(self):
        project = {**V2, "addresses": [9, 5, 7]}  # Station 7 hat kein I-Symbol.
        runtime = self.start(project, local_recipes=True, bind=LOCAL, local_alarms=True)
        for address, bit in ((9, 15), (9, 3), (9, 0), (5, 8), (7, 0), (7, 15)):
            self.input(address, bit, True)
        self.running(self.confirmation()["run_epoch"], project)
        self.cycle()
        self.assertEqual(runtime.state()["stations"][1]["outputs"], 1 << 7)
        self.api(MODE, data={"mode": "STOP"})
        before = runtime.state()
        generation = runtime.stop_generation
        previous_words = runtime._inputs
        original_words = {9: 0x8009, 5: 0x0100, 7: 0x8001}
        self.assertEqual(previous_words, original_words)
        self.assertEqual(runtime.retained_values(), {"GEMERKT": True})
        confirmed = self.confirmation()
        self.assertEqual(self.confirmation(), confirmed)
        untouched = {path: self.api(path) for path in ("/api/trace?address=9", "/api/trace?address=5",
                                                       "/api/trace?address=7", "/api/events")}
        pending = self.request(confirmed)
        self.assertEqual(pending["inputs"], [{"address": a, "inputs": original_words[a]} for a in project["addresses"]])
        expected_words = {9: 0x8000, 5: 0x0102, 7: 0x8001}
        writes = []
        setattr = Runtime.__setattr__

        def observe_assignment(target, name, value):
            if target is runtime and name == "_inputs":
                self.assertTrue(self.server.lock.locked())
                self.assertIs(target._inputs, previous_words)
                self.assertIsNot(value, previous_words)
                self.assertEqual(target._inputs, original_words)
                self.assertEqual(value, expected_words)
                writes.append(value)
            setattr(target, name, value)

        with patch.object(Runtime, "__setattr__", observe_assignment), \
             patch.object(runtime, "set_input", side_effect=AssertionError("Einzelmutation")), \
             patch.object(runtime, "set_mode", side_effect=AssertionError("Modusmutation")), \
             patch.object(runtime, "tick", side_effect=AssertionError("Tick")), \
             patch.object(runtime, "scan", side_effect=AssertionError("Scan")):
            reply = self.recipe(pending)
        self.assertEqual(len(writes), 1)
        self.assertIs(runtime._inputs, writes[0])
        self.assertEqual(previous_words, original_words)
        expected = {**before, "stations": [{**station, "inputs": expected_words[station["address"]]}
                                           for station in before["stations"]]}
        self.assertEqual(reply, {**expected, "run_epoch": reply["run_epoch"]})
        self.assertNotEqual(reply["run_epoch"], pending["run_epoch"])
        self.assertEqual(runtime.state(), expected)
        self.assertIs(self.server.runtime, runtime)
        self.assertEqual(runtime.stop_generation, generation)
        self.assertEqual(runtime.retained_values(), {"GEMERKT": True})
        self.save.assert_not_called()
        for path, state in untouched.items():
            self.assertEqual(self.api(path), state)
        self.assertEqual(self.api(STATE)["alarm_status"], confirmed["alarm_status"])

        self.running(pending["run_epoch"], project, status=409)
        self.recipe(pending, status=409)
        now = self.confirmation()
        self.assertEqual(now["run_epoch"], reply["run_epoch"])
        self.assertNotEqual(now["recipe_token"], pending["recipe_token"])
        noop = self.request(now)
        reply = self.recipe(noop)  # Dieselben Werte, aber ein neuer Auftrag.
        self.assertEqual(reply, {**expected, "run_epoch": reply["run_epoch"]})
        self.assertNotEqual(reply["run_epoch"], noop["run_epoch"])
        self.assertEqual(runtime.stop_generation, generation)
        self.running(noop["run_epoch"], project, status=409)
        self.recipe(noop, status=409)
        self.running(reply["run_epoch"], project)

    def test_recipe_binds_to_exact_get_source_after_loading_v2_with_crlf_or_cr(self):
        lf = V2["program"]
        for label, source in (("gemischt", lf.replace("\n", "\r\n", 1).replace("END_VAR\n", "END_VAR\r")),
                              ("nur CR", lf.replace("\n", "\r"))):
            with self.subTest(line_endings=label):
                runtime = self.start({**V2, "program": source}, local_recipes=True, bind=LOCAL)
                state = self.confirmation()
                pending = self.request(state)
                self.assertEqual(state["program"], lf)
                self.assertEqual(pending["expected"], project_of(runtime))
                previous_words = runtime._inputs
                for different in (source, lf + "(* anderes Projekt *)\n"):
                    with self.subTest(expected_program=different):
                        self.recipe(changed(pending, ("expected", "program"), different), status=409)
                        self.assertIs(runtime._inputs, previous_words)
                        self.assertEqual(self.confirmation(), state)
                reply = self.recipe(pending)
                self.assertEqual(reply["program"], state["program"])
                self.assertEqual(self.inputs(reply), [{"address": 9, "inputs": 0}, {"address": 5, "inputs": 2}])
                self.assertEqual(self.inputs(runtime.state()), self.inputs(reply))

    def test_input_invalidation_is_independent_of_value_and_detects_aba_without_intervening_get(self):
        self.start(local_recipes=True, bind=LOCAL)
        pending = self.request()
        self.input(9, 15, False)  # Erfolgreich, gleicher Wert und freies Bit.
        self.recipe(pending, status=409)
        fresh = self.request()
        self.assertEqual(pending["inputs"], fresh["inputs"])
        self.assertNotEqual(pending["recipe_token"], fresh["recipe_token"])
        self.input(9, 15, True)
        self.input(9, 15, False)
        self.recipe(fresh, status=409)
        latest = self.request()
        self.assertEqual(latest["inputs"], fresh["inputs"])
        self.assertNotIn(latest["recipe_token"], (pending["recipe_token"], fresh["recipe_token"]))
        self.input(8, 15, True, status=400)
        self.assertEqual(self.request(), latest)  # Ein abgelehnter Eingabe-POST entwertet das Token nicht.
        self.recipe(latest)

    def test_stop_running_and_real_scan_failure_invalidate_confirmation(self):
        runtime = self.start(local_recipes=True, bind=LOCAL)
        first = self.request()
        stopped = self.api(MODE, data={"mode": "STOP", "run_epoch": "f" * 32})
        self.assertNotIn("recipe_token", stopped)
        self.assertNotEqual(stopped["run_epoch"], first["run_epoch"])
        self.recipe(first, status=409)
        # Auch eine neue Epoche autorisiert kein Token der vorherigen STOP-Generation.
        self.recipe({**first, "run_epoch": stopped["run_epoch"]}, status=409)
        self.running(first["run_epoch"], status=409)
        pending = self.request()
        run = self.running(pending["run_epoch"])
        self.assertNotIn("recipe_token", self.api(STATE))
        self.recipe({**pending, "run_epoch": run["run_epoch"]}, status=409)
        self.api(MODE, data={"mode": "STOP"})
        before_fault = self.request()
        self.assertNotEqual(before_fault["recipe_token"], pending["recipe_token"])

        old_generation = runtime.stop_generation
        with patch.object(runtime, "_clock_ns", return_value=-1):
            self.cycle()  # Ein Scanfehler auch im bereits bestehenden STOP.
        fault = self.api(STATE)
        self.assertEqual(fault["mode"], "STOP")
        self.assertTrue(fault["scan_error"])
        self.assertNotIn("recipe_token", fault)
        self.assertEqual(runtime.stop_generation, old_generation + 1)
        self.assertEqual(self.inputs(fault), before_fault["inputs"])
        self.recipe({**before_fault, "run_epoch": fault["run_epoch"]}, status=409)
        self.assertEqual(self.api(STATE), fault)
        self.running(fault["run_epoch"])
        self.api(MODE, data={"mode": "STOP"})
        recovered = self.request()
        self.assertNotEqual(recovered["recipe_token"], before_fault["recipe_token"])
        self.recipe(recovered)

    def test_epoch_preparation_failure_never_commits_inputs_or_consumes_confirmation(self):
        runtime = self.start(local_recipes=True, bind=LOCAL)
        state = self.confirmation()
        pending = self.request(state)
        previous_words = runtime._inputs
        for label, probe in (
            ("Entropiefehler", {"side_effect": OSError("Synthetischer Epochenfehler")}),
            ("unveränderte Epoche", {"return_value": Mock(hex=pending["run_epoch"])}),
            ("ungültige Epoche", {"return_value": Mock(hex="ungültig")}),
        ):
            with self.subTest(label=label), patch("server.uuid4", **probe) as create_epoch:
                self.recipe(pending, status=503)
                create_epoch.assert_called_once_with()
                self.assertIs(runtime._inputs, previous_words)
                self.assertEqual(self.confirmation(), state)
        self.recipe(pending)

    def test_project_instances_change_on_equal_installation_and_content_aba(self):
        first_runtime = self.start(local_recipes=True, bind=LOCAL)
        self.input(5, 8, True)
        pending = self.request()
        target = {**V2, "expected": V2}
        bad = {**target, "program": "Start := TRUE;"}
        self.api(PROJECT, data=bad, status=400)
        self.save.assert_not_called()
        self.save.side_effect = OSError("Synthetischer Speicherfehler")
        self.api(PROJECT, data=target, status=503)
        self.assertIs(self.server.runtime, first_runtime)
        self.assertEqual(self.request(), pending)
        self.save.side_effect = lambda path, r: save_project(None, r)

        reply = self.api(PROJECT, data=target)
        same_runtime = self.server.runtime
        self.assertIsNot(same_runtime, first_runtime)
        self.assertNotIn("recipe_token", reply)
        self.assertEqual(project_of(same_runtime), pending["expected"])
        self.assertEqual(self.inputs(reply), pending["inputs"])
        self.recipe(pending, status=409)  # Noch kein GET für die neue Instanz.
        same = self.request()
        self.assertNotEqual(same["run_epoch"], pending["run_epoch"])
        self.assertNotEqual(same["recipe_token"], pending["recipe_token"])
        self.recipe({**pending, "run_epoch": same["run_epoch"]}, status=409)
        self.recipe({**same, "run_epoch": pending["run_epoch"]}, status=409)
        self.assertEqual(self.request(), same)

        other = {**V2, "program": V2["program"] + "(* Zwischenprojekt *)\n"}
        self.api(PROJECT, data={**other, "expected": V2})
        self.api(PROJECT, data={**V2, "expected": other})
        self.assertIsNot(self.server.runtime, same_runtime)
        final = self.request()
        self.assertEqual(final["expected"], same["expected"])
        self.assertEqual(final["inputs"], same["inputs"])
        self.recipe(same, status=409)
        self.running(same["run_epoch"], status=409)
        self.assertEqual(self.request(), final)
        self.recipe(final)

    def test_project_identity_is_rechecked_under_lock(self):
        runtime = self.start(local_recipes=True, bind=LOCAL)
        pending = self.request()
        replacement = build_runtime(V2)  # Gleicher Inhalt und gleiches Abbild, andere Instanz.
        real_lock = self.server.lock
        server = self.server
        entries = []

        class ReplacingLock:
            def locked(self):
                return real_lock.locked()

            def __enter__(self):
                real_lock.acquire()
                if not entries:
                    server.runtime = replacement
                entries.append(server.runtime)

            def __exit__(self, *exc):
                real_lock.release()

        before = runtime.state()
        with patch.object(server, "lock", ReplacingLock()):
            self.recipe(pending, status=409)
        self.assertTrue(entries)
        self.assertIs(server.runtime, replacement)
        self.assertEqual(runtime.state(), before)
        self.assertEqual(replacement.state(), before)
        self.assertNotEqual(self.request()["recipe_token"], pending["recipe_token"])

    def test_token_needs_exact_locality_host_gate_and_post_origin(self):
        runtime = self.start(local_recipes=True, bind=LOCAL)
        local = self.confirmation()
        pending = self.request(local)
        public = {key: value for key, value in local.items() if key != "recipe_token"}
        for peer in ("127.0.0.2", "192.168.10.2", "::ffff:127.0.0.1"):
            with self.subTest(peer=peer):
                self.assertEqual(self.api(STATE, client=peer), public)
                self.recipe(pending, client=peer, status=403)
        for headers in ({}, {"Origin": "null"}, {"Origin": "http://localhost:8080"},
                        {"Host": None, "Origin": ORIGIN},
                        {"Host": "fremd.invalid", "Origin": "http://fremd.invalid"}):
            with self.subTest(headers=headers):
                self.recipe(pending, status=403, headers=headers)
        self.recipe(pending, status=403, extra_headers=(("Origin", "http://fremd.invalid"),))
        self.api(STATE, status=403, headers={"Host": "fremd.invalid"})
        self.api(STATE, status=403, headers={"Origin": "null"})
        for address in ("127.0.0.2", "192.168.10.1"):
            with self.subTest(address=address), patch.object(self.server, "server_address", (address, 8080)):
                host = address + ":8080"
                self.assertEqual(self.api(STATE, headers={"Host": host}), public)
                self.recipe(pending, status=403, headers={"Host": host, "Origin": "http://" + host})
        self.assertEqual(self.confirmation(), local)
        self.assertEqual(self.inputs(runtime.state()), pending["inputs"])
        self.recipe(pending, headers={"Host": "localhost:8080", "Origin": "http://localhost:8080"})

    def test_only_st_with_an_input_symbol_gets_a_token(self):
        for project in (V1, Q_ONLY, KOP):
            with self.subTest(project=project):
                self.start(project, local_recipes=True, bind=LOCAL)
                before = self.api(STATE)
                self.assertNotIn("recipe_token", before)
                pending = {"expected": V2, "inputs": self.inputs(before), "values": VALUES,
                           "run_epoch": before["run_epoch"], "recipe_token": "0" * 32}
                self.recipe(pending, status=(403, 409))
                self.assertEqual(self.api(STATE), before)

    def test_options_are_independent_and_only_opt_in_changes_legacy_run(self):
        for project in (V1, V2):
            for recipes in (False, True):
                for alarms in (False, True):
                    with self.subTest(symbolic=project is V2, recipes=recipes, alarms=alarms):
                        options = {"bind": LOCAL, "local_alarms": alarms}
                        if recipes:
                            options["local_recipes"] = True
                        self.start(project, **options)
                        state = self.api(STATE)
                        self.assertEqual("recipe_token" in state, recipes and project is V2)
                        self.assertEqual("alarm_status" in state, alarms)
                        if not recipes:
                            pending = {"expected": V2, "inputs": self.inputs(state), "values": VALUES,
                                       "run_epoch": state["run_epoch"], "recipe_token": "0" * 32}
                            self.recipe(pending, status=403)
                            self.assertEqual(self.api(STATE), state)
                        legacy = {"mode": "RUN"}
                        if project is V2:
                            legacy["expected"] = project
                            self.api(MODE, data={"mode": "RUN", "run_epoch": state["run_epoch"]}, status=409)
                        self.api(MODE, data=legacy, status=409 if recipes else 200)
                        if recipes:
                            self.running(state["run_epoch"], project)
                        self.input(9, 15, True)  # Auch hier weiterhin ohne Token und ohne Origin.
                        self.assertEqual(self.api(MODE, data={"mode": "STOP"})["mode"], "STOP")

    def test_strict_json_exact_endpoint_and_byte_bound_without_partial_change(self):
        runtime = self.start(local_recipes=True, bind=LOCAL)
        state = self.confirmation()
        valid = self.request(state)
        raw = json.dumps(valid, separators=(",", ":")).encode("utf-8")
        previous_words = runtime._inputs
        for label, body in {
            "leerer Body": b"", "abgeschnitten": raw[:-1], "ungültiges UTF-8": raw + b"\xff",
            "UTF-16": raw.decode("utf-8").encode("utf-16"), "NaN": raw.replace(b"false", b"NaN", 1),
            "Array": b"[" + raw + b"]", "zu tief": b"[" * 1200 + b"0" + b"]" * 1200,
            "doppelter Schlüssel": raw[:-1] + b',"inputs":[]}',
            "doppelter verschachtelter Schlüssel": raw.replace(b'"inputs":0}', b'"inputs":0,"inputs":0}', 1),
            "Escape desselben Schlüssels": raw[:-1] + b',"inpu\\u0074s":[]}',
            "ein Byte zu viel": raw.ljust(MAX_BYTES + 1),
        }.items():
            with self.subTest(label=label):
                self.recipe(body=body, status=400)
        for bad_headers in ({"Content-Length": "x"}, {"Content-Length": str(len(raw) + 1)},
                            {"Content-Length": None}, {"Content-Type": "text/plain"},
                            {"Content-Type": "application/json; charset=latin-1"},
                            {"Transfer-Encoding": "chunked"}, {"Content-Encoding": "gzip"}):
            with self.subTest(headers=bad_headers):
                self.recipe(body=raw, status=400, headers={"Origin": ORIGIN, **bad_headers})
        self.recipe(body=raw, status=400, extra_headers=(("Content-Length", str(len(raw))),))
        self.api(RECIPE, status=404)
        for path in (RECIPE + "?", RECIPE + "?x=1", RECIPE + "/", "/" + RECIPE, ORIGIN + RECIPE, "/api/%72ecipe"):
            with self.subTest(path=path):
                self.recipe(body=raw, path=path, status=(400, 404))
        self.assertIs(runtime._inputs, previous_words)
        self.assertEqual(self.confirmation(), state)
        self.recipe(body=raw.ljust(MAX_BYTES))

    def test_invalid_shapes_and_stale_preconditions_never_change_words_token_or_epoch(self):
        runtime = self.start(local_recipes=True, bind=LOCAL)
        state = self.confirmation()
        pending = self.request(state)
        previous_words = runtime._inputs
        generation = runtime.stop_generation
        for key in pending:
            with self.subTest(missing=key):
                self.recipe({k: v for k, v in pending.items() if k != key}, status=400)
        self.recipe({**pending, "extra": None}, status=400)
        for invalid_project in (
            changed(V2, ("symbols", 2, "bit"), True),
            changed(V2, ("symbols", 2), {**V2["symbols"][2], "address": 9, "bit": 3}),
            {**V2, "program": "Start := TRUE;"},
            {**V2, "program": V2["program"] + "(*" + "x" * (65536 - len(V2["program"]) - 4) + "*)"},
        ):
            with self.subTest(program_length=len(invalid_project["program"])):
                self.recipe({**pending, "expected": invalid_project}, status=400)
        for path, values in (
            (("expected",), ([], None, {**V2, "version": 2}, {"addresses": [9, 5], "program": V2["program"]})),
            (("inputs", 0), ({"address": 9}, {"address": 9, "inputs": 0, "outputs": 0})),
            (("inputs", 0, "address"), (True, 9.0, "9", None)),
            (("inputs", 1, "inputs"), (False, 0.0, -1, 65536, "0", None)),
            (("values", 2), ({"name": "Taster"}, {"name": "Taster", "value": False, "bit": 0})),
            (("values", 2, "value"), (0, 1, 1.0, "true", None)),
            (("recipe_token",), (None, True, "0" * 31, "A" * 32, "g" * 32, "0" * 32 + "\n")),
            (("run_epoch",), (None, True, "0" * 31, "A" * 32)),
        ):
            for value in values:
                with self.subTest(path=path, value=value):
                    self.recipe(changed(pending, path, value), status=400)

        inputs, values = pending["inputs"], pending["values"]
        for bad in (
            {**pending, "inputs": inputs[:1]}, {**pending, "inputs": inputs[::-1]},
            {**pending, "inputs": [inputs[0], inputs[0]]}, {**pending, "inputs": [*inputs, {"address": 7, "inputs": 0}]},
            changed(pending, ("inputs", 1, "address"), 7),
            {**pending, "values": values[:2]}, {**pending, "values": values[::-1]},
            {**pending, "values": [values[0], values[1], values[0]]},
            *[changed(pending, ("values", 2, "name"), name) for name in ("Lampe", "S9.I0", "taster", "Fremd")],
        ):
            # Abgleich der Reihenfolgen mit der in der Anfrage angegebenen Bindung.
            with self.subTest(inputs=bad["inputs"], values=bad["values"]):
                self.recipe(bad, status=400)

        other_token = "1" * 32 if pending["recipe_token"] == "0" * 32 else "0" * 32
        other_epoch = "1" * 32 if pending["run_epoch"] == "0" * 32 else "0" * 32
        for label, stale in {
            "Token": {**pending, "recipe_token": other_token}, "Epoche": {**pending, "run_epoch": other_epoch},
            "auch unbenannte Bits": changed(pending, ("inputs", 1, "inputs"), 1 << 8),
            "ST-Text bytegenau": changed(pending, ("expected", "program"), V2["program"].replace("\n", "\r\n")),
            "anderer ST-Text": changed(pending, ("expected", "program"), V2["program"] + "(* anders *)"),
            "Symbolschreibweise": changed(changed(pending, ("expected", "symbols", 0, "name"), "START"),
                                         ("values", 0, "name"), "START"),
            "Symbolreihenfolge": changed(pending, ("expected", "symbols"),
                                         [V2["symbols"][0], *V2["symbols"][2:], V2["symbols"][1]]),
            "Stationsreihenfolge": {**changed(pending, ("expected", "addresses"), [5, 9]), "inputs": inputs[::-1]},
        }.items():
            with self.subTest(label=label):
                self.recipe(stale, status=409)
        self.assertIs(runtime._inputs, previous_words)
        self.assertEqual(runtime.stop_generation, generation)
        self.assertEqual(self.confirmation(), state)
        self.server.done.set()
        self.recipe(pending, status=(403, 503))
        self.assertIs(runtime._inputs, previous_words)
        self.assertEqual(self.inputs(runtime.state()), inputs)


class RecipeBindTest(unittest.TestCase):
    def test_invalid_or_implicit_opt_in_bind_is_rejected_before_listener(self):
        for bind in (None, "127.0.0.2", "192.168.1.23", "0.0.0.0", "localhost"):
            with self.subTest(bind=bind), \
                 patch.object(ThreadingHTTPServer, "__init__", side_effect=AssertionError("Bind verboten")) as listener, \
                 patch("server.signal.signal"), redirect_stderr(io.StringIO()):
                argv = ["--local-recipes"]
                options = {} if bind is None else {"bind": bind}
                if bind is not None:
                    argv += ["--bind", bind]
                with self.assertRaises(ValueError):
                    Simulator(local_recipes=True, **options)
                with patch("server.Simulator", side_effect=AssertionError("Kein Simulatorstart")) as constructor:
                    with self.assertRaises((ValueError, SystemExit)) as cli:
                        main(argv)
                    if isinstance(cli.exception, SystemExit):
                        self.assertNotEqual(cli.exception.code, 0)
                    constructor.assert_not_called()
                listener.assert_not_called()

    def test_cli_flags_reach_simulator_independently_without_starting_it(self):
        class ConstructorReached(Exception):
            pass

        for recipes, alarms in ((False, False), (False, True), (True, False), (True, True)):
            args = ["--bind", LOCAL] if recipes else []
            if recipes:
                args.append("--local-recipes")
            if alarms:
                args.append("--local-alarms")
            with self.subTest(recipes=recipes, alarms=alarms), patch("server.signal.signal"), \
                 patch("server.Simulator", side_effect=ConstructorReached) as constructor:
                with self.assertRaises(ConstructorReached):
                    main(args)
                constructor.assert_called_once()
                self.assertIs(constructor.call_args.kwargs.get("local_recipes", False), recipes)
                self.assertIs(constructor.call_args.kwargs.get("local_alarms", False), alarms)
                self.assertEqual(constructor.call_args.kwargs["bind"], LOCAL)


if __name__ == "__main__":
    unittest.main()
