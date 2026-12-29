"""HMI-Server nur mit Speicher-HTTP und synthetischen TLS-Doubles prüfen."""

from contextlib import redirect_stderr, redirect_stdout
from email.message import Message
from http.server import ThreadingHTTPServer
import io
import json
from pathlib import Path
import re
import signal
import ssl
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import hmi_service as hmi
from sentinel.services.live_access import AccessPolicy, Principal
from runtime import ScanError
from tests.services.test_live_access import document, tls_double, user


HOST = "127.0.0.1:8444"
ORIGIN = "https://" + HOST
WINDOW = {"notBefore": "Jan  1 00:00:00 2020 GMT", "notAfter": "Jan  1 00:00:00 2100 GMT"}
EXAMPLES = Path(__file__).resolve().parents[2] / "examples"
RAW = (EXAMPLES / "symbolik.json").read_bytes()
ROLES = {"Anna": "Leitung", "Ben": "Bedienung", "Carl": "Instandhaltung", "Dora": "Beobachtung",
         "Eva": "Bedienung"}


def policy():
    return AccessPolicy.from_bytes(document([user(name, role, name.encode()) for name, role in ROLES.items()]))


def station():
    runtime, project, allowed = hmi._project(RAW, ["Start"])
    return SimpleNamespace(runtime=runtime, server_address=("127.0.0.1", 8444), policy=policy(),
                           done=threading.Event(), lock=threading.Lock(), hmi_project=project,
                           allowed=allowed, offers={}, local_alarms=False, local_recipes=False,
                           stop_requested=lambda: False, watch=hmi._CycleWatch(), alarms=None, events=None)


def request(server, path="state", data=None, *, who="Anna", raw=None, headers=None, extra=(),
            client="127.0.0.1", connection=None, wire=False):
    handler = object.__new__(hmi.HMIHandler)
    handler.server = server
    handler.client_address = client, 10000
    handler.path = path if path.startswith("/") else "/api/hmi/" + path
    handler.connection = connection or tls_double(der=who.encode(), metadata=WINDOW)
    handler.headers = Message()
    fields = {"Host": HOST}
    post = data is not None or raw is not None
    if post:
        body = raw if raw is not None else json.dumps(data).encode()
        fields.update({"Origin": ORIGIN, "Content-Type": "application/json", "Content-Length": str(len(body))})
        handler.rfile = io.BytesIO(body)
    for name, value in [*{**fields, **(headers or {})}.items(), *extra]:
        if value is not None:
            handler.headers[name] = value
    response = []
    if wire:
        # Echte gepufferte HTTP-Header; den Status erst am Speichertransport lesen.
        handler.command = "POST" if post else "GET"
        handler.request_version = "HTTP/1.1"
        handler.wfile = io.BytesIO()
    else:
        handler.send = lambda code, body, *mime: response.append((code, body))
    if post:
        handler.do_POST()
    else:
        handler.do_GET()
    if wire:
        head, body = handler.wfile.getvalue().split(b"\r\n\r\n", 1)
        assert head.count(b"HTTP/1.") == 1
        assert head.count(b"Content-Length:") == 1
        assert f"Content-Length: {len(body)}".encode() in head.split(b"\r\n")
        return int(head.split()[1]), json.loads(body)
    assert len(response) == 1
    return response[0]


def change(status, value=True, name="Start"):
    return {"ticket": status["ticket"], "symbol": name, "value": value}


def run(status):
    return {"ticket": status["ticket"], "confirmed": True}


