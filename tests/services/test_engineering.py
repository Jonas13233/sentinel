"""Engineering contract tests; HTTP requests and responses never use a socket."""
from html.parser import HTMLParser
import io
import json
from pathlib import Path
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from urllib.parse import urljoin, urlsplit

from live_service import LiveHandler
from sentinel.projects.project_store import MAX_FILE_BYTES, build_runtime, load_project, project_of, save_project
from runtime import Runtime, ValidationError
from server import Handler


START = {"name": "Start", "address": 5, "port": "I", "bit": 0}
LAMP = {"name": "Lamp", "address": 6, "port": "Q", "bit": 15}
SYMBOLIC = {"addresses": [5, 6], "program": "Lamp := Start;", "symbols": [START, LAMP]}
CONFLICT = {"error": "Serverprojekt wurde inzwischen geändert."}
EPOCH_CONFLICT = {"error": "RUN-Epoche fehlt oder ist nicht mehr aktuell."}
HMI_ASSETS = ("/hmi-model.js", "/hmi-panel.js", "/hmi.css")
RUNNER_MAP_ASSETS = ("/runner-map.js", "/runner-map-panel.js", "/runner-map.css")
PROFILE_ASSETS = ("/profile-history.js", "/dp-profile.js", "/dp-profile.css", "/sfc-history.js")
RECIPE_ASSETS = ("/recipe-model.js", "/recipes.js", "/recipes.css")


class EngineeringRuntimeTest(unittest.TestCase):
    def test_symbolic_program_uses_direct_io_and_independent_snapshots(self):
        symbols = [dict(START), dict(LAMP), {"name": "_Other", "address": 5, "port": "Q", "bit": 0}]
        runtime = build_runtime({**SYMBOLIC, "symbols": symbols, "program": (
            "lAmP := sTaRt AND NOT S6.I15;\r\n_OtHeR := TRUE;\rS5.Q0 := FALSE;"
        )})
        self.assertEqual(runtime.state()["program"], "lAmP := sTaRt AND NOT S6.I15;\n"
                         "_OtHeR := TRUE;\nS5.Q0 := FALSE;")
        symbols[0]["bit"] = 1
        runtime.state()["symbols"][0]["bit"] = 2
        self.assertEqual(runtime.state()["symbols"][:2], [START, LAMP])
        runtime.set_mode("RUN")
        runtime.set_input(5, 0, True)
        runtime.tick()
        self.assertEqual([s["outputs"] for s in runtime.state()["stations"]], [0, 32768])
        runtime.set_input(6, 15, True)
        runtime.tick()
        self.assertEqual([s["outputs"] for s in runtime.state()["stations"]], [0, 0])

    def test_invalid_symbol_table_entries(self):
        cases = (
            (None, "Liste"),
            ([{"name": "Start"}], "erforderlich"),
            ([{**START, "comment": "extra"}], "erforderlich"),
            ([{**START, "name": "Übung"}], "Muster"),
            ([{**START, "name": "Bad\n"}], "Muster"),
            ([{**START, "name": "5Start"}], "Muster"),
            ([{**START, "name": "s0005"}], "reserviert"),
            ([{**START, "name": "aNd"}], "reserviert"),
            ([{**START, "name": "end_if"}], "reserviert"),
            ([START, {**LAMP, "name": "sTART"}], "Name ist doppelt"),
            ([START, {**START, "name": "Other"}], "Signaladresse ist doppelt"),
            ([{**START, "address": 7}], "konfigurierte Adresse"),
            ([{**START, "address": True}], "konfigurierte Adresse"),
            ([{**START, "port": "i"}], "Port muss I oder Q"),
            ([{**START, "bit": False}], "zwischen 0 und 15"),
            ([{**START, "bit": 0.0}], "zwischen 0 und 15"),
            ([{**START, "bit": 16}], "zwischen 0 und 15"),
        )
        for symbols, message in cases:
            with self.subTest(symbols=symbols):
                with self.assertRaisesRegex(ValidationError, message) as error:
                    build_runtime({"addresses": [1, 5, 6], "program": "", "symbols": symbols})
                self.assertEqual(error.exception.diagnostic["field"], "symbols")

    def test_symbol_direction_unknown_name_and_ascii_lookup(self):
        for text, column, message in (
            ("Start := TRUE;", 1, "Eingangssymbol kann nur gelesen werden"),
            ("Lamp := lamp;", 9, "Ausgangssymbol kann nur geschrieben werden"),
            ("Lamp := Ghost;", 9, "Unbekanntes Symbol"),
            ("Ghost := TRUE;", 1, "Unbekanntes Symbol"),
            ("Lamp := ı;", 9, "Boolescher Ausdruck erwartet"),
        ):
            with self.subTest(text=text):
                with self.assertRaisesRegex(ValidationError, message) as error:
                    build_runtime({**SYMBOLIC, "program": text, "symbols": [
                        *SYMBOLIC["symbols"], {**START, "name": "I", "bit": 1},
                    ]})
                self.assertEqual(error.exception.diagnostic["field"], "program")
                self.assertEqual(error.exception.diagnostic["line"], 1)
                self.assertEqual(error.exception.diagnostic["column"], column)


