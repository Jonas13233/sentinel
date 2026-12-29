"""Offline-Regressionen für V1-Vorschau, flüchtige Übernahme und separaten Start."""

import hashlib
import io
import json
import unittest
from concurrent.futures import Future
from contextlib import contextmanager
from email.message import Message
from threading import Event, Thread, current_thread
from types import SimpleNamespace
from unittest.mock import Mock, patch

import live_service as live
from sentinel.services.live_access import Principal
from runtime import _BenchScan


SOURCE = "(* Prüfstand *)\nS2.Q0 := S3.I0 XOR S3.I1;\n"
LF_SHA = hashlib.sha256(("sentinel-bench-st-v1\n" + SOURCE).encode("utf-8")).hexdigest()
STATIONS = {2: 0x17, 3: 0x15}
PREVIEW = "/api/live/install-preview"
INSTALL = "/api/live/install"
START = "/api/live/program"
RESET = "/api/live/reset"
LIVE = "/api/live"
LONG_POLL = "/api/live/wait?after=0"
HOST = "sentinel.test:8443"
ORIGIN = "https://" + HOST
LEAD = Principal("Test", "Leitung")
OTHER_LEAD = Principal("Test-Zwei", "Leitung")
ACCESS = {"name": "Test", "role": "Leitung", "can_program": True, "can_reset": True}
ID = "0" * 32
GET = object()
TIMEOUT = 3  # Nur Synchronisation von Testaktionen, kein Bench-/Wire-Thread.


def project(source=SOURCE):
    return {"version": 1, "addresses": [2, 3], "program": source}


def install_body(ticket, expected_id=None, source=SOURCE, confirmed=True):
    return {"project": project(source), "expected_id": expected_id, "ticket": ticket,
            "confirmed": confirmed}


def start_body(ticket, installed_id=ID, source=SOURCE, confirmed=True):
    return {"installed_id": installed_id, "source": source, "ticket": ticket, "confirmed": confirmed}


class MemoryHandler(live.LiveHandler):
    """Echte Handlerlogik mit BytesIO und synthetischer Principal-Auflösung."""

    def __init__(self, bench, path, data=GET, *, raw=None, principals=(LEAD, LEAD), headers=None):
        self.server = SimpleNamespace(bench=bench, server_address=("sentinel.test", 8443))
        self.path = path
        self._principal = Mock(side_effect=principals)
        self.connection = SimpleNamespace(settimeout=Mock())
        fields = {"Host": HOST, "Origin": ORIGIN}
        self.command = "GET" if data is GET and raw is None else "POST"
        if self.command == "POST":
            body = json.dumps(data).encode("utf-8") if raw is None else raw
            self.reader = io.BytesIO(body)
            self.rfile = Mock(wraps=self.reader, spec=io.BytesIO)
            fields.update({"Content-Type": "application/json", "Content-Length": str(len(body))})
        fields.update(headers or {})
        self.headers = Message()
        for key, value in fields.items():
            if value is not None:
                self.headers[key] = value

    def send(self):
        getattr(self, "do_" + self.command)()
        return self

    def reply(self, status, value, mime="application/json"):
        self.status, self.body = status, value


@contextmanager
def background(name, action):
    result = Future()

    def invoke():
        try:
            result.set_result(action())
        except BaseException as exc:
            result.set_exception(exc)

    thread = Thread(name=name, target=invoke, daemon=True)
    thread.start()
    try:
        yield result
    finally:
        thread.join(TIMEOUT)
        if thread.is_alive():
            raise AssertionError(f"Testaktion {name} blieb blockiert.")


def wait(event):
    if not event.wait(TIMEOUT):
        raise AssertionError("Testbarriere nicht erreicht.")