class Operations(unittest.TestCase):
    def setUp(self):
        self.server = station()
        self.runtime = self.server.runtime
        clock = patch("hmi_service.time.monotonic_ns", return_value=200)
        self.clock = clock.start()
        self.addCleanup(clock.stop)

    def call(self, *args, code=200, **kwargs):
        status, data = request(self.server, *args, **kwargs)
        self.assertEqual(status, code, data.get("error") if isinstance(data, dict) else args[0])
        return data

    def test_operator_page_all_assets_without_project_or_engineering_api(self):
        page = self.call("/", who="Unbekannt").decode()
        self.assertIn('id="op-stop"', page)
        self.assertNotIn("Lampe := Start", page)
        scripts = re.findall(r'<script src="([^"]+)" defer>', page)
        self.assertEqual(scripts, ["bus-plan.js", "hmi-model.js", "alarms.js", "hmi-operator.js",
                                   "hmi-panel.js", "recipe-model.js", "recipes.js"])
        files = re.findall(r'(?:src|href)="([^"]+)"', page)
        self.assertEqual({"/" + name for name in files}, hmi._PAGES.keys() - {"/"})
        for name in files:
            self.assertTrue(self.call("/" + name, who="Unbekannt"))
        for path in ("/app.js", "/live.js", "/recipes.js?alt", "/index.html", "/hmi-operator.js?alt"):
            self.call(path, code=404)
        self.call(who="Unbekannt", code=403)
        self.assertFalse(self.server.offers)

    def test_role_matrix_and_no_unconditional_routes(self):
        state = self.call()
        self.assertNotIn("alarm_status", state)
        self.assertNotIn("ack_ticket", state)
        self.call("ack", {}, code=404)
        self.assertNotIn("recipe_token", state)
        self.assertNotIn("can_recipe", state["access"])
        self.call("recipe", {}, code=404)
        for name, role in ROLES.items():
            state = self.call(who=name)
            operate = role in ("Bedienung", "Leitung")
            self.assertEqual(state["access"], {"name": name, "role": role, "can_run": role == "Leitung",
                                               "inputs": ["Start"] if operate else []})
            self.assertEqual(state["ticket"] is not None, operate)
            self.call("input", change(state), who=name, code=200 if operate else 403)
            self.assertEqual(self.runtime.station_words(), ((5, int(operate), 0),))
            self.runtime.set_input(5, 0, False)
            self.call("run", run(self.call(who=name)), who=name, code=200 if role == "Leitung" else 403)
            self.assertEqual(self.runtime.mode, "RUN" if role == "Leitung" else "STOP")
            self.call("stop", {}, who="Unbekannt")
        for path in ("/api/input", "/api/mode", "/api/program", "/api/project", "/api/alarms/ack",
                     "/api/recipe", "/api/live/program", "/api/validate", "input?extra"):
            self.call(path, {}, code=404)
        for path in ("/api/state", "/api/events", "/api/trace", "/api/hardware", "/api/live/status", "state?"):
            self.call(path, code=404)

    def test_real_scan_sequence_and_stop_without_policy(self):
        state = self.call()
        self.assertEqual(state["mode"], "STOP")
        self.call("input", change(state))
        self.runtime.tick()
        self.assertEqual(self.runtime.station_words(), ((5, 1, 0),))
        self.call("run", run(self.call()))
        self.assertEqual(self.runtime.station_words(), ((5, 1, 0),))
        self.runtime.tick()
        running = self.call()
        self.assertFalse(running["access"]["can_run"])
        self.assertEqual(running["stations"], [{"address": 5, "inputs": 1, "outputs": 1}])
        self.call("input", change(running, False))
        self.assertEqual(self.runtime.station_words(), ((5, 0, 1),))
        self.runtime.tick()
        self.assertEqual(self.runtime.station_words(), ((5, 0, 0),))
        self.call("input", change(self.call()))
        self.runtime.tick()
        self.assertEqual(self.runtime.station_words(), ((5, 1, 1),))
        old = self.call()
        with patch.object(self.server.policy.__class__, "identify", side_effect=AssertionError) as identify:
            self.assertEqual(self.call("stop", {}), {"mode": "STOP"})
            identify.assert_not_called()
        self.assertEqual(self.runtime.station_words(), ((5, 1, 0),))
        self.call("input", change(old, False), code=409)
        self.assertNotEqual(self.call()["run_epoch"], old["run_epoch"])
        self.assertEqual(self.runtime.mode, "STOP")

    def test_missing_unknown_or_changed_identity_cannot_authorize(self):
        for connection in (Mock(), tls_double(der=b"missing"), tls_double(der=b"Anna", mode=ssl.CERT_NONE)):
            self.call(connection=connection, headers={"X-Role": "Leitung"}, code=403)
            self.call("input", change(self.call()), connection=connection, code=403)
        state = self.call(who="Ben")
        self.call("input", change(state), who="Eva", code=409)
        self.server.policy = Mock()
        self.server.policy.identify.side_effect = [Principal("Ben", "Bedienung"), Principal("Eva", "Bedienung")]
        self.call("input", change(state), code=403)
        self.assertEqual(self.runtime.station_words(), ((5, 0, 0),))

    def test_expired_at_commit_and_server_shutdown(self):
        self.server.policy = Mock()
        self.server.policy.identify.return_value = Principal("Anna", "Leitung", 1, 10)
        with patch("hmi_service.time.time", return_value=5) as wall:
            state = self.call()
            wall.side_effect = [5, 10, 11]
            self.call("run", run(state), code=403)
        self.assertEqual(self.runtime.mode, "STOP")
        self.server.policy = policy()
        data = run(self.call())
        self.server.done.set()
        self.call("run", data, code=503)
        self.call(code=503)
        self.call("stop", {})
        self.assertEqual(self.runtime.mode, "STOP")

    def test_boundary_and_single_use(self):
        for delta, code in ((-1, 409), (1_500_000_000, 409), (1_499_999_999, 200)):
            self.clock.return_value = 200
            action = change(self.call())
            self.clock.return_value += delta
            self.call("input", action, code=code)
            self.clock.return_value = 201
            self.call("input", action, code=409)
            self.assertEqual(self.runtime.station_words(), ((5, int(code == 200), 0),))

    def test_declined_start_consumes_only_this_principals_offer(self):
        start = run(self.call())
        other = self.call(who="Ben")
        self.assertEqual(self.call("run", {**start, "confirmed": False}), {"cancelled": True})
        self.call("run", start, code=409)
        self.assertEqual(self.runtime.mode, "STOP")
        self.call("input", change(other), who="Ben")

    def test_signal_while_confirming_blocks_commit_and_new_offers(self):
        start = run(self.call())
        self.server.stop_requested = Mock(side_effect=[False, True, True])
        self.call("run", start, code=503)
        self.assertEqual(self.runtime.mode, "STOP")
        self.call(code=503)
        self.call("stop", {})

    def test_other_validity_window_cannot_reuse_same_person_offer(self):
        state = self.call()
        changed = {**WINDOW, "notAfter": "Jan  1 00:00:01 2100 GMT"}
        self.call("input", change(state), connection=tls_double(der=b"Anna", metadata=changed), code=409)
        self.assertEqual(self.runtime.station_words(), ((5, 0, 0),))

    def test_new_get_or_any_mutation_retires_offers(self):
        first, second = self.call(), self.call()
        self.call("input", change(first), code=409)
        alternate = self.call(who="Ben")
        self.call("input", change(second, False))  # Selbst identisches IW.
        self.call("input", change(alternate), who="Ben", code=409)
        waiting = self.call()
        self.call("stop", {})
        self.call("run", run(waiting), code=409)
        self.assertEqual(self.runtime.mode, "STOP")

    def test_mode_image_runtime_and_scan_failure(self):
        state = self.call()
        self.runtime.set_input(5, 15, True)
        self.call("run", run(state), code=409)
        state = self.call()
        self.runtime.set_mode("RUN")
        self.call("input", change(state), code=409)
        state = self.call()
        with self.assertRaises(ScanError):
            self.runtime.scan({})
        self.call("input", change(state), code=409)
        stopped = self.call()
        self.assertTrue(stopped["scan_error"])
        self.assertEqual(stopped["mode"], "STOP")
        self.runtime.set_input(5, 15, False)
        data = run(self.call())
        self.server.runtime = station().runtime
        self.call("run", data, code=409)
        self.assertEqual(self.server.runtime.mode, "STOP")

    def test_symbol_binding_input_only_and_static_allow_list(self):
        doc = json.loads(RAW)
        doc["symbols"].append({"name": "Andere", "address": 5, "bit": 15, "port": "I"})
        self.server.runtime, self.server.hmi_project, self.server.allowed = hmi._project(
            json.dumps(doc).encode(), ["Start"])
        for name in ("Andere", "start", "S5.I0", "Lampe", "", "Start "):
            self.call("input", change(self.call(), name=name), code=403)
        self.assertEqual(self.server.runtime.station_words(), ((5, 0, 0),))

    def test_headers_origin_and_strict_body(self):
        data = change(self.call())
        for headers in ({"Origin": None}, {"Origin": "http://" + HOST}, {"Host": "anders"},
                        {"Origin": "https://localhost:8444"}):
            self.call("input", data, headers=headers, code=403)
        self.call("input", data, client="192.0.2.1", code=403)
        for key in ("Host", "Origin"):
            self.call("input", data, extra=[(key, HOST if key == "Host" else ORIGIN)], code=403)
        for headers in ({"Content-Type": "text/plain"}, {"Content-Length": "513"},
                        {"Transfer-Encoding": "chunked"}, {"Content-Encoding": "gzip"}):
            self.call("input", data, headers=headers, code=400)
        for raw in (b'{"value":true,"value":false}', b'{"value":NaN}', b'[]', b'\xff'):
            self.call("input", raw=raw, code=400)
        for bad in ({**data, "value": 1}, {**data, "symbol": None}, {**data, "role": "Leitung"}):
            self.call("input", bad, code=400)
        self.call("run", {"ticket": data["ticket"], "confirmed": 1}, code=400)
        self.call("stop", {"mode": "RUN"}, code=400)
        self.assertEqual(self.runtime.station_words(), ((5, 0, 0),))


