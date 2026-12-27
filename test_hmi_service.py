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
from live_access import AccessPolicy, Principal
from runtime import ScanError
from test_live_access import document, tls_double, user


HOST = "127.0.0.1:8444"
ORIGIN = "https://" + HOST
WINDOW = {"notBefore": "Jan  1 00:00:00 2020 GMT", "notAfter": "Jan  1 00:00:00 2100 GMT"}
EXAMPLES = Path(__file__).parent / "examples"
RAW = (EXAMPLES / "symbolik.json").read_bytes()
ROLES = {"Anna": "Leitung", "Ben": "Bedienung", "Carl": "Instandhaltung", "Dora": "Beobachtung",
         "Eva": "Bedienung"}


def policy():
    return AccessPolicy.from_bytes(document([user(name, role, name.encode()) for name, role in ROLES.items()]))


def station():
    runtime, project, allowed = hmi._project(RAW, ["Start"])
    return SimpleNamespace(runtime=runtime, server_address=("127.0.0.1", 8444), policy=policy(),
                           done=threading.Event(), lock=threading.Lock(), hmi_project=project,
                           allowed=allowed, offers={}, stop_requested=lambda: False)


def request(server, path="state", data=None, *, who="Anna", raw=None, headers=None, extra=(),
            client="127.0.0.1", connection=None):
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
    handler.send = lambda code, body, *mime: response.append((code, body))
    if post:
        handler.do_POST()
    else:
        handler.do_GET()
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
        self.assertEqual(scripts, ["bus-plan.js", "hmi-model.js", "hmi-operator.js", "hmi-panel.js"])
        files = re.findall(r'(?:src|href)="([^"]+)"', page)
        self.assertEqual({"/" + name for name in files}, hmi._PAGES.keys() - {"/"})
        for name in files:
            self.assertTrue(self.call("/" + name, who="Unbekannt"))
        for path in ("/app.js", "/live.js", "/recipes.js", "/index.html", "/hmi-operator.js?alt"):
            self.call(path, code=404)
        self.call(who="Unbekannt", code=403)
        self.assertFalse(self.server.offers)

    def test_role_matrix_and_no_unconditional_routes(self):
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
            return handlers.setdefault(sig, callback)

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
            server.handle_request.side_effect = lambda: handlers[signal.SIGTERM](None, None)
            hmi.main(options)
            server.handle_request.assert_called_once()
            self.assertEqual(tls.return_value.minimum_version, ssl.TLSVersion.TLSv1_2)
            configure.assert_called_with(tls.return_value, ca_path="ca", users_path="mapping")
            service.return_value.__exit__.assert_called_once()
