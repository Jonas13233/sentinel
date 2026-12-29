"""Offline unit tests: no sockets, TLS handshakes, credential files or devices."""

import hashlib
import io
import json
import os
import ssl
import stat
import unittest
from contextlib import ExitStack, redirect_stderr
from datetime import datetime, timedelta, timezone
from email.message import Message
from ipaddress import ip_network
from os import fspath
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, PropertyMock, call, patch

from sentinel.services import live_access
import live_service
from sentinel.profibus import live_wire
from sentinel.services.live_access import AccessPolicy, Principal, configure_access
from live_service import LiveHandler


RIGHTS = {
    "Beobachtung": (False, False),
    "Bedienung": (True, False),
    "Instandhaltung": (False, True),
    "Leitung": (True, True),
}
LEAF = b"synthetic peer-certificate bytes, not a certificate"
CERT_TIMES = {"notBefore": "Jan  1 00:00:00 2025 GMT", "notAfter": "Jan  2 00:00:00 2025 GMT"}
HOST = "sentinel.test:8443"
ORIGIN = "https://" + HOST
TICKET = "b" * 32  # Synthetic raw Bench ticket, not an HTTP credential.
INSTALLED = {"id": "a" * 32, "sha256": "0" * 64}
PROJECT = {"version": 1, "addresses": [2, 3], "program": "S2.Q0 := FALSE;"}
POSTS = {
    "program": {"installed_id": INSTALLED["id"], "source": PROJECT["program"],
                "ticket": TICKET, "confirmed": True},
    "reset": {"ticket": TICKET, "confirmed": True},
}
POST_HANDOFF = {"program": "start_installed", "reset": "reset"}
INSTALL_POSTS = {
    "install-preview": {"project": PROJECT},
    "install": {"project": PROJECT, "expected_id": None, "ticket": TICKET, "confirmed": True},
}


def user(name="Tester", role="Beobachtung", leaf=LEAF):
    return {"name": name, "role": role, "sha256": hashlib.sha256(leaf).hexdigest()}


def document(users=None, version=1):
    return json.dumps({"version": version, "users": [user()] if users is None else users}).encode()


def cert_time(offset):
    then = datetime.now(timezone.utc) + timedelta(days=offset)
    month = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()[then.month - 1]
    return f"{month} {then.day:2d} {then:%H:%M:%S %Y} GMT"


def tls_double(*, der=LEAF, metadata=None, mode=ssl.CERT_OPTIONAL, server_side=True):
    if metadata is None:
        metadata = {"notBefore": cert_time(-1), "notAfter": cert_time(1)}
    conn = Mock(spec=ssl.SSLSocket)
    conn.server_side = server_side
    conn.context = SimpleNamespace(verify_mode=mode)
    conn.getpeercert.side_effect = lambda binary_form=False: der if binary_form else metadata
    return conn


def memory_request(method, path, *, bench, policy, data=None, raw=None, headers=None):
    handler = object.__new__(LiveHandler)  # bypass BaseHTTPRequestHandler's socket constructor
    handler.path = path
    handler.command = method
    handler.connection = Mock(spec=ssl.SSLSocket)
    handler.server = SimpleNamespace(bench=bench, server_address=("sentinel.test", 8443))
    if policy is not False:
        handler.server.access_policy = policy
    request_headers = {"Host": HOST, "Origin": ORIGIN}
    body = json.dumps(data).encode() if raw is None else raw
    if method == "POST":
        request_headers.update({"Content-Type": "application/json", "Content-Length": str(len(body))})
    request_headers.update(headers or {})
    handler.headers = Message()
    for key, value in request_headers.items():
        if value is not None:
            handler.headers[key] = value
    handler.rfile = Mock(spec=io.BytesIO, wraps=io.BytesIO(body))
    handler.reply = Mock()
    return handler


