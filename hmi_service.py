"""Eigenständige lokale HMI für ein flüchtiges V2-Simulatorprojekt, ohne Gerätepfad."""

import argparse
from dataclasses import dataclass
import json
import secrets
import signal
import ssl
import time
from typing import Optional

from sentinel.services.live_access import Principal, configure_access
from sentinel.projects.project_store import MAX_FILE_BYTES, decode_project, parse_project_json, project_of
from project_versions import read_regular_file
from server import (ASSETS, ROOT, Handler, Simulator, _CycleWatch, _hex_id,
                    _LATE_REPLY_BYTES, _recent_cycle, _recipe_fields, _safe_counter)


_PORT = 8444
_LIFETIME_NS = 1_500_000_000
_ROUTES = {"/api/hmi/input", "/api/hmi/run", "/api/hmi/stop", "/api/hmi/ack", "/api/hmi/recipe"}
_ACK_ROLES = ("Instandhaltung", "Leitung")
_PAGES = {path: ASSETS[path] for path in
          ("/style.css", "/hmi.css", "/bus-plan.js", "/hmi-model.js", "/hmi-panel.js",
           "/alarms.css", "/alarms.js", "/recipe-model.js", "/recipes.js", "/recipes.css")}
_PAGES.update({"/": ("hmi-operator.html", "text/html"),
               "/hmi-operator.js": ("hmi-operator.js", "text/javascript"),
               "/hmi-operator.css": ("hmi-operator.css", "text/css")})
_DENIED = (403, {"error": "Keine Berechtigung für diese HMI-Aktion."})
_CONFLICT = (409, {"error": "Bestätigung fehlt, ist abgelaufen oder der Simulatorstand hat sich geändert."})
_STOPPING = (503, {"error": "HMI-Simulator wird beendet."})
_STALLED = (503, {"code": "CYCLE_TIMEOUT", "error": "Simulatortakt ausgefallen. STOP angefordert."})


@dataclass(frozen=True, repr=False)
class _AlarmOffer:
    ticket: str
    project_id: str
    revision: int


@dataclass(frozen=True, repr=False)
class _Offer:
    ticket: Optional[str]
    alarm: Optional[_AlarmOffer]
    recipe: Optional[str]
    owner: Principal
    epoch: str
    mode: str
    inputs: tuple
    issued: int

    def ticket_for(self, action):
        if action == "recipe":
            return self.recipe
        if action == "ack":
            return self.alarm.ticket if self.alarm else None
        return self.ticket


def _inputs(runtime):
    return tuple((address, word) for address, word, _ in runtime.station_words())


def _project(raw, names):
    runtime = decode_project(raw)
    project = project_of(runtime)
    if "graph" in project or not project.get("symbols") or runtime.retained_values():
        raise ValueError("HMI benötigt ein symbolisches V2-ST-Projekt ohne RETAIN.")
    inputs = {s["name"]: (s["address"], s["bit"]) for s in project["symbols"] if s["port"] == "I"}
    if not names or len(set(names)) != len(names) or not set(names) <= inputs.keys():
        raise ValueError("Mindestens ein eindeutiges Eingangssymbol exakt wie im Projekt angeben.")
    return runtime, project, {name: inputs[name] for name in names}


