"""Offline-Vertragstests für FC04, Stream-Framing und den lokalen Reader.

Alle Transportoperationen laufen über begrenzte In-Memory-Doubles.
"""

import socket
import struct
import threading
import unittest
from contextlib import ExitStack, redirect_stderr
from unittest.mock import Mock, patch

from sentinel.protocols import modbus_read
from sentinel.protocols.modbus_read import ModbusProtocolError, ModbusReader, reply, serve_client


REFERENCE_REQUEST = bytes.fromhex('12 34 00 00 00 06 FF 04 00 08 00 01')
REFERENCE_REPLY = bytes.fromhex('12 34 00 00 00 05 FF 04 02 00 0A')
WORDS = ((4, 0x000A, 0xBEEF),)


def adu(pdu, *, transaction=0x1234, unit=0xFF, protocol=0):
    return struct.pack('>HHHB', transaction, protocol, 1 + len(pdu), unit) + pdu


def read_request(start=8, count=1, **mbap):
    return adu(struct.pack('>BHH', 4, start, count), **mbap)


def exception(function, code, **mbap):
    return adu(bytes((function | 0x80, code)), **mbap)


class ReplyTests(unittest.TestCase):
    codec = staticmethod(reply)

    def test_fc04_spec_example(self):
        # MODBUS Application Protocol V1.1b3, §6.4, Beispiel; eigener TCP-MBAP.
        snapshot = Mock(return_value=WORDS)
        self.assertEqual(self.codec(REFERENCE_REQUEST, snapshot), REFERENCE_REPLY)
        snapshot.assert_called_once_with()

    def test_maximum_read_and_echo_for_distinct_unit_ids(self):
        # Start bei QW(3), dann IW/QW(4..65); Stationen nicht vorsortiert.
        rows = tuple((n, 0xA000 + n, 0xC100 + n) for n in range(65, 2, -1))
        data = bytes.fromhex('C1 03') + b''.join(
            bytes((0xA0, n, 0xC1, n)) for n in range(4, 66)
        )
        self.assertEqual(len(data), 250)
        for unit, tx in ((0, 0x00FF), (1, 0xFF00), (0xA7, 0xBEEF), (255, 0)):
            with self.subTest(unit=unit):
                snapshot = Mock(return_value=rows)
                expected = struct.pack('>HHHBBB', tx, 0, 253, unit, 4, 250) + data
                frame = read_request(7, 125, unit=unit, transaction=tx)
                self.assertEqual(self.codec(frame, snapshot), expected)
                snapshot.assert_called_once_with()

    def test_each_reply_uses_current_snapshot_and_preserves_a_zero_qw(self):
        snapshot = Mock(side_effect=[((0, 0xABCD, 0),), ((0, 0x1234, 0x5678),)])
        request = read_request(0, 2)
        self.assertEqual(self.codec(request, snapshot), adu(bytes.fromhex('04 04 AB CD 00 00')))
        self.assertEqual(self.codec(request, snapshot), adu(bytes.fromhex('04 04 12 34 56 78')))
        self.assertEqual(snapshot.call_count, 2)
        self.assertEqual(self.codec(read_request(250, 2), lambda: ((125, 0xFFFF, 0),)),
                         adu(bytes.fromhex('04 04 FF FF 00 00')))

    def test_holes_absent_stations_and_overflow_have_no_partial_answer(self):
        rows = ((1, 0xAAAA, 0xBBBB), (3, 0xCCCC, 0xDDDD), (125, 1, 2))
        for start, count, words in ((3, 4, rows), (4, 1, rows), (6, 3, rows),
                                    (251, 2, rows), (0xFFFF, 2, rows), (8, 1, ())):
            with self.subTest(start=start, count=count):
                snapshot = Mock(return_value=words)
                self.assertEqual(self.codec(read_request(start, count), snapshot), exception(4, 2))
                self.assertLessEqual(snapshot.call_count, 1)

    def test_bad_fc04_shape_or_quantity_is_exception_03_without_snapshot(self):
        for pdu in (b'\x04', b'\x04\x00\x08\x00', b'\x04\x00\x08\x00\x01\x00',
                    struct.pack('>BHH', 4, 8, 0), struct.pack('>BHH', 4, 8, 126),
                    struct.pack('>BHH', 4, 8, 0xFFFF)):
            with self.subTest(pdu=pdu):
                snapshot = Mock(return_value=WORDS)
                self.assertEqual(self.codec(adu(pdu, transaction=0xCDEF, unit=0x11), snapshot),
                                 exception(4, 3, transaction=0xCDEF, unit=0x11))
                snapshot.assert_not_called()

    def test_other_normal_function_codes_are_exception_01_without_snapshot(self):
        snapshot = Mock(return_value=WORDS)
        for fc in range(1, 128):
            if fc != 4:
                with self.subTest(fc=fc):
                    self.assertEqual(self.codec(adu(bytes((fc,))), snapshot), exception(fc, 1))
        # Volle Anfragen zum Schreiben eines bzw. mehrerer Register.
        for pdu in ('06 00 08 12 34', '10 00 08 00 02 04 12 34 56 78'):
            body = bytes.fromhex(pdu)
            self.assertEqual(self.codec(adu(body), snapshot), exception(body[0], 1))
        largest = adu(b'\x7f' + bytes(252))
        self.assertEqual(len(largest), 260)
        self.assertEqual(self.codec(largest, snapshot), exception(0x7F, 1))
        snapshot.assert_not_called()

    def test_unavailable_or_inconsistent_snapshot_is_exception_04(self):
        valid = WORDS[0]
        bad = (None, list(WORDS), (list(valid),), (valid, (4, 1, 2)),
               (valid, (2, 1, 2)), (valid, (-1, 1, 2)), (valid, (126, 1, 2)),
               (valid, (True, 1, 2)), (valid, ('5', 1, 2)), (valid, (5, 1)),
               (valid, (5, -1, 0)), (valid, (5, 0, 0x10000)),
               (valid, (5, True, 0)), (valid, (5, 0, False)), (valid, (5, 1.0, 0)))
        for words in bad:
            with self.subTest(words=words):
                snapshot = Mock(return_value=words)
                self.assertEqual(self.codec(REFERENCE_REQUEST, snapshot), exception(4, 4))
                snapshot.assert_called_once_with()
        snapshot = Mock(side_effect=RuntimeError('nicht im Protokoll ausgeben'))
        self.assertEqual(self.codec(REFERENCE_REQUEST, snapshot), exception(4, 4))
        snapshot.assert_called_once_with()

    def test_invalid_mbap_and_reserved_function_codes_raise_without_snapshot(self):
        self.assertTrue(issubclass(ModbusProtocolError, ValueError))
        snapshot = Mock(return_value=WORDS)
        for frame in (b'', REFERENCE_REQUEST[:6], REFERENCE_REQUEST[:-1],
                      REFERENCE_REQUEST + b'\x00\x00', REFERENCE_REQUEST * 2,
                      read_request(protocol=1), struct.pack('>HHH', 0, 0, 0),
                      adu(b''), adu(b'\x7f' + bytes(253)), adu(b'\x00'),
                      adu(b'\x80'), adu(b'\x84'), adu(b'\xff')):
            with self.subTest(frame=frame):
                with self.assertRaises(ModbusProtocolError):
                    self.codec(frame, snapshot)
        snapshot.assert_not_called()


class Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now


class Client:
    def __init__(self, data, *, chunks=260, clock=None, recv_delay=0.0,
                 send_delay=0.0, recv_error=None, send_error=None, after_recv=None,
                 boundaries=(), read_deadline=None, recv_budget=1600, io_log=None,
                 after_timeout=None):
        self.data = data
        self.chunks = chunks
        self.clock = clock if clock is not None else Clock()
        self.recv_delay = recv_delay
        self.send_delay = send_delay
        self.recv_error = recv_error
        self.send_error = send_error
        self.after_recv = after_recv
        self.boundaries = tuple(boundaries)
        self.read_deadline = read_deadline
        self.recv_budget = recv_budget
        self.io_log = io_log
        self.after_timeout = after_timeout
        self.position = 0
        self.recv_calls = 0
        self.send_attempts = 0
        self.sent = []
        self.timeout = None
        self.closed = False

    def settimeout(self, seconds):
        if not (0 < seconds <= 2.0 + 1e-9):
            raise AssertionError(f'ungültiges Client-Timeout: {seconds!r}')
        self.timeout = seconds
        if self.after_timeout is not None:
            self.after_timeout(self)

    def recv(self, size):
        self.recv_calls += 1
        if self.recv_calls > self.recv_budget:
            raise AssertionError('zu viele recv-Aufrufe')
        if self.closed or self.timeout is None or not 1 <= size <= 260:
            raise AssertionError('unbegrenztes oder ungültiges recv')
        if self.read_deadline is not None:
            remaining = self.read_deadline - self.clock.now
            if remaining <= 0 or self.timeout > remaining + 1e-9:
                raise AssertionError('recv überschreitet die verbleibende ADU-Frist')
        for end in self.boundaries:
            if self.position < end:
                if self.position + size > end:
                    raise AssertionError('recv greift über die aktuelle ADU hinaus')
                break
        if self.io_log is not None:
            self.io_log.append(('recv', threading.current_thread(), self))
        if self.recv_error is not None:
            raise self.recv_error
        # Auch eine spät zurückkehrende Operation muss der Adapter erkennen.
        self.clock.now += self.recv_delay
        data = self.data[self.position:self.position + min(size, self.chunks)]
        self.position += len(data)
        if self.after_recv is not None:
            self.after_recv(self)
        return data

    def sendall(self, data):
        self.send_attempts += 1
        if self.closed or self.timeout is None:
            raise AssertionError('unbegrenztes oder ungültiges sendall')
        if self.send_error is not None:
            raise self.send_error
        if self.send_delay > self.timeout:
            self.clock.now += self.timeout
            raise socket.timeout()
        self.clock.now += self.send_delay
        self.sent.append(data)

    def close(self):
        self.closed = True
        if self.io_log is not None:
            self.io_log.append(('client-close', threading.current_thread(), self))