class EngineeringFileTest(unittest.TestCase):
    def test_v1_v2_round_trip_and_downgrade(self):
        plain = {"addresses": [5, 6], "program": "S5.Q0 := S5.I0;"}
        with tempfile.TemporaryDirectory() as dirname:
            path = Path(dirname) / "project.json"
            for version, project in ((1, plain), (2, SYMBOLIC), (1, plain)):
                with self.subTest(version=version, project=project):
                    runtime = build_runtime(project)
                    runtime.set_input(5, 0, True)
                    runtime.set_mode("RUN")
                    runtime.tick()
                    save_project(path, runtime)
                    self.assertEqual(json.loads(path.read_text(encoding="utf-8")), {"version": version, **project})
                    loaded = load_project(path)
                    self.assertEqual(project_of(loaded), project)
                    self.assertEqual(loaded.state()["mode"], "STOP")
                    self.assertFalse(any(s["inputs"] or s["outputs"] for s in loaded.state()["stations"]))

    def test_version_enforces_symbol_schema(self):
        plain = {"addresses": [5], "program": ""}
        cases = (
            {"version": 2, **plain},
            {"version": 2, **plain, "symbols": []},
            {"version": 2, **plain, "symbols": None},
            {"version": 1, **plain, "symbols": []},
            {"version": 1, **SYMBOLIC},
            {"version": True, **plain},
            {"version": 2.0, **SYMBOLIC},
            {"version": 3, **plain},
        )
        with tempfile.TemporaryDirectory() as dirname:
            path = Path(dirname) / "project.json"
            for project in cases:
                with self.subTest(project=project):
                    path.write_text(json.dumps(project), encoding="utf-8")
                    with self.assertRaises(ValueError):
                        load_project(path)


class MemoryHandler(Handler):
    def setup(self):
        self.rfile = io.BytesIO(self.request)
        self.wfile = io.BytesIO()
        self.connection = SimpleNamespace(settimeout=lambda seconds: None)

    def finish(self):
        pass

    def log_message(self, format, *args):
        pass