class PolicyTests(unittest.TestCase):
    def test_role_matrix_on_verified_tls_and_immutable_principals(self):
        rows = [user(f"User{i}", role, LEAF + bytes([i])) for i, role in enumerate(RIGHTS)]
        policy = AccessPolicy.from_bytes(document(rows))
        for i, (role, (program, reset)) in enumerate(RIGHTS.items()):
            for mode in (ssl.CERT_OPTIONAL, ssl.CERT_REQUIRED):
                with self.subTest(role=role, verify_mode=mode):
                    conn = tls_double(der=LEAF + bytes([i]), mode=mode)
                    principal = policy.identify(conn)
                    self.assertIsInstance(principal, Principal)
                    self.assertEqual((principal.name, principal.role), (f"User{i}", role))
                    self.assertIs(principal.can_program, program)
                    self.assertIs(principal.can_reset, reset)
                    for field in ("name", "role", "can_program", "can_reset"):
                        with self.assertRaises((AttributeError, TypeError)):
                            setattr(principal, field, "changed")

    def test_identification_carries_immutable_inclusive_window(self):
        start = ssl.cert_time_to_seconds(CERT_TIMES["notBefore"])
        end = ssl.cert_time_to_seconds(CERT_TIMES["notAfter"])
        policy = AccessPolicy.from_bytes(document())
        with patch.object(live_access, "time", SimpleNamespace(time=lambda: start)):
            principal = policy.identify(tls_double(metadata=CERT_TIMES))
        self.assertIsInstance(principal, Principal)
        self.assertEqual((principal.not_before, principal.not_after), (start, end))
        for field in ("not_before", "not_after"):
            with self.assertRaises((AttributeError, TypeError)):
                setattr(principal, field, None)
        for now, expected in ((start - 1, False), (start, True), (end, True), (end + 1, False)):
            with self.subTest(now=now):
                self.assertIs(principal.valid_at(now), expected)
        self.assertTrue(Principal("Tester", "Beobachtung").valid_at(end + 1))

    def test_identification_fails_closed(self):
        policy = AccessPolicy.from_bytes(document())
        tls = tls_double()
        bad = {
            "plain_connection": SimpleNamespace(server_side=True, context=tls.context, getpeercert=tls.getpeercert),
            "client_side": tls_double(server_side=False),
            "unverified": tls_double(mode=ssl.CERT_NONE),
            "no_certificate": tls_double(der=None),
            "empty_der": tls_double(der=b""),
            "non_bytes_der": tls_double(der=bytearray(LEAF)),
            "unknown_leaf_even_with_matching_cn": tls_double(
                der=LEAF + b" other", metadata={
                    "notBefore": cert_time(-1), "notAfter": cert_time(1),
                    "subject": ((('commonName', 'Tester'),),),
                }),
            "expired": tls_double(metadata={"notBefore": cert_time(-2), "notAfter": cert_time(-1)}),
            "not_yet_valid": tls_double(metadata={"notBefore": cert_time(1), "notAfter": cert_time(2)}),
            "missing_metadata": tls_double(metadata={}),
            "missing_start": tls_double(metadata={"notAfter": cert_time(1)}),
            "missing_expiry": tls_double(metadata={"notBefore": cert_time(-1)}),
            "invalid_time": tls_double(metadata={"notBefore": "invalid", "notAfter": cert_time(1)}),
            "invalid_expiry": tls_double(metadata={"notBefore": cert_time(-1), "notAfter": "invalid"}),
        }
        bad["tls_error"] = tls_double()
        bad["tls_error"].getpeercert.side_effect = ssl.SSLError("synthetic TLS failure")
        bad["decoded_tls_error"] = tls_double()

        def fail_decoded(binary_form=False):
            if binary_form:
                return LEAF
            raise ssl.SSLError("synthetic TLS metadata failure")

        bad["decoded_tls_error"].getpeercert.side_effect = fail_decoded
        bad["broken_context"] = tls_double()
        bad["broken_context"].context = None
        for reason, conn in bad.items():
            with self.subTest(reason=reason):
                self.assertIsNone(policy.identify(conn))

    def test_configuration_size_count_and_name_boundaries(self):
        raw = document([user("A" + "0_.-" * 11 + "123")])
        exact = raw.ljust(64 * 1024, b" ")
        self.assertIsNotNone(AccessPolicy.from_bytes(exact).identify(tls_double()))
        with self.assertRaises(ValueError):
            AccessPolicy.from_bytes(exact + b" ")
        rows = [user(f"User{i}", leaf=bytes([i])) for i in range(65)]
        self.assertEqual(AccessPolicy.from_bytes(document(rows[:64])).identify(
            tls_double(der=bytes([63]))).name, "User63")
        with self.assertRaises(ValueError):
            AccessPolicy.from_bytes(document(rows))

    def test_malformed_or_ambiguous_policy_is_rejected_without_data(self):
        raw = document()
        fingerprint = user()["sha256"]
        invalid = {
            "missing_users": b'{"version":1}',
            "extra_root_key": raw[:-1] + b', "extra":0}',
            "extra_user_key": document([{**user(), "extra": 0}]),
            "missing_user_key": document([{"name": "Tester", "role": "Beobachtung"}]),
            "duplicate_root": raw.replace(b'"version": 1', b'"version": 1, "version": 1'),
            "escaped_duplicate_root": raw.replace(b'"users":', br'"us\u0065rs": [], "users":'),
            "escaped_duplicate_user": raw.replace(b'"name":', br'"n\u0061me": "Tester", "name":'),
            "escaped_key": raw.replace(b'"version":', br'"v\u0065rsion":'),
            "bom": b"\xef\xbb\xbf" + raw,
            "malformed_utf8": raw.replace(b"Tester", b"\xff"),
            "not_object": b"[]",
            "trailing_data": raw + b" {}",
            "wrong_version": document(version=2),
            "boolean_version": document(version=True),
            "float_version": document(version=1.0),
            "string_version": document(version="1"),
            "missing_user": document([]),
            "not_array": document(user()),
            "not_user_object": document([None]),
            "wrong_role": document([user(role="leitung")]),
            "uppercase_hex": document([{**user(), "sha256": "A" + fingerprint[1:]}]),
            "short_hex": document([{**user(), "sha256": fingerprint[1:]}]),
            "non_hex": document([{**user(), "sha256": "g" + fingerprint[1:]}]),
            "non_string_fingerprint": document([{**user(), "sha256": 0}]),
            "duplicate_fingerprint": document([user(), user("Other")]),
            "duplicate_name_casefold": document([user(), user("tESTER", leaf=LEAF + b" other")]),
        }
        for name in ("", "A" * 49, "9Test", "_Test", " Test", "Test\n", "Téster", "Test/Other", True):
            invalid[f"invalid_name_{name!r}"] = document([user(name=name)])
        for reason, data in invalid.items():
            with self.subTest(reason=reason):
                with self.assertRaises(ValueError) as error:
                    AccessPolicy.from_bytes(data)
                self.assertNotIn(fingerprint, str(error.exception))
                self.assertNotIn("Tester", str(error.exception))