class StreamTests(unittest.TestCase):
    codec = staticmethod(reply)

    def serve(self, client, snapshot=None, stop=None):
        if snapshot is None:
            snapshot = Mock(return_value=WORDS)
        if stop is None:
            stop = threading.Event()
        serve_client(client, snapshot, stop, clock=client.clock, codec=self.codec)
        return snapshot

    def test_fragmented_and_coalesced_adus_are_read_and_replied_to_separately(self):
        unsupported = adu(b'\x06' + bytes(252), transaction=3, unit=0x12)
        third = read_request(9, transaction=0xA5F0, unit=0)
        data = REFERENCE_REQUEST + unsupported + third
        for chunk in (1, 3, 260):
            with self.subTest(chunk=chunk):
                client = Client(data, chunks=chunk,
                                boundaries=(len(REFERENCE_REQUEST),
                                            len(REFERENCE_REQUEST + unsupported), len(data)))
                snapshot = self.serve(client)
                self.assertEqual(client.sent, [REFERENCE_REPLY,
                                              exception(6, 1, transaction=3, unit=0x12),
                                              adu(bytes.fromhex('04 02 BE EF'),
                                                  transaction=0xA5F0, unit=0)])
                self.assertEqual(snapshot.call_count, 2)

    def test_protocol_exception_does_not_close_connection(self):
        invalid = read_request(8, 0)
        client = Client(invalid + REFERENCE_REQUEST)
        snapshot = self.serve(client)
        self.assertEqual(client.sent, [exception(4, 3), REFERENCE_REPLY])
        snapshot.assert_called_once_with()

    def test_eof_truncation_and_invalid_adu_end_only_this_stream(self):
        for i in range(len(REFERENCE_REQUEST)):
            with self.subTest(truncated_at=i):
                client = Client(REFERENCE_REQUEST[:i], chunks=2)
                self.serve(client).assert_not_called()
                self.assertEqual(client.send_attempts, 0)
        for fatal in (read_request(protocol=1), adu(b''), adu(b'\x84'),
                      struct.pack('>HHHB', 0, 0, 255, 0),
                      struct.pack('>HHHB', 0, 0, 0xFFFF, 0)):
            with self.subTest(fatal=fatal):
                client = Client(REFERENCE_REQUEST + fatal + REFERENCE_REQUEST)
                self.serve(client).assert_called_once_with()
                self.assertEqual(client.sent, [REFERENCE_REPLY])
                self.assertLessEqual(client.position, len(REFERENCE_REQUEST + fatal))

    def test_timeout_and_io_error_end_stream_without_further_reads_or_responses(self):
        for error in (socket.timeout(), OSError('synthetisch')):
            for phase in ('recv', 'send'):
                with self.subTest(error=type(error), phase=phase):
                    client = Client(REFERENCE_REQUEST * 2, **{phase + '_error': error})
                    snapshot = self.serve(client)
                    self.assertEqual(client.sent, [])
                    if phase == 'recv':
                        snapshot.assert_not_called()
                        self.assertEqual(client.recv_calls, 1)
                        self.assertEqual(client.send_attempts, 0)
                    else:
                        snapshot.assert_called_once_with()
                        self.assertEqual(client.position, len(REFERENCE_REQUEST))
                        self.assertEqual(client.send_attempts, 1)

    def test_slow_fragments_cannot_extend_the_adu_deadline(self):
        client = Client(REFERENCE_REQUEST, chunks=1, recv_delay=0.6, read_deadline=2.0)
        self.serve(client).assert_not_called()
        self.assertEqual(client.send_attempts, 0)
        self.assertLessEqual(client.recv_calls, 4)

    def test_send_uses_remaining_receive_and_snapshot_budget(self):
        client = Client(REFERENCE_REQUEST * 2, chunks=6, recv_delay=0.4, send_delay=0.75)

        def snapshot():
            client.clock.now += 0.5
            return WORDS

        provider = Mock(side_effect=snapshot)
        self.serve(client, provider)
        provider.assert_called_once_with()
        self.assertEqual(client.position, len(REFERENCE_REQUEST))
        self.assertEqual(client.sent, [])

    def test_expired_deadline_after_snapshot_prevents_send(self):
        client = Client(REFERENCE_REQUEST * 2)

        def snapshot():
            client.clock.now += 2.01
            return WORDS

        provider = Mock(side_effect=snapshot)
        self.serve(client, provider)
        provider.assert_called_once_with()
        self.assertEqual(client.position, len(REFERENCE_REQUEST))
        self.assertEqual(client.send_attempts, 0)

    def test_timeout_setup_can_exhaust_budget_before_recv_or_send(self):
        for phase in ('recv', 'send'):
            with self.subTest(phase=phase):
                def after_timeout(client):
                    if (client.position == len(REFERENCE_REQUEST)) == (phase == 'send'):
                        client.clock.now += 2.01

                client = Client(REFERENCE_REQUEST, after_timeout=after_timeout)
                snapshot = self.serve(client)
                self.assertEqual(client.send_attempts, 0)
                if phase == 'recv':
                    self.assertEqual(client.recv_calls, 0)
                    snapshot.assert_not_called()
                else:
                    self.assertEqual(client.position, len(REFERENCE_REQUEST))
                    snapshot.assert_called_once_with()

    def test_recv_timeout_accounts_for_time_spent_setting_timeout(self):
        setup_delayed = False

        def after_timeout(client):
            nonlocal setup_delayed
            if not setup_delayed:
                setup_delayed = True
                client.clock.now += 0.75

        # recv checks the installed timeout against the remaining 1.25 s
        # before raising the simulated socket timeout.
        client = Client(REFERENCE_REQUEST, after_timeout=after_timeout,
                        read_deadline=2.0, recv_error=socket.timeout())
        self.serve(client).assert_not_called()
        self.assertTrue(setup_delayed)
        self.assertEqual(client.recv_calls, 1)
        self.assertEqual(client.send_attempts, 0)

    def test_send_timeout_accounts_for_time_spent_setting_timeout(self):
        setup_delayed = False

        def after_timeout(client):
            nonlocal setup_delayed
            if client.position == len(REFERENCE_REQUEST) and not setup_delayed:
                setup_delayed = True
                client.clock.now += 0.75

        client = Client(REFERENCE_REQUEST, after_timeout=after_timeout,
                        recv_delay=0.25, send_delay=0.9)
        self.serve(client).assert_called_once_with()
        self.assertTrue(setup_delayed)
        self.assertEqual(client.sent, [])  # 0.75 s left, not the original 1.5 s.
        self.assertEqual(client.send_attempts, 1)

    def test_deadline_is_fresh_per_adu_not_per_connection(self):
        client = Client(REFERENCE_REQUEST * 3, chunks=6, recv_delay=0.55)
        snapshot = self.serve(client)
        self.assertEqual(client.sent, [REFERENCE_REPLY] * 3)
        self.assertEqual(snapshot.call_count, 3)
        self.assertGreater(client.clock.now, 2.0)

    def test_stop_before_reads_during_fragments_and_after_last_read(self):
        for stop_at in (0, 1, 6, len(REFERENCE_REQUEST)):
            with self.subTest(stop_at=stop_at):
                stop = threading.Event()
                if stop_at == 0:
                    stop.set()

                def after_recv(client):
                    if client.position == stop_at:
                        stop.set()

                client = Client(REFERENCE_REQUEST, chunks=1, after_recv=after_recv)
                self.serve(client, stop=stop).assert_not_called()
                self.assertEqual(client.recv_calls, stop_at)
                self.assertEqual(client.send_attempts, 0)

    def test_stop_in_snapshot_prevents_send(self):
        stop = threading.Event()

        def snapshot():
            stop.set()
            return WORDS

        client = Client(REFERENCE_REQUEST * 2)
        self.serve(client, snapshot, stop)
        self.assertEqual(client.position, len(REFERENCE_REQUEST))
        self.assertEqual(client.send_attempts, 0)

    def test_stop_during_timeout_clock_blocks_io_including_exception(self):
        for request in (REFERENCE_REQUEST, adu(b'\x06')):
            for phase in ("recv", "send"):
                with self.subTest(function=request[7], phase=phase):
                    stop = threading.Event()
                    armed = False

                    def setup(client):
                        nonlocal armed
                        armed = client.position == (0 if phase == "recv" else len(request))

                    def clock():
                        if armed:
                            stop.set()
                        return 0.0

                    client = Client(request + REFERENCE_REQUEST, after_timeout=setup)
                    current = Mock(return_value=True)
                    serve_client(client, lambda: WORDS, stop, clock=clock, codec=self.codec, current=current)
                    self.assertTrue(stop.is_set())
                    self.assertEqual(client.position, 0 if phase == "recv" else len(request))
                    self.assertEqual(client.send_attempts, 0)
                    current.assert_not_called()

    def test_stop_in_budget_clock_after_bool_check_discards_data(self):
        stop = threading.Event()
        current = Mock(return_value=True)
        client = Client(REFERENCE_REQUEST * 2)

        def clock():
            if current.called:
                stop.set()
            return 0.0

        serve_client(client, lambda: WORDS, stop, clock=clock, codec=self.codec, current=current)
        current.assert_called_once_with()
        self.assertTrue(stop.is_set())
        self.assertEqual(client.send_attempts, 0)
        self.assertEqual(client.position, len(REFERENCE_REQUEST))

    def test_external_stop_and_time_spent_checking_it_are_both_binding(self):
        for phase in ("recv", "exception", "bool"):
            for action in ("stop", "delay", "local"):
                with self.subTest(phase=phase, action=action):
                    request = adu(b'\x06') if phase == "exception" else REFERENCE_REQUEST
                    stage = "waiting"
                    stop = threading.Event()

                    def after_timeout(client):
                        nonlocal stage
                        if (phase == "recv" and not client.position or
                                phase == "exception" and client.position == len(request)):
                            stage = "armed"

                    def current():
                        nonlocal stage
                        self.assertEqual(phase, "bool")
                        stage = "armed"
                        return True

                    def clock():
                        nonlocal stage
                        if stage == "armed":
                            stage = "checking"
                        elif stage == "finished" and action == "local":
                            stop.set()
                        return client.clock.now

                    def stopping():
                        nonlocal stage
                        if stage == "checking":
                            stage = "finished"
                            if action == "delay":
                                client.clock.now += 2.01
                            return action == "stop"
                        return False

                    client = Client(request * 2, after_timeout=after_timeout)
                    serve_client(client, lambda: WORDS, stop, clock=clock, codec=self.codec,
                                 stopping=stopping, current=current)
                    self.assertEqual(stage, "finished")
                    self.assertEqual(client.position, 0 if phase == "recv" else len(request))
                    self.assertEqual(client.send_attempts, 0)
                    self.assertEqual(stop.is_set(), action == "local")

    def test_only_data_uses_final_check_and_every_adu_needs_its_own_sample(self):
        requests = [adu(b'\x06'), read_request(8, 0), read_request(10),
                    REFERENCE_REQUEST, REFERENCE_REQUEST, REFERENCE_REQUEST, REFERENCE_REQUEST]
        client = Client(b''.join(requests))
        snapshot = Mock(side_effect=[WORDS, None, WORDS, WORDS])
        current = Mock(side_effect=[True, False])
        serve_client(client, snapshot, threading.Event(), clock=client.clock,
                     codec=self.codec, current=current)
        self.assertEqual(client.sent, [exception(6, 1), exception(4, 3), exception(4, 2),
                                       exception(4, 4), REFERENCE_REPLY])
        self.assertEqual((snapshot.call_count, current.call_count), (4, 2))
        self.assertEqual(client.data[client.position:], REFERENCE_REQUEST)

    def test_final_check_must_confirm_within_installed_timeout_budget(self):
        for result, delay, stopping, sent in ((True, 0.0009, False, 1), (True, 0.0011, False, 0),
                                              (True, 2, False, 0), (True, 0, True, 0),
                                              (1, 0, False, 0), (None, 0, False, 0)):
            with self.subTest(result=result, delay=delay, stopping=stopping):
                stop = threading.Event()
                client = Client(REFERENCE_REQUEST)

                def confirm():
                    self.assertEqual(client.position, len(REFERENCE_REQUEST))
                    self.assertAlmostEqual(client.timeout, 1.999)
                    client.clock.now += delay
                    if stopping:
                        stop.set()
                    return result

                current = Mock(side_effect=confirm)
                serve_client(client, lambda: WORDS, stop, clock=client.clock,
                             codec=self.codec, current=current)
                self.assertEqual(client.send_attempts, sent)
                current.assert_called_once_with()

    def test_missing_sample_or_disguised_data_cannot_skip_final_check(self):
        def fake(frame, sample):
            if frame == REFERENCE_REQUEST:
                return answer
            return self.codec(frame, sample)

        for answer in (REFERENCE_REPLY, exception(4, 4) + b'\x00\x01', b'', None):
            with self.subTest(answer=answer):
                client = Client(read_request(10) + REFERENCE_REQUEST)
                snapshot = Mock(return_value=WORDS)
                current = Mock(return_value=True)
                serve_client(client, snapshot, threading.Event(), clock=client.clock, codec=fake, current=current)
                self.assertEqual(client.sent, [exception(4, 2)])
                snapshot.assert_called_once_with()
                current.assert_not_called()

    def test_worker_closes_stale_stream_and_accepts_fresh_client(self):
        old = Client(REFERENCE_REQUEST * 2)
        new = Client(REFERENCE_REQUEST)
        listener = Listener([], clients=((old, ("127.0.0.1", 40101)), (new, ("127.0.0.1", 40102))))
        current = Mock(side_effect=[False, True])
        reader = ModbusReader(15020, lambda: WORDS, codec=self.codec, current=current,
                              socket_factory=lambda *_: listener, report=lambda _: None)
        try:
            reader.start()
            self.assertTrue(listener.idle.wait(1))
        finally:
            reader.close()
        self.assertEqual((old.position, old.sent), (len(REFERENCE_REQUEST), []))
        self.assertEqual(new.sent, [REFERENCE_REPLY])
        self.assertTrue(old.closed and new.closed and listener.closed.is_set())
        self.assertEqual(current.call_count, 2)

    def test_connection_is_bounded_to_128_adus(self):
        client = Client(REFERENCE_REQUEST * 129)
        snapshot = self.serve(client)
        self.assertEqual(client.sent, [REFERENCE_REPLY] * 128)
        self.assertEqual(client.position, len(REFERENCE_REQUEST) * 128)
        self.assertEqual(snapshot.call_count, 128)