def recipe(state, values=None):
    return {"expected": state["project"], "run_epoch": state["run_epoch"],
            "recipe_token": state["recipe_token"], "confirmed": True,
            "inputs": [{"address": s["address"], "inputs": s["inputs"]} for s in state["stations"]],
            "values": [{"name": "Start", "value": True}] if values is None else values}


class RecipeOperations(unittest.TestCase):
    def setUp(self):
        self.server = station()
        self.server.local_recipes = True
        self.runtime = self.server.runtime
        clock = patch("hmi_service.time.monotonic_ns", return_value=200)
        self.clock = clock.start()
        self.addCleanup(clock.stop)

    def call(self, *args, code=200, **kwargs):
        status, data = request(self.server, *args, **kwargs)
        self.assertEqual(status, code, data.get("error"))
        return data

    def test_explicit_role_and_separate_confirmation(self):
        for who, role in ROLES.items():
            state = self.call(who=who)
            allowed = role in ("Bedienung", "Leitung")
            self.assertIs(state["access"]["can_recipe"], allowed)
            self.assertEqual(state["recipe_token"] is not None, allowed)
            if not allowed:
                self.call("recipe", recipe(self.call()), who=who, code=403)
                continue
            self.assertNotEqual(state["ticket"], state["recipe_token"])
            self.call("recipe", {**recipe(state), "recipe_token": state["ticket"]}, who=who, code=409)
            self.call("input", {**change(state), "ticket": state["recipe_token"]}, who=who, code=409)
            answer = self.call("recipe", recipe(state), who=who)
            self.assertEqual(answer, {"accepted": True, "mode": "STOP", "run_epoch": self.server.run_epoch})
            self.assertNotEqual(answer["run_epoch"], state["run_epoch"])
            self.assertEqual(self.runtime.station_words(), ((5, 1, 0),))
            self.call("recipe", recipe(state), who=who, code=409)
            self.runtime.set_input(5, 0, False)
        payload = recipe(self.call(who="Ben"))
        self.call("recipe", payload, who="Eva", code=409)
        self.call("recipe", payload, who="Unbekannt", code=403)
        self.call("/api/recipe", payload, code=404)
        self.assertEqual(self.runtime.station_words(), ((5, 0, 0),))

    def test_second_tab_same_identity_replaces_only_the_prior_offer(self):
        first = self.call(who="Ben")
        second = self.call(who="Ben")
        self.assertEqual(first["run_epoch"], second["run_epoch"])
        self.assertNotEqual(first["recipe_token"], second["recipe_token"])
        self.call("recipe", recipe(first), who="Ben", code=409)
        self.assertEqual(self.runtime.station_words(), ((5, 0, 0),))
        self.call("recipe", recipe(second), who="Ben")
        self.assertEqual(self.runtime.station_words(), ((5, 1, 0),))

    def test_multiple_stations_preserve_unmapped_bits_and_invalidate_run_even_if_unchanged(self):
        doc = json.loads(RAW)
        doc["addresses"].append(9)
        doc["symbols"].append({"name": "Freigabe", "address": 9, "port": "I", "bit": 15})
        doc["program"] = "Lampe := Start AND Freigabe;"
        raw = json.dumps(doc).encode()
        with patch.object(ThreadingHTTPServer, "__init__") as bind:
            with self.assertRaisesRegex(ValueError, "alle Eingangssymbole"):
                hmi.HMISimulator(raw, ["Start"], Mock(), policy(), local_recipes=True)
            bind.assert_not_called()
        s = self.server
        s.runtime, s.hmi_project, s.allowed = hmi._project(raw, ["Freigabe", "Start"])
        s.runtime.set_input(5, 3, True)
        s.runtime.set_input(9, 0, True)
        generation = s.runtime.stop_generation
        values = [{"name": name, "value": True} for name in ("Start", "Freigabe")]
        first = self.call()
        self.call("recipe", recipe(first, values[::-1]), code=400)
        self.call("recipe", recipe(first, values[:1]), code=400)
        self.assertEqual(s.runtime.station_words(), ((5, 8, 0), (9, 1, 0)))
        for _ in range(2):
            previous = self.call()
            payload = recipe(self.call(who="Ben"), values)
            self.assertGreater(len(json.dumps(payload)), 512)
            result = self.call("recipe", payload, who="Ben")
            self.call("run", run(previous), code=409)
            self.assertNotEqual(previous["run_epoch"], result["run_epoch"])
            self.assertEqual(s.runtime.mode, "STOP")
            self.assertEqual(s.runtime.stop_generation, generation)
            self.assertEqual(s.runtime.station_words(), ((5, 9, 0), (9, 32769, 0)))
        self.call("run", run(self.call()))
        s.runtime.tick()
        self.assertEqual(s.runtime.station_words(), ((5, 9, 1), (9, 32769, 0)))

    def test_reject_incomplete_or_unconfirmed_recipe_and_stale_inputs(self):
        payload = recipe(self.call())
        for patch_data in ({"confirmed": False}, {"confirmed": 1}, {"role": "Leitung"},
                           {"values": [{"name": "Start", "value": 1}]},
                           {"values": [{"name": "Lampe", "value": True}]},
                           {"inputs": [{"address": 5, "inputs": False}]}):
            self.call("recipe", {**payload, **patch_data}, code=400)
        self.call("recipe", {k: v for k, v in payload.items() if k != "confirmed"}, code=400)
        self.call("recipe", raw=b'{"confirmed":true,' + json.dumps(payload).encode()[1:], code=400)
        self.call("recipe", payload, headers={"Content-Length": "1048577"}, code=400)
        self.call("recipe", payload, headers={"Origin": None}, code=403)
        for field, altered in (("expected", {**payload["expected"], "program": "Lampe := FALSE;"}),
                               ("inputs", [{"address": 5, "inputs": 1}]), ("run_epoch", "0" * 32)):
            original = recipe(self.call())
            self.call("recipe", {**original, field: altered}, code=409)
            self.call("recipe", original, code=409)
        self.assertEqual(self.runtime.station_words(), ((5, 0, 0),))
        old = recipe(self.call())
        self.runtime.set_input(5, 2, True)
        self.call("recipe", old, code=409)
        self.assertEqual(self.runtime.station_words(), ((5, 4, 0),))

    def test_no_recipe_after_stop_run_scan_fault_or_lost_permission(self):
        state = self.call()
        del self.server.allowed["Start"]
        self.call("recipe", recipe(state), code=403)
        self.assertEqual(self.runtime.station_words(), ((5, 0, 0),))
        self.server.allowed["Start"] = (5, 0)
        old = recipe(self.call())
        self.call("stop", {}, who="Unbekannt")
        self.call("recipe", old, code=409)
        old = recipe(self.call(who="Ben"))
        self.call("run", run(self.call()))
        self.assertIsNone(self.call()["recipe_token"])
        self.call("recipe", old, who="Ben", code=409)
        with self.assertRaises(ScanError):
            self.runtime.scan({})
        self.assertTrue(self.call()["scan_error"])
        self.assertIsNone(self.call()["recipe_token"])
        self.assertEqual(self.runtime.station_words(), ((5, 0, 0),))

    def test_late_expiry_shutdown_and_epoch_failure_leave_original_image(self):
        original = self.runtime.state()
        for condition, code in (("clock", 409), ("stop", 503), ("identity", 403)):
            payload = recipe(self.call())
            with patch("hmi_service.time.time", return_value=1_800_000_000) as wall:
                apply = self.runtime.apply_input_recipe
                def delayed(expected, values, *, allow_commit):
                    def last_check():
                        if condition == "clock":
                            self.clock.return_value += 1_500_000_000
                        elif condition == "identity":
                            wall.return_value = 5_000_000_000
                        else:
                            self.server.stop_requested = lambda: True
                        return allow_commit()
                    return apply(expected, values, allow_commit=last_check)
                with patch.object(self.runtime, "apply_input_recipe", side_effect=delayed):
                    self.call("recipe", payload, code=code)
            self.server.stop_requested = lambda: False
            self.assertEqual(self.runtime.state(), original)
            self.assertEqual(self.server.run_epoch, payload["run_epoch"])
        payload = recipe(self.call())
        with patch("hmi_service.secrets.token_hex", return_value=payload["run_epoch"]):
            self.call("recipe", payload, code=503)
        self.assertEqual(self.runtime.state(), original)