class EngineeringHTTPTest(unittest.TestCase):
    @staticmethod
    def make_server(runtime):
        return SimpleNamespace(server_address=("192.0.2.1", 8080), server_port=8080,
                               runtime=runtime, lock=threading.Lock(), project=None)

    def setUp(self):
        self.server = self.make_server(Runtime())
        self.original = project_of(self.server.runtime)

    def test_conditional_input_is_bound_to_runtime_mode_stop_and_station_word(self):
        runtime = build_runtime(SYMBOLIC)
        self.server.runtime = runtime
        token = self.request("/api/state")[1]["run_epoch"]
        guard = {"run_epoch": token, "mode": "STOP", "inputs": 0}
        click = {"address": 5, "bit": 0, "value": True, "if_current": guard}

        def conflict():
            before = self.server.runtime.state()
            self.assertEqual(self.request("/api/input", click)[0], 409)
            self.assertEqual(self.server.runtime.state(), before)

        runtime.set_mode("RUN")
        conflict()  # STOP → RUN allein wechselt die Epoche nicht.
        guard["mode"] = "RUN"
        runtime.set_input(5, 15, True)
        conflict()
        guard["inputs"] = 32768
        runtime.set_input(6, 1, True)  # Andere Station beeinflusst S5 nicht.
        with patch.object(runtime, "set_input", wraps=runtime.set_input) as setter:
            status, state = self.request("/api/input", click)
            setter.assert_called_once_with(5, 0, True)
        self.assertEqual(status, 200)
        self.assertEqual(state["stations"][0], {"address": 5, "inputs": 32769, "outputs": 0})
        conflict()
        runtime.set_input(5, 0, False)
        runtime.set_mode("STOP")
        runtime.set_mode("RUN")
        conflict()
        guard["run_epoch"] = self.request("/api/state")[1]["run_epoch"]
        self.server.runtime = build_runtime(SYMBOLIC)
        self.server.runtime.set_mode("RUN")
        self.server.runtime.set_input(5, 15, True)
        conflict()
        # Bestehende Clients können die bisherige unbedingte Schnittstelle weiter nutzen.
        self.assertEqual(self.request("/api/input", {"address": 5, "bit": 0, "value": True})[0], 200)

    def test_conditional_input_never_treats_invalid_guard_as_unconditional(self):
        runtime = self.server.runtime = build_runtime(SYMBOLIC)
        token = self.request("/api/state")[1]["run_epoch"]
        valid = {"run_epoch": token, "mode": "STOP", "inputs": 0}
        click = {"address": 5, "bit": 0, "value": True}
        for invalid in (None, {}, [], False, {"inputs": 0}, {**valid, "extra": 0},
                        {**valid, "mode": "stop"}, {**valid, "run_epoch": token[:-1]},
                        *({**valid, "inputs": value} for value in (False, 0.0, -1, 65536, "0"))):
            with self.subTest(invalid=invalid):
                self.assertEqual(self.request("/api/input", {**click, "if_current": invalid})[0], 400)
                self.assertEqual(runtime.station_words()[0], (5, 0, 0))
        runtime.scan({5: 65535, 6: 0})
        status, _ = self.request("/api/input", {**click, "value": False,
                                               "if_current": {**valid, "inputs": 65535}})
        self.assertEqual(status, 200)
        self.assertEqual(runtime.station_words()[0], (5, 65534, 0))

    def assert_state_response(self, response, runtime_state):
        status, state = response
        self.assertEqual(status, 200)
        state = state.copy()
        self.assertIn("run_epoch", state)
        epoch = state.pop("run_epoch")
        self.assertIsInstance(epoch, str)
        self.assertRegex(epoch, r"\A[0-9a-f]{32}\Z")
        self.assertEqual(state, runtime_state)
        return epoch

    def request(self, path, data=None, *, raw=None, headers=None):
        status, _, response = self.request_bytes(path, data, raw=raw, headers=headers)
        return status, json.loads(response)

    def request_bytes(self, path, data=None, *, raw=None, headers=None):
        method = "GET" if data is None and raw is None else "POST"
        body = (b"" if data is None else json.dumps(data).encode()) if raw is None else raw
        fields = {"Host": "192.0.2.1:8080", "Content-Type": "application/json",
                  "Content-Length": str(len(body)), **(headers or {})}
        request = (f"{method} {path} HTTP/1.1\r\n" + "".join(f"{k}: {v}\r\n" for k, v in fields.items())
                   + "\r\n").encode() + body
        handler = MemoryHandler(request, ("192.0.2.2", 10000), self.server)
        head, _, response = handler.wfile.getvalue().partition(b"\r\n\r\n")
        status, *fields = head.decode("iso-8859-1").split("\r\n")
        return int(status.split()[1]), dict(line.split(": ", 1) for line in fields), response

    def test_serves_all_local_simulator_scripts_and_stylesheets(self):
        class BrowserAssets(HTMLParser):
            def __init__(self):
                super().__init__()
                self.assets = []

            def handle_starttag(self, tag, attrs):
                attrs = dict(attrs)
                if tag == "script" and attrs.get("src"):
                    self.assets.append((attrs["src"], "text/javascript", "defer" in attrs and "async" not in attrs))
                if tag == "link" and "stylesheet" in (attrs.get("rel") or "").lower().split() and attrs.get("href"):
                    self.assets.append((attrs["href"], "text/css", False))

        origin = "http://192.0.2.1:8080"
        web = (Path(__file__).resolve().parents[2] / "web")
        for entry in ("/", "/index.html"):
            with self.subTest(entry=entry):
                status, headers, html = self.request_bytes(entry)
                self.assertEqual(status, 200)
                self.assertEqual(headers["Content-Type"], "text/html; charset=utf-8")
                parser = BrowserAssets()
                parser.feed(html.decode("utf-8"))
                parser.close()
                paths = []
                scripts = []
                for ref, mime, deferred in parser.assets:
                    url = urlsplit(urljoin(origin + entry, ref))
                    if (url.scheme, url.netloc) != ("http", "192.0.2.1:8080"):
                        continue
                    path = url.path + (f"?{url.query}" if url.query else "")
                    with self.subTest(asset=path):
                        status, headers, body = self.request_bytes(path)
                        self.assertEqual(status, 200)
                        self.assertEqual(headers["Content-Type"], mime + "; charset=utf-8")
                        self.assertEqual(body, (web / url.path.lstrip("/")).read_bytes())
                    paths.append(url.path)
                    if mime == "text/javascript":
                        scripts.append((url.path, deferred))
                self.assertIn("/st-editor.js", paths)
                for path in (*HMI_ASSETS, *RUNNER_MAP_ASSETS, *PROFILE_ASSETS, *RECIPE_ASSETS):
                    self.assertEqual(paths.count(path), 1, path)
                required_scripts = ("/app.js", "/bus-plan.js", "/bus-panel.js", "/io-map.js",
                                    HMI_ASSETS[0], *RUNNER_MAP_ASSETS[:2], *PROFILE_ASSETS[:2],
                                    "/sfc-history.js", "/profile-map.js",
                                    HMI_ASSETS[1], *RECIPE_ASSETS[:2])
                self.assertEqual([script for script in scripts if script[0] in required_scripts],
                                 [(path, True) for path in required_scripts])

    def test_hmi_section_has_tree_link_and_fallback_before_station_monitor(self):
        status, _, body = self.request_bytes("/")
        self.assertEqual(status, 200)
        html = body.decode("utf-8")
        self.assertRegex(html, r'(?s)<nav\b[^>]*>.*?<a href="#hmi-panel">HMI-Bild</a>.*?</nav>')
        self.assertRegex(html, r'<section id="hmi-panel" class="panel" aria-labelledby="hmi-title" tabindex="-1">\s*'
                               r'<h2 id="hmi-title">HMI-Bild</h2>\s*'
                               r'<div id="hmi-root"><p class="hint">Der lokale HMI-Bildeditor ist nicht verfügbar\.[^<]*'
                               r'</p></div>\s*</section>\s*'
                               r'<section id="recipes-panel" class="panel" aria-labelledby="recipes-title" tabindex="-1">\s*'
                               r'<h2 id="recipes-title">Rezepte</h2>\s*'
                               r'<div id="recipes-root"><p class="hint">Der lokale Rezepteditor ist nicht verfügbar\.[^<]*'
                               r'</p></div>\s*</section>\s*<section id="stationen"(?=\s|>)')

    def test_live_handler_does_not_expose_hmi_recipe_or_runner_map_assets(self):
        for path in (*HMI_ASSETS, *RECIPE_ASSETS, *RUNNER_MAP_ASSETS, *PROFILE_ASSETS):
            with self.subTest(path=path):
                replies = []
                handler = SimpleNamespace(path=path, local=lambda: True, reply=lambda *args: replies.append(args))
                LiveHandler.do_GET(handler)
                self.assertEqual(replies, [(404, {"error": "Unbekannter Pfad."})])

    def test_validate_in_stop_and_run_is_read_only_with_lf_codepoint_diagnostic(self):
        runtime = self.server.runtime = build_runtime(SYMBOLIC)
        runtime.set_input(5, 0, True)
        self.server.project = object()
        bad = {**SYMBOLIC, "program": "(* vorher *)\r\n(* zweite Zeile *)\r(*🚦*) Lamp := ;"}
        previous_epoch = self.assert_state_response(self.request("/api/state"), runtime.state())
        with patch("server.save_project") as save:
            for mode in ("STOP", "RUN"):
                with self.subTest(mode=mode):
                    runtime.set_mode(mode)
                    runtime.tick()
                    before = runtime.state()
                    epoch = self.assert_state_response(self.request("/api/state"), before)
                    if mode == "STOP":
                        self.assertNotEqual(epoch, previous_epoch)
                    else:
                        self.assertEqual(epoch, previous_epoch)
                    previous_epoch = epoch
                    self.assertEqual(self.request("/api/validate", SYMBOLIC), (200, {"valid": True, "diagnostics": []}))
                    status, result = self.request("/api/validate", bad)
                    self.assertEqual(status, 200)
                    self.assertFalse(result["valid"])
                    diagnostic, = result["diagnostics"]
                    self.assertEqual({k: diagnostic[k] for k in ("field", "line", "column")},
                                     {"field": "program", "line": 3, "column": 15})
                    self.assertIn("Boolescher Ausdruck erwartet", diagnostic["message"])
                    self.assertIs(self.server.runtime, runtime)
                    self.assertEqual(self.assert_state_response(self.request("/api/state"), before), epoch)
            save.assert_not_called()

    def test_validate_reports_non_positional_fields(self):
        cases = (
            ({**SYMBOLIC, "addresses": [5, 5]}, "addresses"),
            ({**SYMBOLIC, "addresses": "5,6"}, "addresses"),
            ({**SYMBOLIC, "symbols": {}}, "symbols"),
            ({**SYMBOLIC, "program": False}, "program"),
            ({**SYMBOLIC, "extra": 1}, "project"),
            ({"program": ""}, "project"),
            ([], "project"),
        )
        for project, field in cases:
            with self.subTest(project=project):
                status, result = self.request("/api/validate", project)
                self.assertEqual(status, 200)
                self.assertFalse(result["valid"])
                diagnostic, = result["diagnostics"]
                self.assertEqual(set(diagnostic), {"message", "field"})
                self.assertEqual(diagnostic["field"], field)
                self.assertTrue(diagnostic["message"])

    def test_validate_and_save_share_program_and_file_size_limits(self):
        overhead = len((json.dumps({"version": 2, **SYMBOLIC, "program": "(**)"},
                                   ensure_ascii=False, indent=2) + "\n").encode("utf-8"))
        pairs, single = divmod(MAX_FILE_BYTES - overhead, 2)
        at_limit = "é" * pairs + "a" * single
        before = self.server.runtime.state()
        for text, field, message in (
            (" " * 65537, "program", "Programm zu lang"),
            ("Lamp := " + "(" * 33 + "Start" + ")" * 33 + ";", "program", "zu tief verschachtelt"),
            ("Lamp := " + " OR ".join(["Start"] * 129) + ";", "program", "Ausdruck zu komplex"),
            ("(*" + at_limit + "a*)", "project", "Projektdatei überschreitet 64 KiB."),
            ("(*\ud800*)", "program", "gültiger Unicode-Text"),
        ):
            with self.subTest(field=field, message=message):
                project = {**SYMBOLIC, "program": text}
                v_status, result = self.request("/api/validate", project)
                self.assertEqual(v_status, 200)
                self.assertFalse(result["valid"])
                diagnostic, = result["diagnostics"]
                self.assertEqual(diagnostic["field"], field)
                self.assertIn(message, diagnostic["message"])
                status, failure = self.request("/api/project", {**project, "expected": self.original})
                self.assertEqual(status, 400)
                self.assertIn(diagnostic["message"], failure["error"])
                self.assertEqual(self.server.runtime.state(), before)
        project = {**SYMBOLIC, "program": "(*" + at_limit + "*)"}
        self.assertEqual(self.request("/api/validate", project), (200, {"valid": True, "diagnostics": []}))
        self.assertEqual(self.request("/api/project", {**project, "expected": self.original})[0], 200)

    def test_project_post_saves_two_exactly_64_kib_projects(self):
        overhead = len((json.dumps({"version": 2, **SYMBOLIC, "program": "(**)"},
                                   ensure_ascii=False, indent=2) + "\n").encode("utf-8"))
        count, padding = divmod(MAX_FILE_BYTES - overhead, 4)
        # Four UTF-8 bytes per emoji, or twelve bytes with surrogate-pair escapes.
        expected = {**SYMBOLIC, "program": "(*" + "🚦" * count + "a" * padding + "*)"}
        draft = {**SYMBOLIC, "program": "(*" + "🚧" * count + "a" * padding + "*)"}
        for ensure_ascii in (False, True):
            with self.subTest(ensure_ascii=ensure_ascii), tempfile.TemporaryDirectory() as dirname:
                path = Path(dirname) / "project.json"
                save_project(path, build_runtime(expected))
                self.assertEqual(path.stat().st_size, MAX_FILE_BYTES)
                self.server.project = path
                self.server.runtime = load_project(path)
                body = json.dumps({**draft, "expected": expected}, ensure_ascii=ensure_ascii,
                                  separators=(",", ":")).encode("utf-8")
                status, _ = self.request("/api/project", raw=body)
                self.assertEqual(status, 200)
                self.assertEqual(path.stat().st_size, MAX_FILE_BYTES)
                self.assertEqual(project_of(load_project(path)), draft)
                self.assertEqual(project_of(self.server.runtime), draft)

    def test_project_expectations_and_legacy_updates_preserve_symbols(self):
        self.request("/api/input", {"address": 5, "bit": 0, "value": True})
        status, symbolic = self.request("/api/project", {**SYMBOLIC, "expected": {**self.original, "symbols": []}})
        self.assertEqual(status, 200)
        self.assertEqual(symbolic["symbols"], SYMBOLIC["symbols"])
        self.assertEqual(symbolic["stations"][0]["inputs"], 1)

        for stale in ([{**START, "bit": 1}, LAMP], [{**START, "bit": False}, LAMP], [LAMP, START]):
            with self.subTest(stale=stale):
                self.assertEqual(self.request("/api/project", {**SYMBOLIC,
                                 "expected": {**SYMBOLIC, "symbols": stale}}), (409, CONFLICT))
        legacy = {key: SYMBOLIC[key] for key in ("addresses", "program")}
        for expected in (legacy, SYMBOLIC):
            self.assertEqual(self.request("/api/project", {**legacy, "expected": expected}), (409, CONFLICT))
        self.assertEqual(self.request("/api/state"), (200, symbolic))

        replacement = {"program": "Lamp := NOT Start;", "expected": SYMBOLIC}
        self.assertEqual(self.request("/api/mode", {"mode": "RUN", "expected": SYMBOLIC})[0], 200)
        self.assertEqual(self.request("/api/program", replacement),
                         (400, {"error": "Projektänderungen sind nur in STOP erlaubt."}))
        symbolic_state = symbolic.copy()
        original_epoch = symbolic_state.pop("run_epoch")
        stopped = self.request("/api/mode", {"mode": "STOP"})
        self.assertNotEqual(self.assert_state_response(stopped, symbolic_state), original_epoch)
        self.assertEqual(self.request("/api/program", {**replacement, "expected": SYMBOLIC["program"]}),
                         (409, CONFLICT))
        status, after = self.request("/api/program", replacement)
        self.assertEqual(status, 200)
        self.assertEqual(after["symbols"], SYMBOLIC["symbols"])
        self.assertEqual(after["stations"][0]["inputs"], 1)
        self.assertEqual(self.request("/api/program", replacement), (409, CONFLICT))
        self.assertEqual(self.request("/api/input", {"address": 5, "bit": 0, "value": False})[1]["symbols"],
                         SYMBOLIC["symbols"])

        expected = {**SYMBOLIC, "program": after["program"]}
        remapped = {**expected, "symbols": [START, {**LAMP, "bit": 14}]}
        status, remapped_state = self.request("/api/project", {**remapped, "expected": expected})
        self.assertEqual(status, 200)
        self.assertEqual(remapped_state["symbols"], remapped["symbols"])
        self.assertEqual(self.request("/api/project", {**expected, "expected": expected}), (409, CONFLICT))
        for stale in (expected, expected["program"], {**remapped, "addresses": [5, 6, 7]}):
            with self.subTest(stale=stale):
                self.assertEqual(self.request("/api/program", {"program": "", "expected": stale}), (409, CONFLICT))
                self.assertEqual(self.request("/api/state"), (200, remapped_state))
        status, cleared = self.request("/api/project", {**legacy, "program": "", "symbols": [], "expected": remapped})
        self.assertEqual(status, 200)
        self.assertNotIn("symbols", cleared)

    def test_run_requires_current_project_under_same_lock_as_mode_change(self):
        runtime = self.server.runtime = build_runtime(SYMBOLIC)
        runtime.set_input(5, 0, True)
        before = runtime.state()
        epoch = self.assert_state_response(self.request("/api/state"), before)
        for payload in (
            {},
            {"expected": None},
            {"expected": SYMBOLIC["program"]},
            {"expected": {"addresses": [5, 6], "program": SYMBOLIC["program"]}},
            {"expected": {**SYMBOLIC, "addresses": [5, 6, 7]}},
            {"expected": {**SYMBOLIC, "program": ""}},
            {"expected": {**SYMBOLIC, "symbols": [START, {**LAMP, "bit": 14}]}},
            {"expected": {**SYMBOLIC, "run_epoch": epoch}, "run_epoch": epoch},
        ):
            with self.subTest(payload=payload):
                self.assertEqual(self.request("/api/mode", {"mode": "RUN", **payload}), (409, CONFLICT))
                self.assertEqual(self.assert_state_response(self.request("/api/state"), before), epoch)

        set_mode = runtime.set_mode

        def locked_project(active_runtime):
            self.assertTrue(self.server.lock.locked())
            return project_of(active_runtime)

        def locked_mode(mode):
            self.assertTrue(self.server.lock.locked())
            set_mode(mode)

        with patch("server.project_of", side_effect=locked_project) as snapshot, \
             patch.object(runtime, "set_mode", side_effect=locked_mode) as set_locked_mode:
            status, state = self.request("/api/mode", {"mode": "RUN", "expected": SYMBOLIC, "run_epoch": epoch})
            self.assertEqual((status, state["mode"]), (200, "RUN"))
            self.assertEqual(self.assert_state_response((status, state), runtime.state()), epoch)
            snapshot.assert_called_once_with(runtime)
            set_locked_mode.assert_called_once_with("RUN")

        runtime.tick()
        running = runtime.state()
        self.assertEqual(running["stations"][1]["outputs"], 32768)
        self.assertEqual(self.request("/api/mode", {"mode": "RUN"}), (409, CONFLICT))
        self.assertEqual(self.assert_state_response(self.request("/api/state"), running), epoch)
        stopped = self.request("/api/mode", {"mode": "STOP"})
        stop_epoch = self.assert_state_response(stopped, {**before, "cycle_ms": running["cycle_ms"]})
        self.assertNotEqual(stop_epoch, epoch)

    def test_stop_and_identical_project_replacements_invalidate_pending_run(self):
        self.server.runtime = build_runtime(SYMBOLIC)
        epoch = self.assert_state_response(self.request("/api/state"), self.server.runtime.state())
        inputs = self.request("/api/input", {"address": 5, "bit": 0, "value": True})
        before = self.server.runtime.state()
        self.assertEqual(self.assert_state_response(inputs, before), epoch)
        self.assertEqual(before["mode"], "STOP")

        for path, data in (
            ("/api/project", {**SYMBOLIC, "expected": SYMBOLIC}),
            ("/api/program", {"program": SYMBOLIC["program"], "expected": SYMBOLIC}),
            ("/api/mode", {"mode": "STOP", "run_epoch": epoch}),
        ):
            with self.subTest(path=path):
                pending_run = {"mode": "RUN", "expected": SYMBOLIC, "run_epoch": epoch}
                new_epoch = self.assert_state_response(self.request(path, data), before)
                self.assertNotEqual(new_epoch, epoch)
                self.assertEqual(self.request("/api/mode", pending_run), (409, EPOCH_CONFLICT))
                self.assertEqual(self.assert_state_response(self.request("/api/state"), before), new_epoch)
                epoch = new_epoch

        ran = self.request("/api/mode", {"mode": "RUN", "expected": SYMBOLIC, "run_epoch": epoch})
        self.assertEqual(self.assert_state_response(ran, {**before, "mode": "RUN"}), epoch)

    def test_run_epoch_is_independent_for_each_server_instance(self):
        self.server.runtime = build_runtime(SYMBOLIC)
        before = self.server.runtime.state()
        first_epoch = self.assert_state_response(self.request("/api/state"), before)
        with patch.object(self, "server", self.make_server(build_runtime(SYMBOLIC))):
            second_epoch = self.assert_state_response(self.request("/api/state"), before)
            self.assertNotEqual(second_epoch, first_epoch)
            foreign_run = {"mode": "RUN", "expected": SYMBOLIC, "run_epoch": first_epoch}
            self.assertEqual(self.request("/api/mode", foreign_run), (409, EPOCH_CONFLICT))
            self.assertEqual(self.assert_state_response(self.request("/api/state"), before), second_epoch)
        self.assertEqual(self.assert_state_response(self.request("/api/state"), before), first_epoch)

    def test_v1_mode_and_program_expectations_remain_compatible(self):
        self.assertEqual(self.request("/api/mode", {"mode": "RUN", "expected": None}), (409, CONFLICT))
        status, state = self.request("/api/mode", {"mode": "RUN"})
        self.assertEqual((status, state["mode"]), (200, "RUN"))
        self.assertEqual(self.request("/api/mode", {"mode": "STOP"})[0], 200)
        program = "S5.Q0 := TRUE;"
        status, state = self.request("/api/program", {"program": program, "expected": self.original["program"]})
        self.assertEqual((status, state["program"]), (200, program))
        expected = {**self.original, "program": program, "symbols": []}
        status, state = self.request("/api/program", {"program": self.original["program"], "expected": expected})
        self.assertEqual((status, state["program"]), (200, self.original["program"]))
        self.assertEqual(self.request("/api/mode", {"mode": "RUN", "expected": self.original})[0], 200)

    def test_legacy_project_without_symbols_and_transport_guards(self):
        draft = {"addresses": [7], "program": "\r\nS7.Q0 := TRUE;", "expected": self.original}
        status, state = self.request("/api/project", draft)
        self.assertEqual(status, 200)
        self.assertEqual(state["program"], "\nS7.Q0 := TRUE;")
        self.assertNotIn("symbols", state)
        self.assertEqual(self.request("/api/project", draft), (409, CONFLICT))
        self.assertEqual(self.request("/api/validate", self.original,
                                      headers={"Origin": "http://example.invalid"})[0], 403)
        self.assertEqual(self.request("/api/validate", self.original,
                                      headers={"Content-Type": "text/plain"})[0], 415)
        self.assertEqual(self.request("/api/validate", raw=b"{broken")[0], 400)
        self.assertEqual(self.request("/api/validate", raw=b"", headers={"Content-Length": "1048577"})[0], 413)

    def test_failed_save_keeps_current_runtime_and_input(self):
        self.request("/api/input", {"address": 5, "bit": 0, "value": True})
        runtime = self.server.runtime
        before = runtime.state()
        with patch("server.save_project", side_effect=OSError("test")):
            self.assertEqual(self.request("/api/project", {**SYMBOLIC, "expected": self.original}),
                             (503, {"error": "Projekt konnte nicht gespeichert werden."}))
        self.assertIs(self.server.runtime, runtime)
        self.assertEqual(runtime.state(), before)