class PolicyFileTests(unittest.TestCase):
    PATH = "synthetic-users-path"
    FD = 99

    def file_doubles(self, stack, raw):
        info = SimpleNamespace(st_mode=stat.S_IFREG | 0o600, st_size=len(raw))
        stream = MagicMock(wraps=io.BytesIO(raw))
        stream.__enter__.return_value = stream
        operations = SimpleNamespace(lstat=Mock(return_value=info), open=Mock(return_value=self.FD),
                                     fstat=Mock(return_value=info), fdopen=Mock(return_value=stream), close=Mock())
        stack.enter_context(patch.multiple(live_access.os, **vars(operations)))
        return operations, stream

    def test_reads_regular_policy_without_following_symlinks_and_closes(self):
        with ExitStack() as stack:
            fs, stream = self.file_doubles(stack, document())
            principal = live_access.load_policy(self.PATH).identify(tls_double())
            self.assertEqual((principal.name, principal.role), ("Tester", "Beobachtung"))
            fs.open.assert_called_once()
            self.assertEqual(fs.open.call_args.args[0], self.PATH)
            self.assertTrue(fs.open.call_args.args[1] & os.O_NOFOLLOW)
            fs.fstat.assert_called_once_with(self.FD)
            stream.read.assert_called_once()
            self.assertTrue(0 < stream.read.call_args.args[0] <= 64 * 1024 + 1)
            fs.close.assert_called_once_with(self.FD)

    def test_rejects_non_regular_or_unsafe_files_at_both_checks(self):
        modes = (stat.S_IFLNK | 0o700, stat.S_IFDIR | 0o700, stat.S_IFIFO | 0o600,
                 stat.S_IFREG | 0o620, stat.S_IFREG | 0o602)
        for phase in ("lstat", "fstat"):
            for mode in modes:
                with self.subTest(phase=phase, mode=oct(mode)), ExitStack() as stack:
                    raw = document()
                    fs, stream = self.file_doubles(stack, raw)
                    getattr(fs, phase).return_value = SimpleNamespace(st_mode=mode, st_size=len(raw))
                    with self.assertRaises(ValueError):
                        live_access.load_policy(self.PATH)
                    fs.fdopen.assert_not_called()
                    stream.read.assert_not_called()
                    if phase == "lstat":
                        fs.open.assert_not_called()
                    else:
                        fs.close.assert_called_once_with(self.FD)

    def test_size_is_bounded_even_if_file_grows_and_io_errors_hide_data(self):
        limit = 64 * 1024
        raw = document().ljust(limit + 1, b" ")
        for above_limit_at in ("lstat", "fstat", "read", "open_error"):
            with self.subTest(above_limit_at=above_limit_at), ExitStack() as stack:
                fs, stream = self.file_doubles(stack, raw)
                small = SimpleNamespace(st_mode=stat.S_IFREG | 0o600, st_size=limit)
                if above_limit_at != "lstat":
                    fs.lstat.return_value = small
                if above_limit_at == "read":
                    fs.fstat.return_value = small
                if above_limit_at == "open_error":
                    fs.open.side_effect = PermissionError("synthetic internal detail " + self.PATH)
                with self.assertRaises(ValueError) as caught:
                    live_access.load_policy(self.PATH)
                self.assertNotIn(self.PATH, str(caught.exception))
                self.assertNotIn("synthetic internal detail", str(caught.exception))
                if above_limit_at == "read":
                    stream.read.assert_called_once_with(limit + 1)
                else:
                    stream.read.assert_not_called()
                if above_limit_at in ("fstat", "read"):
                    fs.close.assert_called_once_with(self.FD)