class Startup(unittest.TestCase):
    def test_rejects_bad_profile_before_bind(self):
        retained = json.loads(RAW)
        retained["program"] = "VAR RETAIN M:BOOL; END_VAR M := Start; Lampe := M;"
        with patch.object(ThreadingHTTPServer, "__init__") as bind:
            for raw, names in ((RAW, []), (RAW, ["Start", "Start"]), (RAW, ["Lampe"]), (RAW, ["start"]),
                               (json.dumps(retained).encode(), ["Start"]), (b"{}", ["Start"]),
                               ((EXAMPLES / "schrittkette.json").read_bytes(), ["Wahl"])):
                with self.assertRaises(ValueError):
                    hmi.HMISimulator(raw, names, Mock(), policy())
            bind.assert_not_called()

    def test_loads_exact_project_wraps_before_serving_and_starts_in_stop(self):
        def bind(server, address, handler):
            self.assertEqual(address, ("127.0.0.1", 8444))
            self.assertIs(handler, hmi.HMIHandler)
            server.server_address = address
            server.socket = object()

        with patch.object(ThreadingHTTPServer, "__init__", autospec=True, side_effect=bind), \
                patch.object(ThreadingHTTPServer, "server_close", autospec=True) as close:
            context = Mock()
            with hmi.HMISimulator(RAW, ["Start"], context, policy()) as server:
                self.assertEqual(server.runtime.mode, "STOP")
                self.assertEqual(server.runtime.station_words(), ((5, 0, 0),))
                self.assertEqual(server.allowed, {"Start": (5, 0)})
                self.assertIs(server.socket, context.wrap_socket.return_value)
                self.assertIsNone(server.project)
                self.assertIsNone(server.hardware_status)
                self.assertFalse(server.local_recipes or server.local_alarms)
                self.assertEqual(context.wrap_socket.call_args.kwargs,
                                 {"server_side": True, "do_handshake_on_connect": False})
                with server.lock:
                    server.runtime.set_input(5, 0, True)
                    server.runtime.set_mode("RUN")
                    server.runtime.tick()
                    self.assertEqual(server.runtime.station_words(), ((5, 1, 1),))
                request(server)
                self.assertTrue(server.offers)
            self.assertTrue(server.done.is_set())
            self.assertFalse(server.clock.is_alive())
            self.assertEqual(server.runtime.mode, "STOP")
            self.assertEqual(server.runtime.station_words(), ((5, 1, 0),))
            self.assertFalse(server.offers)
            context.wrap_socket.side_effect = OSError("TLS-Test")
            with self.assertRaises(OSError):
                hmi.HMISimulator(RAW, ["Start"], context, policy())
            self.assertEqual(close.call_count, 2)

    def test_close_waits_out_admitted_run_and_stops_before_return(self):
        def bind(server, address, handler):
            server.server_address = address
            server.socket = object()

        with patch.object(ThreadingHTTPServer, "__init__", autospec=True, side_effect=bind), \
                patch.object(ThreadingHTTPServer, "server_close"):
            server = hmi.HMISimulator(RAW, ["Start"], Mock(), policy())
            command = run(request(server)[1])
            entered = threading.Event()
            release = threading.Event()
            responses = []
            original = server.runtime.set_mode

            def delayed(mode):
                if mode == "RUN":
                    entered.set()
                    if not release.wait(3):
                        raise TimeoutError
                original(mode)

            with patch.object(server.runtime, "set_mode", side_effect=delayed):
                post = threading.Thread(target=lambda: responses.append(request(server, "run", command)))
                close = threading.Thread(target=server.server_close)
                post.start()
                try:
                    self.assertTrue(entered.wait(2))
                    close.start()
                    self.assertTrue(server.done.wait(2))
                    self.assertTrue(close.is_alive())
                finally:
                    release.set()
                    post.join(3)
                    if close.ident is not None:
                        close.join(3)
                    server.server_close()
                self.assertFalse(post.is_alive() or close.is_alive())
                self.assertEqual(responses, [(200, {"accepted": True})])
                self.assertEqual(server.runtime.mode, "STOP")
                self.assertFalse(server.offers)

    def test_cli_with_only_doubles_and_no_policy_fallback(self):
        options = ["--project", "demo", "--allow-input", "Start", "--cert", "server", "--key", "local",
                   "--client-ca", "ca", "--users", "mapping"]
        handlers = {}
        def handle(sig, callback):
            previous = handlers.get(sig, signal.SIG_DFL)
            handlers[sig] = callback
            return previous

        with patch("hmi_service.read_regular_file", return_value=RAW), \
                patch("hmi_service.ssl.SSLContext") as tls, patch("hmi_service.configure_access") as configure, \
                patch("hmi_service.HMISimulator") as service, patch("hmi_service.signal.signal", side_effect=handle), \
                redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            configure.return_value = None
            with self.assertRaises(SystemExit) as failure:
                hmi.main(options)
            self.assertEqual(failure.exception.code, 1)
            service.assert_not_called()
            configure.return_value = policy()
            server = service.return_value.__enter__.return_value
            server.done.is_set.return_value = False
            def terminate():
                self.assertEqual(server.handle_request.call_count, 1)
                handlers[signal.SIGTERM](None, None)
            server.handle_request.side_effect = terminate
            hmi.main(options)
            server.handle_request.assert_called_once()
            server.check_cycle.assert_called_once()
            self.assertEqual(tls.return_value.minimum_version, ssl.TLSVersion.TLSv1_2)
            configure.assert_called_with(tls.return_value, ca_path="ca", users_path="mapping")
            service.return_value.__exit__.assert_called_once()
            self.assertFalse(service.call_args.kwargs["local_alarms"])
            self.assertFalse(service.call_args.kwargs["local_recipes"])
            server.handle_request.reset_mock()
            hmi.main(options + ["--local-alarms", "--local-recipes"])
            self.assertTrue(service.call_args.kwargs["local_alarms"])
            self.assertTrue(service.call_args.kwargs["local_recipes"])
            server.handle_request.assert_called_once()
            self.assertEqual(handlers[signal.SIGTERM], signal.SIG_DFL)


