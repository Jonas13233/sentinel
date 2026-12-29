"""Offline regressions for opt-in MQTT 3.1.1 simulator telemetry.

Packet vectors derive from OASIS MQTT Version 3.1.1 (29 October 2014):
https://docs.oasis-open.org/mqtt/mqtt/v3.1.1/os/mqtt-v3.1.1-os.html
No broker, listener, real sockets, sleeps, worker scheduling or project writes.
Tests inject changes before the final check; they do not prove atomicity
between the check and socket entry.
"""

from contextlib import ExitStack, contextmanager, redirect_stderr, redirect_stdout
from http.server import ThreadingHTTPServer
import importlib
import importlib.util
from io import StringIO
import os
import secrets
import signal
import socket
import threading
import time
import unittest
from unittest.mock import Mock, patch

from sentinel.native.rust_mqtt import LIBRARY, RustMqtt


PORT = 18830
OPT_IN = ["--bind", "127.0.0.1", "--local-mqtt-port", str(PORT), "--mqtt-station", "5"]
TOPIC_BYTES = b"sentinel/simulator/v1/words"
CONNACK_OK = bytes.fromhex("20 02 00 00")
DISCONNECT = bytes.fromhex("e0 00")
EMPTY_BODY = b'{"version":1,"stations":[]}'
BODY = b'{"version":1,"stations":[{"address":5,"inputs":3072,"outputs":0}]}'
ROWS = ((5, 3072, 0),)


def expected_publish(body):
    # These fixtures fit in a one-byte Remaining Length; no production encoder.
    return bytes((0x30, 2 + len(TOPIC_BYTES) + len(body), 0, len(TOPIC_BYTES))) + TOPIC_BYTES + body


class ForbiddenOperation(BaseException):
    """Bypass the adapter's deliberate catch of ordinary transport errors."""


def forbidden(*args, **kwargs):
    raise ForbiddenOperation("Unexpected network, blocking, or unbounded test operation")


class OfflineTest(unittest.TestCase):
    def setUp(self):
        self.patches = ExitStack()
        self.addCleanup(self.patches.close)

        # Guard module imports as well. Unlike a Mock, this remains a type.
        class NoSocket(socket.socket):
            __new__ = staticmethod(forbidden)

        self.patches.enter_context(patch.object(socket, "socket", NoSocket))
        for name in ("socketpair", "create_server", "create_connection", "getaddrinfo", "getfqdn",
                     "gethostbyname", "gethostbyname_ex", "gethostbyaddr", "getnameinfo"):
            self.patches.enter_context(patch.object(socket, name, forbidden))

    def replace(self, target, name, **kwargs):
        return self.patches.enter_context(patch.object(target, name, **kwargs))


class PacketTest(OfflineTest):
    def setUp(self):
        super().setUp()
        self.mqtt = importlib.import_module("sentinel.protocols.mqtt_publish")

    def test_fresh_module_execution_starts_no_threads_or_diagnostics(self):
        spec = importlib.util.spec_from_file_location("_mqtt_import_probe", self.mqtt.__file__)
        module = importlib.util.module_from_spec(spec)
        with patch.object(threading, "Thread", forbidden), patch.object(os, "write", forbidden):
            spec.loader.exec_module(module)

    def test_remaining_length_from_spec_and_boundaries(self):
        # §2.2.3, Table 2.4 (64, 128 and 321), plus all width transitions.
        for length, wire in ((0, "00"), (64, "40"), (127, "7f"), (128, "80 01"),
                             (321, "c1 02"), (16383, "ff 7f"), (16384, "80 80 01"),
                             (2097151, "ff ff 7f"), (2097152, "80 80 80 01"),
                             (268435455, "ff ff ff 7f")):
            with self.subTest(length=length):
                self.assertEqual(self.mqtt.remaining_length(length), bytes.fromhex(wire))
        for invalid in (-1, 268435456, True, 128.0, "128", None):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                self.mqtt.remaining_length(invalid)

    def test_utf8_field_counts_bytes_and_enforces_mqtt_limits(self):
        # §1.5.3.1, Figure 1.2: 'A' plus U+2A6D4 is five bytes, not two.
        self.assertEqual(self.mqtt.utf8_field("A\U0002a6d4"), bytes.fromhex("00 05 41 f0 aa 9b 94"))
        self.assertEqual(self.mqtt.utf8_field("\ufeffx"), b"\x00\x04\xef\xbb\xbfx")
        boundary = "ä" * 32767 + "x"
        self.assertEqual(self.mqtt.utf8_field(boundary), b"\xff\xff" + boundary.encode("utf-8"))
        for invalid in ("\x00", "\x01", "\ud800", "\udfff", "\ufdd0", "\U0010ffff", "ä" * 32768, b"x", None):
            with self.subTest(invalid=repr(invalid)[:60]), self.assertRaises(ValueError):
                self.mqtt.utf8_field(invalid)

    def test_connect_wire_format_and_portable_ids(self):
        # §3.1: level 4, Clean Session only, Keep Alive 0, no auxiliary fields.
        self.assertEqual(self.mqtt.connect_packet("abc"), bytes.fromhex(
            "10 0f 00 04 4d 51 54 54 04 02 00 00 00 03 61 62 63"))
        self.assertEqual(self.mqtt.connect_packet("Z0" * 11 + "a")[-25:], b"\x00\x17" + b"Z0" * 11 + b"a")
        for invalid in ("", "a" * 24, "ä", "a_b", "a-b", "a b", "a\x00", "１２", b"abc", None):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                self.mqtt.connect_packet(invalid)

    def test_publish_qos_zero_and_disconnect(self):
        # §§3.3/4.3.1: no flags, packet identifier or PUBACK; §3.14: DISCONNECT.
        self.assertEqual(self.mqtt.publish_packet("t/ä", b"1"), bytes.fromhex("30 07 00 04 74 2f c3 a4 31"))
        self.assertEqual(self.mqtt.publish_packet("t", b""), b"\x30\x03\x00\x01t")
        self.assertEqual(self.mqtt.publish_packet("t", b"\x00\xff"), b"\x30\x05\x00\x01t\x00\xff")
        self.assertEqual(self.mqtt.DISCONNECT, DISCONNECT)
        self.assertEqual(self.mqtt.TOPIC, TOPIC_BYTES.decode("ascii"))
        # §4.7.3: topic names are not filters; reject control characters too.
        for invalid in ("", "t/+", "t/#", "t\x00x", "t\nx", "t\x7f", "t\x9f", b"t", None):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                self.mqtt.publish_packet(invalid, b"1")
        for invalid in ("1", 1, None):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                self.mqtt.publish_packet("t", invalid)

    def test_telemetry_exact_compact_sorted_schema_and_empty_list(self):
        self.assertEqual(self.mqtt.telemetry_payload(ROWS), BODY)
        self.assertEqual(self.mqtt.telemetry_payload(((125, 65535, 0), (0, 0, 65535))),
                         b'{"version":1,"stations":[{"address":0,"inputs":0,"outputs":65535},'
                         b'{"address":125,"inputs":65535,"outputs":0}]}')
        self.assertEqual(self.mqtt.telemetry_payload(()), EMPTY_BODY)

    def test_telemetry_rejects_malformed_or_ambiguous_station_words(self):
        cases = (None, [], list(ROWS), ([5, 0, 0],), ((5, 0),), ((5, 0, 0, 0),), ROWS + ((5, 0, 0),),
                 ((2, 0, 0),), ((-1, 0, 0),), ((126, 0, 0),), ((True, 0, 0),), ((5.0, 0, 0),),
                 ((5, False, 0),), ((5, 0, True),), ((5, 1.0, 0),), ((5, 0, 1.0),),
                 ((5, -1, 0),), ((5, 0, -1),), ((5, 65536, 0),), ((5, 0, 65536),))
        for invalid in cases:
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                self.mqtt.telemetry_payload(invalid)