class HttpTicketTests(unittest.TestCase):
    def test_derivation_is_opaque_and_binds_raw_ticket_name_and_role(self):
        principal = Principal("Tester", "Leitung", 1, 2)
        ticket = live_service._http_ticket(TICKET, principal)
        self.assertRegex(ticket, r"\A[0-9a-f]{32}\Z")
        self.assertNotEqual(ticket, TICKET)
        self.assertEqual(ticket, live_service._http_ticket(TICKET, Principal("Tester", "Leitung", 3, 4)))
        for raw, other in (("c" * 32, principal), (TICKET, Principal("Other", "Leitung", 1, 2)),
                           (TICKET, Principal("Tester", "Bedienung", 1, 2))):
            with self.subTest(raw=raw, principal=other):
                self.assertNotEqual(ticket, live_service._http_ticket(raw, other))


class HandlerTests(unittest.TestCase):
    def setUp(self):
        # Return the same snapshot object so a mutation by the handler is visible.
        self.snapshot = {"enabled": False, "can_reset": True, "ticket": TICKET, "edge_revision": 9,
                         "message": "synthetic diagnostic detail", "wait_ms": 4, "installed": INSTALLED}
        self.bench = Mock(spec_set=["state", "wait_state", "program", "start_installed", "install", "reset", "stop"])
        self.bench.state.return_value = self.snapshot
        self.bench.wait_state.return_value = self.snapshot
        self.policy = Mock(spec_set=["identify"])
        self.policy.identify.return_value = None

    def request(self, method, path, *, data=None, raw=None, headers=None, policy=True):
        return memory_request(method, path, bench=self.bench, policy=self.policy if policy is True else policy,
                              data=data, raw=raw, headers=headers)

    def response(self, handler, status):
        handler.reply.assert_called_once()
        code, result = handler.reply.call_args.args[:2]
        self.assertEqual(code, status)
        return result

    def denied(self, handler):
        result = self.response(handler, 403)
        self.assertTrue(set(result).isdisjoint(set(self.snapshot) | {"access", "accepted"}))
        for detail in (TICKET, self.snapshot["message"], "synthetic internal detail"):
            self.assertNotIn(detail, json.dumps(result))

    def test_read_and_dispatch_rights_for_each_role(self):
        start, end = (ssl.cert_time_to_seconds(cert_time(offset)) for offset in (-1, 1))
        for role, (program, reset) in RIGHTS.items():
            principal = Principal("Tester", role, start, end)
            self.policy.identify.return_value = principal
            ticket = live_service._http_ticket(TICKET, principal) if program or reset else ""
            for route in ("/api/live", "/api/live/wait?after=8"):
                with self.subTest(role=role, route=route):
                    self.bench.reset_mock()
                    self.policy.reset_mock()
                    handler = self.request("GET", route, headers={"Origin": None})
                    handler.do_GET()
                    self.assertEqual(self.bench.mock_calls, [call.wait_state(8)] if "wait" in route else [call.state()])
                    self.assertEqual(self.policy.identify.call_args_list,
                                     [call(handler.connection)] * (2 if "wait" in route else 1))
                    result = self.response(handler, 200)
                    self.assertIsNot(result, self.snapshot)
                    self.assertEqual(result, {**self.snapshot, "ticket": ticket,
                                             "access": {"name": "Tester", "role": role,
                                                        "can_program": program, "can_reset": reset}})
                    self.assertNotIn("access", self.snapshot)
                    self.assertEqual(self.snapshot["ticket"], TICKET)
            for action, permitted in (("program", program), ("reset", reset)):
                with self.subTest(role=role, action=action):
                    self.bench.reset_mock()
                    self.policy.reset_mock()
                    data = {**POSTS[action], "ticket": ticket}
                    handler = self.request("POST", f"/api/live/{action}", data=data,
                                           headers={"X-User-Role": "Leitung"})
                    handler.do_POST()
                    if permitted:
                        self.assertEqual(self.response(handler, 202), {"accepted": True})
                        self.assertEqual(self.bench.mock_calls, [getattr(call, POST_HANDOFF[action])(
                            **data, principal=principal, http_ticket=True)])
                        self.assertEqual(self.policy.identify.call_args_list, [call(handler.connection)] * 2)
                    else:
                        self.denied(handler)
                        handler.rfile.read.assert_not_called()
                        self.assertEqual(self.bench.mock_calls, [])

    def test_install_routes_are_leitung_only(self):
        preview_result = {"sha256": INSTALLED["sha256"], "outputs": [False] * 4}
        self.bench.install.return_value = INSTALLED
        with patch.object(live_service, "preview_install", return_value=preview_result) as preview:
            for role in RIGHTS:
                principal = Principal("Tester", role)
                self.policy.identify.return_value = principal
                for action, data in INSTALL_POSTS.items():
                    with self.subTest(role=role, action=action):
                        if action == "install" and role == "Leitung":
                            data = {**data, "ticket": live_service._http_ticket(TICKET, principal)}
                        self.bench.reset_mock()
                        self.policy.reset_mock()
                        preview.reset_mock()
                        handler = self.request("POST", f"/api/live/{action}", data=data,
                                               headers={"X-User-Role": "Leitung"})
                        handler.do_POST()
                        checks = 2 if role == "Leitung" else 1
                        self.assertEqual(self.policy.identify.call_args_list, [call(handler.connection)] * checks)
                        if role != "Leitung":
                            self.denied(handler)
                            handler.rfile.read.assert_not_called()
                            preview.assert_not_called()
                            self.assertEqual(self.bench.mock_calls, [])
                        elif action == "install-preview":
                            self.assertEqual(self.response(handler, 200), preview_result)
                            preview.assert_called_once_with(PROJECT)
                            self.assertEqual(self.bench.mock_calls, [])
                        else:
                            self.assertEqual(self.response(handler, 200), INSTALLED)
                            self.assertEqual(self.bench.mock_calls,
                                             [call.install(**data, principal=principal, http_ticket=True)])
                        if role == "Leitung":
                            handler.connection.settimeout.assert_called_once_with(2)

    def test_no_policy_no_principal_or_failure_denies_even_with_claimed_identity(self):
        for policy in (False, None, self.policy):
            for raises in ((False, True) if policy is self.policy else (False,)):
                self.policy.identify.side_effect = RuntimeError("synthetic internal detail") if raises else None
                post_data = {**POSTS, **INSTALL_POSTS}
                routes = [("GET", "/api/live"), ("GET", "/api/live/wait?after=8")]
                routes.extend(("POST", f"/api/live/{action}") for action in post_data)
                for method, route in routes:
                    with self.subTest(policy_present=bool(policy), raises=raises, route=route):
                        handler = self.request(method, route, policy=policy, data=post_data.get(route.rsplit("/", 1)[-1]),
                                               headers={"X-Forwarded-User": "Tester", "X-User-Role": "Leitung",
                                                        "X-SSL-Client-Verify": "SUCCESS", "Cookie": "role=Leitung"})
                        getattr(handler, f"do_{method}")()
                        self.denied(handler)
        self.assertEqual(self.bench.mock_calls, [])

    def test_wait_rechecks_the_same_principal_after_return_from_bench(self):
        first = Principal("Tester", "Leitung")
        for next_principal in (Principal("Tester", "Leitung"), None, Principal("Other", "Leitung"),
                               Principal("Tester", "Beobachtung"), RuntimeError("synthetic internal detail")):
            with self.subTest(next_principal=next_principal):
                order = []

                def wait(after):
                    order.append("wait")
                    self.assertEqual(after, 8)
                    return self.snapshot

                self.policy.identify.side_effect = lambda _: self._tracked_identity(order, first, next_principal)
                self.bench.wait_state.side_effect = wait
                handler = self.request("GET", "/api/live/wait?after=8")
                handler.do_GET()
                self.assertEqual(order, ["identify", "wait", "identify"])
                if next_principal == first:
                    self.assertEqual(self.response(handler, 200)["ticket"],
                                     live_service._http_ticket(TICKET, next_principal))
                else:
                    self.denied(handler)

    def test_program_and_reset_authorize_before_rejecting_content_type(self):
        for role, rights in (*RIGHTS.items(), (None, (False, False))):
            self.policy.identify.return_value = None if role is None else Principal("Tester", role)
            for action, permitted in zip(("program", "reset"), rights):
                with self.subTest(role=role, action=action):
                    self.policy.reset_mock()
                    handler = self.request("POST", f"/api/live/{action}", data=POSTS[action],
                                           headers={"Content-Type": "text/plain"})
                    handler.do_POST()
                    if permitted:
                        self.assertEqual(self.response(handler, 415), {"error": "JSON erforderlich."})
                    else:
                        self.denied(handler)
                    self.policy.identify.assert_called_once_with(handler.connection)
                    handler.rfile.read.assert_not_called()
                    self.assertEqual(self.bench.mock_calls, [])

    def test_mutating_routes_recheck_identity_after_body_and_pass_second_principal(self):
        first = Principal("Tester", "Leitung")
        for action, payload in {**POSTS, "install": INSTALL_POSTS["install"]}.items():
            data = {**payload, "ticket": live_service._http_ticket(TICKET, first)}
            for next_principal in (Principal("Tester", "Leitung"), None, Principal("Other", "Leitung"),
                                   Principal("Tester", "Beobachtung"), RuntimeError("synthetic internal detail")):
                with self.subTest(action=action, next_principal=next_principal):
                    self.bench.reset_mock()
                    order = []
                    self.policy.identify.side_effect = lambda _: self._tracked_identity(order, first, next_principal)

                    def read(size):
                        order.append("body")
                        raw = json.dumps(data).encode()
                        self.assertEqual(size, len(raw))
                        return raw

                    handler = self.request("POST", f"/api/live/{action}", data=data)
                    handler.rfile.read.side_effect = read
                    handoff = getattr(self.bench, POST_HANDOFF.get(action, action))

                    def hand_over(**kwargs):
                        order.append("handoff")
                        return INSTALLED

                    handoff.side_effect = hand_over
                    handler.do_POST()
                    if next_principal == first:
                        self.assertEqual(order, ["identify", "body", "identify", "handoff"])
                        handoff.assert_called_once_with(**data, principal=next_principal, http_ticket=True)
                        self.assertIs(handoff.call_args.kwargs["principal"], next_principal)
                        if action == "install":
                            self.assertEqual(self.response(handler, 200), INSTALLED)
                        else:
                            self.assertEqual(self.response(handler, 202), {"accepted": True})
                    else:
                        self.assertEqual(order, ["identify", "body", "identify"])
                        self.denied(handler)
                        self.assertEqual(self.bench.mock_calls, [])

    @staticmethod
    def _tracked_identity(order, first, next_principal):
        order.append("identify")
        if len(order) == 1:
            return first
        if isinstance(next_principal, Exception):
            raise next_principal
        return next_principal

    def test_stop_never_queries_policy_identity_or_state(self):
        self.bench.state.side_effect = AssertionError("STOP must not read state")
        for role in (*RIGHTS, None):
            self.policy.identify.return_value = Principal("Tester", role) if role else None
            self.policy.identify.side_effect = None if role else AssertionError("STOP must not identify")
            for policy, decided in ((False, False), (None, True), (self.policy, False), (self.policy, True)):
                with self.subTest(role=role, policy_present=bool(policy), decided=decided):
                    self.bench.reset_mock()
                    self.bench.stop.return_value = decided
                    handler = self.request("POST", "/api/live/stop", data={}, policy=policy, headers={"Origin": None})
                    handler.connection.getpeercert.side_effect = AssertionError("STOP must not inspect certificate")
                    handler.do_POST()
                    result = self.response(handler, 202)
                    self.assertEqual(set(result), {"reset_already_decided"})
                    self.assertIs(result["reset_already_decided"], decided)
                    self.assertEqual(self.bench.mock_calls, [call.stop()])
                    handler.connection.getpeercert.assert_not_called()
        self.policy.identify.assert_not_called()

    def test_stop_does_not_even_read_faulty_policy_attribute(self):
        class Server(SimpleNamespace):
            access_policy = PropertyMock(side_effect=RuntimeError("synthetic internal detail"))

        self.bench.stop.return_value = False
        handler = self.request("POST", "/api/live/stop", data={}, policy=False)
        handler.server = Server(**vars(handler.server))
        handler.do_POST()
        type(handler.server).__dict__["access_policy"].assert_not_called()
        self.assertEqual(self.response(handler, 202), {"reset_already_decided": False})
        self.assertEqual(self.bench.mock_calls, [call.stop()])

    def test_existing_request_gates_still_hold(self):
        self.policy.identify.return_value = Principal("Tester", "Leitung")
        checks = [
            ("GET", "", {"Host": "foreign.test"}, None, 403),
            ("GET", "", {"Origin": "null"}, None, 403),
            ("POST", "/program", {"Origin": None}, None, 403),
            ("POST", "/reset", {"Origin": None, "Content-Type": "text/plain"}, None, 403),
            ("POST", "/unknown", {"Content-Type": "text/plain"}, None, 404),
            ("POST", "/stop", {"Host": "foreign.test"}, None, 403),
            ("POST", "/stop", {"Origin": "https://foreign.test"}, None, 403),
            ("POST", "/stop", {"Content-Type": "text/plain"}, None, 415),
            ("POST", "/stop", {}, b"{", 400),
            ("POST", "/stop", {}, b'{"extra":true}', 400),
            ("POST", "/stop", {"Content-Length": "129"}, None, 400),
            ("POST", "/program", {}, json.dumps({**POSTS["program"], "role": "Leitung"}).encode(), 400),
            ("POST", "/program", {}, json.dumps({key: value for key, value in POSTS["program"].items()
                                                if key != "installed_id"}).encode(), 400),
            ("GET", "/wait?after=-1", {}, None, 400),
            ("GET", "/wait?after=12345678901234567", {}, None, 400),
        ]
        for method, suffix, headers, raw, expected in checks:
            with self.subTest(method=method, suffix=suffix, headers=headers, raw=raw):
                self.policy.reset_mock()
                handler = self.request(method, "/api/live" + suffix,
                                       data=POSTS.get(suffix[1:], {}), raw=raw, headers=headers)
                getattr(handler, f"do_{method}")()
                self.response(handler, expected)
                self.assertEqual(self.bench.mock_calls, [])
                if expected in (403, 404) or suffix == "/stop":
                    self.policy.identify.assert_not_called()

    def test_json_cannot_supply_internal_principal_or_ticket_mode(self):
        self.policy.identify.return_value = Principal("Tester", "Leitung")
        for action, data in {**POSTS, "install": INSTALL_POSTS["install"]}.items():
            for key, value in (("principal", {"name": "Other", "role": "Leitung"}), ("http_ticket", False)):
                with self.subTest(action=action, field=key):
                    self.policy.reset_mock()
                    handler = self.request("POST", f"/api/live/{action}", data={**data, key: value})
                    handler.do_POST()
                    self.response(handler, 400)
                    self.policy.identify.assert_called_once_with(handler.connection)
                    self.assertEqual(self.bench.mock_calls, [])

    def test_existing_confirmation_and_ticket_errors_are_not_success(self):
        principal = Principal("Tester", "Leitung")
        self.policy.identify.return_value = principal
        for action, data in POSTS.items():
            for fields, error, status in (({"confirmed": False}, ValueError("confirmation required"), 400),
                                          ({"ticket": "c" * 32}, RuntimeError("invalid ticket"), 409)):
                with self.subTest(action=action, fields=fields):
                    self.bench.reset_mock()
                    getattr(self.bench, POST_HANDOFF[action]).side_effect = error
                    payload = {**data, "ticket": live_service._http_ticket(TICKET, principal), **fields}
                    handler = self.request("POST", f"/api/live/{action}", data=payload)
                    handler.do_POST()
                    self.response(handler, status)
                    self.assertEqual(self.bench.mock_calls, [getattr(call, POST_HANDOFF[action])(
                        **payload, principal=principal, http_ticket=True)])

    def test_assets_do_not_query_identity(self):
        self.policy.identify.side_effect = AssertionError("public asset must not identify")
        root = MagicMock()
        root.__truediv__.return_value.read_bytes.return_value = b"synthetic asset"
        with patch.object(live_service, "ROOT", root):
            for route, file in (("/", "live.html"), ("/live.js", "live.js"), ("/style.css", "style.css")):
                with self.subTest(route=route):
                    handler = self.request("GET", route)
                    handler.do_GET()
                    self.assertEqual(self.response(handler, 200), b"synthetic asset")
                    root.__truediv__.assert_called_with(file)
        self.policy.identify.assert_not_called()
        self.assertEqual(self.bench.mock_calls, [])