class HMIHandler(Handler):
    """Eigene Routenliste. Kein Durchreichen an die offene Engineering-API."""

    def setup(self):
        self.request.settimeout(3)
        super().setup()

    def log_request(self, code="-", size="-"):
        # Keine Pfade, Anfragen, Identitäten oder Bedienwerte ins Zugriffslog schreiben.
        pass

    def _local(self, *, post=False):
        host = self._single_header("Host")
        origin = self._single_header("Origin")
        if (self.server.server_address != ("127.0.0.1", _PORT) or self.client_address[0] != "127.0.0.1"
                or host not in (f"127.0.0.1:{_PORT}", f"localhost:{_PORT}")):
            return False
        return (not post and "Origin" not in self.headers) or origin == "https://" + host

    def _principal(self):
        try:
            principal = self.server.policy.identify(self.connection)
            if isinstance(principal, Principal) and principal.valid_at(time.time()):
                return principal
        except Exception:
            pass
        return None

    def do_GET(self):
        if not self._local():
            return self.send(*_DENIED)
        if self.path in _PAGES:
            name, mime = _PAGES[self.path]
            return self.send(200, (ROOT / name).read_bytes(), mime)
        if self.path != "/api/hmi/state":
            return self.send(404, {"error": "Unbekannter HMI-Pfad."})
        principal = self._principal()
        if principal is None:
            return self.send(*_DENIED)
        with self.server.lock:
            reply = self._status_locked(principal)
            if reply[0] == 200:
                offer = self.server.offers.get(principal.name)
                alarm = reply[1].get("alarm_status")
                binding = None
                if alarm is not None:
                    # Auch reine Beobachter dürfen keine abgelöste Quittierung sehen.
                    store = self.server.alarms
                    try:
                        rows = store.binding()
                    except Exception:
                        self.server.alarms = rows = None
                    binding = store, rows, alarm["project_id"], alarm["revision"]
                self._state_stamp = (principal, self.server.watch.last, reply[1]["run_epoch"],
                                     reply[1]["mode"], _inputs(self.server.runtime), offer, binding)
        self.send(*reply)

    def _response_problem(self, code):
        # Auch die HTTP-Header sind jetzt gepuffert. Keine Sperre beim Schreiben.
        command = getattr(self, "_mode_reply", None)
        if command is not None:
            del self._mode_reply
            if code == 200:
                with self.server.lock:
                    if not self._mode_current_locked(*command):
                        # Nicht als abgelehnt melden: Der Auftrag hat bereits gewirkt.
                        return 503, _LATE_REPLY_BYTES
            return None
        stamp = getattr(self, "_state_stamp", None)
        if stamp is not None:
            del self._state_stamp
            principal, captured, epoch, mode, inputs, offer, binding = stamp
            server = self.server
            with server.lock:
                current = (code == 200 and self._run_epoch_locked() == epoch
                           and server.runtime.mode == mode and _inputs(server.runtime) == inputs
                           and self._bindings_current_locked(offer, binding))
                problem = None
                if server.done.is_set() or server.stop_requested():
                    problem = _STOPPING
                elif not principal.valid_at(time.time()):
                    problem = _DENIED
                elif not server.watch.check(server):
                    problem = _STALLED
                elif (not current or not _recent_cycle(server, captured)
                      or (offer is not None and not 0 <= time.monotonic_ns() - offer.issued < _LIFETIME_NS)):
                    problem = _CONFLICT
                if problem and offer is not None and server.offers.get(principal.name) is offer:
                    # Eine verspätete Antwort darf niemals ein neueres Angebot löschen.
                    del server.offers[principal.name]
            if problem and code == 200:
                return problem[0], json.dumps(problem[1], allow_nan=False).encode()
        return None

    def _mode_current_locked(self, action, runtime, generation, captured, epoch, principal):
        server = self.server
        if server.runtime is not runtime:
            return False
        if action == "stop":
            # STOP benötigt weder Bedienrecht noch einen laufenden Takt.
            return runtime.mode == "STOP" and runtime.stop_generation == generation
        if (server.done.is_set() or server.stop_requested() or not principal.valid_at(time.time())
                or not server.watch.check(server) or not _recent_cycle(server, captured)
                or runtime.stop_generation != generation):
            return False
        if action == "run":
            return runtime.mode == "RUN"
        return runtime.mode == "STOP" and self._run_epoch_locked() == epoch

    def _bindings_current_locked(self, offer, binding):
        server = self.server
        if offer is not None:
            if server.offers.get(offer.owner.name) is not offer:
                return False
            if offer.recipe is not None and (not server.local_recipes or not server.runtime.input_recipe_available):
                return False
        if binding is None:
            return True
        alarms, rows, project_id, revision = binding
        if not server.local_alarms or alarms is None or server.alarms is not alarms:
            return False
        try:
            return alarms.matches(rows, project_id, revision) is True
        except Exception:
            server.alarms = None
            return False

    def _status_locked(self, principal):
        server = self.server
        if server.done.is_set() or server.stop_requested():
            return _STOPPING
        if not server.watch.check(server):
            return _STALLED
        runtime = server.runtime
        epoch = self._run_epoch_locked()
        words = runtime.station_words()
        stations = [{"address": a, "inputs": i, "outputs": q} for a, i, q in words]
        can_run = runtime.mode == "STOP" and principal.role == "Leitung"
        ticket = secrets.token_hex(16) if principal.can_program else None
        access = {"name": principal.name, "role": principal.role, "can_run": can_run,
                  "inputs": list(server.allowed) if principal.can_program else []}
        state = {"project": server.hmi_project, "stations": stations, "mode": runtime.mode,
                 "run_epoch": epoch, "scan_error": bool(runtime.scan_error),
                 "access": access, "ticket": ticket}
        if server.watch.fault:
            state["watchdog"] = True
        recipe = None
        if server.local_recipes:
            access["can_recipe"] = principal.can_program and runtime.input_recipe_available
            if access["can_recipe"]:
                recipe = secrets.token_hex(16)
            state["recipe_token"] = recipe
        alarm = None
        if server.local_alarms:
            snapshot = self._alarm_snapshot_locked()
            access["can_ack"] = principal.role in _ACK_ROLES
            if access["can_ack"] and snapshot and any(not row["acknowledged"] for row in snapshot["alarms"]):
                alarm = _AlarmOffer(secrets.token_hex(16), snapshot["project_id"], snapshot["revision"])
            state.update(alarm_status=snapshot, ack_ticket=alarm.ticket if alarm else None)
        if not principal.valid_at(time.time()):
            return _DENIED
        if not server.watch.check(server):
            return _STALLED
        state["cycle_age_ns"] = server.watch.seen - server.watch.last
        server.offers.pop(principal.name, None)
        if ticket or alarm:
            # Maximal ein Angebot je konfigurierter Identität, auch über mehrere Tabs.
            server.offers[principal.name] = _Offer(ticket, alarm, recipe, principal, epoch, runtime.mode,
                                                   tuple((a, i) for a, i, _ in words), time.monotonic_ns())
        return 200, state

    def do_POST(self):
        if not self._local(post=True):
            return self.send(*_DENIED)
        if (self.path not in _ROUTES or (self.path == "/api/hmi/ack" and not self.server.local_alarms)
                or (self.path == "/api/hmi/recipe" and not self.server.local_recipes)):
            return self.send(404, {"error": "Unbekannter HMI-Pfad."})
        action = self.path.rsplit("/", 1)[1]
        principal = None
        if action != "stop":
            principal = self._principal()
            if (principal is None or (action == "ack" and principal.role not in _ACK_ROLES)
                    or (action != "ack" and not principal.can_program)
                    or (action == "run" and principal.role != "Leitung")):
                return self.send(*_DENIED)
        try:
            if action == "recipe":
                raw = self._read_utf8_json_body("HMI-Rezept")
                fields = parse_project_json(raw.decode("utf-8"))
                if type(fields) is not dict or fields.pop("confirmed", None) is not True:
                    raise ValueError
                project, epoch, ticket, inputs, values = _recipe_fields(fields)
                data = dict(ticket=ticket, project=project, epoch=epoch, inputs=inputs, values=values)
            else:
                raw = self._read_utf8_json_body("HMI-Anfrage", limit=512)
                data = parse_project_json(raw.decode("utf-8"))
                if not self._valid(action, data):
                    raise ValueError
        except (TypeError, ValueError, RecursionError, OSError):
            self.close_connection = True
            return self.send(400, {"error": "Ungültige HMI-Anfrage."})
        if action != "stop" and self._principal() != principal:
            return self.send(*_DENIED)
        with self.server.lock:
            reply = self._apply_locked(action, data, principal)
            if reply[0] == 200 and (action == "stop" or
                                    (action in ("run", "recipe") and reply[1].get("accepted") is True)):
                runtime = self.server.runtime
                self._mode_reply = (action, runtime, runtime.stop_generation, self.server.watch.last,
                                    reply[1].get("run_epoch"), principal)
        self.send(*reply)

    @staticmethod
    def _valid(action, data):
        if type(data) is not dict:
            return False
        if action == "stop":
            return not data
        if not _hex_id(data.get("ticket")):
            return False
        if action == "run":
            return data.keys() == {"ticket", "confirmed"} and type(data["confirmed"]) is bool
        if action == "ack":
            return (data.keys() == {"ticket", "project_id", "revision", "seq"}
                    and _hex_id(data["project_id"]) and _safe_counter(data["revision"])
                    and _safe_counter(data["seq"]) and data["seq"] > 0)
        return (data.keys() == {"ticket", "symbol", "value"} and type(data["symbol"]) is str
                and type(data["value"]) is bool)

    def _apply_locked(self, action, data, principal):
        server = self.server
        runtime = server.runtime
        if action == "stop":
            runtime.set_mode("STOP")
            server.offers.clear()
            return 200, {"mode": "STOP"}
        if server.done.is_set() or server.stop_requested():
            return _STOPPING
        if not server.watch.check(server):
            return _STALLED
        offer = server.offers.get(principal.name)
        if not offer or offer.owner != principal:
            return _CONFLICT
        expected = offer.ticket_for(action)
        if not expected or not secrets.compare_digest(data["ticket"], expected):
            return _CONFLICT
        del server.offers[principal.name]
        if action == "run" and not data["confirmed"]:
            return 200, {"cancelled": True}
        if (offer.epoch != self._run_epoch_locked() or offer.mode != runtime.mode
                or offer.inputs != _inputs(runtime)):
            return _CONFLICT
        if action == "recipe":
            return self._apply_hmi_recipe_locked(offer, data)
        if action == "ack":
            if not server.local_alarms or principal.role not in _ACK_ROLES:
                return _DENIED
            snapshot = self._alarm_snapshot_locked()
            if snapshot is None:
                return 503, {"error": "Alarmanzeige nicht verfügbar."}
            index = data["seq"] - snapshot["discarded"] - 1
            if (not data["project_id"] == offer.alarm.project_id == snapshot["project_id"]
                    or not data["revision"] == offer.alarm.revision == snapshot["revision"]
                    or not 0 <= index < len(snapshot["alarms"]) or snapshot["alarms"][index]["acknowledged"]):
                return _CONFLICT
        elif action == "run":
            if runtime.mode != "STOP" or principal.role != "Leitung":
                return _DENIED
        else:
            target = server.allowed.get(data["symbol"])
            if target is None or not principal.can_program:
                return _DENIED
        problem = self._offer_problem(offer)
        if problem:
            return problem
        if action == "ack":
            server.offers.clear()
            return self._commit_alarm_locked(snapshot, index)
        if action == "run":
            runtime.set_mode("RUN")
            server.watch.fault = False
        else:
            runtime.set_input(*target, data["value"])
        server.offers.clear()
        return 200, {"accepted": True}

    def _offer_problem(self, offer):
        if not offer.owner.valid_at(time.time()):
            return _DENIED
        if not 0 <= time.monotonic_ns() - offer.issued < _LIFETIME_NS:
            return _CONFLICT
        if self.server.done.is_set() or self.server.stop_requested():
            return _STOPPING
        if not self.server.watch.check(self.server):
            return _STALLED
        return None

    def _apply_hmi_recipe_locked(self, offer, data):
        server = self.server
        runtime = server.runtime
        if not server.local_recipes or not offer.owner.can_program:
            return _DENIED
        if (not runtime.input_recipe_available or data["epoch"] != offer.epoch
                or data["project"] != server.hmi_project or data["project"] != project_of(runtime)
                or tuple(data["inputs"].items()) != offer.inputs):
            return _CONFLICT
        if data["values"].keys() != server.allowed.keys():
            return _DENIED
        try:
            epoch = secrets.token_hex(16)
            if not _hex_id(epoch) or epoch == offer.epoch:
                raise ValueError
        except Exception:
            return 503, {"error": "Neue Laufkennung nicht verfügbar."}

        problem = None

        def allow_commit():
            nonlocal problem
            problem = self._offer_problem(offer)
            return problem is None

        if not runtime.apply_input_recipe(data["inputs"], data["values"], allow_commit=allow_commit):
            return problem or _CONFLICT
        server.run_epoch = epoch
        server.offers.clear()
        return 200, {"accepted": True, "mode": "STOP", "run_epoch": epoch}


