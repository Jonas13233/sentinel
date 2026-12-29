"""Offline OPC UA adapter/SDK contract tests; host lifecycle is tested separately.

Only in-memory doubles run here. In particular these tests do not establish
client roles, security or interoperability with asyncua or a real UA client.
"""

from __future__ import annotations

import asyncio
import builtins
from contextlib import ExitStack, redirect_stderr
from dataclasses import dataclass
from enum import Enum, unique
import importlib
from importlib import metadata, util
from io import StringIO
import os
import socket
import threading
import time
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import patch
from uuid import UUID


PORT = 14840
ENDPOINT = "opc.tcp://127.0.0.1:14840/sentinel/"
NAMESPACE = "urn:sentinel:simulator:words"
INDEX = 17  # Deliberately different from any usual default SDK index.


class ForbiddenOperation(BaseException):
    """An offline guard failure must escape the worker's error isolation."""


def forbidden(*args, **kwargs):
    raise ForbiddenOperation("Unexpected network, event loop, thread, or blocking operation")


def run_immediately(coro):
    """Every SDK method and virtual sleep completes without ever suspending."""
    try:
        coro.send(None)
    except StopIteration as result:
        return result.value
    finally:
        coro.close()
    raise ForbiddenOperation("An in-memory coroutine unexpectedly suspended")


@unique
class StatusCodes(Enum):
    Good = 0
    BadWaitingForInitialData = 1
    BadNoCommunication = 2


class VariantType(Enum):
    UInt16 = 1


class SecurityPolicyType(Enum):
    NoSecurity = 1


class AnonymousIdentityToken:
    pass


@dataclass(frozen=True)
class NodeId:
    Identifier: str
    NamespaceIndex: int


@dataclass(frozen=True)
class QualifiedName:
    Name: str
    NamespaceIndex: int


@dataclass(frozen=True)
class Variant:
    Value: int
    VariantType: VariantType

    def __post_init__(self):
        if type(self.Value) is not int or not 0 <= self.Value <= 65535:
            raise ForbiddenOperation(f"Not a UInt16: {self.Value!r}")
        if self.VariantType is not VariantType.UInt16:
            raise ForbiddenOperation(f"Not a UInt16 variant: {self.VariantType!r}")


@dataclass(frozen=True)
class StatusCode:
    value: StatusCodes


@dataclass(frozen=True)
class DataValue:
    Value: Variant = None
    StatusCode: StatusCode = StatusCode(StatusCodes.Good)


UA = SimpleNamespace(**{cls.__name__: cls for cls in (
    StatusCodes, VariantType, SecurityPolicyType, AnonymousIdentityToken, NodeId,
    QualifiedName, Variant, StatusCode, DataValue,
)})


class SdkFailure(OSError):
    pass


class NodeDouble:
    def __init__(self, server, name):
        self.server = server
        self.name = name
        self.access = {"AccessLevel": {"CurrentRead", "CurrentWrite"},
                       "UserAccessLevel": {"CurrentRead", "CurrentWrite"}}
        self.data = None

    async def set_read_only(self):
        self.server.test.assertIsNone(self.data)
        self.server.scenario.record("read_only", self.name)
        for bits in self.access.values():
            bits.discard("CurrentWrite")

    async def write_data_value(self, value):
        test = self.server.test
        test.assertEqual(self.access, {"AccessLevel": {"CurrentRead"},
                                       "UserAccessLevel": {"CurrentRead"}})
        test.assertIs(type(value), DataValue)
        test.assertIs(type(value.StatusCode), StatusCode)
        status = value.StatusCode.value
        test.assertIs(type(status), StatusCodes)
        if status is StatusCodes.Good:
            test.assertIs(type(value.Value), Variant)
        else:
            test.assertIsNone(value.Value, "Bad status must not carry a word, including zero")
        if not self.server.started:
            test.assertIs(status, StatusCodes.BadWaitingForInitialData)
        else:
            test.assertIsNot(status, StatusCodes.BadWaitingForInitialData)
        self.server.scenario.record("write", self.name, value)
        self.data = value