class StartupTests(unittest.TestCase):
    def test_configure_access_requires_both_paths_and_uses_explicit_ca(self):
        ctx = Mock(spec=ssl.SSLContext)
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        ctx.verify_mode = ssl.CERT_NONE
        policy = object()
        with patch.object(live_access, "load_policy", return_value=policy) as load:
            self.assertIsNone(configure_access(ctx))
            for kwargs in ({"ca_path": "test-ca"}, {"users_path": "test-users"}):
                with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                    configure_access(ctx, **kwargs)
            load.assert_not_called()
            self.assertEqual(ctx.mock_calls, [])
            self.assertEqual(ctx.verify_mode, ssl.CERT_NONE)
            self.assertIs(configure_access(ctx, ca_path="test-ca", users_path="test-users"), policy)
            load.assert_called_once()
            self.assertEqual(fspath(load.call_args.args[0]), "test-users")
            ctx.load_verify_locations.assert_called_once()
            self.assertEqual(set(ctx.load_verify_locations.call_args.kwargs), {"cafile"})
            self.assertEqual(fspath(ctx.load_verify_locations.call_args.kwargs["cafile"]), "test-ca")
            self.assertEqual(ctx.verify_mode, ssl.CERT_OPTIONAL)
            self.assertEqual(ctx.minimum_version, ssl.TLSVersion.TLSv1_2)
            ctx.load_default_certs.assert_not_called()
            ctx.set_default_verify_paths.assert_not_called()

    def test_main_never_binds_or_creates_bench_after_access_configuration_failure(self):
        for options, fail in ((["--client-ca", "test-ca"], None), (["--users", "test-users"], None),
                              (["--client-ca", "test-ca", "--users", "test-users"], "users"),
                              (["--client-ca", "test-ca", "--users", "test-users"], "ca")):
            with self.subTest(options=options, failure=fail), ExitStack() as stack:
                ctx, listener, bench, wire = self.stub_startup(stack, options)
                if fail == "users":
                    stack.enter_context(patch.object(live_access, "load_policy", side_effect=ValueError("invalid policy")))
                elif fail == "ca":
                    stack.enter_context(patch.object(live_access, "load_policy", return_value=object()))
                    ctx.load_verify_locations.side_effect = ssl.SSLError("invalid mock CA")
                with self.assertRaises((SystemExit, ValueError, OSError)) as caught:
                    live_service.main()
                if isinstance(caught.exception, SystemExit):
                    self.assertNotIn(caught.exception.code, (None, 0))
                listener.assert_not_called()
                bench.assert_not_called()
                wire.assert_not_called()

    def test_main_configures_before_bind_and_starts_without_switching(self):
        for required in (False, True):
            options = ["--client-ca", "test-ca", "--users", "test-users"] if required else []
            with self.subTest(access_configured=required), ExitStack() as stack:
                ctx, listener, bench, wire = self.stub_startup(stack, options)
                policy = object()
                load = stack.enter_context(patch.object(live_access, "load_policy", return_value=policy))
                server = MagicMock(socket=object())
                scope = MagicMock()
                scope.__enter__.return_value = server

                def bind(*args, **kwargs):
                    self.assertEqual(ctx.minimum_version, ssl.TLSVersion.TLSv1_2)
                    self.assertEqual(ctx.verify_mode, ssl.CERT_OPTIONAL if required else ssl.CERT_NONE)
                    if required:
                        ctx.load_verify_locations.assert_called_once()
                        load.assert_called_once()
                    else:
                        ctx.load_verify_locations.assert_not_called()
                        load.assert_not_called()
                    bench.assert_not_called()
                    return scope

                listener.side_effect = bind
                live_service.main()
                self.assertIs(server.access_policy, policy if required else None)
                self.assertEqual(bench.call_count, 1)
                self.assertEqual(bench.return_value.mock_calls, [call.close()])
                server.handle_request.assert_not_called()
                wire.assert_not_called()

    @staticmethod
    def stub_startup(stack, options):
        # Paths and address are inert CLI arguments; consumers are replaced before main().
        argv = ["live_service.py", "--bind", "192.0.2.1", "--adapter", "test-adapter",
                "--config-dir", "unused-test-path", *options]
        stack.enter_context(patch("sys.argv", argv))
        stack.enter_context(redirect_stderr(io.StringIO()))
        stack.enter_context(patch.object(live_service, "LAN_NETWORKS", [ip_network("192.0.2.0/24")]))
        ctx = Mock(spec=ssl.SSLContext)
        ctx.verify_mode = ssl.CERT_NONE
        stack.enter_context(patch.object(live_service.ssl, "SSLContext", return_value=ctx))
        listener = stack.enter_context(patch.object(live_service, "ThreadingHTTPServer"))
        bench = stack.enter_context(patch.object(live_service, "Bench"))
        wire = stack.enter_context(patch.object(live_wire, "Wire"))
        stack.enter_context(patch.object(live_service.signal, "signal"))
        stack.enter_context(patch.object(live_service.threading, "Event", return_value=Mock(is_set=lambda: True)))
        # Without both options (or if policy setup fails), no user file may actually be opened.
        stack.enter_context(patch.object(live_access, "load_policy", side_effect=AssertionError("real policy I/O")))
        return ctx, listener, bench, wire


if __name__ == "__main__":
    unittest.main()