class ManualThread:
    """Capture the public Thread boundary without running any side thread."""

    def __init__(self, group=None, target=None, name=None, args=(), kwargs=None, *, daemon=None):
        self.entry = lambda: target(*args, **(kwargs or {}))
        self.daemon = daemon
        self.ident = None
        self.started = self.active = self.finished = False
        self.joins = []

    def start(self):
        if self.started:
            forbidden()
        self.started = True
        self.ident = 42

    def is_alive(self):
        return self.active

    def join(self, timeout=None):
        if not self.started:
            raise RuntimeError("Not started")
        self.joins.append((timeout, self.active))
        if timeout is None or not 0 <= timeout <= 0.5:
            forbidden()

    def run_captured_target(self):
        if not self.started or self.active or self.finished:
            forbidden()
        self.active = True
        try:
            self.entry()
        finally:
            self.active = False
            self.finished = True


class VirtualEvent:
    def __init__(self, scenario):
        self.scenario = scenario
        self.flag = False

    def set(self):
        self.flag = True

    def clear(self):
        self.flag = False

    def is_set(self):
        return self.flag

    def wait(self, timeout=None):
        if not self.flag:
            self.scenario.waits.append(timeout)
            if timeout is None or not 0 <= timeout <= 2 or len(self.scenario.waits) > 12:
                forbidden()
            self.scenario.now += timeout
        return self.flag


class MemorySocket:
    """Limit every response to one byte and enforce the software I/O budget."""

    def __init__(self, scenario, ack, on_stage, on_close):
        self.scenario = scenario
        self.ack = ack
        self.on_stage = on_stage
        self.on_close = on_close
        self.created = scenario.now
        self.timeout = None
        self.sent = []
        self.connected = False
        self.reads = 0
        self.closed = None

    def settimeout(self, seconds):
        if not 0 < seconds <= 2:
            forbidden()
        self.timeout = seconds
        self.on_stage("settimeout")

    def check_io(self):
        remaining = self.created + 2 - self.scenario.now
        if self.closed is not None or self.timeout is None or remaining <= 0 or self.timeout > remaining + 1e-9:
            forbidden()

    def connect(self, address):
        self.check_io()
        if self.connected or address != ("127.0.0.1", PORT):
            forbidden()
        self.connected = True
        self.on_stage("connect")

    def sendall(self, data):
        self.check_io()
        if not self.connected or not data or len(self.sent) >= 3:
            forbidden()
        self.sent.append(bytes(data))
        self.on_stage({0x10: "CONNECT", 0x30: "PUBLISH", 0xe0: "DISCONNECT"}.get(data[0], "other"))

    def recv(self, size):
        self.check_io()
        self.reads += 1
        if not self.connected or not self.sent or self.sent[0][0] != 0x10 or not 1 <= size <= 4 or self.reads > 5:
            forbidden()
        head, self.ack = self.ack[:1], self.ack[1:]
        self.on_stage(f"recv{self.reads}")
        return head

    def close(self):
        self.closed = self.scenario.now
        self.on_close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


class Scenario:
    def __init__(self):
        self.now = 10.0
        self.waits, self.streams, self.threads, self.events = [], [], [], []
        self.plan = []
        self.stopped = False

    def clock(self):
        return self.now

    def stopping(self):
        return self.stopped

    def stop(self):
        self.stopped = True

    def add_exchange(self, ack=CONNACK_OK, on_stage=lambda stage: None, on_close=lambda: None):
        self.plan.append((ack, on_stage, on_close))

    def socket(self, family=socket.AF_INET, type=socket.SOCK_STREAM, *args, **kwargs):
        if (family, type) != (socket.AF_INET, socket.SOCK_STREAM) or not self.plan or self.stopped:
            forbidden()
        stream = MemorySocket(self, *self.plan.pop(0))
        self.streams.append(stream)
        stream.on_stage("factory")
        return stream

    def thread(self, *args, **kwargs):
        if len(self.threads) >= 4:
            forbidden()
        thread = ManualThread(*args, **kwargs)
        self.threads.append(thread)
        return thread

    def event(self):
        event = VirtualEvent(self)
        self.events.append(event)
        return event