class HMISimulator(Simulator):
    handler_type = HMIHandler

    def __init__(self, raw, names, context, policy, *, rust_backend=None, local_alarms=False,
                 local_recipes=False, stop_requested=lambda: False):
        self._initial, self.hmi_project, self.allowed = _project(raw, names)
        if local_recipes and any(s["port"] == "I" and s["name"] not in self.allowed
                                 for s in self.hmi_project["symbols"]):
            raise ValueError("Für Rezepte müssen alle Eingangssymbole ausdrücklich freigegeben sein.")
        self.policy = policy
        self.stop_requested = stop_requested
        self.offers = {}
        # Keine Projektdatei am Laufzeitkern: weder automatischer Demo-Ersatz noch Checkpoint.
        super().__init__(port=_PORT, bind="127.0.0.1", rust_backend=rust_backend,
                         local_alarms=local_alarms, local_recipes=local_recipes)
        try:
            self.socket = context.wrap_socket(self.socket, server_side=True, do_handshake_on_connect=False)
        except BaseException:
            self.server_close()
            raise

    def _initial_runtime(self):
        return self._initial

    def server_close(self):
        # Also wait out an already admitted action before leaving the volatile runtime.
        self.done.set()
        try:
            with self.lock:
                self.offers.clear()
                if self._initial.mode != "STOP":
                    self._initial.set_mode("STOP")
        finally:
            super().server_close()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    for option in ("project", "cert", "key", "client-ca", "users"):
        parser.add_argument("--" + option, required=True)
    parser.add_argument("--allow-input", required=True, action="append", metavar="SYMBOL")
    parser.add_argument("--rust-scan", action="store_true")
    parser.add_argument("--local-alarms", action="store_true", help="Scanalarme mit Rollenquittierung")
    parser.add_argument("--local-recipes", action="store_true", help="BOOL-Eingangsrezepte nur in STOP")
    args = parser.parse_args(argv)
    stopping = False

    def stop(_signum, _frame):
        nonlocal stopping
        stopping = True

    previous = {}
    try:
        raw = read_regular_file(args.project, MAX_FILE_BYTES)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        context.load_cert_chain(args.cert, args.key, password=lambda: b"")
        policy = configure_access(context, ca_path=args.client_ca, users_path=args.users)
        if policy is None:
            raise ValueError
        backend = None
        if args.rust_scan:
            from sentinel.native.rust_scan import RustScan
            backend = RustScan()
        for sig in (signal.SIGTERM, signal.SIGINT):
            previous[sig] = signal.signal(sig, stop)
        with HMISimulator(raw, args.allow_input, context, policy, rust_backend=backend,
                          local_alarms=args.local_alarms, local_recipes=args.local_recipes,
                          stop_requested=lambda: stopping) as server:
            print(f"SENTINEL HMI · nur Simulator · https://127.0.0.1:{_PORT}", flush=True)
            server.timeout = 0.25
            while not stopping and not server.done.is_set():
                server.handle_request()
                server.check_cycle()
    except (ValueError, OSError, ImportError, RecursionError):
        parser.exit(1, "HMI-Simulator nicht verfügbar. Projekt, Eingangsfreigabe, TLS und Startoptionen prüfen.\n")
    finally:
        for sig, old in previous.items():
            signal.signal(sig, old)


if __name__ == "__main__":
    main()
