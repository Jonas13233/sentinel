"""SENTINEL simulator. No serial device or subprocess access."""
import argparse
from errno import EACCES, EROFS
from fcntl import LOCK_EX, LOCK_NB, flock
from ipaddress import IPv4Address, IPv4Network
import json
import os
import re
from secrets import token_hex
import signal
import stat
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from uuid import uuid4

from sentinel.monitoring.alarm_store import AlarmStore, CAPACITY as ALARM_CAPACITY
from sentinel.projects.bench_transfer import inspect_project, prepare_transfer
from dp_profile import channel_usage, check_request as check_profile
from sentinel.monitoring.event_store import EventStore
from sentinel.profibus.hardware_report import read_hardware_report
from sentinel.protocols.modbus_read import ModbusReader, reply as modbus_reply, report_to_stderr
from sentinel.protocols.mqtt_publish import MqttPublisher, telemetry_packet
from sentinel.protocols.opcua_read import OpcUaReader
from profile_map import preview_request as preview_profile_map, probe_request as probe_profile_map
from sentinel.projects.project_store import (build_runtime, load_project, parse_project_json, project_of,
                                             save_project, validate_project)
from sentinel.projects.retain_store import RetainError, restore_checkpoint, save_checkpoint
from runner_preview import preview as preview_runner
from runtime import ValidationError
from sentinel.languages.st_library import preview_library
from sentinel.monitoring.trace_store import TraceStore