class ObjectsDouble:
    def __init__(self, server):
        self.server = server

    async def add_variable_with_id(self, nodeid, qname, value):
        test = self.server.test
        test.assertTrue(self.server.initialized)
        test.assertFalse(self.server.started)
        test.assertEqual(self.server.settings.get("namespace"), NAMESPACE)
        test.assertIs(type(nodeid), NodeId)
        name = nodeid.Identifier
        test.assertIs(type(name), str)
        test.assertEqual(nodeid.NamespaceIndex, INDEX)
        test.assertIs(type(qname), QualifiedName)
        test.assertEqual(qname, QualifiedName(name, INDEX))
        test.assertIs(type(value), Variant)
        test.assertEqual(value, Variant(0, VariantType.UInt16))  # Declaration, not an initial sample.
        test.assertNotIn(name, self.server.variables)
        self.server.scenario.record("create", name)
        node = NodeDouble(self.server, name)
        self.server.variables[name] = node
        return node


class ServerDouble:
    def __init__(self, scenario):
        self.scenario, self.test = scenario, scenario.test
        self.nodes = SimpleNamespace(objects=ObjectsDouble(self))
        self.variables = {}
        self.initialized = self.started = False
        self.resource_active = False
        self.resource_releases = 0
        self.settings = {}
        self._socket_address = None

    async def init(self):
        self.scenario.record("init")
        self.initialized = True

    def configure(self, operation, value):
        self.test.assertTrue(self.initialized)
        self.test.assertFalse(self.started)
        self.test.assertNotIn(operation, self.settings)
        self.scenario.record(operation, value)
        self.settings[operation] = value

    async def set_application_uri(self, uri):
        self.configure("application", uri)

    def allow_remote_admin(self, allowed):
        self.configure("admin", allowed)

    def set_security_policy(self, policies):
        self.configure("security", policies)

    def set_identity_tokens(self, tokens):
        self.configure("identity", tokens)

    def set_endpoint(self, endpoint):
        self.configure("endpoint", endpoint)

    @property
    def socket_address(self):
        return self._socket_address

    @socket_address.setter
    def socket_address(self, address):
        self.configure("bind", address)
        self._socket_address = address

    async def register_namespace(self, uri):
        self.configure("namespace", uri)
        return INDEX

    async def start(self):
        test = self.test
        test.assertTrue(self.initialized)
        test.assertFalse(self.started)
        expected = {"admin": False, "security": [SecurityPolicyType.NoSecurity],
                    "identity": [AnonymousIdentityToken], "endpoint": ENDPOINT,
                    "bind": ("127.0.0.1", PORT), "namespace": NAMESPACE}
        settings = self.settings.copy()
        uri = settings.pop("application")
        test.assertTrue(uri.startswith("urn:uuid:"))
        test.assertEqual(uri, "urn:uuid:" + str(UUID(uri[len("urn:uuid:"):])))
        test.assertEqual(settings, expected)
        test.assertIs(settings["admin"], False)
        waiting = DataValue(StatusCode=StatusCode(StatusCodes.BadWaitingForInitialData))
        test.assertEqual(self.values(), dict.fromkeys(self.scenario.names, waiting))
        self.scenario.record("start")
        test.assertFalse(self.resource_active)
        self.resource_active = True
        if self.scenario.fail_after_acquire:
            raise SdkFailure("synthetic start failure after resource acquisition")
        self.started = True

    async def stop(self):
        self.scenario.record("stop")
        if self.resource_active:
            self.resource_active = False
            self.resource_releases += 1
        self.started = False

    def values(self):
        return {name: node.data for name, node in self.variables.items()}


class Scenario:
    def __init__(self, test, rounds, *, stations=frozenset({5, 6}), hook=None,
                 fail_after_acquire=False):
        self.test, self.stations = test, stations
        self.names = {f"S{address}.{word}" for address in stations for word in ("IW", "QW")}
        self.rounds = list(rounds)
        self.hook = hook or (lambda operation: None)
        self.fail_after_acquire = fail_after_acquire
        self.events, self.frames = [], []
        self.stopped = False
        self.next_round = 0
        self.probe = None
        self.server = None

    def record(self, operation, *details):
        if len(self.events) >= 512:
            forbidden()
        self.events.append((operation, *details))
        self.hook(operation)

    def make_server(self):
        self.test.assertIsNone(self.server, "SDK server must not be retried or restarted")
        self.record("server")
        self.server = ServerDouble(self)
        return self.server

    def snapshot(self):
        self.test.assertTrue(self.server.started)
        self.test.assertFalse(self.stopped)
        if self.next_round >= len(self.rounds):
            forbidden()
        rows, self.probe = self.rounds[self.next_round]
        self.next_round += 1
        self.record("snapshot")
        return rows

    def current(self):
        self.test.assertIsNotNone(self.probe, "Each snapshot's current check is single-use")
        result, self.probe = self.probe, None
        self.record("current")
        return result

    async def sleep(self, seconds):
        self.test.assertFalse(self.stopped)
        self.test.assertGreater(seconds, 0)
        self.test.assertAlmostEqual(seconds, 0.25, delta=0.05)
        self.frames.append(self.server.values())
        self.record("sleep", seconds)
        if self.next_round >= len(self.rounds):
            self.stopped = True

    def reader(self, module):
        return module.OpcUaReader(PORT, self.stations, self.snapshot, current=self.current,
                                  stopping=lambda: self.stopped, report=self.test.report)


