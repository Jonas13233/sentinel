"""Deterministic send-boundary tests; no serial device or frame codec."""

import unittest
from types import SimpleNamespace
from unittest.mock import patch

from live_wire import Wire, WireError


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


class WireStopTests(unittest.TestCase):
    def run_program(self, medium, *, target=True):
        wire = FakeCodecWire(medium)
        wire.confirm_isolated_bench()
        messages = []

        def evaluate(_sample):
            medium.evaluated = True
            medium.interrupt("evaluate")
            return target

        with patch("live_wire.monotonic", medium.monotonic), patch("live_wire.sleep", medium.advance):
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
                            patch("live_wire.monotonic", medium.monotonic), \
                            patch("live_wire.sleep", medium.advance):
                        with self.assertRaisesRegex(WireError, "S3: Eingangswort"):
                            getattr(wire, phase)(arg)
                    self.assertEqual(calls, [(address, 0) for address in expected_addresses])
