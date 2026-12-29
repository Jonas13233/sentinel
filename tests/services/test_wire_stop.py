"""Deterministic send-boundary tests; no serial device or frame codec."""

import unittest
from types import SimpleNamespace
from unittest.mock import patch

from sentinel.profibus.live_wire import Wire, WireError


class FakeSerial:
    def __init__(self, stage, *, expire=False, after_active=0):
        self.stage = stage
        self.expire = expire
        self.after_active = after_active
        self.now = 0.0
        self.stopped = False
        self.trip_index = None
        self.active_request = False
        self.evaluated = False
        self.outputs = []
        self.rx = b""

    def monotonic(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds
        if self.now >= 3:
            raise AssertionError("Testlauf hat nicht beendet")

    def interrupt(self, stage):
        if self.stage != stage or self.trip_index is not None:
            return
        if self.outputs.count(1) != self.after_active:
            return
        self.trip_index = len(self.outputs)
        if self.expire:
            self.advance(1.0)
        else:
            self.stopped = True

    def request(self, address, master, *, du):
        active = self.active_request = address == 2 and du == b"\x01\x00"
        if active:
            self.interrupt("request")

        def to_fdl():
            if active:
                self.interrupt("toFdlTelegram")

            def raw():
                if active:
                    self.interrupt("getRawData")
                elif address == 2:
                    phase = "cyclic" if self.evaluated else "baseline"
                    self.interrupt(f"{phase} zero getRawData")
                return bytes((address,)) + du

            return SimpleNamespace(getRawData=raw)

        return SimpleNamespace(da=address, toFdlTelegram=to_fdl)

    @property
    def in_waiting(self):
        return len(self.rx)

    def read(self, size):
        self.advance(.010)
        chunk, self.rx = self.rx[:size], self.rx[size:]
        return chunk

    @property
    def write(self):
        if self.active_request:
            self.interrupt("write lookup")
        return self._write

    def _write(self, raw):
        if raw[0] == 2:
            if raw[1]:
                self.interrupt("inside write")
            self.outputs.append(raw[1])
        self.rx = b"R"
        return len(raw)


class FakeCodecWire(Wire):
    def __init__(self, medium):
        super().__init__("unused")
        self._serial = medium
        self._dp = SimpleNamespace(DpTelegram_DataExchange_Req=medium.request)
        self._fdl = SimpleNamespace(FdlTelegram=SimpleNamespace(getSizeFromRaw=len))

    def _identify(self, cancel):
        pass

    def _configure(self, address, cancel):
        pass

    def _diag(self, address):
        return SimpleNamespace(identNumber={2: 23, 3: 21}[address], masterAddr=0,
                               b0=0, b1=12, b2=0, B1_ONE=4, B1_WD=8)

    def _frames(self, raw, address):
        if raw != b"R":
            raise AssertionError("Unerwartete Fake-Antwort")
        output = self._serial.outputs[-1]
        du = bytes(2) if address == 2 else bytes((output << 1, 0, 0, 0))
        return SimpleNamespace(fc=0x08, dae=b"", sae=b"", du=du)


class WireReceiveTests(unittest.TestCase):
    def run_fault(self, medium, wire, expected):
        wire.confirm_isolated_bench()
        messages = []
        with patch("sentinel.profibus.live_wire.monotonic", medium.monotonic), patch("sentinel.profibus.live_wire.sleep", medium.advance):
            with self.assertRaisesRegex(WireError, expected):
                wire.run_program(lambda _: True, lambda: medium.stopped, messages.append)
        self.assertTrue(wire._faulted)
        self.assertIsNone(wire._cycle_write_cancel)
        with self.assertRaisesRegex(WireError, "gesperrt"):
            wire.confirm_isolated_bench()
        return messages[-1]

    def test_rx_while_preparing_first_or_repeated_on_and_shutdown_zero(self):
        for stage, after in (("getRawData", 0), ("write lookup", 1), ("cyclic zero getRawData", 1)):
            with self.subTest(stage=stage):
                medium = FakeSerial("inside write" if stage.startswith("cyclic") else None)
                wire = FakeCodecWire(medium)
                interrupt = medium.interrupt
                before = []

                def receive(name):
                    interrupt(name)
                    if name == stage and medium.outputs.count(1) == after:
                        before.append(len(medium.outputs))
                        medium.rx = b"T"

                def evaluate(_):
                    medium.evaluated = True
                    return True

                medium.interrupt = receive
                wire.confirm_isolated_bench()
                with patch("sentinel.profibus.live_wire.monotonic", medium.monotonic), patch("sentinel.profibus.live_wire.sleep", medium.advance):
                    with self.assertRaisesRegex(WireError, "Unabhängig physisch abschalten"):
                        wire.run_program(evaluate, lambda: medium.stopped, lambda _: None)
                self.assertEqual(before, [len(medium.outputs)])
                self.assertEqual(medium.outputs.count(1), after)
                self.assertTrue(wire._contended)
                self.assertEqual(medium.rx, b"T")

    def test_undecodable_buffer_differs_from_silent_or_invalid_dx(self):
        for reply in (b"B", b"BT", b"?T", b"T", b"", b"S"):
            with self.subTest(reply=reply):
                medium = FakeSerial("inside write")
                wire = FakeCodecWire(medium)
                write, frames = medium._write, wire._frames

                def respond(raw):
                    count = write(raw)
                    if raw == b"\x02\x01\x00":
                        medium.rx = reply
                    return count

                def size(raw):
                    if raw.startswith(b"?"):
                        raise ValueError("Format")
                    return 1

                def decode(raw):
                    if raw == b"B":
                        raise ValueError("Prüfsumme")
                    return SimpleNamespace(sd=220)

                def parse(raw, address):
                    if raw == b"R":
                        return frames(raw, address)
                    if raw == b"S":
                        return SimpleNamespace(fc=8, dae=[], sae=[], du=b"x")
                    return Wire._frames(wire, raw, address)

                medium._write = respond
                wire._fdl.FdlError = ValueError
                wire._fdl.FdlTelegram = SimpleNamespace(SD4=220, getSizeFromRaw=size, fromRawData=decode)
                wire._frames = parse
                ambiguous = reply not in (b"", b"S")
                message = self.run_fault(medium, wire, "AUS nicht eindeutig" if ambiguous else "Data_Exchange")
                self.assertEqual(wire._contended, ambiguous)
                self.assertEqual(medium.outputs[medium.trip_index:], [1] if ambiguous else [1, 0, 0])
                self.assertEqual("AUS über S3.I1 verifiziert" in message, not ambiguous)

    def test_invalid_start_time_cannot_disable_first_on_deadline(self):
        medium = FakeSerial(None)
        wire = FakeCodecWire(medium)
        medium.outputs.append(0)
        first = True

        def clock():
            nonlocal first
            if first:
                first = False
                return float("nan")
            return medium.now

        def delayed_on(_):
            medium.advance(.4)
            return True

        with patch("sentinel.profibus.live_wire.monotonic", clock), \
                patch("sentinel.profibus.live_wire.sleep", medium.advance), \
                self.assertRaisesRegex(WireError, "Empfangsuhr"):
            wire._program_cycles(delayed_on, lambda: len(medium.outputs) > 1, lambda _: None)
        self.assertEqual(medium.outputs, [0])
        self.assertTrue(wire._contended)

    def test_stalled_clock_after_on_never_reports_off_or_sends_again(self):
        medium = FakeSerial("inside write")
        wire = FakeCodecWire(medium)
        original = medium.read
        empty = 0

        def read(n):
            nonlocal empty
            if medium.active_request and not medium.rx:
                empty += 1
                if empty > 4:
                    raise AssertionError("Testgrenze")
                return b""
            return original(n)

        medium.read = read
        message = self.run_fault(medium, wire, "Unabhängig physisch abschalten")
        self.assertIn("FDL-Empfangsuhr steht", message)
        self.assertNotIn("AUS über S3.I1 verifiziert", message)
        self.assertTrue(wire._contended)
        self.assertEqual((empty, medium.outputs[medium.trip_index:]), (4, [1]))

    def test_read_returns_bytes_after_reply_window_on_first_on(self):
        medium = FakeSerial("inside write")
        wire = FakeCodecWire(medium)
        read = medium.read

        def delayed(size):
            if medium.active_request and medium.rx:
                medium.advance(.050)  # Mit dem Lesen 60 ms statt weniger als 55 ms.
            return read(size)

        medium.read = delayed
        message = self.run_fault(medium, wire, "AUS nicht eindeutig")
        self.assertTrue(wire._contended)
        self.assertEqual(medium.outputs[medium.trip_index:], [1])
        self.assertNotIn("AUS über S3.I1 verifiziert", message)

    def test_receive_during_last_feedback_decode_disallows_off_confirmation(self):
        medium = FakeSerial("inside write")
        wire = FakeCodecWire(medium)
        parse = wire._frames
        seen = []

        def tail(raw, address):
            frame = parse(raw, address)
            if medium.stopped and address == 3:
                seen.append(medium.now)
                if len(seen) == 2:
                    medium.rx = b"T"
            return frame

        wire._frames = tail
        message = self.run_fault(medium, wire, "AUS nicht eindeutig.*Antwortfenster")
        self.assertEqual(len(seen), 2)
        self.assertEqual(medium.outputs[medium.trip_index:], [1, 0, 0])
        self.assertNotIn("AUS über S3.I1 verifiziert", message)
        self.assertTrue(wire._contended)

    def test_deadline_during_final_stop_query_prevents_write(self):
        medium = FakeSerial(None)
        wire = FakeCodecWire(medium)
        wire.confirm_isolated_bench()
        messages = []

        def cancel():
            if medium.active_request:
                medium.advance(.4)
            return False

        with patch("sentinel.profibus.live_wire.monotonic", medium.monotonic), patch("sentinel.profibus.live_wire.sleep", medium.advance):
            with self.assertRaisesRegex(WireError, "Programmzyklus verspätet"):
                wire.run_program(lambda _: True, cancel, messages.append)
        self.assertNotIn(1, medium.outputs)
        self.assertIn("AUS über S3.I1 verifiziert", messages[-1])

    def test_off_window_uses_returned_sample_times_and_restarts_on_closed_contact(self):
        for times, success in (
                ([(0, 0), (.020, 0)], True),
                # Exakt die im simulierten sleep addierte Zeit, nicht ein ULP rückwärts.
                ([(.016, 0), (.016 + .010, 0), (.700, 2)], False),
                ([(0, 0), (.010, 2), (.020, 0), (.700, 0)], False),
                ([(0, 0), (.699999999, 0)], True),
                ([(0, 0), (.700, 0)], False)):
            with self.subTest(times=times):
                medium = FakeSerial(None)
                wire = FakeCodecWire(medium)
                samples = iter(times)
                writes = []

                def io(address, value=0):
                    if address == 2:
                        writes.append(value)
                        return 0
                    medium.now, sample = next(samples)
                    return sample

                wire._io = io
                with patch("sentinel.profibus.live_wire.monotonic", medium.monotonic), patch("sentinel.profibus.live_wire.sleep", medium.advance):
                    if success:
                        wire._off(False)
                    else:
                        with self.assertRaisesRegex(WireError, "nicht stabil bestätigt"):
                            wire._off(False)
                self.assertEqual(writes, [0, 0])
                self.assertIsNone(next(samples, None))

    def test_reset_settles_from_first_valid_return_not_request(self):
        for fourth in (0, 1, 2):
            medium = FakeSerial(None)
            wire = FakeCodecWire(medium)
            wire.confirm_isolated_bench()
            samples = []

            def sample(cancel):
                if not samples:
                    medium.advance(.310)
                samples.append(medium.now)
                return fourth if len(samples) == 4 else 0

            wire._read_s3 = sample
            with patch("sentinel.profibus.live_wire.monotonic", medium.monotonic), patch("sentinel.profibus.live_wire.sleep", medium.advance):
                if fourth:
                    with self.assertRaisesRegex(WireError, "Schalter|Hilfskontakt"):
                        wire.verify_reset(lambda: False)
                    self.assertEqual(len(samples), 4)
                else:
                    wire.verify_reset(lambda: False)
                    self.assertGreaterEqual(samples[-1] - samples[0], .300)
            self.assertFalse(medium.outputs)


class WireStopTests(unittest.TestCase):
    def run_program(self, medium, *, target=True):
        wire = FakeCodecWire(medium)
        wire.confirm_isolated_bench()
        messages = []

        def evaluate(_sample):
            medium.evaluated = True
            medium.interrupt("evaluate")
            return target

        with patch("sentinel.profibus.live_wire.monotonic", medium.monotonic), patch("sentinel.profibus.live_wire.sleep", medium.advance):
            args = (evaluate, lambda: medium.stopped, messages.append)
            if medium.expire:
                with self.assertRaisesRegex(WireError, "Programmzyklus verspätet"):
                    wire.run_program(*args)
            else:
                wire.run_program(*args)
                self.assertTrue(messages[-1].startswith("STOP:"))

        self.assertIn("AUS über S3.I1 verifiziert.", messages[-1])
        self.assertIsNotNone(medium.trip_index)
        return medium.outputs[medium.trip_index:]

    def test_stop_before_write_never_submits_active_command_but_sends_off(self):
        for stage in ("evaluate", "request", "toFdlTelegram", "getRawData", "write lookup"):
            with self.subTest(stage=stage):
                self.assertEqual(self.run_program(FakeSerial(stage)), [0, 0])

    def test_stop_during_serialization_also_blocks_repeated_active_command(self):
        medium = FakeSerial("getRawData", after_active=1)
        self.assertEqual(self.run_program(medium), [0, 0])
        self.assertEqual(medium.outputs.count(1), 1)

    def test_deadline_before_write_never_submits_active_command_but_sends_off(self):
        for stage in ("getRawData", "write lookup"):
            with self.subTest(stage=stage):
                self.assertEqual(self.run_program(FakeSerial(stage, expire=True)), [0, 0])

    def test_stop_or_deadline_at_serialization_blocks_cyclic_zero_but_sends_off(self):
        for expire in (False, True):
            with self.subTest(expire=expire):
                medium = FakeSerial("cyclic zero getRawData", expire=expire)
                self.assertEqual(self.run_program(medium, target=False), [0, 0])

    def test_stop_during_baseline_zero_serialization_does_not_block_it(self):
        medium = FakeSerial("baseline zero getRawData")
        self.assertEqual(self.run_program(medium), [0, 0, 0])
        self.assertFalse(medium.evaluated)

    def test_stop_inside_write_cannot_recall_active_command_but_sends_off(self):
        self.assertEqual(self.run_program(FakeSerial("inside write")), [1, 0, 0])

    def test_invalid_s3_words_raise_wire_error_in_reset_baseline_and_off(self):
        for phase, expected_addresses in (("verify_reset", [3]), ("_baseline", [2, 3]),
                                          ("_off", [2, 2, 3])):
            for word in (False, None, 0.0, -4, 65536):
                with self.subTest(phase=phase, word=word):
                    medium = FakeSerial(None)
                    wire = FakeCodecWire(medium)
                    wire.confirm_isolated_bench()
                    calls = []

                    def io(address, value=0, *, latest=None):
                        calls.append((address, value))
                        return word if address == 3 else 0

                    arg = False if phase == "_off" else lambda: False
                    with patch.object(wire, "_io", io), \
                            patch("sentinel.profibus.live_wire.monotonic", medium.monotonic), \
                            patch("sentinel.profibus.live_wire.sleep", medium.advance):
                        with self.assertRaisesRegex(WireError, "S3: Eingangswort"):
                            getattr(wire, phase)(arg)
                    self.assertEqual(calls, [(address, 0) for address in expected_addresses])