def good(word):
    return DataValue(Value=Variant(word, VariantType.UInt16), StatusCode=StatusCode(StatusCodes.Good))


BAD = DataValue(StatusCode=StatusCode(StatusCodes.BadNoCommunication))


class ManualThread:
    """A daemon is captured and can be stepped; it is never scheduled."""

    def __init__(self, target, args, kwargs, daemon):
        self.run = lambda: target(*args, **kwargs)
        self.daemon = daemon
        self.ident = None
        self.active = self.ran = False
        self.joins = []

    def start(self):
        if self.ident is not None:
            forbidden()
        self.ident = 142

    def execute(self):
        if self.ident is None or self.ran:
            forbidden()
        self.ran = self.active = True
        try:
            self.run()
        finally:
            self.active = False

    def is_alive(self):
        return self.active

    def join(self, timeout=None):
        if timeout is None or not 0 <= timeout <= 0.5:
            forbidden()
        self.joins.append((timeout, self.active))
        if self.ident is None:
            raise RuntimeError("Not started")


class OpcUaReaderTest(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.replace = lambda target, name, **kw: stack.enter_context(patch.object(target, name, **kw))
        self.sdk = None
        self.loads = []
        self.threads = []
        self.notice = StringIO()
        stack.enter_context(redirect_stderr(self.notice))
        self.replace(os, "write", new=self.notice_write)

        class NoSocket(socket.socket):
            __new__ = staticmethod(forbidden)

        self.replace(socket, "socket", new=NoSocket)
        for name in ("socketpair", "create_server", "create_connection", "getaddrinfo",
                     "getfqdn", "gethostbyname", "gethostbyname_ex", "gethostbyaddr", "getnameinfo"):
            self.replace(socket, name, new=forbidden)
        self.replace(time, "sleep", new=forbidden)
        self.replace(asyncio.BaseEventLoop, "__init__", new=forbidden)
        for name in ("new_event_loop", "set_event_loop", "get_event_loop", "get_running_loop"):
            self.replace(asyncio, name, new=forbidden)
        self.replace(asyncio, "sleep", new=forbidden)
        self.run_hook = self.replace(asyncio, "run", side_effect=self.run_captured)
        self.thread_hook = self.replace(threading, "Thread", side_effect=self.make_thread)
        self.requirement = "3.0.1"
        self.replace(metadata, "version", new=self.sdk_version)
        self.replace(builtins, "__import__", new=self.guard_import(builtins.__import__))
        self.replace(importlib, "import_module", new=self.guard_import(importlib.import_module))
        self.allow_worker = False
        self.module = importlib.import_module("sentinel.protocols.opcua_read")
        self.application_ids = []
        self.replace(self.module, "uuid", new=SimpleNamespace(uuid4=self.next_uuid))

    def next_uuid(self):
        identifier = UUID(int=len(self.application_ids) + 1, version=4)
        self.application_ids.append(identifier)
        return identifier

    def report(self, message):
        # Bypass the shared stderr reporter's own notice thread; never write a real fd.
        self.notice.write(message + "\n")

    def notice_write(self, fd, data):
        self.assertEqual(fd, 2)
        self.notice.write(bytes(data).decode("utf-8"))
        return len(data)

    def guard_import(self, original):
        def checked(name, *args, **kwargs):
            if name.lstrip(".").split(".", 1)[0] == "asyncua":
                self.assert_worker()
                if self.sdk is None or name != "asyncua":
                    forbidden()
                self.loads.append("import")
                return self.sdk
            return original(name, *args, **kwargs)
        return checked

    def assert_worker(self):
        if not self.allow_worker or not any(thread.active for thread in self.threads):
            forbidden()

    def sdk_version(self, distribution):
        self.assert_worker()
        self.assertEqual(distribution, "asyncua")
        self.loads.append("version")
        if self.requirement is None:
            raise metadata.PackageNotFoundError(distribution)
        return self.requirement

    def run_captured(self, coro, **kwargs):
        try:
            self.assert_worker()
        except BaseException:
            coro.close()
            raise
        self.loads.append("run")
        return run_immediately(coro)

    def make_thread(self, group=None, target=None, name=None, args=(), kwargs=None, *, daemon=None):
        if not self.allow_worker or len(self.threads) >= 8:
            forbidden()
        thread = ManualThread(target, args, kwargs or {}, daemon)
        self.threads.append(thread)
        return thread

    def drive(self, scenario):
        reader = scenario.reader(self.module)
        try:
            run_immediately(reader._serve(scenario.make_server, UA, scenario.sleep))
        finally:
            reader.close()

    def test_fresh_import_checks_no_dependency_and_starts_nothing(self):
        spec = util.spec_from_file_location("_opcua_import_probe", self.module.__file__)
        module = util.module_from_spec(spec)
        spec.loader.exec_module(module)
        self.assertTrue(callable(module.OpcUaReader))
        self.assertEqual(self.loads, [])
        self.thread_hook.assert_not_called()
        self.run_hook.assert_not_called()
        self.assertEqual(self.notice.getvalue(), "")

    def test_sdk_configuration_initial_state_and_one_snapshot_per_round(self):
        grants = [0, 5, 125]

        def mutate_caller_list(operation):
            if operation == "init":
                grants[:] = [7]

        scenario = Scenario(self, [(((125, 65535, 0), (0, 0, 65535), (5, 32768, 0x1234)), True)],
                            stations=grants, hook=mutate_caller_list)
        self.drive(scenario)
        events = scenario.events
        ops = [event[0] for event in events]
        self.assertEqual(ops[:2], ["server", "init"])
        start = ops.index("start")
        self.assertEqual(ops[start:], ["start", "snapshot", "current"] + ["write"] * 6 + ["sleep", "stop"])
        for name in scenario.names:
            history = [event[0] for event in events[:start] if len(event) >= 2 and event[1] == name]
            self.assertEqual(history, ["create", "read_only", "write"])
            self.assertGreater(events.index(("create", name)), events.index(("namespace", NAMESPACE)))
        self.assertEqual(scenario.frames, [{
            "S0.IW": good(0), "S0.QW": good(65535), "S5.IW": good(32768),
            "S5.QW": good(0x1234), "S125.IW": good(65535), "S125.QW": good(0),
        }])

    def test_each_sdk_instance_gets_a_new_application_uri(self):
        instances = [Scenario(self, [((), True)]) for _ in range(2)]
        for scenario in instances:
            self.drive(scenario)
        uris = [scenario.server.settings["application"] for scenario in instances]
        self.assertEqual(len(self.application_ids), 2)
        self.assertEqual(uris, [f"urn:uuid:{identifier}" for identifier in self.application_ids])

    def test_missing_station_busy_and_project_replacement_do_not_publish_old_words(self):
        scenario = Scenario(self, [
            (((5, 4, 9), (6, 8, 11)), True),
            (((5, 7, 0),), True),  # S6 absent; STOP target for the remaining S5 is valid zero.
            (None, False),         # Busy snapshot.
            (((5, 60, 61), (6, 62, 63)), False),  # Lock busy/replaced after copying.
            ((), True),            # Current project has no approved stations.
            (((6, 12, 0),), True),  # A new current probe restores Good.
        ])
        self.drive(scenario)
        no_words = dict.fromkeys(scenario.names, BAD)
        self.assertEqual(scenario.frames, [
            {"S5.IW": good(4), "S5.QW": good(9), "S6.IW": good(8), "S6.QW": good(11)},
            {**no_words, "S5.IW": good(7), "S5.QW": good(0)},
            no_words, no_words, no_words,
            {**no_words, "S6.IW": good(12), "S6.QW": good(0)},
        ])
        ops = [event[0] for event in scenario.events]
        self.assertEqual(ops.count("snapshot"), len(scenario.rounds))
        publications = scenario.events[ops.index("start") + 1:]
        batches, batch = [], []
        for event in publications:
            if event[0] == "sleep":
                batches.append(batch)
                batch = []
            else:
                batch.append(event)
        self.assertEqual(batch, [("stop",)])
        self.assertEqual(len(batches), len(scenario.rounds))
        for index, (batch, frame) in enumerate(zip(batches, scenario.frames)):
            prefix = [("snapshot",), ("current",)]
            if index == 2 and ("current",) not in batch:  # No copied Runtime on busy.
                prefix = [("snapshot",)]
            self.assertEqual(batch[:len(prefix)], prefix)
            self.assertCountEqual(batch[len(prefix):], [("write", name, value) for name, value in frame.items()])

    def test_one_malformed_row_makes_the_whole_probe_bad_then_recovers(self):
        first = (5, 4, 9)
        malformed = [[], [first], True, (first, [6, 8, 11]), (first, (6, 8)),
                     (first, (6, 8, 11, 12)), (first, (5, 8, 11)),
                     (first, (7, 8, 11)), (first, (2, 8, 11)),
                     (first, (-1, 8, 11)), (first, (126, 8, 11)),
                     (first, (True, 8, 11)), (first, (6.0, 8, 11)),
                     (first, (6, True, 11)), (first, (6, 8, False)),
                     (first, (6, 8.0, 11)), (first, (6, 8, 11.0)),
                     (first, (6, -1, 11)), (first, (6, 8, -1)),
                     (first, (6, 65536, 11)), (first, (6, 8, 65536))]
        valid = ((5, 100, 101), (6, 102, 103))
        recovery = {"S5.IW": good(100), "S5.QW": good(101), "S6.IW": good(102), "S6.QW": good(103)}
        for rows in malformed:
            with self.subTest(rows=rows):
                scenario = Scenario(self, [(valid, True), (rows, True), (valid, True)])
                self.drive(scenario)
                self.assertEqual(scenario.frames, [recovery, dict.fromkeys(scenario.names, BAD), recovery])
                ops = [op[0] for op in scenario.events]
                change = [i for i, op in enumerate(ops) if op == "snapshot"][1]
                next_sleep = ops.index("sleep", change)
                writes = [event for event in scenario.events[change:next_sleep] if event[0] == "write"]
                self.assertCountEqual(writes, [("write", name, BAD) for name in scenario.names])

    def test_stop_at_phase_boundaries_does_not_publish_or_take_another_probe(self):
        for boundary in ("init", "namespace", "read_only", "start", "snapshot", "current", "sleep"):
            with self.subTest(boundary=boundary):
                scenario = Scenario(self, [(((5, 4, 9),), True)] * 2)

                def stop_at(operation):
                    if operation == boundary:
                        scenario.stopped = True

                scenario.hook = stop_at
                self.drive(scenario)
                ops = [event[0] for event in scenario.events]
                self.assertEqual(ops.count("stop"), 1)
                self.assertEqual(ops[-2:], [boundary, "stop"])
                self.assertEqual(ops.count("snapshot"), int(boundary in ("snapshot", "current", "sleep")))
                if boundary in ("init", "namespace", "read_only"):
                    self.assertNotIn("start", ops)
                if boundary != "sleep":
                    self.assertNotIn("sleep", ops)
                    if "start" in ops:
                        self.assertNotIn("write", ops[ops.index("start") + 1:])

    def test_adapter_close_during_value_construction_prevents_write(self):
        for status in StatusCodes:
            with self.subTest(status=status):
                sample = None if status is StatusCodes.BadNoCommunication else ((5, 1, 1),)
                scenario = Scenario(self, [(sample, True)])
                reader = scenario.reader(self.module)

                def build(**kwargs):
                    value = DataValue(**kwargs)
                    if value.StatusCode.value is status:
                        reader.close()
                    return value

                with patch.object(UA, "DataValue", build):
                    run_immediately(reader._serve(scenario.make_server, UA, scenario.sleep))
                self.assertEqual(scenario.events[-1], ("stop",))
                self.assertFalse(any(event[0] == "write" and event[2].StatusCode.value is status
                                     for event in scenario.events))
                self.assertEqual(scenario.frames, [])
                self.assertEqual(self.notice.getvalue(), "")

    def test_guard_after_value_construction_and_failed_invalidation(self):
        for fail in (False, True):
            with self.subTest(fail=fail):
                valid = True

                def build(**kwargs):
                    nonlocal valid
                    value = DataValue(**kwargs)
                    if value == good(9):
                        valid = False
                    return value

                def on_write(op):
                    if op == "write" and scenario.events[-1][2] == BAD and fail:
                        raise SdkFailure("synthetic invalidation failure")

                scenario = Scenario(self, [(((5, 4, 9), (6, 8, 11)), lambda: valid)], hook=on_write)
                with patch.object(UA, "DataValue", build):
                    self.drive(scenario)
                writes = [event[1:] for event in scenario.events if event[0] == "write"
                          and event[2].StatusCode.value is StatusCodes.Good]
                self.assertEqual(writes, [("S5.IW", good(4))])
                self.assertEqual(scenario.server.resource_releases, 1)
                self.assertEqual(scenario.next_round, 1)
                if fail:
                    self.assertIn("wegen eines Fehlers beendet", self.notice.getvalue())
                    self.assertEqual(scenario.frames, [])
                    self.assertEqual(scenario.events[-2:], [("write", "S5.IW", BAD), ("stop",)])
                else:
                    self.assertEqual(scenario.frames, [dict.fromkeys(scenario.names, BAD)])

    def test_full_batch_last_await_retires_all_250_nodes(self):
        stations = frozenset(range(126)) - {2}
        words = tuple((address, address, 65535) for address in stations)
        written = []
        checks = 0

        def recheck():
            nonlocal checks
            checks += 1
            return len(written) < 250

        scenario = Scenario(self, [(words, recheck)], stations=stations)
        record = scenario.record

        def compact(operation, *details):
            # Keep the ordinary event budget; only collect the actual publication.
            if operation == "write" and scenario.server.started:
                written.append(details)
            elif operation not in ("write", "create", "read_only"):
                record(operation, *details)

        scenario.record = compact
        self.drive(scenario)
        self.assertEqual((checks, len(written)), (251, 500))
        self.assertEqual(written[0], ("S0.IW", good(0)))
        self.assertEqual(written[249], ("S125.QW", good(65535)))
        self.assertEqual(scenario.frames, [dict.fromkeys(scenario.names, BAD)])
        self.assertCountEqual(written[250:], scenario.frames[0].items())
        self.assertEqual(self.notice.getvalue(), "")

    def test_cleanup_after_init_partial_configuration_and_start_failure(self):
        for stage in ("init", "read_only", "start"):
            with self.subTest(stage=stage):
                def fail_at(operation):
                    if operation == stage:
                        raise SdkFailure("synthetic SDK failure")

                self.notice.seek(0)
                self.notice.truncate()
                scenario = Scenario(self, [], hook=fail_at)
                self.drive(scenario)
                self.assertRegex(self.notice.getvalue().lower(), r"opc[ -]?ua")
                ops = [event[0] for event in scenario.events]
                self.assertEqual(ops.count("server"), 1)
                self.assertEqual(ops.count(stage), 1)
                self.assertEqual(ops[-2:], [stage, "stop"])
                self.assertNotIn("snapshot", ops)
                self.assertNotIn("sleep", ops)

    def test_cleanup_error_is_reported_without_retry(self):
        def fail_on_stop(operation):
            if operation == "stop":
                raise SdkFailure("synthetic cleanup failure")

        scenario = Scenario(self, [((), True)], hook=fail_on_stop)
        self.drive(scenario)
        self.assertEqual([event[0] for event in scenario.events].count("stop"), 1)
        self.assertRegex(self.notice.getvalue().lower(), r"opc[ -]?ua")

    def test_worker_lazily_requires_exact_sdk_version_no_retry(self):
        self.allow_worker = True
        runtime = SimpleNamespace(version_info=(3, 11))
        self.replace(self.module, "sys", new=runtime)
        cases = [(version, (3, 11)) for version in (None, "3.0.0", "3.0.2", "3.0.1+local", "3.0.1rc1")]
        for version, python in cases + [("3.0.1", (3, 10))]:
            with self.subTest(version=version, python=python):
                runtime.version_info = python
                self.loads.clear()
                self.notice.seek(0)
                self.notice.truncate()
                self.requirement = version
                reader = Scenario(self, []).reader(self.module)
                count = len(self.threads)
                reader.start()
                self.assertEqual(len(self.threads), count + 1)
                thread = self.threads[-1]
                self.assertIs(thread.daemon, True)
                self.assertEqual(self.loads, [])
                thread.execute()
                self.assertEqual(self.loads, ["version"])
                self.assertRegex(self.notice.getvalue().lower(), r"opc[ -]?ua")
                self.assertIn("3.0.1", self.notice.getvalue())
                reader.start()
                self.assertEqual(len(self.threads), count + 1)
                reader.close()
                self.assertTrue(thread.joins)
        self.run_hook.assert_not_called()

    def enable_pinned_sdk(self, scenario):
        self.allow_worker = True
        # Exercise the supported-Python branch even on the simulator's Python 3.9 baseline.
        self.replace(self.module, "sys", new=SimpleNamespace(version_info=(3, 11)))
        self.sdk = ModuleType("asyncua")
        self.sdk.Server, self.sdk.ua = scenario.make_server, UA
        self.replace(asyncio, "sleep", new=scenario.sleep)

    def test_worker_releases_resource_after_partial_sdk_start_failure_without_retry(self):
        scenario = Scenario(self, [], fail_after_acquire=True)
        self.enable_pinned_sdk(scenario)
        factory = self.replace(self.sdk, "Server", wraps=scenario.make_server)
        reader = scenario.reader(self.module)
        try:
            reader.start()
            self.assertEqual(len(self.threads), 1)
            self.threads[0].execute()
            self.assertFalse(scenario.server.resource_active)
            self.assertEqual(scenario.server.resource_releases, 1)
            self.assertFalse(scenario.stopped)
            reader.start()
        finally:
            reader.close()

        self.thread_hook.assert_called_once()
        self.run_hook.assert_called_once()
        factory.assert_called_once_with()
        self.assertEqual(self.loads, ["version", "import", "run"])
        ops = [event[0] for event in scenario.events]
        self.assertEqual(ops[ops.index("start"):], ["start", "stop"])
        self.assertEqual(ops.count("stop"), 1)
        self.assertEqual(scenario.server.resource_releases, 1)
        self.assertIn("konnte nicht gestartet werden", self.notice.getvalue())

    def test_pinned_sdk_worker_ends_on_write_error_and_cleans_up_once(self):
        def fail_on_update(operation):
            if operation == "write" and scenario.server.started:
                raise SdkFailure("synthetic write failure")

        scenario = Scenario(self, [(((5, 4, 9),), True)], hook=fail_on_update)
        self.enable_pinned_sdk(scenario)
        reader = scenario.reader(self.module)
        reader.start()
        self.assertEqual(self.loads, [])
        self.assertEqual(scenario.events, [])
        self.assertEqual(len(self.threads), 1)
        thread = self.threads[0]
        self.assertIs(thread.daemon, True)
        thread.execute()
        self.assertEqual(self.loads, ["version", "import", "run"])
        ops = [event[0] for event in scenario.events]
        self.assertEqual(ops[ops.index("start"):], ["start", "snapshot", "current", "write", "stop"])
        self.assertRegex(self.notice.getvalue().lower(), r"opc[ -]?ua")
        reader.start()
        self.assertEqual(len(self.threads), 1)
        reader.close()
        self.assertTrue(thread.joins)

    def test_close_while_worker_is_active_has_bounded_join_and_no_new_round(self):
        scenario = Scenario(self, [(((5, 4, 9),), True)] * 2)
        self.enable_pinned_sdk(scenario)
        reader = scenario.reader(self.module)

        def close_on_sleep(operation):
            if operation == "sleep":
                reader.close()

        scenario.hook = close_on_sleep
        reader.start()
        self.assertEqual(len(self.threads), 1)
        thread = self.threads[0]
        thread.execute()
        self.assertEqual(len(thread.joins), 1)
        budget, was_active = thread.joins[0]
        self.assertGreater(budget, 0)
        self.assertLessEqual(budget, 0.5)
        self.assertTrue(was_active)
        self.assertEqual(scenario.next_round, 1)
        self.assertEqual([event[0] for event in scenario.events][-2:], ["sleep", "stop"])
        self.assertEqual(self.notice.getvalue(), "")


if __name__ == "__main__":
    unittest.main()