ROOT = Path(__file__).parent / "web"
_PREVIEW_ROUTES = {
    "/api/profile-check": check_profile,
    "/api/profile-usage": channel_usage,
    "/api/profile-map-preview": preview_profile_map,
    "/api/profile-map-probe": probe_profile_map,
    "/api/runner-preview": preview_runner,
}
_WEB_PORT = 8080
LAN_NETWORKS = tuple(map(IPv4Network, ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")))
ASSETS = {
    "/": ("index.html", "text/html"),
    "/index.html": ("index.html", "text/html"),
    "/app.js": ("app.js", "text/javascript"),
    "/st-editor.js": ("st-editor.js", "text/javascript"),
    "/logic-builder.js": ("logic-builder.js", "text/javascript"),
    "/kop.js": ("kop.js", "text/javascript"),
    "/fup.js": ("fup.js", "text/javascript"),
    "/sfc.js": ("sfc.js", "text/javascript"),
    "/gsd.js": ("gsd.js", "text/javascript"),
    "/gsd-panel.js": ("gsd-panel.js", "text/javascript"),
    "/bus-plan.js": ("bus-plan.js", "text/javascript"),
    "/bus-panel.js": ("bus-panel.js", "text/javascript"),
    "/dp-diagnosis.js": ("dp-diagnosis.js", "text/javascript"),
    "/dp-diagnosis-panel.js": ("dp-diagnosis-panel.js", "text/javascript"),
    "/io-map.js": ("io-map.js", "text/javascript"),
    "/io-map-panel.js": ("io-map-panel.js", "text/javascript"),
    "/hmi-model.js": ("hmi-model.js", "text/javascript"),
    "/runner-map.js": ("runner-map.js", "text/javascript"),
    "/runner-map-panel.js": ("runner-map-panel.js", "text/javascript"),
    "/runner-map.css": ("runner-map.css", "text/css"),
    "/profile-history.js": ("profile-history.js", "text/javascript"),
    "/dp-profile.js": ("dp-profile.js", "text/javascript"),
    "/sfc-history.js": ("sfc-history.js", "text/javascript"),
    "/profile-map.js": ("profile-map.js", "text/javascript"),
    "/dp-profile.css": ("dp-profile.css", "text/css"),
    "/hmi-panel.js": ("hmi-panel.js", "text/javascript"),
    "/hmi.css": ("hmi.css", "text/css"),
    "/recipe-model.js": ("recipe-model.js", "text/javascript"),
    "/recipes.js": ("recipes.js", "text/javascript"),
    "/recipes.css": ("recipes.css", "text/css"),
    "/trace.js": ("trace.js", "text/javascript"),
    "/trace.css": ("trace.css", "text/css"),
    "/events.js": ("events.js", "text/javascript"),
    "/events.css": ("events.css", "text/css"),
    "/alarms.js": ("alarms.js", "text/javascript"),
    "/alarms.css": ("alarms.css", "text/css"),
    "/style.css": ("style.css", "text/css"),
    "/flow.css": ("flow.css", "text/css"),
}


_ALARM_ACK_PATH = "/api/alarms/ack"
_RECIPE_PATH = "/api/recipe"
_SHADOW_PATH = "/api/shadow-status"
_SHADOW_REVISION_PATH = "/api/shadow-revision"
_SHADOW_PATHS = (_SHADOW_PATH, _SHADOW_REVISION_PATH)
_SHADOW_UNAVAILABLE = b'{"error": "Kein frischer Zwischenstand."}'
_MAX_JSON_BYTES = 1024 * 1024
_HEX_ID = re.compile(r"[0-9a-f]{32}")
_UTF8_JSON = re.compile(r'[ \t]*application/json(?:[ \t]*;[ \t]*charset[ \t]*=[ \t]*'
                        r'(?:utf-8|"utf-8"))?[ \t]*', re.IGNORECASE | re.ASCII)
_MAX_SAFE_INTEGER = (1 << 53) - 1
_MAX_UTC_MS = 253402300799999


class _PreviewJSONError(ValueError):
    pass


def _unique_json_object(pairs, *, preview="Transfervorschau"):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise _PreviewJSONError(f"Doppelter JSON-Schlüssel in der {preview}.")
        obj[key] = value
    return obj


def _reject_json_constant(_value):
    raise _PreviewJSONError("NaN und Infinity sind in JSON nicht erlaubt.")


def _library_preview_request(body):
    try:
        data = json.loads(
            body.decode("utf-8"), parse_constant=_reject_json_constant,
            object_pairs_hook=lambda pairs: _unique_json_object(pairs, preview="Bibliotheksvorschau"),
        )
    except _PreviewJSONError:
        raise
    except UnicodeDecodeError as exc:
        raise ValueError("JSON-Anfrage muss UTF-8-kodiert sein.") from exc
    except (ValueError, RecursionError) as exc:
        raise ValueError("Ungültige JSON-Anfrage.") from exc
    if (not isinstance(data, dict) or set(data) != {"source", "project"}
            or not isinstance(data["source"], str) or not isinstance(data["project"], dict)):
        raise ValueError("Bibliotheksvorschau benötigt genau source (Text) und project (Objekt).")
    project = data["project"]
    if "graph" in project:
        raise ValueError("Die ST-Bibliotheksvorschau unterstützt keine grafischen Projekte (KOP/FUP/SFC).")
    if set(project) not in ({"addresses", "program"}, {"addresses", "program", "symbols"}):
        raise ValueError("project benötigt genau addresses und program, optional symbols.")
    # Entwurfswerte liefert die Vorschau als feldbezogene Diagnosen zurück.
    return preview_library(data["source"], project)


def _normalize_line_endings(program):
    return program.replace("\r\n", "\n").replace("\r", "\n")


def _matches_project(expected, current):
    if not isinstance(expected, dict):
        return False
    if "graph" in current:
        # For graphical projects every field, including an empty symbols list, is required.
        if expected.keys() != current.keys():
            return False
    else:
        # Keep the optional symbol list and line-ending tolerance for ST.
        expected = {"symbols": [], **expected}
        if isinstance(expected.get("program"), str):
            expected["program"] = _normalize_line_endings(expected["program"])
        current = {"symbols": [], **current}
    # Compare JSON types strictly (True != 1), with list order preserved.
    return json.dumps(expected, sort_keys=True) == json.dumps(current, sort_keys=True)


class _LockCreationDenied(RetainError):
    pass


def _lease_project(path):
    # Keep the directory entry across restarts: unlinking a locked inode lets
    # another process lock its replacement. Hold the descriptor until close.
    lock_path = path.with_name(path.name + ".retain.lock")
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = None
    try:
        try:
            fd = os.open(lock_path, flags)
        except FileNotFoundError:
            try:
                lock_path.mkdir(mode=0o700, parents=True)
            except FileExistsError:
                pass  # Another start created the entry; it still has to be locked.
            except OSError as exc:
                if exc.errno in (EROFS, EACCES):
                    raise _LockCreationDenied(f"Projektsperre konnte nicht angelegt werden: {exc}") from exc
                raise
            fd = os.open(lock_path, flags)
        flock(fd, LOCK_EX | LOCK_NB)
    except OSError as exc:
        if fd is not None:
            os.close(fd)
        if isinstance(exc, BlockingIOError):
            raise RetainError("Für diese Projektdatei läuft bereits ein Simulator.") from exc
        raise RetainError(f"Projektsperre konnte nicht geöffnet werden: {exc}") from exc
    return fd


def _read_only_runtime(path):
    # load_project normally creates an empty runtime for a missing path. Here
    # require an existing regular project and reject changes during loading.
    before = path.stat()
    if not stat.S_ISREG(before.st_mode):
        return None
    runtime = load_project(path)
    after = path.stat()
    if (runtime.retained_values() or not os.path.samestat(before, after)
            or before.st_ctime_ns != after.st_ctime_ns):
        return None
    # Check absence without following links; unreadable entries are not absent.
    for suffix in (".retain.json", ".retain.lock"):
        try:
            path.with_name(path.name + suffix).lstat()
        except FileNotFoundError:
            continue
        return None
    return runtime


class _SimulatorStopping(Exception):
    pass


def _mark_trace_broken(server, trace):
    # The recorder may also fail to mark itself. Keep it disabled until replacement.
    server._broken_trace = trace
    try:
        trace.mark_broken()
    except Exception:
        pass


def _trace_broken(server, trace):
    if trace is getattr(server, "_broken_trace", None):
        return True
    try:
        return bool(trace.broken)
    except Exception:
        _mark_trace_broken(server, trace)
        return True


def _new_event_store():
    try:
        return EventStore()
    except Exception:
        # Fail open for the runtime, but never offer an incomplete history.
        return None


def _new_alarm_store():
    try:
        return AlarmStore()
    except Exception:
        return None


def _hex_id(value):
    return type(value) is str and _HEX_ID.fullmatch(value) is not None


def _input_matches(runtime, epoch, data):
    """Vergleich unter derselben Simulatorsperre wie das anschließende set_input."""
    guard = data["if_current"]
    if (type(guard) is not dict or guard.keys() != {"run_epoch", "mode", "inputs"}
            or not _hex_id(guard["run_epoch"]) or guard["mode"] not in ("STOP", "RUN")
            or type(guard["inputs"]) is not int or not 0 <= guard["inputs"] <= 65535
            or type(data["address"]) is not int):
        raise ValueError("Für if_current werden Laufkennung, Modus und Eingangswort benötigt.")
    return (guard["run_epoch"] == epoch and guard["mode"] == runtime.mode
            and any(address == data["address"] and inputs == guard["inputs"]
                    for address, inputs, _ in runtime.station_words()))


def _recipe_request(raw):
    return _recipe_fields(parse_project_json(raw.decode("utf-8")))


def _recipe_fields(data):
    if (type(data) is not dict or data.keys() != {"expected", "run_epoch", "recipe_token", "inputs", "values"}
            or not _hex_id(data["run_epoch"]) or not _hex_id(data["recipe_token"])):
        raise ValueError("Rezeptanfrage benötigt genau expected, run_epoch, recipe_token, inputs und values.")
    expected = data["expected"]
    if type(expected) is not dict or expected.keys() != {"addresses", "program", "symbols"}:
        raise ValueError("Rezept benötigt einen symbolischen V2-ST-Projektstand.")
    validate_project(expected)
    names = [row["name"] for row in expected["symbols"] if row["port"] == "I"]
    if not names:
        raise ValueError("Rezeptprojekt benötigt mindestens ein Eingangssymbol.")

    inputs, addresses = data["inputs"], expected["addresses"]
    invalid_inputs = "Rezept benötigt das vollständige Eingangsabbild mit uint16-Wörtern in Stationsreihenfolge."
    if type(inputs) is not list or len(inputs) != len(addresses):
        raise ValueError(invalid_inputs)
    for row, address in zip(inputs, addresses):
        if (type(row) is not dict or row.keys() != {"address", "inputs"}
                or type(row["address"]) is not int or row["address"] != address
                or type(row["inputs"]) is not int or not 0 <= row["inputs"] <= 0xFFFF):
            raise ValueError(invalid_inputs)

    values = data["values"]
    invalid_values = "Rezept benötigt genau alle Eingangssymbole in Projektreihenfolge mit BOOL-Werten."
    if type(values) is not list or len(values) != len(names):
        raise ValueError(invalid_values)
    for row, name in zip(values, names):
        if (type(row) is not dict or row.keys() != {"name", "value"}
                or row["name"] != name or type(row["value"]) is not bool):
            raise ValueError(invalid_values)
    return (expected, data["run_epoch"], data["recipe_token"],
            {row["address"]: row["inputs"] for row in inputs}, {row["name"]: row["value"] for row in values})


def _safe_counter(value):
    return type(value) is int and 0 <= value <= _MAX_SAFE_INTEGER


def _alarm_snapshot(store):
    return _validate_alarms(store.snapshot())


def _validate_alarms(snapshot):
    # Reject a malformed producer before it can break serialization of /api/state.
    if (type(snapshot) is not dict
            or snapshot.keys() != {"version", "project_id", "capacity", "discarded", "revision", "alarms"}
            or not _hex_id(snapshot["project_id"])
            or not all(_safe_counter(snapshot[key]) for key in ("version", "capacity", "discarded", "revision"))
            or snapshot["version"] != 1 or snapshot["capacity"] != ALARM_CAPACITY):
        raise ValueError("Ungültiger Alarmstatus.")
    rows, discarded = snapshot["alarms"], snapshot["discarded"]
    if (type(rows) is not list or len(rows) > ALARM_CAPACITY
            or (discarded and len(rows) != ALARM_CAPACITY)):
        raise ValueError("Ungültiger Alarmring.")
    newest = discarded + len(rows)
    # Every alarm was raised and every evicted alarm was cleared. Only the
    # acknowledgments of evicted alarms are unknown.
    minimum_revision = newest + discarded
    copied_rows = []
    for seq, row in enumerate(rows, discarded + 1):
        if (type(row) is not dict
                or row.keys() != {"seq", "kind", "active", "acknowledged", "raised_ms", "cleared_ms", "ack_ms"}
                or not _safe_counter(row["seq"]) or row["seq"] != seq
                or type(row["kind"]) is not str or row["kind"] != "SCAN_ERROR"
                or type(row["active"]) is not bool or type(row["acknowledged"]) is not bool
                or any(row[key] is not None and not (type(row[key]) is int and 0 <= row[key] <= _MAX_UTC_MS)
                       for key in ("raised_ms", "cleared_ms", "ack_ms"))
                or (row["active"] and (seq != newest or row["cleared_ms"] is not None))
                or (not row["acknowledged"] and row["ack_ms"] is not None)):
            raise ValueError("Ungültiges Alarmvorkommnis.")
        minimum_revision += (not row["active"]) + row["acknowledged"]
        copied_rows.append(row.copy())
    if not minimum_revision <= snapshot["revision"] <= minimum_revision + discarded:
        raise ValueError("Ungültige Alarmrevision.")
    # Keep snapshots independent of any mutable containers the producer returned.
    return {**snapshot, "alarms": copied_rows}


_CYCLE_LIMIT_NS = 1_500_000_000
_CYCLE_ERROR = {"error": "Simulatortakt ausgefallen. STOP angefordert. Frischen STOP-Takt abwarten."}
_CYCLE_ERROR_BYTES = json.dumps(_CYCLE_ERROR).encode()
_LATE_REPLY_BYTES = json.dumps({"error": "Aktion eventuell ausgeführt. Simulatorzustand neu abrufen."}).encode()


class _CycleTimeout(ValueError):
    pass


class _CycleWatch:
    """Nur unter Simulator-Lock. Abrufe prüfen die Frist, verlängern sie aber nie."""

    def __init__(self):
        self.clock = time.monotonic_ns
        self.seen = 0
        self.last = self.read()
        if self.last is None:
            raise _CycleTimeout("Keine gültige Uhr für die Zyklusüberwachung.")
        self.blocked = self.fault = False

    def read(self):
        try:
            now = self.clock()
        except Exception:
            return None
        if type(now) is not int or now < self.seen:
            return None
        self.seen = now
        return now

    def check(self, server):
        now = self.read()
        if not self.blocked and now is not None and now - self.last < _CYCLE_LIMIT_NS:
            return True
        if not self.blocked:
            # Außerhalb des Takts gibt es keinen nachfolgenden Alarm-/Ereignisabgleich.
            before = server.runtime.mode
            self.trip(server)
            if server.alarms is not None:
                try:
                    server.alarms.tick(failed=True, running=False)
                except Exception:
                    server.alarms = None
            if server.events is not None:
                try:
                    server.events.tick(before, "STOP", True, "WATCHDOG")
                except Exception:
                    server.events = None
        return False

    def trip(self, server):
        self.blocked = self.fault = True
        server.runtime.watchdog_stop()
        server._recipe_confirmation = None
        server._watchdog_epoch_required = True
        offers = getattr(server, "offers", None)
        if offers is not None:
            offers.clear()

    def tick(self, server, record):
        start = self.read()
        tripped = not self.blocked and (start is None or start - self.last >= _CYCLE_LIMIT_NS)
        if tripped:
            self.trip(server)
        # Bei einer Lücke ausschließlich STOP rechnen. Auch ein zu langer Tick
        # darf beim Loslassen des Locks kein RUN-Abbild hinterlassen.
        runtime = server.runtime
        generation = runtime.stop_generation
        runtime.tick(record=record)
        end = self.read()
        if (start is None or end is None or end - start >= _CYCLE_LIMIT_NS
                or (not self.blocked and end - self.last >= _CYCLE_LIMIT_NS)):
            if not self.blocked:
                self.trip(server)
                tripped = True
        elif runtime.stop_generation == generation and (not self.blocked or runtime.mode == "STOP"):
            # ScanError ruft auch in STOP erneut STOP auf. Ein solcher Tick
            # bestätigt weder den letzten Erfolg noch die Wiederanlauffreigabe.
            if self.blocked:
                # Eine STOP-Antwort während der Sperre darf keinen Neustart bestätigen.
                server.run_epoch = None
            self.last = end
            self.blocked = False
        return tripped


def _cycle_ok(server):
    """Unter dem Simulator-Lock; reinen Runtime-Aufrufern fehlt der Taktgeber."""
    watch = getattr(server, "watch", None)
    return watch is None or watch.check(server)


def _require_cycle(server):
    if not _cycle_ok(server):
        raise _CycleTimeout


def _cycle_stamp(server):
    watch = getattr(server, "watch", None)
    return watch.last if watch is not None else None


def _recent_cycle(server, captured):
    return captured is None or server.watch.seen - captured < _CYCLE_LIMIT_NS


class Simulator(ThreadingHTTPServer):
    handler_type = None

    def _initial_runtime(self):
        return load_project(self._checkpoint_project)

    def __init__(self, port=_WEB_PORT, bind=None, project=None, hardware_status=None, *,
                 local_alarms=False, local_recipes=False, rust_backend=None, trace_encoder=None,
                 kop_encoder=None):
        self.rust_backend = rust_backend
        self.trace_encoder = trace_encoder
        self.kop_encoder = kop_encoder
        self.local_recipes = bool(local_recipes)
        if self.local_recipes and bind != "127.0.0.1":
            raise ValueError("--local-recipes erfordert ein explizites --bind 127.0.0.1.")
        self._recipe_confirmation = None
        address = IPv4Address("127.0.0.1" if bind is None else bind)
        self.local_alarms = bool(local_alarms)
        if self.local_alarms and str(address) != "127.0.0.1":
            raise ValueError("--local-alarms erfordert --bind 127.0.0.1.")
        if not (address.is_loopback or any(address in net for net in LAN_NETWORKS)):
            raise ValueError("Nur Loopback oder eine konkrete private IPv4-Adresse verwenden.")
        self.project = self._checkpoint_project = project.absolute() if project is not None else None
        self.hardware_status = hardware_status
        self.lock = threading.Lock()
        self.done = threading.Event()
        self._ready = threading.Event()
        self._close_lock = threading.Lock()
        self._closed = self._started = False
        self.project_read_only = False
        self._project_lease = self.clock = None
        super().__init__((str(address), port), self.handler_type or Handler)
        try:
            try:
                if self._checkpoint_project is not None:
                    self._project_lease = _lease_project(self._checkpoint_project)
            except _LockCreationDenied as exc:
                try:
                    self.runtime = _read_only_runtime(self._checkpoint_project)
                except (OSError, ValueError, RecursionError) as load_error:
                    raise RetainError(f"{exc}. Projektprüfung fehlgeschlagen: {load_error}") from load_error
                if self.runtime is None:
                    raise
                self.project_read_only = True
            else:
                self.runtime = self._initial_runtime()
            if self.rust_backend is not None:
                self.runtime.enable_rust_scan(self.rust_backend)
            self.trace = TraceStore(project_of(self.runtime)["addresses"])
            self.events = _new_event_store()
            with self.lock:
                self.alarms = _new_alarm_store() if self.local_alarms else None
            # Start the thread before consuming a checkpoint, but don't allow a
            # tick until restore succeeded. serve_forever/handle_request are not
            # called until the constructor returns.
            self.watch = _CycleWatch()
            self.clock = threading.Thread(target=self.cycle, daemon=True)
            self.clock.start()
            if self._project_lease is not None:
                restore_checkpoint(self._checkpoint_project, self.runtime)
            self._started = True
            self._ready.set()
        except BaseException:
            self.server_close()
            raise

    def _simulator_tick(self, *, record=None):
        return self.watch.tick(self, record)

    def check_cycle(self):
        # Die Annahmeschleife nicht hinter einem laufenden Tick festhalten.
        # Der Tick prüft die Frist selbst vor der Freigabe seines Abbilds.
        if not self.lock.acquire(blocking=False):
            return
        try:
            if not self.done.is_set():
                self.watch.check(self)
        finally:
            self.lock.release()

    def modbus_snapshot(self, stations):
        """Kopiert nur die statisch freigegebenen Adressen der aktuellen Runtime."""
        if not self.lock.acquire(blocking=False):
            return None
        try:
            if not self._ready.is_set() or self.done.is_set():
                return None
            runtime = getattr(self, "runtime", None)
            if runtime is None:
                return None
            words = tuple(row for row in runtime.station_words() if row[0] in stations)
            return None if self.done.is_set() or not _cycle_ok(self) else words
        finally:
            self.lock.release()

    def cycle(self):
        self._ready.wait()
        while not self.done.wait(0.05):
            with self.lock:
                if self.done.is_set():
                    break
                runtime, trace = self.runtime, self.trace
                events = getattr(self, "events", None)
                alarms = getattr(self, "alarms", None) if getattr(self, "local_alarms", False) is True else None
                if events is not None or alarms is not None:
                    before_mode, generation = runtime.mode, runtime.stop_generation
                recording = trace is not None and not _trace_broken(self, trace)
                if recording:
                    try:
                        before_seq = trace.sequence
                        record = trace.record
                    except Exception:
                        _mark_trace_broken(self, trace)
                        recording = False
                # Beide Simulatoren überwachen die Lücke vor und die Dauer des Ticks.
                tick = getattr(self, "_simulator_tick", runtime.tick)
                if recording:
                    # Runtime isolates recorder exceptions from execution and STOP.
                    timed_out = tick(record=record)
                else:
                    timed_out = tick()
                if events is not None or alarms is not None:
                    try:
                        # A failed scan calls STOP even in STOP; recorder errors do not.
                        failed, after_mode = runtime.stop_generation != generation, runtime.mode
                    except Exception:
                        if alarms is not None:
                            self.alarms = None
                        if events is not None:
                            self.events = None
                    else:
                        if alarms is not None:
                            try:
                                alarms.tick(failed=failed, running=not failed and before_mode == after_mode == "RUN")
                            except Exception:
                                self.alarms = None
                        if events is not None:
                            try:
                                detail = getattr(runtime, "scan_error_code", None) if failed else None
                                if type(detail) is not str or detail not in ("TIME", "INPUT", "MODE"):
                                    detail = None
                                if timed_out is True:
                                    detail = "WATCHDOG"
                                events.tick(before_mode, after_mode, failed, detail)
                            except Exception:
                                # No retry or restart: recording may have partially succeeded.
                                self.events = None
                if not recording:
                    continue
                try:
                    after = trace.sequence
                    if after == before_seq and getattr(runtime, "trace_error", None):
                        try:
                            trace.record_gap(runtime.stop_generation)
                        except Exception:
                            # Even the repair could raise after committing; check before giving up.
                            pass
                        after = trace.sequence
                    if after != before_seq + 1:
                        _mark_trace_broken(self, trace)
                    elif getattr(self, "watch", None) is not None and self.watch.blocked:
                        # Erst nach der Buchung kann die Dauer des ganzen Ticks
                        # geprüft werden. Keine verspätete RUN-Probe freigeben.
                        trace.reject_last(after, runtime.stop_generation)
                except Exception:
                    _mark_trace_broken(self, trace)

    def server_close(self):
        with self._close_lock:
            if self._closed:
                return
            self._closed = True
            self.done.set()
            self._ready.set()
            try:
                if self.clock is not None and self.clock.ident is not None:
                    self.clock.join()
                if self._started and self._project_lease is not None:
                    # Wait out any already-admitted mutation. No further tick or
                    # mutating request can pass the done check under this lock.
                    with self.lock:
                        save_checkpoint(self._checkpoint_project, self.runtime)
            finally:
                try:
                    super().server_close()
                finally:
                    if self._project_lease is not None:
                        os.close(self._project_lease)


_STATE_ERROR = b'{"error": "Simulatorzustand nicht darstellbar."}'


class _EncodedJSON:
    """Nur intern kodierte Antworten, keine ungeprüften Eingabebytes."""

    def __init__(self, data):
        self.data = data


def _kop_json(parts, encoder, epoch, extras):
    base, observation, sample, plan = parts
    rungs = encoder(sample, plan)
    if type(rungs) is not bytes or not rungs.startswith(b'[{"coil": ') or not rungs.endswith(b"]}]}]"):
        raise ValueError("Keine KOP-Stromflussliste.")
    # Nur die äußeren Klammern nichtleerer Objekte entfernen. Keine
    # Platzhaltersuche in frei wählbaren Projektdaten oder Alarmfeldern.
    prefix = json.dumps(base, allow_nan=False).encode()
    header = json.dumps(observation, allow_nan=False).encode()
    suffix = json.dumps({"run_epoch": epoch, **extras}, allow_nan=False).encode()
    return _EncodedJSON(b"".join((prefix[:-1], b', "observation": ', header[:-1],
                                  b', "rungs": ', rungs, b'}, ', suffix[1:])))


class Handler(BaseHTTPRequestHandler):
    def log_request(self, code="-", size="-"):
        # Frequent status reads from open tabs should not fill the Pi's journal.
        if getattr(self, "path", "").partition("?")[0] in _SHADOW_PATHS:
            # Auch bei Fehlern keine URL-Parameter der Standabfrage protokollieren.
            return
        if code == 200 and getattr(self, "_run_reply", None) is not None:
            return
        if code == 200 and self.command == "GET" and self.path in ("/api/state", "/api/hardware"):
            return
        super().log_request(code, size)

    def send(self, code, body, mime="application/json", *, event_project=None):
        if mime == "application/json":
            try:
                body = body.data if type(body) is _EncodedJSON else json.dumps(body, allow_nan=False).encode()
            except Exception:
                # Nur lesende Status-/Historienantworten. Keine Aussage über
                # den Erfolg einer bereits durchgeführten Änderung ableiten.
                if getattr(self, "_state_poll", None) is not None:
                    body = _STATE_ERROR
                elif getattr(self, "_shadow_poll", None) is not None:
                    body = _SHADOW_UNAVAILABLE
                elif code == 200 and getattr(self, "path", None) in ("/api/events", "/api/hmi/state"):
                    body = b'{"error": "Anzeige nicht darstellbar."}'
                else:
                    raise
                code, event_project = 503, None
        self._send_bytes(code, body, mime, event_project=event_project)

    def _response_headers(self, code, body, mime, event_project):
        self.send_response(code)
        self.send_header("Content-Type", mime + "; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        if event_project is not None:
            self.send_header("X-Sentinel-Event-Project", event_project)

    def _response_problem(self, code):
        """Nach dem Headeraufbau, vor dem ersten Schreiben: ggf. (Status, JSON-Bytes)."""
        poll = getattr(self, "_state_poll", None)
        reply = getattr(self, "_run_reply", None)
        if code == 200 and (poll is not None or reply is not None):
            server = self.server
            with server.lock:
                if reply is not None:
                    # Ein POST kann bereits gewirkt haben. Nie automatisch wiederholen.
                    runtime, generation, captured = reply
                    current = (_cycle_ok(server) and server.runtime is runtime
                               and runtime.mode == "RUN" and runtime.stop_generation == generation
                               and _recent_cycle(server, captured) and not server.done.is_set())
                    if not current:
                        return 409, _LATE_REPLY_BYTES
                elif not _cycle_ok(server):
                    return 503, _CYCLE_ERROR_BYTES
                elif not self._poll_current_locked(*poll):
                    return 409, b'{"error": "Simulatorzustand nicht mehr aktuell. Erneut abrufen."}'
        return None

    def _send_bytes(self, code, body, mime, *, event_project=None):
        reply = getattr(self, "_run_reply", None)
        # send_response protokolliert normalerweise schon vor dem ersten Byte.
        # Bei einer RUN-Antwort den Erfolg erst nach der Übergabe protokollieren.
        self._response_headers(code, body, mime, event_project)
        shadow = getattr(self, "_shadow_poll", None)
        if code == 200 and shadow is not None:
            # Kleine Standantwort komplett vorbereiten, auch den Schreiber.
            # Erst danach dieselbe Meldung prüfen. Kein Lock über der Ausgabe.
            packet = b"".join(self._headers_buffer) + b"\r\n" + body
            self._headers_buffer = []
            try:
                write = self.wfile.write
                if self._shadow_current(*shadow):
                    write(packet)
                    return
            except OSError:
                self.close_connection = True
                return
            problem = 503, _SHADOW_UNAVAILABLE
        else:
            problem = self._response_problem(code)
        if problem is not None:
            code, body = problem
            # BaseHTTPRequestHandler puffert bis end_headers(). Auch Länge
            # und Projektkennung der verworfenen Antwort müssen entfallen.
            self._headers_buffer = []
            self._response_headers(code, body, "application/json", None)
        try:
            self.end_headers()
            self.wfile.write(body)
            if code == 200 and reply is not None:
                self._run_reply = None
                self.log_request(code)
        except OSError:
            # Headers or body may already be on the wire. Do not retry the response.
            self.close_connection = True

    def local(self):
        port = self.server.server_port
        address = self.server.server_address[0]
        hosts = {f"{address}:{port}"}
        if address == "127.0.0.1":
            hosts.add(f"localhost:{port}")
        host = self.headers.get("Host", "")
        origin = self.headers.get("Origin")
        if host not in hosts or (origin is not None and origin != "http://" + host):
            self.send(403, {"error": "Host oder Origin nicht erlaubt."})
            return False
        return True

    def _alarms_allowed(self):
        return (getattr(self.server, "local_alarms", False) is True
                and (getattr(self.server, "server_address", None) or (None,))[0] == "127.0.0.1"
                and (getattr(self, "client_address", None) or (None,))[0] == "127.0.0.1")

    def _recipes_allowed(self):
        return (getattr(self.server, "local_recipes", False) is True
                and (getattr(self.server, "server_address", None) or (None,))[0] == "127.0.0.1"
                and (getattr(self, "client_address", None) or (None,))[0] == "127.0.0.1")

    def _recipe_post_allowed(self):
        host = self._single_header("Host") if self._recipes_allowed() else None
        return bool(host and self._single_header("Origin") == "http://" + host)

    def _alarm_snapshot_locked(self, *, defer_validation=False):
        alarms = getattr(self.server, "alarms", None)
        if alarms is not None:
            try:
                return alarms.snapshot() if defer_validation else _alarm_snapshot(alarms)
            except Exception:
                self.server.alarms = None
        return None

    def _single_header(self, name):
        get_all = getattr(self.headers, "get_all", None)
        if get_all is None:
            return self.headers.get(name)
        values = get_all(name, [])
        return values[0] if len(values) == 1 else None

    def _read_alarm_ack(self):
        content_type = self._single_header("Content-Type")
        length = self._single_header("Content-Length")
        if (content_type is None or _UTF8_JSON.fullmatch(content_type) is None
                or self.headers.get("Transfer-Encoding") is not None
                or self.headers.get("Content-Encoding") is not None
                or length is None or re.fullmatch(r"[0-9]{1,3}", length.strip(" \t")) is None
                or not 1 <= (size := int(length)) <= 256):
            raise ValueError("Ungültige Quittieranfrage.")
        self.connection.settimeout(3)
        body = self.rfile.read(size)
        if len(body) != size:
            raise ValueError("Unvollständige Quittieranfrage.")
        data = json.loads(body.decode("utf-8"), parse_constant=_reject_json_constant,
                          object_pairs_hook=lambda pairs: _unique_json_object(pairs, preview="Quittieranfrage"))
        if (type(data) is not dict or data.keys() != {"project_id", "seq"}
                or not _hex_id(data["project_id"]) or not _safe_counter(data["seq"]) or data["seq"] == 0):
            raise ValueError("Ungültige Quittieranfrage.")
        return data["project_id"], data["seq"]

    def _ack_alarm_locked(self, project_id, seq):
        self._require_active_locked()
        snapshot = self._alarm_snapshot_locked()
        if snapshot is None:
            return 503, {"error": "Alarmanzeige nicht verfügbar."}
        if project_id != snapshot["project_id"]:
            return 409, {"error": "Alarminstanz wurde inzwischen gewechselt."}
        index = seq - snapshot["discarded"] - 1
        if not 0 <= index < len(snapshot["alarms"]):
            return 409, {"error": "Alarmvorkommnis ist nicht mehr verfügbar."}
        return self._commit_alarm_locked(snapshot, index)

    def _commit_alarm_locked(self, snapshot, index):
        """Nur nach Freigabe und Zeilenauswahl unter derselben Simulatorsperre."""
        project_id = snapshot["project_id"]
        seq = snapshot["alarms"][index]["seq"]
        try:
            alarms = self.server.alarms
            if alarms.acknowledge(seq) is not True:
                raise ValueError("Ungültiger Quittierstatus.")
            after = _alarm_snapshot(alarms)
            expected_row = snapshot["alarms"][index]
            if not expected_row["acknowledged"]:
                expected_row.update(acknowledged=True, ack_ms=after["alarms"][index]["ack_ms"])
                snapshot["revision"] += 1
            if after != snapshot:
                raise ValueError("Ungültiger Quittierübergang.")
        except Exception:
            self.server.alarms = None
            return 503, {"error": "Alarmanzeige nicht verfügbar."}
        return 200, {"project_id": project_id, "seq": seq, "acknowledged": True, "revision": after["revision"]}

    def _ack_alarm(self):
        self.close_connection = True
        host = self._single_header("Host") if self._alarms_allowed() else None
        if not host or self._single_header("Origin") != "http://" + host:
            return self.send(403, {"error": "Quittieren erfordert den freigeschalteten lokalen Simulator mit passendem Origin."})
        # BaseHTTPRequestHandler normalizes leading slashes in self.path.
        requestline = getattr(self, "requestline", None)
        if (self.path != _ALARM_ACK_PATH
                or (requestline is not None and requestline.split()[:2] != ["POST", _ALARM_ACK_PATH])):
            return self.send(400, {"error": "Quittieranfrage erwartet den exakten Pfad ohne Parameter."})
        try:
            project_id, seq = self._read_alarm_ack()
        except (ValueError, RecursionError, OSError):
            return self.send(400, {"error": "Ungültige Quittieranfrage; UTF-8-JSON mit project_id und seq erforderlich."})
        try:
            with self.server.lock:
                status, body = self._ack_alarm_locked(project_id, seq)
        except _SimulatorStopping:
            return self.send(503, {"error": "Simulator wird beendet."})
        return self.send(status, body)

    def _read_utf8_json_body(self, label, *, allow_padding=False, limit=_MAX_JSON_BYTES):
        content_type = self._single_header("Content-Type")
        length = self._single_header("Content-Length")
        if length is not None and allow_padding:
            length = length.strip(" \t")
            if re.fullmatch(r"[0-9]+", length):
                length = length.lstrip("0") or "0"
        if (content_type is None or _UTF8_JSON.fullmatch(content_type) is None
                or self.headers.get("Transfer-Encoding") is not None
                or self.headers.get("Content-Encoding") is not None
                or length is None or re.fullmatch(r"[0-9]{1,7}", length.strip(" \t")) is None
                or not 1 <= (size := int(length)) <= limit):
            size_label = "1 MiB" if limit == _MAX_JSON_BYTES else f"{limit} Bytes"
            raise ValueError(f"{label} benötigt UTF-8-JSON mit höchstens {size_label}.")
        self.connection.settimeout(3)
        body = self.rfile.read(size)
        if len(body) != size:
            raise ValueError(f"Unvollständige {label}.")
        return body

    def _shadow_allowed(self):
        host = self._single_header("Host")
        port = self.server.server_port
        return (self.server.server_address[0] == "127.0.0.1" and self.client_address[0] == "127.0.0.1"
                and host in (f"127.0.0.1:{port}", f"localhost:{port}")
                and self._single_header("Origin") == "http://" + host)

    def _shadow_current(self, channel, plan, revision, item):
        server = self.server
        if (not self._shadow_allowed() or server.done.is_set()
                or getattr(server, "shadow_channel", None) is not channel):
            return False
        current = channel.sample()
        return (current is not None and current[0] is item and getattr(server, "shadow_channel", None) is channel
                and channel.matches(plan, revision) and not server.done.is_set())

    def _shadow_status(self):
        channel = getattr(self.server, "shadow_channel", None)
        path = self.path.partition("?")[0]
        revision_mode = path == _SHADOW_REVISION_PATH
        if channel is None or channel.revision_mode != revision_mode:
            return self.send(404, {"error": "Unbekannter Pfad."})
        if not self._shadow_allowed():
            return self.send(403, {"error": "Lokaler Standvergleich nicht erlaubt."})
        if path not in _SHADOW_PATHS or self.path != path or self.requestline.split()[1] != path:
            return self.send(400, {"error": "Standvergleich erwartet keine Pfadvarianten oder Parameter."})
        try:
            fields = {"plan_sha256"}
            if revision_mode:
                fields.add("revision_sha256")
            raw = self._read_utf8_json_body("Standvergleich", limit=224 if revision_mode else 128)
            data = parse_project_json(raw.decode("utf-8"))
            if (type(data) is not dict or data.keys() != fields
                    or any(type(v) is not str or not re.fullmatch("[0-9a-f]{64}", v) for v in data.values())):
                raise ValueError
        except (ValueError, OSError):
            self.close_connection = True
            return self.send(400, {"error": "Ungültige Standanfrage."})
        plan = data["plan_sha256"]
        revision = data.get("revision_sha256")
        if not channel.matches(plan, revision):
            return self.send(409, {"error": "Entwurf passt nicht zur lokalen Vergleichsdatei."})
        sample = None if self.server.done.is_set() else channel.sample()
        if sample is None:
            return self.send(503, _EncodedJSON(_SHADOW_UNAVAILABLE))
        item, result = sample
        self._shadow_poll = channel, plan, revision, item
        try:
            return self.send(200, result)
        finally:
            self._shadow_poll = None

    def _read_recipe(self):
        return _recipe_request(self._read_utf8_json_body("Rezeptanfrage"))

    def _runner_preview(self, path):
        # Auch vor der Normalisierung führender Schrägstriche nur genau diese Route.
        if self.requestline.split()[1] != path:
            return self.send(400, {"error": "Die Runner-Vorschau erwartet keine Pfadvarianten oder Parameter."})
        try:
            verify = _PREVIEW_ROUTES[path]
            result = verify(self._read_utf8_json_body("Runner-Prüfanfrage", allow_padding=True))
        except TimeoutError:
            self.close_connection = True
            return self.send(400, {"error": "Zeitüberschreitung beim Lesen der Prüfanfrage."})
        except ValidationError as exc:
            return self.send(400, {"error": str(exc), "diagnostic": exc.diagnostic})
        except (ValueError, RecursionError) as exc:
            return self.send(400, {"error": str(exc)})
        return self.send(200, result)

    def _recipe_token_locked(self, epoch):
        server = self.server
        runtime = server.runtime
        done = getattr(server, "done", None)
        if (not self._recipes_allowed() or (done is not None and done.is_set())
                or not runtime.input_recipe_available):
            return None
        confirmation = getattr(server, "_recipe_confirmation", None)
        if confirmation is None or confirmation[:2] != (runtime, epoch):
            confirmation = server._recipe_confirmation = (runtime, epoch, token_hex(16))
        return confirmation[2]

    def _apply_recipe_locked(self, expected, epoch, token, inputs, values):
        self._require_active_locked()
        _require_cycle(self.server)
        forbidden = {"error": "Rezeptübernahme erfordert den freigeschalteten lokalen Simulator mit passendem Origin."}
        if not self._recipe_post_allowed():
            return 403, forbidden, None
        server = self.server
        runtime = server.runtime
        # Do not refresh expired confirmations in a POST, even on rejection.
        if (getattr(server, "_run_epoch_runtime", None) is not runtime
                or getattr(server, "_run_epoch_stop_generation", None) != runtime.stop_generation
                or getattr(server, "run_epoch", None) != epoch
                or getattr(server, "_recipe_confirmation", None) != (runtime, epoch, token)):
            return 409, {"error": "Rezeptbestätigung ist nicht mehr aktuell."}, None
        if not runtime.input_recipe_available:
            return 409, {"error": "Rezeptübernahme ist nur im symbolischen ST-Projekt in STOP ohne Scanfehler möglich."}, None
        # The request schema already guarantees exact JSON types. Do not normalize
        # the source or allow optional fields as in the older ST confirmations.
        if expected != project_of(runtime):
            return 409, {"error": "Serverprojekt wurde inzwischen geändert."}, None
        try:
            next_epoch = uuid4().hex
            if not _hex_id(next_epoch) or next_epoch == epoch:
                raise ValueError("Ungültige neue RUN-Epoche.")
        except Exception:
            return 503, {"error": "Neue RUN-Epoche konnte nicht vorbereitet werden; Rezept nicht übernommen."}, None
        self._require_active_locked()
        _require_cycle(server)
        if not runtime.apply_input_recipe(inputs, values):
            return 409, {"error": "Simuliertes Eingangsabbild wurde inzwischen geändert."}, None
        # Invalidate prior RUN confirmations without performing STOP or a tick.
        server.run_epoch = next_epoch
        server._recipe_confirmation = None
        state, event_project = self._state_response_locked()
        return 200, state, event_project

    def _post_recipe(self):
        self.close_connection = True
        if not self._recipe_post_allowed():
            return self.send(403, {"error": "Rezeptübernahme erfordert den freigeschalteten lokalen Simulator mit passendem Origin."})
        # BaseHTTPRequestHandler normalizes leading slashes in self.path.
        requestline = getattr(self, "requestline", None)
        if (self.path != _RECIPE_PATH
                or (requestline is not None and requestline.split()[:2] != ["POST", _RECIPE_PATH])):
            return self.send(400, {"error": "Rezeptanfrage erwartet den exakten Pfad ohne Parameter."})
        try:
            recipe = self._read_recipe()
        except (UnicodeError, json.JSONDecodeError, RecursionError, OSError):
            return self.send(400, {"error": "Ungültige oder nicht lesbare UTF-8-JSON-Rezeptanfrage."})
        except (ValueError, TypeError) as exc:
            return self.send(400, {"error": str(exc)})
        try:
            with self.server.lock:
                status, state, event_project = self._apply_recipe_locked(*recipe)
        except _CycleTimeout:
            return self.send(503, _CYCLE_ERROR)
        except _SimulatorStopping:
            return self.send(503, {"error": "Simulator wird beendet."})
        return self._send_state(status, state, event_project)

    def _run_epoch_locked(self):
        # A scan can STOP without a request; bind the epoch to the same
        # runtime and STOP generation both when issuing and when checking it.
        server = self.server
        runtime = server.runtime
        generation = runtime.stop_generation
        epoch = getattr(server, "run_epoch", None)
        if (epoch is None or getattr(server, "_run_epoch_runtime", None) is not runtime
                or getattr(server, "_run_epoch_stop_generation", None) != generation):
            server.run_epoch = epoch = uuid4().hex
            server._run_epoch_runtime = runtime
            server._run_epoch_stop_generation = generation
            if getattr(server, "local_recipes", False) is True:
                server._recipe_confirmation = None
        return epoch

    def _state_response_locked(self):
        epoch = self._run_epoch_locked()
        runtime = self.server.runtime
        if runtime.mode == "RUN" and getattr(self.server, "watch", None) is not None:
            self._run_reply = runtime, runtime.stop_generation, _cycle_stamp(self.server)
        state = {**runtime.state(), "run_epoch": epoch}
        return state, self._event_project_locked()

    def _event_project_locked(self):
        try:
            event_project = getattr(getattr(self.server, "events", None), "project_id", None)
        except Exception:
            return None
        return event_project if _hex_id(event_project) else None

    def _send_state(self, status, state, event_project):
        try:
            if event_project is None:
                return self.send(status, state)
            return self.send(status, state, event_project=event_project)
        finally:
            self._run_reply = None

    def _poll_current_locked(self, runtime, epoch, image, token, alarms, captured):
        server = self.server
        done = getattr(server, "done", None)
        if (server.runtime is not runtime or server.run_epoch != epoch or not _recent_cycle(server, captured)
                or not image.matches(runtime) or (done is not None and done.is_set())):
            return False
        if token is not None and (not self._recipes_allowed()
                                  or server._recipe_confirmation != (runtime, epoch, token)):
            return False
        # Auch eine Behebung im Folgetakt gehört zum nächsten GET. Die kopierte
        # Revision nicht mit späteren Werten desselben Rings vermischen.
        return alarms is None or (self._alarms_allowed() and server.alarms is alarms)

    def _get_state(self):
        server = self.server
        try:
            with server.lock:
                runtime = server.runtime
                _require_cycle(server)
                captured = _cycle_stamp(server)
                stamp = runtime.scan_stamp()
                image = runtime.capture_state()
                epoch = self._run_epoch_locked()
                event_project = self._event_project_locked()
                extras = {}
                alarms = None
                if self._alarms_allowed():
                    extras["alarm_status"] = self._alarm_snapshot_locked(defer_validation=True)
                    alarms = getattr(server, "alarms", None)
                token = self._recipe_token_locked(epoch)
                if token is not None:
                    extras["recipe_token"] = token
            if alarms is not None:
                # Nur die Engineering-Anzeige: keine Quittierung und kein
                # HMI-Angebot auf Grundlage einer noch ungeprüften Kopie.
                try:
                    extras["alarm_status"] = _validate_alarms(extras["alarm_status"])
                except Exception:
                    with server.lock:
                        if server.alarms is alarms:
                            server.alarms = None
                    alarms = extras["alarm_status"] = None
            encoder = getattr(server, "kop_encoder", None)
            parts = image.kop_parts(encoder.accepts) if encoder is not None else None
            if parts is not None:
                state = _kop_json(parts, encoder, epoch, extras)
            else:
                state = image.render()
                state["run_epoch"] = epoch
                if stamp is not None:
                    state["sfc_scan" if "sfc" in state else "local_scan"] = stamp
                state.update(extras)
        except _CycleTimeout:
            return self.send(503, _CYCLE_ERROR)
        except Exception:
            return self.send(503, _EncodedJSON(_STATE_ERROR))
        # Nur dieser GET wird nach der JSON-Kodierung noch einmal geprüft.
        # Kein zweiter Scan, keine neue Bestätigung, kein Versand unter der Sperre.
        self._state_poll = runtime, epoch, image, token, alarms, captured
        try:
            return self._send_state(200, state, event_project)
        finally:
            del self._state_poll

    def _trace(self, query):
        match = re.fullmatch(r"address=(0|[1-9][0-9]{0,2})", query)
        if match is None:
            return self.send(400, {"error": "Genau eine kanonische Dezimaladresse angeben."})
        address = int(match[1])
        if address == 2 or address > 125:
            return self.send(400, {"error": "Stationsadresse muss zwischen 0 und 125 liegen, außer 2."})
        try:
            with self.server.lock:
                trace = getattr(self.server, "trace", None)
                broken = trace is not None and _trace_broken(self.server, trace)
                window = None
                if trace is not None and not broken:
                    try:
                        window = trace.capture(address)
                    except ValueError:
                        raise  # Nicht konfigurierte Stationsadresse.
                    except Exception:
                        _mark_trace_broken(self.server, trace)
                        broken = True
                    warning = bool(getattr(self.server.runtime, "trace_error", None))
        except ValueError:
            return self.send(400, {"error": "Stationsadresse ist nicht konfiguriert."})
        if broken:
            return self.send(503, {"error": "Signalaufzeichnung wegen eines Recorderfehlers nicht verfügbar."})
        if window is None:
            return self.send(503, {"error": "Signalaufzeichnung nicht verfügbar."})
        encoder = getattr(self.server, "trace_encoder", None)
        try:
            if encoder is None:
                response = json.dumps(window.snapshot(warning), allow_nan=False).encode()
            else:
                response = encoder(window, warning)
        except Exception:
            # Ein Ausgabefehler darf weder den Ring noch ein mittlerweile
            # übernommenes anderes Projekt sperren.
            response = None
        del window, trace  # Während der Ausgabe keine alten Stationsbilder festhalten.
        if type(response) is not bytes:
            return self.send(503, {"error": "Signalaufzeichnung konnte nicht aufbereitet werden."})
        return self.send(200, _EncodedJSON(response))

    def _events(self):
        events = None
        try:
            with self.server.lock:
                events = getattr(self.server, "events", None)
                window = events.capture() if events is not None else None
            snapshot = window.snapshot() if window is not None else None
        except Exception:
            # Dauerhafte Lücke nur im betroffenen Ring, nie im Nachfolgeprojekt.
            if events is not None:
                with self.server.lock:
                    if self.server.events is events:
                        if isinstance(events, EventStore):
                            events.mark_broken()
                        else:
                            self.server.events = None
            snapshot = None
        if snapshot is None:
            return self.send(503, {"error": "Fehlerhistorie wegen eines internen Fehlers nicht verfügbar."})
        return self.send(200, snapshot)

    def do_GET(self):
        if not self.local():
            return
        if self.path == "/api/state":
            return self._get_state()
        path, separator, query = self.path.partition("?")
        if path == "/api/trace":
            return self._trace(query)
        if path == "/api/events":
            if separator:
                return self.send(400, {"error": "Die Fehlerhistorie erwartet keine Parameter."})
            return self._events()
        if self.path == "/api/hardware":
            return self.send(200, read_hardware_report(self.server.hardware_status))
        if self.path in ASSETS:
            name, mime = ASSETS[self.path]
            return self.send(200, (ROOT / name).read_bytes(), mime)
        self.send(404, {"error": "Unbekannter Pfad."})

    def _require_active_locked(self):
        done = getattr(self.server, "done", None)
        if done is not None and done.is_set():
            raise _SimulatorStopping

    def _replace_project(self, method, data):
        server = self.server
        with server.lock:
            self._require_active_locked()
            _require_cycle(server)
            if getattr(server, "project_read_only", False):
                return 503, {"error": "Projekt ist schreibgeschützt; Speichern ist deaktiviert."}, None
            runtime = server.runtime
            current = project_of(runtime)
            has_graph = "graph" in current
            if method == "set_project":
                matches = _matches_project(data["expected"], current)
                # Replacing a symbolic ST or graphical project with ST requires
                # an explicit symbol list (possibly empty).
                matches = matches and ("graph" in data or "symbols" in data or "symbols" not in current)
                draft = {key: value for key, value in data.items() if key != "expected"}
            else:
                symbols = current.get("symbols", [])
                expected = data["expected"]
                matches = (_matches_project(expected, current) if isinstance(expected, dict)
                           else (not has_graph and not symbols and isinstance(expected, str)
                                 and _normalize_line_endings(expected) == current["program"]))
                draft = {"addresses": current["addresses"], "program": data["program"], "symbols": symbols}
            if not matches:
                return 409, {"error": "Serverprojekt wurde inzwischen geändert."}, None
            if method == "set_program" and has_graph:
                language = current["graph"]["language"]
                raise ValueError(f"{language}-Projekte können nur über /api/project bearbeitet werden.")
            if runtime.mode != "STOP":
                raise ValueError("Projektänderungen sind nur in STOP erlaubt.")
            stop_generation = runtime.stop_generation

        # Prepare the new runtime and the existing recorders outside the scan lock.
        replacement = build_runtime(draft)
        backend = getattr(server, "rust_backend", None)
        if backend is not None:
            replacement.enable_rust_scan(backend)
        candidate = project_of(replacement)
        trace = TraceStore(candidate["addresses"])
        has_events = hasattr(server, "events")
        events = _new_event_store() if has_events else None
        if has_events and events is None:
            return 503, {"error": "Neue Fehlerhistorie konnte nicht angelegt werden; Projekt nicht übernommen."}, None
        with server.lock:
            self._require_active_locked()
            _require_cycle(server)
            if server.runtime.mode != "STOP":
                raise ValueError("Projektänderungen sind nur in STOP erlaubt.")
            # The confirmation only applies to this runtime in this STOP generation.
            if server.runtime is not runtime:
                return 409, {"error": "Serverprojekt wurde inzwischen geändert."}, None
            if runtime.stop_generation != stop_generation:
                return 409, {"error": "STOP-Zustand wurde inzwischen geändert."}, None
            state = runtime.state()
            if candidate == current:
                replacement.restore_retained(runtime.retained_values())
            # Preserve the latest simulated inputs for unchanged stations.
            keep = set(candidate["addresses"])
            for station in state["stations"]:
                if station["address"] in keep:
                    for bit in range(16):
                        if station["inputs"] & (1 << bit):
                            replacement.set_input(station["address"], bit, True)
            try:
                save_project(server.project, replacement)
            except OSError:
                return 503, {"error": "Projekt konnte nicht gespeichert werden."}, None
            server.runtime, server.trace = replacement, trace
            server._broken_trace = None
            if has_events:
                server.events = events
            if getattr(server, "local_alarms", False) is True:
                # Create a new alarm instance only after the project was saved.
                server.alarms = _new_alarm_store()
            state, event_project = self._state_response_locked()
            return 200, state, event_project

    def do_POST(self):
        if not self.local():
            return
        path = self.path.partition("?")[0]
        if path in _SHADOW_PATHS:
            return self._shadow_status()
        if path == _ALARM_ACK_PATH:
            return self._ack_alarm()
        if path == _RECIPE_PATH:
            return self._post_recipe()
        if path in _PREVIEW_ROUTES:
            return self._runner_preview(path)
        routes = {"/api/mode": ("set_mode", ("mode",)),
                  "/api/project": ("set_project", ("addresses", "program", "expected")),
                  "/api/program": ("set_program", ("program", "expected")),
                  "/api/input": ("set_input", ("address", "bit", "value"))}
        library_preview = self.path == "/api/library-preview"
        preview = library_preview or self.path == "/api/bench-preview"
        if not preview and self.path != "/api/validate" and self.path not in routes:
            return self.send(404, {"error": "Unbekannter Pfad."})
        if self.headers.get_content_type() != "application/json":
            return self.send(400 if preview else 415, {"error": "JSON erforderlich."})
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError as exc:
            return self.send(400, {"error": "Ungültige Anfragegröße." if library_preview else str(exc)})
        try:
            # Escaped project drafts, including expected + draft, or an escaped
            # library source plus draft fit under this request limit.
            if not 0 < length <= _MAX_JSON_BYTES:
                return self.send(400 if preview else 413, {"error": "Ungültige Anfragegröße."})
            try:
                self.connection.settimeout(3)
                body = self.rfile.read(length)
            except TimeoutError:
                self.close_connection = True
                return self.send(400, {"error": "Zeitüberschreitung beim Lesen der Anfrage."})
            if len(body) != length:
                raise ValueError("Unvollständige JSON-Anfrage.")
            if preview:
                if library_preview:
                    return self.send(200, _library_preview_request(body))
                data = json.loads(body, object_pairs_hook=_unique_json_object)
                if not isinstance(data, dict) or set(data) not in ({"project"}, {"project", "mapping"}):
                    raise ValueError("Transfervorschau benötigt project und optional mapping.")
                if "mapping" in data:
                    return self.send(200, prepare_transfer(data["project"], data["mapping"]))
                return self.send(200, {"channels": inspect_project(data["project"])})
            if self.path == "/api/validate":
                try:
                    validate_project(parse_project_json(body, graph_diagnostics=True))
                except ValidationError as exc:
                    return self.send(200, {"valid": False, "diagnostics": [exc.diagnostic]})
                return self.send(200, {"valid": True, "diagnostics": []})
            method, keys = routes[self.path]
            data = parse_project_json(body, graph_diagnostics=(method == "set_project"))
            optional = {"set_project": {"symbols", "graph"},
                        "set_input": {"if_current"},
                        "set_mode": {"expected", "run_epoch"}}.get(method, set())
            if not isinstance(data, dict) or set(data) - optional != set(keys):
                raise ValueError("Unerwartete Felder.")
            if method in ("set_program", "set_project"):
                status, state, event_project = self._replace_project(method, data)
            else:
                status, event_project = 200, None
                with self.server.lock:
                    self._require_active_locked()
                    runtime = self.server.runtime
                    if not _cycle_ok(self.server) and not (method == "set_mode" and data["mode"] == "STOP"):
                        raise _CycleTimeout
                    if method == "set_mode":
                        mode = data["mode"]
                        if mode == "RUN":
                            current = project_of(runtime)
                            rust_enabled = getattr(self.server, "rust_backend", None) is not None
                            matches = (_matches_project(data["expected"], current) if "expected" in data
                                       else not rust_enabled and not ({"symbols", "graph"} & current.keys()))
                            if not matches:
                                status, state = 409, {"error": "Serverprojekt wurde inzwischen geändert."}
                            elif ((rust_enabled or getattr(self.server, "local_recipes", False) is True
                                   or getattr(self.server, "_watchdog_epoch_required", False) is True
                                   or "graph" in current or "run_epoch" in data)
                                  and data.get("run_epoch") != self._run_epoch_locked()):
                                status, state = 409, {"error": "RUN-Epoche fehlt oder ist nicht mehr aktuell."}
                        if status == 200:
                            events = getattr(self.server, "events", None)
                            before = runtime.mode if events is not None else None
                            if mode == "RUN":
                                _require_cycle(self.server)
                            runtime.set_mode(mode)
                            if events is not None and runtime.mode != before:
                                try:
                                    events.mode_change(before, runtime.mode)
                                except Exception:
                                    self.server.events = None
                    elif (method == "set_input" and "if_current" in data
                          and not _input_matches(runtime, self._run_epoch_locked(), data)):
                        status, state = 409, {"error": "Simulatorstand oder Eingangswort geändert. Erneut prüfen."}
                    else:
                        getattr(runtime, method)(*(data[k] for k in keys))
                    if status == 200:
                        if getattr(self.server, "local_recipes", False) is True:
                            self.server._recipe_confirmation = None
                        state, event_project = self._state_response_locked()
        except _CycleTimeout:
            return self.send(503, _CYCLE_ERROR)
        except _SimulatorStopping:
            return self.send(503, {"error": "Simulator wird beendet."})
        except (ValueError, TypeError, RecursionError) as exc:
            error = {"error": str(exc)}
            if isinstance(exc, ValidationError) and exc.diagnostic["field"] == "graph":
                error["field"] = "graph"
            return self.send(400, error)
        self._send_state(status, state, event_project)


def _report_modbus(message):
    report_to_stderr(f"Modbus-TCP: {message}")


def _close_modbus_reader(reader):
    if reader is not None:
        try:
            reader.close()
        except Exception:
            _report_modbus("Adapter konnte nicht sauber beendet werden.")


def _station_callbacks(server, stopping, copy_words, *, batch=False, handoff=False):
    """Bind each one-shot sample to its Runtime, mode and STOP generation."""
    sample = None

    def snapshot():
        nonlocal sample
        sample = None
        lock = server.lock
        if stopping() or not lock.acquire(blocking=False):
            return None
        try:
            if not server._ready.is_set() or stopping():
                return None
            runtime = getattr(server, "runtime", None)
            if runtime is None:
                return None
            if not _cycle_ok(server):
                return None
            stamp = (runtime, runtime.mode, runtime.stop_generation, _cycle_stamp(server))
            words = copy_words(runtime)
            if words is None or stopping() or not _cycle_ok(server) or not _recent_cycle(server, stamp[3]):
                return None
            sample = stamp
            return words
        finally:
            lock.release()

    def matches(stamp, slack_seconds=None):
        lock = server.lock
        if not lock.acquire(blocking=False):
            return False
        try:
            runtime, mode, generation, captured = stamp
            if (not server._ready.is_set() or stopping() or not _cycle_ok(server)
                    or not _recent_cycle(server, captured)):
                return False
            if slack_seconds is not None:
                # Die Zeitabfrage für MQTT oder FC04 kann eine Taktgrenze überqueren.
                # Die beiden Watchdog-Lesungen umschließen sie. Konservativ
                # das ganze Intervall gegen die verbleibende Reserve rechnen.
                watch = getattr(server, "watch", None)
                before = watch.seen if watch is not None else 0
                slack = slack_seconds()
                if not _cycle_ok(server) or not _recent_cycle(server, captured):
                    return False
                elapsed = (watch.seen - before) / 1e9 if watch is not None else 0
                if not (slack >= elapsed) or stopping() or not server._ready.is_set():
                    return False
            return (server.runtime is runtime and runtime.mode == mode
                    and runtime.stop_generation == generation)
        finally:
            lock.release()

    def current():
        nonlocal sample
        # Consume the identity even on contention; this sample is never retried.
        stamp, sample = sample, None
        if stamp is None or not matches(stamp):
            return False
        if handoff:
            # MQTT/FC04: auch bei Fristfehler oder belegter Sperre nur ein Versuch.
            def release(*, slack_seconds):
                nonlocal stamp
                saved, stamp = stamp, None
                return saved is not None and callable(slack_seconds) and matches(saved, slack_seconds)

            return release
        if not batch:
            return True

        # A batch spans several SDK calls. Bind the guard to *this* copy,
        # not to a later snapshot from the same adapter.
        def recheck():
            nonlocal stamp
            if stamp is None or not matches(stamp):
                stamp = None
                return False
            return True

        return recheck

    return snapshot, current


def _word_callbacks(server, stations, stopping, *, handoff=False):
    """Separate one-shot bindings for the Modbus and MQTT workers."""
    return _station_callbacks(server, stopping, lambda runtime: tuple(
        row for row in runtime.station_words() if row[0] in stations), handoff=handoff)


def _opcua_callbacks(server, stations, stopping):
    def copy_words(runtime):
        # Reject inconsistent rows before projecting onto the allowlist.
        rows = runtime.station_words()
        if type(rows) is not tuple:
            return None
        selected = []
        seen = set()
        for row in rows:
            if type(row) is not tuple or len(row) != 3:
                return None
            address, inputs, outputs = row
            if (type(address) is not int or not 0 <= address <= 125 or address == 2
                    or address in seen or type(inputs) is not int or not 0 <= inputs <= 65535
                    or type(outputs) is not int or not 0 <= outputs <= 65535):
                return None
            seen.add(address)
            if address in stations:
                selected.append(row)
        return tuple(selected)

    return _station_callbacks(server, stopping, copy_words, batch=True)


def _report_mqtt(message):
    report_to_stderr(f"MQTT: {message}")


def _close_mqtt_publisher(publisher):
    if publisher is not None:
        try:
            publisher.close()
        except Exception:
            _report_mqtt("Adapter konnte nicht sauber beendet werden.")


def _report_opcua(message):
    report_to_stderr(f"OPC UA: {message}")


def _close_opcua_reader(reader):
    if reader is not None:
        try:
            reader.close()
        except Exception:
            _report_opcua("Adapter konnte nicht sauber beendet werden.")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, epilog=(
        "Pro Projektpfad nur einen Simulator betreiben und das Sperrverzeichnis "
        "<Projektdatei>.retain.lock im Betrieb nicht entfernen. Für einen gewollten "
        "Kaltstart bei beendetem Simulator <Projektdatei>.retain.json manuell umbenennen. "
        "Keine Retain-Garantie bei Stromausfall oder hartem Abbruch. "
        "Modbus-TCP ist standardmäßig aus und erfordert --local-modbus-port und mindestens "
        "ein --modbus-station. FC04 liest nullbasiert IW bei 2*Adresse und Soll-QW "
        "bei 2*Adresse+1 (0 in STOP, keine physische Rückmeldung). "
        "Die Freigabe ist statisch: Auch nach Projektersatz werden nur freigegebene, "
        "aktuell konfigurierte Adressen ausgegeben; fehlende Stationen bleiben Registerlücken. "
        "MQTT ist standardmäßig aus und erfordert --local-mqtt-port und mindestens ein "
        "--mqtt-station. Nur für einen separat vertrauenswürdig konfigurierten, rein lokalen "
        "Testbroker ohne Bridges (Klartext, keine Zugangsdaten). MQTT veröffentlicht nur die "
        "aktuell konfigurierten Adressen der separaten statischen MQTT-Freigabe, auch nach "
        "Projektersatz; ohne Treffer ist die Stationsliste leer. Die letzte Prüfung vor dem "
        "Senden ist nicht atomar mit Projektersatz oder Beenden. Der Simulator kontrolliert "
        "weder Brokerzugriff noch Weiterleitung und bestätigt keine Zustellung. "
        "OPC UA ist standardmäßig aus und erfordert --local-opcua-port, mindestens ein "
        "--opcua-station und separat bereitgestelltes asyncua 3.0.1. Endpoint: "
        "opc.tcp://127.0.0.1:<port>/sentinel/. Nur für ein anonymes lokales Leselabor ohne "
        "Verschlüsselung oder Rollenabnahme. IW und Soll-QW (0 in STOP, keine physische "
        "Rückmeldung) haben eine separate statische Freigabe. Getrennte Lesezugriffe auf "
        "mehrere Knoten ergeben kein garantiert gemeinsames Abbild. Keine bestätigte "
        "Interoperabilität oder Zertifizierung. Beim Beenden wartet der Join höchstens "
        "0,5 s auf den OPC-UA-Worker, ohne vollständiges Aufräumen zu garantieren."
    ))
    parser.add_argument("--bind", action="append", help="Konkrete Heimnetz-IP oder Loopback (Standard: 127.0.0.1)")
    parser.add_argument("--project", type=Path, default=ROOT.parent / "data/project.json")
    parser.add_argument("--hardware-status", type=Path, default=ROOT.parent / "data/hardware.json")
    shadow = parser.add_mutually_exclusive_group()
    shadow.add_argument("--local-shadow-status", action="append", nargs=2, metavar=("FD", "PROFIL"),
                        help="Passiver Mischprofil-Vergleich aus anonymer Standpipe, nur mit --bind 127.0.0.1")
    shadow.add_argument("--local-shadow-revision", action="append", nargs=4,
                        metavar=("FD", "SPRACHE", "SHA256", "ORIGINAL"),
                        help="Revisionsstand aus Standpipe V2 gegen Original und Sollhash, nur mit --bind 127.0.0.1")
    parser.add_argument("--rust-scan", action="store_true",
                        help="Lokal gebauten Rust-Kern für größere BOOL-, KOP-, FUP-, Analog- und PID-Programme nutzen")
    parser.add_argument("--rust-trace", action="store_true",
                        help="JSON der Simulator-Signalaufzeichnung in Rust bilden")
    parser.add_argument("--rust-kop-flow", action="store_true",
                        help="KOP-Stromfluss ab 128 Kontakten im Simulator-Status mit Rust als JSON ausgeben")
    parser.add_argument("--local-alarms", action="store_true", help="Alarmanzeige nur auf 127.0.0.1 freischalten")
    parser.add_argument("--local-recipes", action="store_true", help="Rezeptübernahme nur auf 127.0.0.1 freischalten")
    parser.add_argument("--local-modbus-port", type=int, metavar="PORT",
                        help="Lesendes Modbus-TCP nur auf 127.0.0.1 (1024–65535; nicht der Web-Port)")
    parser.add_argument("--rust-modbus", action="store_true",
                        help="Für den explizit freigegebenen Modbus-Leseadapter den lokalen Rust-Codec nutzen")
    parser.add_argument("--modbus-station", type=int, action="append", metavar="ADRESSE",
                        help="Stationsadresse statisch freigeben (0–125 außer 2; wiederholbar)")
    parser.add_argument("--local-mqtt-port", type=int, metavar="PORT",
                        help="MQTT-Testbroker auf 127.0.0.1 (1024–65535; nicht der Web- oder Modbus-Port)")
    parser.add_argument("--rust-mqtt", action="store_true",
                        help="Für den explizit freigegebenen MQTT-Publisher das PUBLISH-Paket in Rust bilden")
    parser.add_argument("--mqtt-station", type=int, action="append", metavar="ADRESSE",
                        help="Stationsadresse separat für MQTT freigeben (0–125 außer 2; wiederholbar)")
    parser.add_argument("--local-opcua-port", type=int, metavar="PORT",
                        help="Lesendes OPC UA nur auf 127.0.0.1 (1024–65535; eigener Port)")
    parser.add_argument("--opcua-station", type=int, action="append", metavar="ADRESSE",
                        help="Stationsadresse separat für OPC UA freigeben (0–125 außer 2; wiederholbar)")
    argv = list(sys.argv[1:] if argv is None else argv)
    args = parser.parse_args(argv)
    shadow_options = args.local_shadow_status or args.local_shadow_revision
    shadow_revision = None
    if shadow_options is not None:
        option = "--local-shadow-revision" if args.local_shadow_revision else "--local-shadow-status"
        if (len(shadow_options) != 1 or option not in argv or args.bind != ["127.0.0.1"]
                or not any(arg in ("--bind", "--bind=127.0.0.1") for arg in argv)):
            parser.error(f"{option} genau einmal und nur mit explizitem --bind 127.0.0.1.")
        if args.local_shadow_revision:
            descriptor, language, expected, reference = shadow_options[0]
            if language not in ("V2", "KOP", "FUP") or not re.fullmatch("[0-9a-f]{64}", expected):
                parser.error("V2, KOP oder FUP und Sollhash mit 64 kleinen Hexzeichen erforderlich.")
            shadow_revision = language, expected
        else:
            descriptor, reference = shadow_options[0]
        if not re.fullmatch("[1-9][0-9]{0,9}", descriptor) or not 3 <= int(descriptor) <= 0x7fffffff:
            parser.error("Eigener Stand-Lesedeskriptor ab 3 erforderlich.")
    args.bind = args.bind[-1] if args.bind else None  # Sonst wie bisher: letzte Angabe zählt.
    if args.local_recipes and args.bind != "127.0.0.1":
        parser.error("--local-recipes erfordert ein explizites --bind 127.0.0.1.")
    bind = "127.0.0.1" if args.bind is None else args.bind
    if args.local_alarms and bind != "127.0.0.1":
        parser.error("--local-alarms erfordert --bind 127.0.0.1.")
    modbus_port = args.local_modbus_port
    selected_stations = args.modbus_station or ()
    modbus_stations = frozenset(selected_stations)
    if args.rust_modbus and modbus_port is None:
        parser.error("--rust-modbus erfordert --local-modbus-port und --modbus-station.")
    if (modbus_port is not None) != bool(selected_stations):
        parser.error("--local-modbus-port und mindestens ein --modbus-station sind gemeinsam erforderlich.")
    if modbus_port is not None:
        if not 1024 <= modbus_port <= 65535:
            parser.error("--local-modbus-port muss zwischen 1024 und 65535 liegen.")
        if bind != "127.0.0.1":
            parser.error("--local-modbus-port ist nur bei Simulator-Bind 127.0.0.1 zulässig.")
        if modbus_port == _WEB_PORT:
            parser.error("--local-modbus-port darf nicht dem Web-Port entsprechen.")
        if any(not 0 <= address <= 125 or address == 2 for address in modbus_stations):
            parser.error("--modbus-station muss zwischen 0 und 125 liegen (außer 2).")
        if len(modbus_stations) != len(selected_stations):
            parser.error("--modbus-station darf dieselbe Adresse nicht mehrfach freigeben.")
    mqtt_port = args.local_mqtt_port
    selected_mqtt_stations = args.mqtt_station or ()
    mqtt_stations = frozenset(selected_mqtt_stations)
    if args.rust_mqtt and mqtt_port is None:
        parser.error("--rust-mqtt erfordert --local-mqtt-port und --mqtt-station.")
    if (mqtt_port is not None) != bool(selected_mqtt_stations):
        parser.error("--local-mqtt-port und mindestens ein --mqtt-station sind gemeinsam erforderlich.")
    if mqtt_port is not None:
        if not 1024 <= mqtt_port <= 65535:
            parser.error("--local-mqtt-port muss zwischen 1024 und 65535 liegen.")
        if bind != "127.0.0.1":
            parser.error("--local-mqtt-port ist nur bei Simulator-Bind 127.0.0.1 zulässig.")
        if mqtt_port in (_WEB_PORT, modbus_port):
            parser.error("--local-mqtt-port darf nicht dem Web- oder Modbus-Port entsprechen.")
        if any(not 0 <= address <= 125 or address == 2 for address in mqtt_stations):
            parser.error("--mqtt-station muss zwischen 0 und 125 liegen (außer 2).")
        if len(mqtt_stations) != len(selected_mqtt_stations):
            parser.error("--mqtt-station darf dieselbe Adresse nicht mehrfach freigeben.")
    opcua_port = args.local_opcua_port
    selected_opcua_stations = args.opcua_station or ()
    opcua_stations = frozenset(selected_opcua_stations)
    if (opcua_port is not None) != bool(selected_opcua_stations):
        parser.error("--local-opcua-port und mindestens ein --opcua-station sind gemeinsam erforderlich.")
    if opcua_port is not None:
        if not 1024 <= opcua_port <= 65535:
            parser.error("--local-opcua-port muss zwischen 1024 und 65535 liegen.")
        if bind != "127.0.0.1":
            parser.error("--local-opcua-port ist nur bei Simulator-Bind 127.0.0.1 zulässig.")
        if opcua_port in (_WEB_PORT, modbus_port, mqtt_port):
            parser.error("--local-opcua-port darf nicht dem Web-, Modbus- oder MQTT-Port entsprechen.")
        if any(not 0 <= address <= 125 or address == 2 for address in opcua_stations):
            parser.error("--opcua-station muss zwischen 0 und 125 liegen (außer 2).")
        if len(opcua_stations) != len(selected_opcua_stations):
            parser.error("--opcua-station darf dieselbe Adresse nicht mehrfach freigeben.")
    stopping = False

    codec = modbus_reply
    if args.rust_modbus:
        try:
            from sentinel.native.rust_modbus import RustModbus
            codec = RustModbus()
        except (ImportError, ValueError) as exc:
            parser.exit(1, f"SENTINEL Simulator: Modbus-Codec nicht geladen: {exc}\n")

    mqtt_encode = telemetry_packet
    if args.rust_mqtt:
        try:
            from sentinel.native.rust_mqtt import RustMqtt
            mqtt_encode = RustMqtt()
        except (ImportError, ValueError) as exc:
            parser.exit(1, f"SENTINEL Simulator: MQTT-Codec nicht geladen: {exc}\n")

    trace_encoder = None
    if args.rust_trace:
        try:
            from sentinel.native.rust_trace import RustTrace
            trace_encoder = RustTrace()
        except (ImportError, ValueError) as exc:
            parser.exit(1, f"SENTINEL Simulator: Trace-Codec nicht geladen: {exc}\n")

    kop_encoder = None
    if args.rust_kop_flow:
        try:
            from sentinel.native.rust_kop_flow import RustKopFlow
            kop_encoder = RustKopFlow()
        except (ImportError, ValueError) as exc:
            parser.exit(1, f"SENTINEL Simulator: KOP-Encoder nicht geladen: {exc}\n")

    rust_backend = None
    if args.rust_scan:
        try:
            from sentinel.native.rust_scan import RustScan
            rust_backend = RustScan()
        except (ImportError, ValueError) as exc:
            parser.exit(1, f"SENTINEL Simulator: Rust-Kern nicht geladen: {exc}\n")

    def request_stop(_signum, _frame):
        nonlocal stopping
        # No locks or shutdown calls in a signal handler. The main loop exits
        # on its own, including when a signal arrives during start or close.
        stopping = True

    previous = {}
    channel = None
    try:
        if shadow_options is not None:
            try:
                from shadow_status import EngineeringChannel
                channel = EngineeringChannel(int(descriptor), Path(reference), lambda: stopping,
                                             revision=shadow_revision)
            except (ImportError, OSError, ValueError, RecursionError):
                kind = "lokale Originalrevision" if shadow_revision else "lokales Vergleichsprofil"
                parser.exit(1, f"SENTINEL Simulator: Standpipe oder {kind} ungültig.\n")
        for sig in (signal.SIGTERM, signal.SIGINT):
            previous[sig] = signal.signal(sig, request_stop)
        with Simulator(bind=bind, project=args.project, hardware_status=args.hardware_status,
                       local_alarms=args.local_alarms, local_recipes=args.local_recipes,
                       rust_backend=rust_backend, trace_encoder=trace_encoder,
                       kop_encoder=kop_encoder) as server:
            if channel is not None:
                server.shadow_channel = channel
                if channel.revision_mode:
                    print("Passiver Revisionsvergleich lokal freigeschaltet.", flush=True)
                else:
                    print("Passiver Mischprofil-Standvergleich lokal freigeschaltet.", flush=True)
            print(f"SENTINEL Simulator: http://{server.server_address[0]}:{server.server_port}", flush=True)
            if rust_backend is not None:
                print("Rust-Kern geladen · automatische Auswahl für BOOL, KOP, FUP, Analog und PID.", flush=True)
            if server.project_read_only:
                print("Projekt schreibgeschützt: Projektspeicherung und RETAIN sind deaktiviert.", flush=True)
            server.timeout = 0.25

            def adapters_stopping():
                return stopping or server.done.is_set()

            reader = publisher = opcua_reader = None
            try:
                if modbus_port is not None and not adapters_stopping():
                    try:
                        # Nur die Freigabe bleibt fest, nicht die beim Start aktive Runtime.
                        snapshot, current = _word_callbacks(
                            server, modbus_stations, adapters_stopping, handoff=True)
                        reader = ModbusReader(modbus_port, snapshot, current=current,
                                              stopping=adapters_stopping, codec=codec)
                        if not adapters_stopping():
                            reader.start()
                    except Exception:
                        _close_modbus_reader(reader)
                        reader = None
                        _report_modbus("Adapter konnte nicht gestartet werden; der Websimulator läuft weiter.")
                if mqtt_port is not None and not adapters_stopping():
                    try:
                        mqtt_snapshot, mqtt_current = _word_callbacks(
                            server, mqtt_stations, adapters_stopping, handoff=True)
                        publisher = MqttPublisher(mqtt_port, mqtt_stations, mqtt_snapshot,
                                                  current=mqtt_current, stopping=adapters_stopping,
                                                  report=_report_mqtt, encode=mqtt_encode)
                        if not adapters_stopping():
                            publisher.start()
                    except Exception:
                        _close_mqtt_publisher(publisher)
                        publisher = None
                        _report_mqtt("Adapter konnte nicht gestartet werden; der Websimulator läuft weiter.")
                if opcua_port is not None and server._ready.is_set() and not adapters_stopping():
                    try:
                        opcua_snapshot, opcua_current = _opcua_callbacks(server, opcua_stations, adapters_stopping)
                        opcua_reader = OpcUaReader(opcua_port, opcua_stations, opcua_snapshot,
                                                   current=opcua_current, stopping=adapters_stopping)
                        if not adapters_stopping():
                            opcua_reader.start()
                    except Exception:
                        _close_opcua_reader(opcua_reader)
                        opcua_reader = None
                        _report_opcua("Adapter konnte nicht gestartet werden; der Websimulator läuft weiter.")
                done = getattr(server, "done", None)
                while not (done is not None and done.is_set()) and not stopping:
                    server.handle_request()
                    server.check_cycle()
            finally:
                # Auch ein Fehler der Webschleife beendet alle Freigaben,
                # bevor der erste Adapter auf seine Beendigung wartet.
                stopping = True
                try:
                    _close_opcua_reader(opcua_reader)
                finally:
                    try:
                        _close_mqtt_publisher(publisher)
                    finally:
                        _close_modbus_reader(reader)
    except (RetainError, _CycleTimeout) as exc:
        parser.exit(1, f"SENTINEL Simulator: {exc}\n")
    finally:
        try:
            if channel is not None:
                channel.close()
        finally:
            for sig, handler in previous.items():
                signal.signal(sig, handler)


if __name__ == "__main__":
    main()