def ack(state, seq=1):
    snapshot = state["alarm_status"]
    return {"ticket": state["ack_ticket"], "project_id": snapshot["project_id"],
            "revision": snapshot["revision"], "seq": seq}


class AlarmOperations(unittest.TestCase):
    def setUp(self):
        def memory_only(server, address, handler):
            self.assertIs(handler, hmi.HMIHandler)
            server.server_address = address
            server.socket = object()

        close = patch.object(ThreadingHTTPServer, "server_close")
        close.start()
        self.addCleanup(close.stop)
        with patch.object(ThreadingHTTPServer, "__init__", autospec=True, side_effect=memory_only), \
                patch("server.threading.Thread") as thread:
            thread.return_value.ident = None
            self.server = hmi.HMISimulator(RAW, ["Start"], Mock(), policy(), local_alarms=True,
                                           local_recipes=True)
        self.addCleanup(self.server.server_close)
        self.runtime = self.server.runtime
        clock = patch("hmi_service.time.monotonic_ns", return_value=1000)
        self.now = clock.start()
        self.addCleanup(clock.stop)

    def call(self, *args, code=200, **kwargs):
        status, data = request(self.server, *args, **kwargs)
        self.assertEqual(status, code, data.get("error"))
        return data

    def cycle(self):
        with patch.object(self.server.done, "wait", side_effect=[False, True]):
            self.server.cycle()

    def fail_tick(self):
        with patch.object(self.runtime, "_clock_ns", return_value=-1):
            self.cycle()
        self.assertEqual(self.runtime.mode, "STOP")
        self.assertTrue(self.runtime.scan_error)

    def start_watched(self):
        self.beat = Mock(return_value=self.server.watch.last)
        self.server.watch.clock = self.beat
        self.call("input", change(self.call()))
        self.call("run", run(self.call()))
        self.cycle()
        self.assertEqual(self.runtime.station_words(), ((5, 1, 1),))
        return self.call()

    def test_watchdog_without_browser_and_explicit_restart(self):
        old = self.start_watched()
        self.beat.return_value += 1_499_999_999
        self.server.check_cycle()
        self.assertEqual(self.call(who="Ben")["cycle_age_ns"], 1_499_999_999)
        self.beat.return_value += 1
        self.server.check_cycle()
        self.assertEqual(self.runtime.mode, "STOP")
        self.assertEqual(self.runtime.station_words(), ((5, 1, 0),))
        self.assertEqual(self.runtime.scan_error_code, "TIME")
        self.assertFalse(self.server.offers)
        generation = self.runtime.stop_generation
        self.server.check_cycle()
        self.assertEqual(self.call(code=503)["code"], "CYCLE_TIMEOUT")
        self.call("input", change(old, False), code=503)
        self.assertEqual(self.runtime.stop_generation, generation)
        self.call("stop", {}, who="Unbekannt")
        self.call(code=503)
        self.cycle()
        self.call("input", change(old, False), code=409)
        recovered = self.call()
        self.assertTrue(recovered["watchdog"] and recovered["scan_error"])
        self.assertIsNone(recovered["recipe_token"])
        self.assertNotEqual(recovered["run_epoch"], old["run_epoch"])
        self.assertEqual(recovered["alarm_status"]["revision"], 1)
        self.call("ack", ack(recovered))
        self.cycle()
        self.assertEqual(self.runtime.station_words(), ((5, 1, 0),))
        self.assertTrue(self.call()["watchdog"])
        self.call("run", run(self.call()))
        self.assertNotIn("watchdog", self.call())
        self.cycle()
        self.assertFalse(self.call()["alarm_status"]["alarms"][0]["active"])
        self.assertEqual(self.runtime.station_words(), ((5, 1, 1),))

    def test_watchdog_before_late_tick_and_after_long_scan(self):
        self.start_watched()
        self.beat.return_value += 1_500_000_000
        original = self.runtime.scan
        modes = []

        def capture(*args, **kwargs):
            modes.append(self.runtime.mode)
            return original(*args, **kwargs)

        with patch.object(self.runtime, "scan", side_effect=capture):
            self.cycle()
        self.assertEqual(modes, ["STOP"])
        self.assertTrue(self.call()["watchdog"])
        self.assertEqual(self.runtime.station_words(), ((5, 1, 0),))
        self.call("run", run(self.call()))
        self.cycle()
        original = self.runtime.tick

        def delayed(**opts):
            original(**opts)
            self.beat.return_value += 1_500_000_000

        with patch.object(self.runtime, "tick", side_effect=delayed):
            self.cycle()
        self.assertEqual(self.runtime.mode, "STOP")
        self.assertEqual(self.runtime.station_words(), ((5, 1, 0),))
        self.call(code=503)
        self.fail_tick()
        self.call(code=503)
        self.cycle()
        self.assertTrue(self.call()["watchdog"])
        self.assertEqual(self.call()["alarm_status"]["revision"], 3)

    def test_watchdog_get_and_post_recheck_after_preparation(self):
        self.start_watched()
        original = self.server.alarms.snapshot

        def delayed():
            self.beat.return_value += 1_500_000_000
            return original()

        with patch.object(self.server.alarms, "snapshot", side_effect=delayed):
            self.assertEqual(set(self.call(code=503)), {"code", "error"})
        self.assertFalse(self.server.offers)
        self.cycle()
        start = run(self.call())
        now = self.beat.return_value
        self.beat.side_effect = [now, now + 1_500_000_000]
        self.call("run", start, code=503)
        self.assertEqual(self.runtime.mode, "STOP")
        self.assertFalse(self.server.offers)

    def test_watchdog_expiry_during_response_encoding(self):
        self.start_watched()
        self.assertEqual(request(self.server, wire=True)[1]["mode"], "RUN")
        encode = json.dumps

        def delayed(body, **kwargs):
            encoded = encode(body, **kwargs)
            if isinstance(body, dict) and body.get("mode") == "RUN":
                self.beat.return_value += 1_500_000_000
                self.server.check_cycle()
            return encoded

        with patch("json.dumps", side_effect=delayed):
            status, body = request(self.server, wire=True)
        self.assertEqual(status, 503)
        self.assertEqual(set(body), {"code", "error"})
        self.assertFalse(self.server.offers)

    def test_watchdog_late_stop_snapshot_cannot_confirm_stop_after_restart(self):
        state = self.call()
        command = run(state)
        encode = json.dumps

        def delayed(body, **kwargs):
            encoded = encode(body, **kwargs)
            if isinstance(body, dict) and body.get("mode") == "STOP":
                self.call("run", command)
            return encoded

        with patch("json.dumps", side_effect=delayed):
            status, body = request(self.server, who="Dora", wire=True)
        self.assertEqual(self.runtime.mode, "RUN")
        self.assertEqual(status, 409)
        self.assertNotIn("stations", body)

    def during_headers(self, change, *args, **kwargs):
        original = hmi.HMIHandler.send_header
        injected = []

        def send_header(handler, key, value):
            original(handler, key, value)
            if key == "X-Frame-Options" and not injected:
                self.assertFalse(handler.server.lock.locked())
                self.assertEqual(handler.wfile.getvalue(), b"")
                injected.append(True)
                change()

        with patch.object(hmi.HMIHandler, "send_header", send_header):
            result = request(self.server, *args, wire=True, **kwargs)
        self.assertEqual(injected, [True])
        return result

    def test_header_tick_deadline_and_stop_without_permission(self):
        self.start_watched()

        def advance(ns):
            self.beat.return_value += ns

        status, state = self.during_headers(lambda: advance(1_499_999_999))
        self.assertEqual((status, state["mode"], state["stations"][0]["outputs"]), (200, "RUN", 1))
        self.assertEqual(self.during_headers(lambda: advance(1)), hmi._STALLED)
        self.assertEqual(self.runtime.station_words(), ((5, 1, 0),))
        self.assertFalse(self.server.offers)
        self.assertEqual(request(self.server, "stop", {}, who="Unbekannt", wire=True),
                         (200, {"mode": "STOP"}))

    def test_header_observer_stop_and_superseded_offer(self):
        self.start_watched()
        fresh = []
        self.assertEqual(self.during_headers(lambda: fresh.append(self.call())), hmi._CONFLICT)
        self.assertEqual(self.server.offers["Anna"].ticket, fresh[0]["ticket"])
        self.call("input", change(fresh[0], False))
        self.assertEqual(self.during_headers(lambda: self.call("stop", {}, who="Unbekannt"),
                                             who="Dora"), hmi._CONFLICT)
        self.assertEqual(self.runtime.mode, "STOP")

    def test_header_offer_expires_during_healthy_cycles(self):
        self.start_watched()

        def tick():
            self.now.return_value += 1_500_000_000
            self.beat.return_value += 50_000_000
            self.cycle()

        self.assertEqual(self.during_headers(tick), hmi._CONFLICT)
        self.assertFalse(self.server.offers)
        self.assertEqual(self.runtime.mode, "RUN")

    def test_header_old_cycle_despite_fresh_scans(self):
        self.start_watched()

        def ticks():
            for _ in range(3):
                self.beat.return_value += 500_000_000
                self.cycle()

        self.assertEqual(self.during_headers(ticks, who="Dora"), hmi._CONFLICT)
        self.assertEqual(self.runtime.mode, "RUN")
        self.assertFalse(self.server.watch.blocked)

    def test_header_late_run_accepted_once_but_not_confirmed(self):
        self.start_watched()
        self.call("stop", {})
        command = run(self.call())

        def timeout():
            self.assertEqual(self.runtime.mode, "RUN")
            self.beat.return_value += 1_500_000_000

        status, body = self.during_headers(timeout, "run", command)
        self.assertEqual((status, set(body)), (503, {"error"}))
        self.assertIn("eventuell ausgeführt", body["error"])
        self.assertEqual(self.runtime.mode, "STOP")
        self.cycle()
        self.call("run", command, code=409)
        self.assertEqual(self.runtime.mode, "STOP")

    def test_header_stop_overtaken_and_run_replaced(self):
        self.start_watched()

        def restart():
            self.call("run", run(self.call()))

        def replace():
            self.call("stop", {})
            restart()

        status, body = self.during_headers(restart, "stop", {}, who="Unbekannt")
        self.assertEqual((status, set(body), self.runtime.mode), (503, {"error"}, "RUN"))
        self.call("stop", {})
        status, body = self.during_headers(replace, "run", run(self.call()))
        self.assertEqual((status, set(body), self.runtime.mode), (503, {"error"}, "RUN"))

    def test_header_recipe_replaced_and_normal_command_replies(self):
        self.start_watched()
        self.assertEqual(request(self.server, "stop", {}, wire=True), (200, {"mode": "STOP"}))
        command = recipe(self.call())

        def replace():
            self.call("recipe", recipe(self.call(), [{"name": "Start", "value": False}]))

        status, body = self.during_headers(replace, "recipe", command)
        self.assertEqual((status, set(body)), (503, {"error"}))
        self.assertEqual(self.runtime.station_words(), ((5, 0, 0),))
        self.assertEqual(request(self.server, "recipe", recipe(self.call()), wire=True)[1]["mode"], "STOP")
        cancelled = dict(run(self.call()), confirmed=False)
        self.assertEqual(request(self.server, "run", cancelled, wire=True), (200, {"cancelled": True}))
        self.assertEqual(request(self.server, "run", run(self.call()), wire=True), (200, {"accepted": True}))

    def test_header_offer_expires_during_final_clock_check(self):
        self.start_watched()

        def last_check():
            self.now.return_value += 1_499_999_999

            def check():
                self.now.return_value += 1
                return self.beat.return_value

            self.beat.side_effect = check

        self.assertEqual(self.during_headers(last_check), hmi._CONFLICT)
        self.assertNotIn("Anna", self.server.offers)
        self.assertEqual(self.runtime.mode, "RUN")

    def test_header_observer_alarm_revision_even_without_ticket(self):
        self.fail_tick()
        state = self.call()
        self.assertEqual(state["alarm_status"]["revision"], 1)
        self.assertEqual(self.during_headers(lambda: self.call("ack", ack(state)),
                                             who="Dora"), hmi._CONFLICT)
        self.assertEqual(self.call(who="Dora")["alarm_status"]["revision"], 2)

    def test_header_stop_after_intermediate_restart_then_stop(self):
        self.start_watched()

        def restart_stop():
            self.call("run", run(self.call()))
            self.call("stop", {})

        status, body = self.during_headers(restart_stop, "stop", {}, who="Unbekannt")
        self.assertEqual((status, set(body), self.runtime.mode), (503, {"error"}, "STOP"))

    def test_header_identity_expired_or_service_ending(self):
        self.start_watched()
        self.server.policy = Mock()
        self.server.policy.identify.return_value = Principal("Anna", "Leitung", 1, 10)
        with patch("hmi_service.time.time", return_value=5) as wall:
            self.assertEqual(self.during_headers(lambda: setattr(wall, "return_value", 11)), hmi._DENIED)
            self.assertNotIn("Anna", self.server.offers)
            wall.return_value = 5
            self.assertEqual(self.during_headers(self.server.done.set), hmi._STOPPING)
            self.assertNotIn("Anna", self.server.offers)
            self.assertEqual(request(self.server, "stop", {}, who="Unbekannt", wire=True),
                             (200, {"mode": "STOP"}))

    def test_stop_after_first_write_cannot_recall_an_accepted_response(self):
        self.start_watched()
        flush = hmi.HMIHandler.flush_headers

        def sent(handler):
            self.assertFalse(handler.server.lock.locked())
            flush(handler)
            self.assertTrue(handler.wfile.getvalue().endswith(b"\r\n\r\n"))
            self.call("stop", {}, who="Unbekannt")

        with patch.object(hmi.HMIHandler, "flush_headers", sent):
            status, state = request(self.server, wire=True)
        self.assertEqual((status, state["mode"]), (200, "RUN"))
        self.assertEqual(self.runtime.station_words(), ((5, 1, 0),))
        self.call("input", change(state), code=409)

    def test_watchdog_busy_tick_does_not_block_request_loop(self):
        self.start_watched()
        pending = threading.Event()
        release = threading.Event()
        finished = threading.Event()
        original = self.runtime.tick

        def delayed(**opts):
            original(**opts)
            pending.set()
            if not release.wait(3):
                raise TimeoutError

        def main_check():
            self.server.check_cycle()
            finished.set()

        with patch.object(self.runtime, "tick", side_effect=delayed):
            worker = threading.Thread(target=self.cycle)
            main = threading.Thread(target=main_check)
            worker.start()
            try:
                self.assertTrue(pending.wait(1))
                self.beat.return_value += 1_500_000_000
                main.start()
                self.assertTrue(finished.wait(1))
            finally:
                release.set()
                worker.join(3)
                if main.ident is not None:
                    main.join(3)
        self.assertFalse(worker.is_alive() or main.is_alive())
        self.assertEqual(self.runtime.mode, "STOP")
        self.assertEqual(self.runtime.station_words(), ((5, 1, 0),))

    def test_watchdog_stale_offer_in_stop_and_alarm_failure(self):
        self.beat = Mock(return_value=self.server.watch.last)
        self.server.watch.clock = self.beat
        payload = recipe(self.call())
        self.beat.return_value += 1_500_000_000
        with patch.object(self.server.alarms, "tick", side_effect=ValueError):
            self.call("recipe", payload, code=503)
        self.assertIsNone(self.server.alarms)
        self.assertEqual(self.runtime.station_words(), ((5, 0, 0),))
        self.assertFalse(self.server.offers)
        self.call("stop", {}, who="Unbekannt")
        self.cycle()
        self.assertIsNone(self.call()["alarm_status"])
        self.assertTrue(self.call()["watchdog"])

    def test_watchdog_bad_clock_cannot_revive_run(self):
        old = self.start_watched()
        self.beat.return_value -= 1
        self.call("input", change(old, False), code=503)
        self.assertEqual(self.runtime.station_words(), ((5, 1, 0),))
        self.beat.side_effect = OSError
        self.cycle()
        self.call(code=503)
        self.beat.side_effect = None
        self.beat.return_value += 1
        self.cycle()
        self.assertTrue(self.call()["watchdog"])

    def test_example_recipe_in_service_with_alarms_no_implicit_ack_or_run(self):
        book = json.loads((EXAMPLES / "symbolik.recipes.json").read_bytes())
        self.fail_tick()
        self.call("run", run(self.call()))
        self.cycle()
        self.call("stop", {})
        state = self.call()
        self.assertEqual(book["project"], state["project"])
        self.assertTrue(state["access"]["can_recipe"] and state["access"]["can_ack"])
        offers = {state["ticket"], state["ack_ticket"], state["recipe_token"]}
        self.assertEqual(len(offers), 3)
        self.assertNotIn(None, offers)
        self.call("ack", {**ack(state), "ticket": state["recipe_token"]}, code=409)
        self.call("recipe", {**recipe(state), "recipe_token": state["ack_ticket"]}, code=409)
        alarms = state["alarm_status"]
        prior = self.server.trace.sequence
        self.call("recipe", recipe(state, book["recipes"][1]["values"]))
        self.call("ack", ack(state), code=409)
        after = self.call()
        self.assertEqual(after["alarm_status"], alarms)
        self.assertEqual(self.runtime.mode, "STOP")
        self.assertEqual(self.runtime.station_words(), ((5, 1, 0),))
        self.assertEqual(self.server.trace.sequence, prior)
        self.call("run", run(after))
        self.cycle()
        self.assertEqual(self.runtime.station_words(), ((5, 1, 1),))
        self.call("stop", {})
        self.call("recipe", recipe(self.call(who="Ben"), book["recipes"][0]["values"]), who="Ben")
        self.assertEqual(self.runtime.station_words(), ((5, 0, 0),))
        self.assertEqual(self.call()["alarm_status"], alarms)

    def test_active_ack_recovery_and_next_failure(self):
        empty = self.call()
        self.assertEqual(empty["alarm_status"]["alarms"], [])
        self.assertIsNone(empty["ack_ticket"])
        self.call("input", change(empty))
        self.call("run", run(self.call()))
        self.cycle()
        self.assertEqual(self.runtime.station_words(), ((5, 1, 1),))
        self.fail_tick()
        self.fail_tick()
        before = self.runtime.state(), self.runtime.stop_generation, self.server.trace.sequence
        state = self.call(who="Carl")
        self.assertIsNone(state["ticket"])
        self.assertEqual(state["alarm_status"]["revision"], 1)
        self.assertTrue(state["scan_error"])
        data = ack(state)
        result = self.call("ack", data, who="Carl")
        self.assertEqual(result, {"project_id": data["project_id"], "seq": 1,
                                  "acknowledged": True, "revision": 2})
        self.assertEqual(before, (self.runtime.state(), self.runtime.stop_generation, self.server.trace.sequence))
        self.assertEqual(self.runtime.station_words(), ((5, 1, 0),))
        self.call("ack", data, who="Carl", code=409)
        acknowledged = self.call()
        self.assertIsNone(acknowledged["ack_ticket"])
        row = acknowledged["alarm_status"]["alarms"][0]
        self.assertTrue(row["active"] and row["acknowledged"])
        self.call("run", run(acknowledged))
        self.assertTrue(self.call()["alarm_status"]["alarms"][0]["active"])
        self.cycle()
        self.assertFalse(self.call()["alarm_status"]["alarms"][0]["active"])
        self.fail_tick()
        self.call("run", run(self.call()))
        self.cycle()
        recovered = self.call()
        self.assertEqual(recovered["alarm_status"]["revision"], 5)
        self.assertEqual(self.call("ack", ack(recovered, 2))["revision"], 6)
        self.assertEqual(self.runtime.mode, "RUN")
        self.assertEqual(self.runtime.station_words(), ((5, 1, 1),))

    def test_separate_role_and_action_without_engineering_route(self):
        self.fail_tick()
        lead = self.call()
        self.assertNotEqual(lead["ticket"], lead["ack_ticket"])
        for name, role in ROLES.items():
            state = self.call(who=name)
            allowed = role in ("Leitung", "Instandhaltung")
            self.assertIs(state["access"]["can_ack"], allowed)
            self.assertEqual(state["alarm_status"], lead["alarm_status"])
            self.assertEqual(state["ack_ticket"] is not None, allowed)
            if not allowed:
                self.call("ack", ack(lead), who=name, code=403)
        self.call("ack", ack(lead), who="Unbekannt", code=403)
        self.call("/api/alarms/ack", ack(lead), code=404)
        maintenance = self.call(who="Carl")
        self.call("input", {**change(maintenance), "ticket": maintenance["ack_ticket"]}, who="Carl", code=403)
        self.call("run", {"ticket": maintenance["ack_ticket"], "confirmed": True}, who="Carl", code=403)
        lead = self.call()
        self.call("ack", ack(lead), who="Carl", code=409)
        self.call("ack", {**ack(lead), "ticket": lead["ticket"]}, code=409)
        self.call("input", {**change(lead), "ticket": lead["ack_ticket"]}, code=409)
        self.call("ack", ack(maintenance), who="Carl")
        self.call("run", run(lead), code=409)
        self.assertEqual(self.runtime.station_words(), ((5, 0, 0),))

    def test_only_exact_open_row_and_revision(self):
        self.fail_tick()
        for bad in ({"seq": True}, {"revision": 1.0}, {"seq": 0}, {"seq": 1 << 53},
                    {"project_id": "kurz"}, {"role": "Leitung"}):
            self.call("ack", {**ack(self.call()), **bad}, code=400)
        for bad in ({"seq": 2}, {"revision": 0}, {"project_id": "f" * 32}):
            original = ack(self.call())
            self.call("ack", {**original, **bad}, code=409)
            self.call("ack", original, code=409)
        self.call("run", run(self.call()))
        old = ack(self.call())
        other = ack(self.call(who="Carl"))
        self.cycle()  # RUN bleibt RUN; nur die Alarmrevision ändert sich.
        self.call("ack", old, code=409)
        self.call("ack", {**other, "revision": 2}, who="Carl", code=409)
        self.assertFalse(self.call()["alarm_status"]["alarms"][0]["acknowledged"])
        self.fail_tick()
        self.call("ack", ack(self.call(), 2))
        self.call("ack", ack(self.call(), 2), code=409)
        self.call("ack", ack(self.call(), 1))
        self.assertIsNone(self.call()["ack_ticket"])

    def test_new_get_input_stop_and_deadline_revoke_ack(self):
        self.fail_tick()
        old = ack(self.call())
        self.call()
        self.call("ack", old, code=409)
        for action, body in (("input", change(self.call(who="Ben"))), ("stop", {})):
            old = ack(self.call())
            self.call(action, body, who="Ben")
            self.call("ack", old, code=409)
        old = ack(self.call())
        self.now.return_value += 1_500_000_000
        self.call("ack", old, code=409)
        current = ack(self.call())
        self.now.return_value += 1_499_999_999
        self.assertEqual(self.call("ack", current)["revision"], 2)

    def test_identity_deadline_and_shutdown_rechecked_after_alarm_snapshot(self):
        self.fail_tick()
        store = self.server.alarms
        snapshot = store.snapshot
        for reason, status in (("time", 409), ("stop", 503), ("identity", 403)):
            payload = ack(self.call())
            with patch("hmi_service.time.time", return_value=1_800_000_000) as wall:
                def interrupted():
                    if reason == "time":
                        self.now.return_value += 1_500_000_000
                    elif reason == "stop":
                        self.server.stop_requested = lambda: True
                    else:
                        wall.return_value = 5_000_000_000
                    return snapshot()
                with patch.object(store, "snapshot", side_effect=interrupted):
                    self.call("ack", payload, code=status)
            self.server.stop_requested = lambda: False
            self.assertEqual(snapshot()["revision"], 1)

    def test_instance_change_at_same_sequence_and_revision(self):
        self.fail_tick()
        old = ack(self.call())
        self.server.alarms = type(self.server.alarms)()
        self.server.alarms.tick(failed=True, running=False)
        current = self.server.alarms.snapshot()
        self.assertNotEqual(current["project_id"], old["project_id"])
        self.assertEqual(current["revision"], old["revision"])
        self.call("ack", {**old, "project_id": current["project_id"]}, code=409)
        self.assertEqual(self.server.alarms.snapshot(), current)

    def test_broken_store_isolated_from_runtime_and_stop(self):
        self.fail_tick()
        state = self.call()
        with patch.object(self.server.alarms, "acknowledge", return_value=True):
            self.call("ack", ack(state), code=503)
        self.assertIsNone(self.server.alarms)
        state = self.call()
        self.assertIsNone(state["alarm_status"])
        self.assertIsNone(state["ack_ticket"])
        self.assertTrue(state["scan_error"])
        self.assertEqual(self.call("stop", {}, who="Unbekannt"), {"mode": "STOP"})