@contextmanager
def manual_worker(mqtt, case):
    with ExitStack() as patches:
        patches.enter_context(patch.object(threading, "Thread", case.thread))
        patches.enter_context(patch.object(threading, "Event", case.event))
        patches.enter_context(patch.object(time, "monotonic", case.clock))
        patches.enter_context(patch.object(time, "sleep", forbidden))
        # The production round binds monotonic as a keyword-only default.
        round_trip = mqtt.MqttPublisher._publish_once
        patches.enter_context(patch.object(round_trip, "__kwdefaults__",
                                            {**round_trip.__kwdefaults__, "clock": case.clock}))
        token_chars = iter("abcdef")
        patches.enter_context(patch.object(secrets, "token_hex",
                                            side_effect=lambda n: next(token_chars) * (2 * n)))
        yield


class WorkerTest(OfflineTest):
    @contextmanager
    def scenario(self):
        case = Scenario()
        with manual_worker(self.mqtt, case):
            try:
                yield case
            finally:
                self.drain_diagnostics(case)

    def setUp(self):
        super().setUp()
        self.mqtt = importlib.import_module("sentinel.protocols.mqtt_publish")
        self.snapshot = Mock(return_value=ROWS)
        self.report = Mock()

    def publisher(self, case, **kwargs):
        return self.mqtt.MqttPublisher(PORT, frozenset({5}), self.snapshot,
                                       stopping=case.stopping, socket_factory=case.socket, report=self.report,
                                       **kwargs)

    def drain_diagnostics(self, case):
        for notice in case.threads[1:]:
            if notice.started and not notice.finished:
                self.assertTrue(notice.daemon)
                notice.run_captured_target()

    def drive(self, publisher, case):
        reports_before = self.report.call_count
        publisher.start()
        self.assertEqual(len(case.threads), 1)
        worker = case.threads[0]
        self.assertTrue(worker.daemon)
        worker.run_captured_target()
        self.assertEqual(self.report.call_count, reports_before, "Diagnostic sink ran synchronously")
        self.drain_diagnostics(case)
        self.assertFalse(case.plan, "Planned exchange did not run")
        self.assertTrue(all(stream.closed is not None for stream in case.streams))
        return case.streams

    def assert_connect(self, wire):
        self.assertEqual(wire[:1], b"\x10")
        self.assertEqual(wire[1], len(wire) - 2)
        self.assertEqual(wire[2:12], bytes.fromhex("00 04 4d 51 54 54 04 02 00 00"))
        self.assertEqual(wire[12:14], bytes((0, len(wire) - 14)))
        self.assertRegex(wire[14:], rb"\A[A-Za-z0-9]{1,23}\Z")

    def test_construct_and_close_without_start_have_no_worker_or_connection(self):
        with self.scenario() as case:
            publisher = self.publisher(case)
            publisher.close()
            self.assertEqual(case.threads, [])
            self.assertEqual(case.streams, [])
        self.snapshot.assert_not_called()

    def test_explicit_stop_before_start_never_opens_connection(self):
        with self.scenario() as case:
            publisher = self.publisher(case)
            case.stop()
            publisher.start()
            for thread in list(case.threads):
                if thread.started:
                    thread.run_captured_target()
            publisher.close()
            self.assertEqual(case.streams, [])
        self.snapshot.assert_not_called()

    def test_fragmented_connack_current_only_and_one_second_after_end(self):
        with self.scenario() as case:
            snapshots = iter((ROWS, None, (), ((5, 1, 65535),)))

            def snapshot():
                self.assertEqual(case.streams[-1].reads, 4)
                case.now += 0.25
                return next(snapshots)

            self.snapshot.side_effect = snapshot
            for _ in range(3):
                case.add_exchange()
            case.add_exchange(on_close=case.stop)
            publisher = self.publisher(case)
            self.assertEqual(case.threads, [])
            first, busy, empty, new = self.drive(publisher, case)
            publisher.close()
            self.assertEqual(self.snapshot.call_count, 4)
            connect = first.sent[0]
            self.assert_connect(connect)
            self.assertEqual(first.sent, [connect, expected_publish(BODY), DISCONNECT])
            self.assertEqual(busy.sent, [connect, DISCONNECT])
            self.assertEqual(empty.sent, [connect, expected_publish(EMPTY_BODY), DISCONNECT])
            self.assertEqual(new.sent, [connect, expected_publish(
                b'{"version":1,"stations":[{"address":5,"inputs":1,"outputs":65535}]}'), DISCONNECT])
            self.assertEqual([stream.reads for stream in case.streams], [4] * 4)
            for previous, following in zip(case.streams, case.streams[1:]):
                self.assertGreaterEqual(following.created - previous.closed, 1)

    def test_client_id_uses_fresh_randomness_per_adapter(self):
        with self.scenario() as case:
            first, second = self.publisher(case), self.publisher(case)
            for publisher in (first, second):
                case.stopped = False
                case.add_exchange(on_close=case.stop)
                publisher.start()
                case.threads[-1].run_captured_target()
            ids = [stream.sent[0] for stream in case.streams]
            self.assertEqual(len(ids), 2)
            for connect in ids:
                self.assert_connect(connect)
            self.assertNotEqual(*ids)

    def test_wrong_or_incomplete_connack_closes_without_snapshot_or_retry(self):
        for ack in (b"", b"\x20", b"\x20\x02\x00", b"\x30\x02\x00\x00",
                    b"\x21\x02\x00\x00", b"\x20\x01\x00", b"\x20\x03\x00\x00\x00",
                    b"\x20\x82\x00\x00\x00", b"\x20\x02\x01\x00",
                    b"\x20\x02\x80\x00", b"\x20\x02\x00\x05"):
            with self.subTest(ack=ack), self.scenario() as case:
                case.add_exchange(ack)
                stream, = self.drive(self.publisher(case), case)
                self.assertEqual(len(stream.sent), 1)
                self.assert_connect(stream.sent[0])
                self.snapshot.assert_not_called()

    def test_defective_snapshot_cannot_publish_unreleased_or_invalid_rows(self):
        for rows in (ROWS + ((9, 54321, 43210),), ((5, 987654321, 0),), ROWS + ROWS):
            with self.subTest(rows=rows), self.scenario() as case:
                self.snapshot.reset_mock()
                self.report.reset_mock()
                self.snapshot.return_value = rows
                case.add_exchange(on_close=case.stop)
                stream, = self.drive(self.publisher(case), case)
                self.snapshot.assert_called_once_with()
                published = [wire for wire in stream.sent if wire[0] >> 4 == 3]
                self.assertEqual(published, [])
                for notice in self.report.call_args_list:
                    for word in ("54321", "43210", "987654321"):
                        self.assertNotIn(word, str(notice))

    def test_transport_timeout_is_terminal_and_diagnostics_do_not_leak_data(self):
        for failure_stage in ("connect", "CONNECT", "recv2", "PUBLISH"):
            with self.subTest(stage=failure_stage), self.scenario() as case:
                self.snapshot.reset_mock()
                self.report.reset_mock()

                def on_stage(stage):
                    if stage == failure_stage:
                        raise TimeoutError("MQTT-TEST-INTERNAL-987654321")

                case.add_exchange(on_stage=on_stage)
                stream, = self.drive(self.publisher(case), case)
                self.assertEqual(self.snapshot.call_count, int(failure_stage == "PUBLISH"))
                self.assertNotIn(DISCONNECT, stream.sent)
                self.assertGreaterEqual(self.report.call_count, 1)
                self.assertLessEqual(self.report.call_count, 3)
                for notice in self.report.call_args_list:
                    self.assertNotIn("MQTT-TEST-INTERNAL", str(notice))
                    self.assertNotIn(BODY.decode("ascii"), str(notice))

    def test_pending_diagnostic_drops_further_notices_instead_of_waiting(self):
        with self.scenario() as case:
            self.report.side_effect = OSError("Simulated unavailable diagnostic sink")
            for ack in (b"", b"\x30"):
                case.add_exchange(ack)
                self.publisher(case).start()
                case.threads[-1].run_captured_target()
            self.assertEqual(len(case.threads), 3)  # Two workers and at most one pending notice.
            self.report.assert_not_called()
            self.assertTrue(all(stream.closed is not None for stream in case.streams))
            self.drain_diagnostics(case)
            self.report.assert_called_once()

    def test_one_deadline_for_connect_send_fragmented_reads_and_snapshot(self):
        stages_to_check = (("settimeout", 0, 0), ("connect", 0, 0), ("CONNECT", 1, 0),
                           ("recv3", 1, 0), ("recv4", 1, 0), ("snapshot", 1, 1))
        for expires_at, sent_count, snapshot_count in stages_to_check:
            with self.subTest(expires_at=expires_at), self.scenario() as case:
                self.snapshot.reset_mock()
                stages = []

                def on_stage(stage):
                    stages.append(stage)
                    if stage == expires_at:
                        case.now = case.streams[0].created + 2
                    elif stage in ("connect", "CONNECT", "recv1", "recv2", "recv3", "recv4"):
                        case.now += 0.1

                def snapshot():
                    on_stage("snapshot")
                    return ROWS

                self.snapshot.side_effect = snapshot
                case.add_exchange(on_stage=on_stage)
                stream, = self.drive(self.publisher(case), case)
                self.assertIn(expires_at, stages)
                self.assertEqual(len(stream.sent), sent_count)
                self.assertEqual(self.snapshot.call_count, snapshot_count)

    def test_stop_between_stages_prohibits_further_telemetry(self):
        for stop_at in ("factory", "settimeout", "connect", "CONNECT", "recv2", "recv4", "snapshot", "PUBLISH"):
            with self.subTest(stop_at=stop_at), self.scenario() as case:
                self.snapshot.reset_mock()
                stages = []

                def on_stage(stage):
                    if stage == stop_at and not case.stopped:
                        case.stop()
                    stages.append(stage)

                def snapshot():
                    on_stage("snapshot")
                    return ROWS

                self.snapshot.side_effect = snapshot
                case.add_exchange(on_stage=on_stage)
                stream, = self.drive(self.publisher(case), case)
                after_stop = stages[stages.index(stop_at) + 1:]
                self.assertTrue(set(after_stop) <= {"DISCONNECT", "settimeout"}, after_stop)
                self.assertEqual(self.snapshot.call_count, int(stop_at in ("snapshot", "PUBLISH")))
                if stop_at != "PUBLISH":
                    self.assertFalse(any(wire[0] >> 4 == 3 for wire in stream.sent))

    def test_current_failure_or_stop_or_deadline_at_current_check_blocks_publish(self):
        for fault in ("exception", "stop", "deadline"):
            with self.subTest(fault=fault), self.scenario() as case:
                self.snapshot.reset_mock()
                stages = []

                def encode_publish(*args, **kwargs):
                    wire = encode(*args, **kwargs)
                    stages.append("serialized")
                    return wire

                def current():
                    stages.append("current")
                    if fault == "exception":
                        raise RuntimeError("Stale snapshot check unavailable")
                    if fault == "stop":
                        case.stop()
                    else:
                        case.now = case.streams[0].created + 2
                    return True  # A successful identity check cannot bypass the final stop/deadline.

                check = Mock(side_effect=current)
                case.add_exchange(on_stage=stages.append, on_close=case.stop)
                publisher = self.publisher(case, current=check)
                encode = publisher._encode
                with patch.object(publisher, "_encode", side_effect=encode_publish):
                    stream, = self.drive(publisher, case)
                check.assert_called_once_with()
                self.snapshot.assert_called_once_with()
                self.assertIn("serialized", stages[:stages.index("current")])
                self.assert_connect(stream.sent[0])
                self.assertFalse(any(wire[0] >> 4 == 3 for wire in stream.sent))

    def test_partial_deadline_consumption_during_final_check(self):
        for delay, expected in ((0.0005, True), (0.002, False), (1.99, False)):
            with self.subTest(delay=delay), self.scenario() as case:
                def current():
                    case.now += delay
                    return True

                case.add_exchange(on_close=case.stop)
                check = Mock(side_effect=current)
                stream, = self.drive(self.publisher(case, current=check), case)
                check.assert_called_once_with()
                self.assertEqual(stream.sent[1:], ([expected_publish(BODY)] if expected else []) + [DISCONNECT])

    def test_close_sets_stop_and_bounds_join_while_recv_is_in_progress(self):
        with self.scenario() as case:
            publisher = self.publisher(case)
            during_recv = []

            def on_stage(stage):
                if stage == "recv2":
                    publisher.close()  # Join returns while the fake recv is still on the stack.
                    during_recv.append((any(event.is_set() for event in case.events),
                                        case.streams[0].closed))

            case.add_exchange(on_stage=on_stage)
            stream, = self.drive(publisher, case)
            self.assertEqual(during_recv, [(True, None)])
            self.assertTrue(any(active for _, active in case.threads[0].joins))
            self.assertEqual(stream.reads, 2)
            self.snapshot.assert_not_called()
            self.assertFalse(any(wire[0] >> 4 == 3 for wire in stream.sent))