class Listener:
    def __init__(self, history, *, clients=(), fail_at=None, on_step=None):
        self.history = history
        self.clients = iter(clients)
        self.fail_at = fail_at
        self.on_step = on_step
        self.idle = threading.Event()
        self.closed = threading.Event()
        self.timeout = None
        self.accept_calls = 0

    def step(self, action, arg=None):
        self.history.append((action, threading.current_thread(), arg))
        if self.on_step is not None:
            self.on_step(action)
        if action == self.fail_at:
            raise OSError('synthetisches-internes-detail')

    def bind(self, addr):
        self.step('bind', addr)

    def listen(self, backlog):
        self.step('listen', backlog)

    def settimeout(self, seconds):
        self.step('listener-timeout', seconds)
        self.timeout = seconds

    def accept(self):
        self.accept_calls += 1
        if self.closed.is_set() or self.accept_calls > 128:
            raise AssertionError('accept auf geschlossenem Listener oder ohne Fortschritt')
        if self.timeout is None or not 0 < self.timeout <= 0.25:
            raise AssertionError(f'ungültiges accept-Timeout: {self.timeout!r}')
        self.step('accept')
        result = next(self.clients, None)
        if result is not None:
            self.step('accepted', result[0])
            return result
        self.idle.set()
        # Begrenztes simuliertes accept: keine Socket- oder Geräteoperation.
        self.closed.wait(min(self.timeout, 0.025))
        raise socket.timeout()

    def close(self):
        self.step('listener-close')
        self.closed.set()

    def setsockopt(self, level, option, value):
        self.step('setsockopt', (level, option, value))