class InstallTests(unittest.TestCase):
    def setUp(self):
        self.clock = SimpleNamespace(now=64.0)
        clock = patch.object(live, "time", SimpleNamespace(monotonic=lambda: self.clock.now, time=lambda: 1))
        clock.start()
        self.addCleanup(clock.stop)
        self.bench = self.make_bench()

    def make_bench(self):
        factory = Mock(side_effect=AssertionError("Kein Wire-Zugriff im Installationstest."))
        pump = Mock(spec=Thread)
        with patch.object(live.threading, "Thread", return_value=pump):
            bench = live.Bench(factory)
        self.addCleanup(factory.assert_not_called)
        self.diagnose(bench)
        return bench

    def diagnose(self, bench):
        with bench.lock:
            bench.expires = self.clock.now + 30
            bench.scanned_at = 1
            bench.scan_error = None
            bench.stations = dict(STATIONS)

    def ticket(self):
        return self.bench.state()["ticket"]

    def install(self, source=SOURCE):
        expected = self.bench.state()["installed"]
        return self.bench.install(project(source), expected["id"] if expected else None, self.ticket(), True)

    def request(self, path, data=GET, **kwargs):
        return MemoryHandler(self.bench, path, data, **kwargs).send()

    def http_ticket(self, principal=LEAD, *, path=LIVE):
        expected_calls = 2 if path == LONG_POLL else 1
        response = self.request(path, principals=(principal,) * expected_calls)
        self.assertEqual(response.status, 200)
        self.assertEqual(response._principal.call_count, expected_calls)
        return response.body["ticket"]

    def assert_other_lead_ticket_conflict(self, path, body):
        before = self.snapshot()
        # OTHER_LEAD wird bei beiden Prüfungen des POSTs aufgelöst. Nur das Ticket stammt von LEAD.
        result = self.request(path, body, principals=(OTHER_LEAD,) * 2)
        self.assertEqual(result.status, 409)
        self.assertEqual(self.snapshot(), before)
        # Die HTTP-Route darf auch für OTHER_LEAD nicht auf das interne Roh-Ticket zurückfallen.
        raw = self.request(path, {**body, "ticket": before[0]["ticket"]}, principals=(OTHER_LEAD,) * 2)
        self.assertEqual(raw.status, 409)
        self.assertEqual(self.snapshot(), before)

    def snapshot(self):
        b = self.bench
        return (b.state(), b.pending, b.program_run, b.last_program, b.cancel.is_set(),
                b.expires, b.next_scan, b.last_bits)

    def test_preview_is_pure_and_uses_bit_order_and_canonical_utf8_identity(self):
        before = self.snapshot()
        with patch.object(live, "_BenchScan", side_effect=AssertionError("Vorschau darf keinen Scan anlegen.")):
            for source in (SOURCE, SOURCE.replace("\n", "\r\n"), SOURCE.replace("\n", "\r")):
                with self.subTest(source=source):
                    result = live.preview_install(project(source))
                    self.assertEqual(result, {"sha256": LF_SHA, "outputs": [False, True, True, False]})
                    self.assertTrue(all(type(bit) is bool for bit in result["outputs"]))
            for source, outputs in (("S2.Q0 := S3.I0 AND NOT S3.I1;", [False, True, False, False]),
                                    ("S2.Q0 := S3.I1;", [False, False, True, True]),
                                    ("S2.Q0 := TRUE;", [True] * 4)):
                self.assertEqual(live.preview_install(project(source))["outputs"], outputs)
        self.assertEqual(self.snapshot(), before)

    def test_exact_v1_profile_and_source_bounds_apply_again_at_install(self):
        first = self.install()
        before = self.snapshot()
        bad = [None, [], {}, {"version": 1, "addresses": [2, 3]},
               *({**project(), key: value} for key, value in (
                   ("version", True), ("version", 1.0), ("version", "1"),
                   *(("version", version) for version in range(2, 6)),
                   ("master", 0), ("symbols", []), ("graph", {}), ("mapping", {}),
                   ("addresses", (2, 3)), ("addresses", [2.0, 3]), ("addresses", [2, 3.0]),
                   ("addresses", [True, 3]), ("addresses", [3, 2]), ("addresses", [2, 2]),
                   ("addresses", [1, 2, 3]), ("addresses", [2, 4]), ("program", False),
               )),
               *(project(source) for source in (
                   "", "S3.Q0 := TRUE;", "S2.Q1 := TRUE;", "S2.Q0 := S2.I0;",
                   "S2.Q0 := S3.I2;", "S2.Q0 := S3.I0; S2.Q0 := S3.I1;",
                   "(* \ud800 *)\n" + SOURCE, SOURCE.ljust(4097),
               ))]
        for candidate in bad:
            with self.subTest(candidate=repr(candidate)[:120]):
                with self.assertRaises(ValueError):
                    live.preview_install(candidate)
                with self.assertRaises(ValueError):
                    self.bench.install(candidate, first["id"], self.ticket(), True)
                self.assertEqual(self.snapshot(), before)
        # Die Grenze bezieht sich auf Zeichen, nicht UTF-8-Bytes.
        exact = SOURCE + "(*" + "ä" * (4096 - len(SOURCE) - 4) + "*)"
        self.assertEqual(len(exact), 4096)
        preview = live.preview_install(project(exact))
        self.assertEqual(self.install(exact)["sha256"], preview["sha256"])

    def test_install_changes_only_ram_identity_and_ticket_even_for_identical_project(self):
        b = self.bench
        b.record(.02, 4.0, (True, False, False, False), .025, .04)
        b.cancel.set()  # Ein früheres Abbruchsignal darf nicht stillschweigend gelöscht werden.
        status, *internals = self.snapshot()
        self.assertIsNone(status["installed"])
        old_ticket = status["ticket"]
        with patch.object(live, "_BenchScan", side_effect=AssertionError("Übernahme darf keinen Scan anlegen.")):
            first = self.install(SOURCE.replace("\n", "\r\n"))
            self.assertEqual(set(first), {"id", "sha256"})
            self.assertRegex(first["id"], r"\A[0-9a-f]{32}\Z")
            self.assertEqual(first["sha256"], LF_SHA)
            self.assertNotEqual(self.ticket(), old_ticket)
            ticket_for_first = self.ticket()
            second = self.install()
        self.assertEqual(second["sha256"], first["sha256"])
        self.assertNotEqual(second["id"], first["id"])
        self.assertNotEqual(self.ticket(), ticket_for_first)
        current, *current_internals = self.snapshot()
        self.assertEqual(current["installed"], second)
        for ignored in ("installed", "ticket", "message"):
            del current[ignored], status[ignored]
        self.assertEqual(current, status)
        self.assertEqual(current_internals, internals)
        with self.assertRaises(RuntimeError):
            b.start_installed(second["id"], SOURCE, ticket_for_first, True)
        with self.assertRaises(RuntimeError):
            b.start_installed(first["id"], SOURCE, self.ticket(), True)
        second["sha256"] = "mutated"
        self.assertEqual(b.state()["installed"]["sha256"], LF_SHA)
        self.assertIsNone(self.make_bench().state()["installed"])

    def test_install_rejects_confirmation_compare_and_all_readiness_failures_atomically(self):
        first = self.install()
        ticket = self.ticket()
        b = self.bench
        before = self.snapshot()
        for confirmed in (False, None, 1, "true"):
            with self.subTest(confirmed=confirmed), self.assertRaises(ValueError):
                b.install(project(), first["id"], ticket, confirmed)
        for expected, supplied in ((None, ticket), (ID, ticket), (first["id"], "stale")):
            with self.subTest(expected=expected, supplied=supplied), self.assertRaises(RuntimeError):
                b.install(project(), expected, supplied, True)
        self.assertEqual(self.snapshot(), before)
        faults = ({"busy": "scan"}, {"busy": "reset"}, {"lockout": True}, {"closed": True},
                  {"expires": self.clock.now}, {"scan_error": "Fehler"}, {"stations": {2: 23}},
                  {"stations": {2: 21, 3: 23}}, {"stations": {**STATIONS, 4: 21}})
        for fault in faults:
            with self.subTest(fault=fault), patch.multiple(b, **fault):
                before = self.snapshot()
                with self.assertRaises(RuntimeError):
                    b.install(project(), first["id"], ticket, True)
                with self.assertRaises(RuntimeError):
                    b.start_installed(first["id"], SOURCE, ticket, True)
                self.assertEqual(self.snapshot(), before)
        b.start_installed(first["id"], SOURCE, ticket, True)
        active = self.snapshot()
        with self.assertRaises(RuntimeError):
            b.install(project(), first["id"], self.ticket(), True)
        self.assertEqual(self.snapshot(), active)

    def test_start_reuses_compiled_installation_but_creates_a_fresh_scan_and_run_each_time(self):
        b = self.bench
        with patch.object(live, "compile_bench_program", wraps=live.compile_bench_program) as compile_st:
            installed = self.install(SOURCE.replace("\n", "\r\n"))
        compile_st.assert_called_once()
        before = self.snapshot()
        no_compile = patch.object(live, "compile_bench_program", side_effect=AssertionError("Start kompiliert."))
        with no_compile, patch.object(live, "_BenchScan", wraps=_BenchScan) as scan:
            for source in (" " + SOURCE, SOURCE.replace("XOR", "xor"), SOURCE.replace("ü", "u\u0308")):
                with self.subTest(source=source), self.assertRaises(RuntimeError):
                    b.start_installed(installed["id"], source, self.ticket(), True)
            with self.assertRaises(ValueError):
                b.start_installed(installed["id"], SOURCE, self.ticket(), False)
            self.assertEqual(self.snapshot(), before)
            scan.assert_not_called()
            runs = []
            for i, source in enumerate((SOURCE, SOURCE.replace("\n", "\r"))):
                self.assertIsNone(b.state()["program_status"]["current"])
                operator = Principal("Test", "Bedienung")
                result = self.request(START, start_body(self.http_ticket(operator), installed["id"], source),
                                      principals=(operator,) * 2)
                self.assertEqual((result.status, result.body), (202, {"accepted": True}))
                run = b.program_run
                runs.append(run)
                self.assertEqual(run._scan._runtime.mode, "STOP")
                checking = b.state()["program_status"]
                self.assertEqual(checking["phase"], "checking")
                self.assertIsNone(checking["current"])
                candidate = checking["candidate"]
                self.assertNotEqual(candidate["id"], installed["id"])
                self.assertEqual(candidate["sha256"], installed["sha256"])
                self.assertEqual([b.pending(sample) for sample in range(4)], [False, True, True, False])
                self.assertIsNone(b.state()["program_status"]["current"])
                b.record(.02, None, (False, False, False, False), .025, .04,
                         run=run, acknowledged_at=self.clock.now)
                state = b.state()
                for path in ("/api/live", f"/api/live/wait?after={state['edge_revision'] - 1}"):
                    response = self.request(path)
                    self.assertEqual(response.status, 200)
                    self.assertEqual(response.body["installed"], installed)
                    self.assertEqual(response.body["program_status"]["current"], candidate)
                    self.assertEqual(response.body["access"], ACCESS)
                    self.assertNotIn("Prüfstand *)", json.dumps(response.body, ensure_ascii=False))
                if i == 0:
                    b.stop()
                    b._finish_program(run)
                    # Die Abarbeitung des gestoppten Auftrags und die Folgediagnose simulieren.
                    with b.lock, b._control:
                        b.pending = b.program_run = None
                        b.busy = "idle"
                    self.diagnose(b)
            self.assertEqual(scan.call_count, 2)
            self.assertIs(scan.call_args_list[0].args[0], scan.call_args_list[1].args[0])
        self.assertIsNot(runs[0], runs[1])
        self.assertIsNot(runs[0]._scan, runs[1]._scan)
        self.assertNotEqual(runs[0].identity["id"], runs[1].identity["id"])

    def test_compile_is_outside_locks_and_stop_invalidates_late_installation(self):
        b = self.bench
        first = self.install()
        ticket = self.ticket()
        compiling, resume = Event(), Event()
        original = live.compile_bench_program

        def compile_st(source):
            compiling.set()
            wait(resume)
            return original(source)

        with patch.object(live, "compile_bench_program", side_effect=compile_st):
            with background("install", lambda: b.install(project(), first["id"], ticket, True)) as install:
                try:
                    wait(compiling)
                    with background("stop", b.stop) as stop:
                        self.assertIs(stop.result(timeout=TIMEOUT), False)
                    after_stop = self.snapshot()
                    self.assertNotEqual(self.ticket(), ticket)
                finally:
                    resume.set()
                with self.assertRaises(RuntimeError):
                    install.result(timeout=TIMEOUT)
        self.assertEqual(self.snapshot(), after_stop)
        self.assertEqual(b.state()["installed"], first)

    def test_stop_and_close_win_at_control_gate_even_before_ticket_can_change(self):
        for action in ("stop", "close"):
            for operation in ("install", "start"):
                with self.subTest(action=action, operation=operation):
                    self.bench = b = self.make_bench()
                    installed = self.install()
                    ticket = self.ticket()
                    at_control, resume, interrupted = Event(), Event(), Event()
                    original = b._control

                    class ControlBarrier:
                        def __enter__(self):
                            if current_thread().name == "candidate" and not at_control.is_set():
                                at_control.set()
                                wait(resume)
                            return original.__enter__()

                        def __exit__(self, *exc):
                            original.__exit__(*exc)
                            if current_thread().name == "interrupt":
                                interrupted.set()

                    def candidate():
                        if operation == "install":
                            return b.install(project("S2.Q0 := TRUE;"), installed["id"], ticket, True)
                        return b.start_installed(installed["id"], SOURCE, ticket, True)

                    def interrupt():
                        wait(at_control)
                        return getattr(b, action)()

                    with patch.object(b, "_control", ControlBarrier()):
                        with background("interrupt", interrupt) as interlock, background("candidate", candidate) as result:
                            try:
                                wait(interrupted)
                                # STOP/Close hat _control passiert, der alte Ticketwert ist noch sichtbar.
                                self.assertEqual(b.ticket, ticket)
                            finally:
                                resume.set()
                            with self.assertRaises(RuntimeError):
                                result.result(timeout=TIMEOUT)
                            interlock.result(timeout=TIMEOUT)
                    self.assertEqual(b.state()["installed"], installed)
                    self.assertIsNone(b.pending)
                    self.assertIsNone(b.program_run)
                    self.assertEqual(b.busy, "idle")

    def test_http_read_tickets_bind_role_and_do_not_rotate_or_expose_raw_ticket(self):
        operator = Principal(LEAD.name, "Bedienung")
        observer = Principal("Test-Beobachtung", "Beobachtung")
        before = self.snapshot()
        lead_ticket = self.http_ticket()
        operator_ticket = self.http_ticket(operator)
        for ticket in (lead_ticket, operator_ticket):
            self.assertRegex(ticket, r"\A[0-9a-f]{32}\Z")
            self.assertNotEqual(ticket, before[0]["ticket"])
        self.assertNotEqual(lead_ticket, operator_ticket)
        for path in (LIVE, LONG_POLL):
            self.assertEqual(self.http_ticket(path=path), lead_ticket)
            self.assertEqual(self.http_ticket(operator, path=path), operator_ticket)
            self.assertEqual(self.http_ticket(observer, path=path), "")
        self.assertEqual(self.snapshot(), before)

    def test_http_install_rejects_ticket_after_get_identity_changes(self):
        ticket = self.http_ticket()
        other_ticket = self.http_ticket(OTHER_LEAD, path=LONG_POLL)
        self.assert_other_lead_ticket_conflict(INSTALL, install_body(ticket))
        self.assertNotEqual(ticket, other_ticket)
        result = self.request(INSTALL, install_body(other_ticket), principals=(OTHER_LEAD,) * 2)
        self.assertEqual(result.status, 200)
        self.assertEqual(result.body, self.bench.state()["installed"])

    def test_http_start_rejects_ticket_after_long_poll_identity_changes(self):
        installed = self.install()
        ticket = self.http_ticket(path=LONG_POLL)
        other_ticket = self.http_ticket(OTHER_LEAD)
        self.assert_other_lead_ticket_conflict(START, start_body(ticket, installed["id"]))
        self.assertNotEqual(ticket, other_ticket)
        result = self.request(START, start_body(other_ticket, installed["id"]), principals=(OTHER_LEAD,) * 2)
        self.assertEqual((result.status, result.body), (202, {"accepted": True}))
        self.assertEqual(self.bench.busy, "program")

    def test_http_reset_rejects_ticket_after_get_identity_changes(self):
        self.bench.lockout = True
        self.assertTrue(self.bench.state()["can_reset"])
        ticket = self.http_ticket()
        other_ticket = self.http_ticket(OTHER_LEAD, path=LONG_POLL)
        self.assert_other_lead_ticket_conflict(RESET, {"ticket": ticket, "confirmed": True})
        self.assertNotEqual(ticket, other_ticket)
        result = self.request(RESET, {"ticket": other_ticket, "confirmed": True}, principals=(OTHER_LEAD,) * 2)
        self.assertEqual((result.status, result.body), (202, {"accepted": True}))
        self.assertEqual(self.bench.busy, "reset")

    def test_internal_calls_with_principal_still_accept_raw_tickets(self):
        installed = self.bench.install(project(), None, self.ticket(), True, principal=LEAD)
        self.assertEqual(self.bench.state()["installed"], installed)
        self.bench.start_installed(installed["id"], SOURCE, self.ticket(), True, principal=LEAD)
        self.assertEqual(self.bench.busy, "program")

        self.bench = self.make_bench()
        self.bench.lockout = True
        self.bench.reset(self.ticket(), True, principal=LEAD)
        self.assertEqual(self.bench.busy, "reset")

    def test_http_install_routes_require_leadership_before_read_and_at_effect(self):
        data = {PREVIEW: {"project": project()}, INSTALL: install_body(self.http_ticket())}
        before = self.snapshot()
        for path, body in data.items():
            for role in (None, "Beobachtung", "Bedienung", "Instandhaltung"):
                with self.subTest(path=path, role=role):
                    principal = Principal("Test", role) if role is not None else None
                    r = self.request(path, body, principals=(principal,), headers={"X-User-Role": "Leitung"})
                    self.assertEqual(r.status, 403)
                    r.rfile.read.assert_not_called()
                    self.assertEqual(self.snapshot(), before)
            for headers in ({"Host": "other.test:8443"}, {"Origin": None}, {"Origin": "null"},
                            {"Origin": "http://" + HOST}):
                with self.subTest(path=path, headers=headers):
                    r = self.request(path, body, headers=headers)
                    self.assertEqual(r.status, 403)
                    r.rfile.read.assert_not_called()
                    r._principal.assert_not_called()
        for path, body in data.items():
            for second in (None, Principal("Other", "Leitung"), Principal("Test", "Bedienung"), LEAD):
                with self.subTest(path=path, second=second):
                    order = []
                    r = MemoryHandler(self.bench, path, body)
                    original = self.bench.install if path == INSTALL else live.preview_install
                    owner, attribute = (self.bench, "install") if path == INSTALL else (live, "preview_install")
                    identities = iter((LEAD, second))

                    def identify():
                        order.append("principal")
                        return next(identities)

                    def read(size):
                        order.append("read")
                        return r.reader.read(size)

                    def effect(*args, **kwargs):
                        order.append("effect")
                        return original(*args, **kwargs)

                    r._principal.side_effect = identify
                    r.rfile.read.side_effect = read
                    with patch.object(owner, attribute, side_effect=effect):
                        r.send()
                    self.assertEqual(r.status, 200 if second == LEAD else 403)
                    self.assertEqual(order, ["principal", "read", "principal"] + (["effect"] if second == LEAD else []))
                    r.connection.settimeout.assert_called_once_with(2)
                    if path == INSTALL and second == LEAD:
                        self.assertEqual(r.body, self.bench.state()["installed"])
                        self.assertNotEqual(self.ticket(), before[0]["ticket"])
                        self.assertNotEqual(self.http_ticket(), body["ticket"])
                    else:
                        self.assertEqual(self.snapshot(), before)
                        if second == LEAD:
                            self.assertEqual(r.body, {"sha256": LF_SHA, "outputs": [False, True, True, False]})

    def test_http_json_is_utf8_strict_and_bounded_for_all_three_routes(self):
        first = self.install()
        ticket = self.http_ticket()
        before = self.snapshot()
        routes = ((PREVIEW, {"project": project()}, "project"),
                  (INSTALL, install_body(ticket, first["id"]), "ticket"),
                  (START, start_body(ticket, first["id"]), "source"))
        for path, body, repeated in routes:
            canonical = json.dumps(body).encode("ascii")
            duplicate = json.dumps({repeated: body[repeated]}).encode("ascii")[:-1] + b", " + canonical[1:]
            extra = canonical[:-1] + b', "extra": null}'
            missing = json.dumps({key: value for key, value in body.items() if key != repeated}).encode("ascii")
            invalid = [b"null", b"[]", extra, missing, duplicate, b"\xef\xbb\xbf" + canonical,
                       canonical.decode("ascii").encode("utf-16-le"),
                       canonical.replace(br"Pr\u00fcfstand", b"Pr\xfffstand"), canonical + b"{}"]
            if path != START:
                invalid.extend((canonical.replace(b'"version": 1', br'"version": 1, "vers\u0069on": 1'),
                                canonical.replace(b'"version": 1', b'"version": NaN'),
                                canonical.replace(b'"version": 1', b'"version": 1, "master": 0'),
                                json.dumps({**body, "project": project("(* \ud800 *) " + SOURCE)}).encode("ascii")))
            else:
                invalid.append(json.dumps({**body, "source": "(* \ud800 *) " + SOURCE}).encode("ascii"))
            for raw in invalid:
                with self.subTest(path=path, raw=raw[:90]):
                    r = self.request(path, raw=raw)
                    self.assertEqual(r.status, 400)
                    self.assertEqual(self.snapshot(), before)
            r = self.request(path, raw=canonical.ljust(32769))
            self.assertEqual(r.status, 400)
            r.rfile.read.assert_not_called()
            r = MemoryHandler(self.bench, path, raw=canonical)
            r.rfile.read.side_effect = TimeoutError
            self.assertEqual(r.send().status, 400)
            r.connection.settimeout.assert_called_once_with(2)
            self.assertEqual(self.snapshot(), before)
        edge = json.dumps({"project": project()}, ensure_ascii=False).encode("utf-8").ljust(32768)
        self.assertEqual(self.request(PREVIEW, raw=edge).status, 200)
        self.assertEqual(self.snapshot(), before)

    def test_http_never_dispatches_legacy_program_and_reports_valid_conflicts(self):
        b = self.bench
        for path in (LIVE, LONG_POLL):
            self.assertIsNone(self.request(path).body["installed"])
        with patch.object(b, "program", side_effect=AssertionError("Kein HTTP-Direktstart.")) as legacy:
            ticket = self.http_ticket()
            before = self.snapshot()
            old_request = start_body(ticket)
            del old_request["installed_id"]
            self.assertEqual(self.request(START, old_request).status, 400)
            self.assertEqual(self.request(START, start_body(ticket)).status, 409)
            self.assertEqual(self.snapshot(), before)
            self.assertEqual(self.request(INSTALL, install_body(ticket, confirmed=False)).status, 400)
            self.assertEqual(self.snapshot(), before)
            first = self.install()
            ticket = self.http_ticket()
            before = self.snapshot()
            old_request["ticket"] = ticket
            self.assertEqual(self.request(START, old_request).status, 400)
            self.assertEqual(self.request(START, start_body(ticket, first["id"], confirmed=False)).status, 400)
            self.assertEqual(self.snapshot(), before)
            for body in (start_body(ticket), start_body(ticket, first["id"], "S2.Q0 := FALSE;"),
                         start_body("stale", first["id"])):
                self.assertEqual(self.request(START, body).status, 409)
                self.assertEqual(self.snapshot(), before)
            for body in (install_body(ticket), install_body("stale", first["id"])):
                self.assertEqual(self.request(INSTALL, body).status, 409)
                self.assertEqual(self.snapshot(), before)
            for role in (None, "Beobachtung", "Instandhaltung"):
                principal = None if role is None else Principal("Test", role)
                r = self.request(START, start_body(ticket, first["id"]), principals=(principal,))
                self.assertEqual(r.status, 403)
                r.rfile.read.assert_not_called()
            operator = Principal("Test", "Bedienung")
            self.assertEqual(self.request(START, start_body(self.http_ticket(operator), first["id"]),
                                          principals=(operator, None)).status, 403)
            self.assertEqual(self.snapshot(), before)
            legacy.assert_not_called()

    def test_internal_program_and_http_stop_reset_stay_independent_of_installation(self):
        self.bench.program(SOURCE, self.ticket(), True)
        self.assertEqual(self.bench.busy, "program")
        self.assertIsNone(self.bench.state()["installed"])
        for populated in (False, True):
            with self.subTest(installed=populated):
                self.bench = b = self.make_bench()
                installed = self.install() if populated else None
                maintenance = Principal("Test", "Instandhaltung")
                auth = (maintenance, maintenance)
                initial_ticket = self.http_ticket(maintenance)
                raw_ticket = self.ticket()
                r = self.request("/api/live/stop", {}, principals=(), headers={"Origin": None})
                self.assertEqual((r.status, r.body), (202, {"reset_already_decided": False}))
                r._principal.assert_not_called()
                self.assertNotEqual(self.ticket(), raw_ticket)
                self.assertEqual(b.state()["installed"], installed)
                b.lockout = True
                current_ticket = self.http_ticket(maintenance)
                self.assertNotEqual(current_ticket, initial_ticket)
                self.assertEqual(self.request(RESET, {"ticket": initial_ticket, "confirmed": True},
                                              principals=auth).status, 409)
                reset = self.request(RESET, {"ticket": current_ticket, "confirmed": True}, principals=auth)
                self.assertEqual((reset.status, reset.body), (202, {"accepted": True}))
                self.assertEqual(b.busy, "reset")
                self.assertEqual(b.state()["installed"], installed)
                self.assertIsNone(b.program_run)
                self.assertEqual(self.request("/api/live/stop", {}, principals=()).status, 202)
                self.assertTrue(b.cancel.is_set())
                self.assertEqual(b.state()["installed"], installed)


if __name__ == "__main__":
    unittest.main()