class SimulatorTest(OfflineTest):
    def setUp(self):
        super().setUp()
        self.server = importlib.import_module("server")
        self.runtime = importlib.import_module("runtime").Runtime
        self.project_of = importlib.import_module("sentinel.projects.project_store").project_of
        self.steps = []
        self.handlers = {}
        self.notices = []
        self.raw_notices = []
        self.stdout, self.stderr = StringIO(), StringIO()
        self.patches.enter_context(redirect_stdout(self.stdout))
        self.patches.enter_context(redirect_stderr(self.stderr))
        self.replace(signal, "signal", side_effect=self.install_signal)
        self.replace(threading, "Thread", side_effect=self.make_thread)
        self.replace(self.runtime, "scan", new=forbidden)
        self.replace(self.runtime, "tick", new=forbidden)
        self.web_bind = self.replace(ThreadingHTTPServer, "__init__", autospec=True, side_effect=self.bind_web)
        self.web_handle = self.replace(ThreadingHTTPServer, "handle_request", autospec=True, side_effect=self.handle_web)
        self.replace(ThreadingHTTPServer, "server_close", autospec=True,
                     side_effect=lambda sim: self.steps.append("web.close"))
        self.replace(ThreadingHTTPServer, "shutdown", new=forbidden)
        self.replace(self.server, "_lease_project", return_value=77)
        self.load = self.replace(self.server, "load_project", side_effect=lambda path: self.runtime((4, 5, 6)))
        self.restore = self.replace(self.server, "restore_checkpoint")
        self.checkpoint = self.replace(self.server, "save_checkpoint")
        self.save = self.replace(self.server, "save_project")
        self.replace(os, "close", return_value=None)
        self.replace(os, "write", side_effect=self.write_notice)
        self.mqtt_cls = self.replace(self.server, "MqttPublisher", autospec=True, side_effect=self.mqtt_init)
        self.mqtt = self.mqtt_cls.return_value
        self.mqtt.start.side_effect = lambda: self.steps.append("mqtt.start")
        self.mqtt.close.side_effect = lambda: self.steps.append("mqtt.close")
        self.modbus_cls = self.replace(self.server, "ModbusReader", autospec=True)
        self.modbus = self.modbus_cls.return_value
        self.modbus.start.side_effect = lambda: self.steps.append("modbus.start")
        self.modbus.close.side_effect = lambda: self.steps.append("modbus.close")
        self.on_request = lambda: None
        self.addCleanup(self.drain_notices)

    def install_signal(self, number, handler):
        old = self.handlers.get(number, signal.SIG_DFL)
        self.handlers[number] = handler
        return old

    def deliver_stop(self):
        self.handlers[signal.SIGTERM](signal.SIGTERM, None)

    def bind_web(self, sim, address, handler):
        self.sim = sim
        sim.server_address, sim.server_port = address, address[1]
        self.steps.append("web.bind")

    def handle_web(self, sim):
        if self.web_handle.call_count != 1:
            forbidden()
        self.steps.append("web.handle")
        self.on_request()
        self.deliver_stop()

    def mqtt_init(self, port, stations, snapshot, *, stopping, current, **kwargs):
        self.encoder = kwargs["encode"]
        self.mqtt_port, self.stations, self.snapshot, self.stopping = port, stations, snapshot, stopping
        self.current = current
        self.started_state = self.sim._ready.is_set(), self.sim.done.is_set()
        self.steps.append("mqtt.init")
        return self.mqtt

    def make_thread(self, *args, **kwargs):
        sim = getattr(self, "sim", None)
        if sim is not None and kwargs.get("target") == sim.cycle:
            return Mock(ident=None)
        thread = ManualThread(*args, **kwargs)
        self.notices.append(thread)
        return thread

    def write_notice(self, fd, data):
        self.assertEqual(fd, 2)
        self.raw_notices.append(data.decode("utf-8"))
        return len(data)

    def drain_notices(self):
        for notice in self.notices:
            if notice.started and not notice.finished:
                self.assertTrue(notice.daemon)
                notice.run_captured_target()

    def assert_closed_before_web(self):
        self.mqtt.close.assert_called_once_with()
        self.assertLess(self.steps.index("mqtt.close"), self.steps.index("web.close"))
        self.checkpoint.assert_called_once()

    def test_standard_mode_never_constructs_an_adapter(self):
        self.server.main([])
        self.mqtt_cls.assert_not_called()
        self.modbus_cls.assert_not_called()
        self.assertEqual(self.steps, ["web.bind", "web.handle", "web.close"])
        self.assertEqual(self.notices, [])

    def test_cli_rejects_bad_opt_in_before_web_or_adapter_construction(self):
        bind, port, station = OPT_IN[:2], OPT_IN[2:4], OPT_IN[4:]
        cases = [bind + port, bind + station, OPT_IN + station, ["--rust-mqtt"],
                 bind + port + ["--rust-mqtt"], bind + station + ["--rust-mqtt"],
                 OPT_IN + ["--local-modbus-port", str(PORT), "--modbus-station", "6"]]
        cases += [["--bind", host] + port + station for host in ("127.0.0.2", "0.0.0.0", "localhost", "::1")]
        cases += [bind + ["--local-mqtt-port", v] + station for v in ("1023", "65536", "8080", "x")]
        cases += [bind + port + ["--mqtt-station", v] for v in ("-1", "2", "126", "5.0", "5,6")]
        for argv in cases:
            with self.subTest(argv=argv):
                with self.assertRaises(SystemExit) as caught:
                    self.server.main(argv)
                self.assertEqual(caught.exception.code, 2)
        self.web_bind.assert_not_called()
        self.load.assert_not_called()
        self.mqtt_cls.assert_not_called()
        self.modbus_cls.assert_not_called()

    def test_missing_native_encoder_stops_before_web_or_adapter(self):
        for options in ({"side_effect": OSError}, {"return_value": object()}):
            with patch("sentinel.native.rust_mqtt.ctypes.CDLL", **options), self.assertRaises(SystemExit) as exc:
                self.server.main(OPT_IN + ["--rust-mqtt"])
            self.assertEqual(exc.exception.code, 1)
        self.web_bind.assert_not_called()
        self.load.assert_not_called()
        self.mqtt_cls.assert_not_called()
        self.modbus_cls.assert_not_called()

    def test_cli_accepts_port_and_station_boundaries(self):
        self.load.side_effect = lambda _: self.runtime((0, 125))
        self.on_request = lambda: self.assertEqual(self.snapshot(), ((0, 0, 0), (125, 0, 0)))
        for port in (1024, 65535):
            with self.subTest(port=port):
                self.web_handle.reset_mock()
                self.mqtt_cls.reset_mock()
                self.server.main(["--local-mqtt-port", str(port), "--mqtt-station", "0", "--mqtt-station", "125"])
                self.mqtt_cls.assert_called_once()
                self.assertEqual(self.mqtt_port, port)

    def test_current_runtime_and_static_separate_allowlists_across_project_replacement(self):
        granted = frozenset({5, 9})

        def exchange():
            self.assertEqual(self.started_state, (True, False))
            self.assertEqual(self.mqtt_port, PORT)
            self.assertIsInstance(self.stations, (frozenset, tuple))
            self.assertEqual(frozenset(self.stations), granted)
            original = self.sim.runtime
            original.set_input(5, 10, True)
            original.set_input(5, 11, True)
            original.set_input(6, 4, True)
            modbus_snapshot = self.modbus_cls.call_args.args[1]
            self.assertEqual(modbus_snapshot(), ((6, 16, 0),))
            self.assertEqual(self.snapshot(), ROWS)
            handler = self.server.Handler.__new__(self.server.Handler)
            handler.server = self.sim

            def replace_project(addresses):
                draft = {"addresses": addresses, "program": "", "expected": self.project_of(self.sim.runtime)}
                status, state, _ = handler._replace_project("set_project", draft)
                self.assertEqual(status, 200, state)

            replace_project([6, 8, 9])
            original.set_input(5, 0, True)  # A detached old Runtime must no longer contribute.
            self.sim.runtime.set_input(8, 1, True)
            self.sim.runtime.set_input(9, 15, True)
            self.assertEqual(self.snapshot(), ((9, 32768, 0),))
            self.assertEqual(modbus_snapshot(), ((6, 16, 0),))
            replace_project([6, 8])
            self.assertEqual(self.snapshot(), ())
            self.assertEqual(self.save.call_count, 2)

        self.on_request = exchange
        self.server.main(OPT_IN + ["--mqtt-station", "9", "--local-modbus-port", "15020", "--modbus-station", "6"])
        self.assertTrue(self.stopping())
        self.assertIsNone(self.snapshot())
        self.assert_closed_before_web()
        self.modbus.close.assert_called_once_with()

    def test_busy_simulator_is_not_waited_on(self):
        def exchange():
            lock = self.sim.lock
            lock_calls = []

            def acquire(blocking=True):
                lock_calls.append(blocking)
                if blocking:
                    forbidden()
                return lock.acquire(False)

            substitute = Mock(acquire=Mock(side_effect=acquire), release=lock.release)
            with lock, patch.object(self.sim, "lock", substitute):
                self.assertIsNone(self.snapshot())
            self.assertEqual(lock_calls, [False])
            self.assertEqual(self.snapshot(), ((5, 0, 0),))

        self.on_request = exchange
        self.server.main(OPT_IN)
        self.assert_closed_before_web()

    def test_last_publish_check_discards_snapshot_and_following_round_copies_fresh(self):
        self._check_last_publish(OPT_IN)
        self.assertIs(self.encoder, self.server.telemetry_packet)

    @unittest.skipUnless(LIBRARY.is_file(), "Optionalen Rust-Codec zuerst lokal bauen.")
    def test_native_last_publish_check(self):
        self._check_last_publish(OPT_IN + ["--rust-mqtt"])
        self.assertIsInstance(self.encoder, RustMqtt)
        self.assertIsNone(self.sim.rust_backend)

    def test_handoff_requires_recent_copy_and_sufficient_slack_once(self):
        def exchange():
            watch = self.sim.watch
            now = watch.last
            watch.clock = lambda: now
            for elapsed in (999_999, 1_000_000, 1_000_001):
                self.assertIsNotNone(self.snapshot())
                release = self.current()

                def slack():
                    nonlocal now
                    now += elapsed
                    return 0.001

                self.assertEqual(release(slack_seconds=slack), elapsed <= 1_000_000)
                self.assertFalse(release(slack_seconds=forbidden))

            # Ein jüngerer Tick frischt das Alter der alten Kopie nicht auf.
            self.assertIsNotNone(self.snapshot())
            release = self.current()
            now = watch.last + 1_499_999_999
            watch.last = now

            def tick_boundary():
                nonlocal now
                now += 1
                return 0.001

            self.assertFalse(release(slack_seconds=tick_boundary))
            self.assertFalse(watch.blocked)
            self.assertFalse(release(slack_seconds=forbidden))

        self.on_request = exchange
        self.server.main(OPT_IN)

    def test_change_during_budget_read_after_first_identity_check(self):
        self._check_last_publish(OPT_IN, late=True)

    @unittest.skipUnless(LIBRARY.is_file(), "Optionalen Rust-Codec zuerst lokal bauen.")
    def test_native_change_during_budget_read_after_first_identity_check(self):
        self._check_last_publish(OPT_IN + ["--rust-mqtt"], late=True)

    def test_last_locked_read_is_budgeted_and_precedes_identity_and_stop_checks(self):
        mqtt = importlib.import_module("sentinel.protocols.mqtt_publish")
        for change in ("short", "slow", "deadline", "stop", "restart", "replace", "signal", "close", "error",
                       "watchdog", "slow-watch"):
            with self.subTest(change=change):
                self.web_handle.reset_mock()

                def exchange():
                    case = Scenario()
                    core = self.sim.runtime
                    core.set_mode("RUN")
                    core._outputs[5] = 1
                    watch = self.sim.watch
                    watch.clock = lambda: watch.last
                    reads = []
                    guards = []

                    def current():
                        guard = self.current()
                        guards.append(guard)
                        return guard

                    def clock():
                        if self.sim.lock.locked():
                            reads.append(change)
                            if change == "short":
                                case.now += 0.0005
                            elif change == "slow":
                                case.now += 0.002
                            elif change == "deadline":
                                case.now += 2
                            elif change in ("stop", "restart"):
                                core.set_mode("STOP")
                                if change == "restart":
                                    core.set_mode("RUN")
                            elif change == "replace":
                                self.sim.runtime = self.runtime((4, 5, 6))
                            elif change == "signal":
                                self.deliver_stop()
                            elif change == "close":
                                worker.close()
                            elif change == "watchdog":
                                watch.clock = lambda: watch.last + 1_500_000_000
                            elif change == "slow-watch":
                                watch.clock = lambda: watch.last + 2_000_000
                            else:
                                raise OSError("Uhr nicht verfügbar")
                        return case.now

                    def unlocked(*args):
                        self.assertFalse(self.sim.lock.locked())

                    case.add_exchange(on_stage=unlocked, on_close=unlocked)
                    worker = mqtt.MqttPublisher(PORT, self.stations, self.snapshot, current=current,
                                                stopping=self.stopping, socket_factory=case.socket)
                    if change in ("error", "deadline"):
                        with self.assertRaises(TimeoutError if change == "deadline" else OSError):
                            worker._publish_once(clock=clock)
                    else:
                        done = worker._publish_once(clock=clock)
                        self.assertEqual(done, change not in ("signal", "close"))
                    self.assertEqual(reads, [change])
                    self.assertFalse(self.sim.lock.locked())
                    guard, = guards
                    self.assertFalse(guard(slack_seconds=forbidden))
                    self.assertFalse(self.current())
                    stream, = case.streams
                    self.assertIsNotNone(stream.closed)
                    packets = [packet for packet in stream.sent if packet[0] == 0x30]
                    self.assertEqual(len(packets), int(change == "short"))
                    if change == "watchdog":
                        self.assertTrue(watch.blocked)
                        self.assertEqual(core.mode, "STOP")

                self.on_request = exchange
                self.server.main(OPT_IN)

    def _check_last_publish(self, argv, *, late=False):
        mqtt = importlib.import_module("sentinel.protocols.mqtt_publish")
        fresh_rows = ((5, 1, 0),)
        fresh_publish = expected_publish(b'{"version":1,"stations":[{"address":5,"inputs":1,"outputs":0}]}')
        for interruption in ("changed", "identical", "busy", "stop", "plc-stop", "restart", "start", "watchdog"):
            with self.subTest(interruption=interruption):
                self.web_handle.reset_mock()

                def exchange():
                    case = Scenario()
                    lock = self.sim.lock
                    original = self.sim.runtime
                    original.set_input(5, 10, True)
                    original.set_input(5, 11, True)
                    initial = ROWS
                    if interruption in ("plc-stop", "restart", "watchdog"):
                        original.set_mode("RUN")
                        original._outputs[5] = 1  # Held setpoint; scan/tick are forbidden in this fixture.
                        initial = ((5, 3072, 1),)
                    copied = []
                    copies_at_injection = None
                    project_matches = []
                    busy = False

                    def acquire(blocking=True):
                        nonlocal busy
                        if blocking:
                            forbidden()
                        if busy:
                            busy = False
                            return False
                        return lock.acquire(False)

                    def lock_free():
                        if not lock.acquire(False):
                            forbidden()
                        lock.release()

                    def snapshot():
                        rows = self.snapshot()
                        copied.append(rows)
                        return rows

                    checked = False

                    def current():
                        nonlocal checked
                        result = self.current()
                        checked = True
                        return result

                    def clock():
                        if late and checked and copies_at_injection is None:
                            interrupt()
                        return case.now

                    def first_stage(stage):
                        lock_free()
                        if not late and stage == "settimeout" and copied and copies_at_injection is None:
                            interrupt()

                    def interrupt():
                        nonlocal copies_at_injection, busy
                        lock_free()
                        copies_at_injection = tuple(copied)
                        if interruption == "stop":
                            self.deliver_stop()
                        elif interruption == "watchdog":
                            self.sim.watch.clock = lambda: self.sim.watch.last + 1_500_000_000
                        elif interruption in ("plc-stop", "restart", "start"):
                            with lock:
                                if interruption != "start":
                                    original.set_mode("STOP")
                                if interruption != "plc-stop":
                                    original.set_mode("RUN")
                        elif interruption == "busy":
                            # Deny exactly the next acquire without holding the lock during I/O.
                            busy = True
                        else:
                            same = interruption == "identical"
                            replacement = self.runtime((4, 5, 6) if same else (5, 6, 9))
                            replacement.set_input(5, 10, True)
                            replacement.set_input(5, 11, True)
                            project_matches.append(self.project_of(original) == self.project_of(replacement))
                            with lock:
                                self.sim.runtime = replacement

                    def first_close():
                        lock_free()
                        if interruption != "stop":
                            with lock:
                                active = self.sim.runtime
                                active.set_input(5, 10, False)
                                active.set_input(5, 11, False)
                                active.set_input(5, 0, True)

                    def last_close():
                        lock_free()
                        case.stop()

                    case.clock = clock
                    case.add_exchange(on_stage=first_stage, on_close=first_close)
                    if interruption != "stop":
                        case.add_exchange(on_stage=lambda stage: lock_free(), on_close=last_close)
                    guard = Mock(acquire=Mock(side_effect=acquire), release=lock.release)
                    with manual_worker(mqtt, case), patch.object(self.sim, "lock", guard):
                        publisher = mqtt.MqttPublisher(
                            self.mqtt_port, self.stations, snapshot, current=current,
                            stopping=lambda: self.stopping() or case.stopping(),
                            socket_factory=case.socket, report=forbidden, encode=self.encoder,
                        )
                        publisher.start()
                        case.threads[0].run_captured_target()
                        publisher.close()

                    self.assertEqual(copies_at_injection, (initial,))
                    if interruption in ("changed", "identical"):
                        self.assertIsNot(self.sim.runtime, original)
                        self.assertEqual(project_matches, [interruption == "identical"])
                    self.assertFalse(busy, "The final check did not probe the busy lock")
                    self.assertFalse(case.plan)
                    self.assertTrue(all(stream.closed is not None for stream in case.streams))
                    self.assertTrue(all(stream.sent[0][0] == 0x10 for stream in case.streams))
                    published = [[wire for wire in stream.sent if wire[0] >> 4 == 3] for stream in case.streams]
                    if interruption == "watchdog":
                        self.assertTrue(self.sim.watch.blocked)
                        self.assertEqual(original.mode, "STOP")
                        self.assertEqual(published, [[], []])
                        self.assertEqual(copied, [initial, None])
                        return
                    self.assertEqual(published, [[]] if interruption == "stop" else [[], [fresh_publish]])
                    self.assertEqual(copied, [initial] if interruption == "stop" else [initial, fresh_rows])

                self.on_request = exchange
                self.server.main(argv)

    def test_signal_before_simulator_ready_never_constructs_mqtt(self):
        self.restore.side_effect = lambda *_: self.deliver_stop()
        self.server.main(OPT_IN)
        self.mqtt_cls.assert_not_called()
        self.web_handle.assert_not_called()

    def test_mqtt_partial_start_is_closed_on_signal(self):
        self.mqtt.start.side_effect = self.deliver_stop
        self.server.main(OPT_IN)
        self.mqtt.start.assert_called_once_with()
        self.web_handle.assert_not_called()
        self.assert_closed_before_web()

    def test_mqtt_construction_race_with_done_does_not_start(self):
        def constructor(*args, **kwargs):
            publisher = self.mqtt_init(*args, **kwargs)
            self.sim.done.set()
            return publisher

        self.mqtt_cls.side_effect = constructor
        self.server.main(OPT_IN)
        self.mqtt.start.assert_not_called()
        self.web_handle.assert_not_called()
        self.assert_closed_before_web()

    def test_exception_in_web_loop_still_closes_mqtt_before_web(self):
        def fail():
            self.assertIsNotNone(self.snapshot())
            raise RuntimeError("Simulated HTTP loop failure")

        self.on_request = fail
        observed = []

        def before_mqtt_close(reader):
            observed.append((self.stopping(), bool(self.current()), self.snapshot()))

        with patch.object(self.server, "_close_opcua_reader", side_effect=before_mqtt_close):
            with self.assertRaisesRegex(RuntimeError, "Simulated HTTP loop failure"):
                self.server.main(OPT_IN)
        self.assertEqual(observed, [(True, False, None)])
        self.mqtt.start.assert_called_once_with()
        self.assert_closed_before_web()

    def test_modbus_failure_does_not_prevent_mqtt_start(self):
        self.modbus_cls.side_effect = OSError("Simulated unavailable Modbus adapter")
        self.server.main(OPT_IN + ["--local-modbus-port", "15020", "--modbus-station", "6"])
        self.mqtt.start.assert_called_once_with()
        self.web_handle.assert_called_once_with(self.sim)
        self.assert_closed_before_web()

    def test_mqtt_start_and_close_errors_do_not_block_web_or_modbus_cleanup(self):
        error = "MQTT-TEST-INTERNAL-987654321"
        self.mqtt.start.side_effect = OSError(error)

        def bad_close():
            self.steps.append("mqtt.close")
            raise OSError(error)

        self.mqtt.close.side_effect = bad_close
        self.server.main(OPT_IN + ["--local-modbus-port", "15020", "--modbus-station", "6"])
        self.assert_closed_before_web()
        self.web_handle.assert_called_once_with(self.sim)
        self.modbus.start.assert_called_once_with()
        self.modbus.close.assert_called_once_with()
        self.assertEqual(self.raw_notices, [], "Simulator wrote diagnostics synchronously")
        self.assertEqual(self.stderr.getvalue(), "")
        self.assertNotIn("MQTT", self.stdout.getvalue())
        self.drain_notices()
        lines = self.stdout.getvalue() + self.stderr.getvalue() + "".join(self.raw_notices)
        self.assertIn("MQTT", lines)
        self.assertNotIn(error, lines)
        self.assertNotIn(BODY.decode("ascii"), lines)


if __name__ == "__main__":
    unittest.main()