def activation_report(message):
    if not isinstance(message, str):
        return False
    text = message.casefold()
    return 'nicht' not in text and any(marker in text for marker in
                                      (' ist aktiv', ' aktiv.', ' lauscht', 'betriebsbereit'))


class ReaderTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        for name in ('socket', 'create_server', 'create_connection', 'getaddrinfo',
                     'gethostbyname', 'gethostbyname_ex', 'gethostbyaddr', 'getnameinfo'):
            original = getattr(socket, name)
            guard = stack.enter_context(patch.object(
                socket, name, side_effect=AssertionError(f'realer Transport/DNS: {name}')
            ))
            self.addCleanup(guard.assert_not_called)
            if getattr(modbus_read, name, None) is original:
                stack.enter_context(patch.object(modbus_read, name, guard))

    def new_reader(self, listener, *, fail_factory=False, after_factory=None,
                   stopping=None, default_report=False):
        history = listener.history
        failed = threading.Event()

        def factory(family=socket.AF_INET, type=socket.SOCK_STREAM, *args, **kwargs):
            history.append(('factory', threading.current_thread(), (family, type)))
            if fail_factory:
                raise OSError('synthetisches-internes-detail')
            if after_factory is not None:
                after_factory()
            return listener

        def report(message):
            history.append(('report', threading.current_thread(), message))
            failed.set()

        snapshot = Mock(return_value=WORDS)
        options = {} if default_report else {'report': report}
        if stopping is not None:
            options['stopping'] = stopping
        reader = ModbusReader(15020, snapshot, socket_factory=factory, **options)
        self.addCleanup(reader.close)
        return reader, snapshot, failed

    def test_worker_starts_only_explicitly_filters_clients_and_closes_its_resources(self):
        history = []
        rejected = Client(REFERENCE_REQUEST, io_log=history)
        broken = Client(REFERENCE_REQUEST, recv_error=OSError('synthetisch'), io_log=history)
        local = Client(REFERENCE_REQUEST, io_log=history)
        second = Client(read_request(9), io_log=history)
        listener = Listener(history, clients=((rejected, ('127.0.0.2', 40000)),
                                             (broken, ('127.0.0.1', 40001)),
                                             (local, ('127.0.0.1', 40002)),
                                             (second, ('127.0.0.1', 40003))))
        reader, snapshot, _ = self.new_reader(listener)
        self.assertEqual(history, [])
        snapshot.assert_not_called()
        reader.start()
        self.assertTrue(listener.idle.wait(1), 'Worker erreicht accept nicht')
        worker = next(thread for action, thread, _ in history if action == 'factory')
        self.assertIsNot(worker, threading.current_thread())
        self.assertTrue(worker.daemon)
        original_join = worker.join
        timeouts = []

        def bounded_join(timeout=None):
            timeouts.append(timeout)
            if timeout is None or not 0 <= timeout <= 0.5:
                raise AssertionError(f'unbegrenztes Reader-Join: {timeout!r}')
            return original_join(timeout)

        with patch.object(worker, 'join', side_effect=bounded_join):
            reader.close()
            reader.close()
        self.assertTrue(timeouts, 'kein Join für laufenden Worker')
        self.assertTrue(listener.closed.wait(1), 'Listener nicht geschlossen')
        self.assertFalse(worker.is_alive())
        by_action = {action: arg for action, _, arg in history}
        self.assertEqual(by_action['factory'], (socket.AF_INET, socket.SOCK_STREAM))
        self.assertEqual(by_action['bind'], ('127.0.0.1', 15020))
        self.assertIn(by_action['listen'], range(1, 17))
        self.assertEqual(local.sent, [REFERENCE_REPLY])
        self.assertEqual(second.sent, [adu(bytes.fromhex('04 02 BE EF'))])
        self.assertEqual(rejected.recv_calls, 0)
        self.assertEqual(rejected.send_attempts, 0)
        self.assertEqual(broken.send_attempts, 0)
        self.assertEqual(snapshot.call_count, 2)
        self.assertTrue(all(c.closed for c in (rejected, broken, local, second)))
        self.assertTrue(all(thread is worker for action, thread, _ in history
                            if action != 'report'))
        lifecycle = [(action, client) for action, _, client in history
                     if action in ('accepted', 'client-close')]
        self.assertEqual(lifecycle, [(action, client)
                                     for client in (rejected, broken, local, second)
                                     for action in ('accepted', 'client-close')])
        actions = [action for action, _, _ in history]
        self.assertLessEqual(actions.count('report'), 1, 'Keine Meldung je Client')
        for index, (action, _, arg) in enumerate(history):
            if action == 'report' and activation_report(arg):
                self.assertLess(actions.index('bind'), index)
                self.assertLess(actions.index('listen'), index)
        self.assertEqual(actions.count('listener-close'), 1)

    def test_thread_start_failure_does_not_create_transport(self):
        history = []
        listener = Listener(history)
        reader, snapshot, reported = self.new_reader(listener)
        with patch.object(threading.Thread, 'start',
                          side_effect=RuntimeError('synthetisches-internes-detail')):
            reader.start()
        reader.close()
        self.assertTrue(reported.is_set())
        snapshot.assert_not_called()
        self.assertEqual([action for action, _, _ in history], ['report'])
        message = history[0][2]
        self.assertIsInstance(message, str)
        self.assertNotIn('synthetisches-internes-detail', message)
        self.assertFalse(activation_report(message))

    def test_start_and_accept_failures_are_reported_safely_without_restart(self):
        for failure in ('factory', 'bind', 'listen', 'accept'):
            with self.subTest(failure=failure):
                history = []
                listener = Listener(history, fail_at=failure)
                reader, snapshot, reported = self.new_reader(listener,
                                                             fail_factory=failure == 'factory')
                reader.start()
                self.assertTrue(reported.wait(1), 'Adapter meldet Fehler nicht')
                worker = next(thread for action, thread, _ in history if action == 'factory')
                worker.join(1)
                self.assertFalse(worker.is_alive(), 'Adapter-Worker beendet sich nicht')
                reader.close()
                snapshot.assert_not_called()
                actions = [action for action, _, _ in history]
                self.assertEqual(actions.count('factory'), 1)
                self.assertEqual(listener.closed.is_set(), failure != 'factory')
                reports = [arg for action, _, arg in history if action == 'report']
                self.assertTrue(all(isinstance(msg, str) and msg.strip() for msg in reports))
                self.assertTrue(all('synthetisches-internes-detail' not in msg for msg in reports))
                self.assertTrue(any(any(term in msg.casefold() for term in
                                        ('fehler', 'fehlgeschlagen', 'gescheitert', 'nicht',
                                         'abgebrochen', 'beendet', 'ausgefallen'))
                                    for msg in reports), reports)
                if failure != 'factory':
                    terminal_report = next(i for i, (action, _, arg) in enumerate(history)
                                           if action == 'report' and not activation_report(arg))
                    self.assertLess(actions.index('listener-close'), terminal_report)
                if failure != 'accept':
                    self.assertNotIn('accept', actions)
                    self.assertFalse(any(map(activation_report, reports)), reports)

    def test_stop_after_start_is_requested_prevents_socket_creation(self):
        stopped = threading.Event()
        history = []
        reader, snapshot, _ = self.new_reader(Listener(history), stopping=stopped.is_set)
        launched = []
        original_start = threading.Thread.start

        def start_thread(worker):
            launched.append(worker)
            stopped.set()
            original_start(worker)

        with patch.object(threading.Thread, 'start', new=start_thread):
            reader.start()
        self.assertTrue(launched, 'Worker wurde nicht gestartet')
        for worker in launched:
            worker.join(1)
            self.assertFalse(worker.is_alive())
        self.assertEqual(history, [])
        snapshot.assert_not_called()

    def test_external_stop_between_listener_steps_prevents_next_operation(self):
        for stop_at, forbidden in (('factory', ('bind', 'listen', 'accept')),
                                   ('bind', ('listen', 'accept')),
                                   ('listen', ('accept',)),
                                   ('accepted', ('recv',))):
            with self.subTest(stop_at=stop_at):
                history = []
                stopped = threading.Event()

                def on_step(action):
                    if action == stop_at:
                        stopped.set()

                client = Client(REFERENCE_REQUEST, io_log=history)
                listener = Listener(history, on_step=on_step,
                                    clients=((client, ('127.0.0.1', 40000)),))
                reader, snapshot, _ = self.new_reader(listener, stopping=stopped.is_set,
                                                      after_factory=lambda: on_step('factory'))
                reader.start()
                self.assertTrue(stopped.wait(1), 'Stopppunkt wurde nicht erreicht')
                self.assertTrue(listener.closed.wait(1), 'Listener bleibt nach externem Stopp offen')
                worker = next(thread for action, thread, _ in history if action == 'factory')
                worker.join(1)
                self.assertFalse(worker.is_alive())
                actions = [action for action, _, _ in history]
                for action in forbidden:
                    self.assertNotIn(action, actions)
                if stop_at == 'accepted':
                    self.assertTrue(client.closed)
                snapshot.assert_not_called()
                self.assertEqual(client.send_attempts, 0)

    def test_close_returns_while_recv_is_blocked_then_worker_cleans_up(self):
        history = []
        in_recv, release_recv, close_returned = (threading.Event() for _ in range(3))
        close_errors = []

        def block_recv(client):
            in_recv.set()
            if not release_recv.wait(3):
                raise AssertionError('Testbarriere für recv wurde nicht freigegeben')

        client = Client(REFERENCE_REQUEST, after_recv=block_recv, io_log=history)
        listener = Listener(history, clients=((client, ('127.0.0.1', 40000)),))
        reader, snapshot, _ = self.new_reader(listener)
        reader.start()

        def close_reader():
            try:
                reader.close()
            except Exception as exc:
                close_errors.append(exc)
            finally:
                close_returned.set()

        closer = threading.Thread(target=close_reader, daemon=True)
        try:
            self.assertTrue(in_recv.wait(1), 'Aktiver Client erreicht recv nicht')
            closer.start()
            self.assertTrue(close_returned.wait(1), 'close wartet auf blockiertes recv')
            self.assertEqual(close_errors, [])
        finally:
            release_recv.set()
            if closer.ident is not None:
                closer.join(1)
        self.assertTrue(listener.closed.wait(1), 'Worker räumt nach recv-Rückkehr nicht auf')
        worker = next(thread for action, thread, _ in history if action == 'factory')
        worker.join(1)
        self.assertFalse(worker.is_alive())
        self.assertTrue(client.closed)
        self.assertEqual([(action, thread) for action, thread, _ in history
                          if action in ('client-close', 'listener-close')],
                         [('client-close', worker), ('listener-close', worker)])
        self.assertEqual(client.recv_calls, 1)
        self.assertEqual(client.send_attempts, 0)
        snapshot.assert_not_called()

    def test_blocked_default_stderr_does_not_hold_listener_or_worker(self):
        history = []
        listener = Listener(history, fail_at='accept')
        in_write, release_write = threading.Event(), threading.Event()
        stderr = Mock()
        stderr.fileno.return_value = 2
        launched = []
        original_start = threading.Thread.start

        def block_write(data):
            in_write.set()
            if not release_write.wait(3):
                raise AssertionError('Testbarriere für stderr wurde nicht freigegeben')
            return len(data)

        def start_thread(thread):
            launched.append(thread)
            original_start(thread)

        stderr.write.side_effect = block_write
        stderr.flush.side_effect = lambda: block_write(b'')
        with (
            redirect_stderr(stderr),
            patch('os.write', side_effect=lambda fd, data: block_write(data)),
            patch('os.set_blocking', side_effect=AssertionError('Fremde Descriptor-Flags')) as flags,
            patch.object(threading.Thread, 'start', new=start_thread),
        ):
            reader, snapshot, _ = self.new_reader(listener, default_report=True)
            try:
                reader.start()
                self.assertTrue(in_write.wait(1), 'Keine Standardmeldung am simulierten stderr')
                self.assertTrue(listener.closed.wait(1), 'stderr hält den Listener fest')
                worker = next(thread for action, thread, _ in history if action == 'factory')
                worker.join(0.5)
                self.assertFalse(worker.is_alive(), 'stderr hält den Reader-Worker fest')
            finally:
                release_write.set()
                reader.close()
                for thread in launched:
                    thread.join(1)
        self.assertTrue(all(not thread.is_alive() for thread in launched))
        flags.assert_not_called()
        snapshot.assert_not_called()


if __name__ == '__main__':
    unittest.main()
