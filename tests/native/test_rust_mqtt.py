"""Offline byte comparison and the same controlled worker lifecycle for Rust."""

import unittest
from unittest.mock import Mock, patch

from tests.protocols import test_mqtt_publish as contract
from sentinel.protocols.mqtt_publish import telemetry_packet
from sentinel.native.rust_mqtt import LIBRARY, RustMqtt
from runtime import Runtime


ADDRESSES = frozenset(a for a in range(126) if a != 2)


@unittest.skipUnless(LIBRARY.is_file(), "Optionalen Rust-Codec zuerst lokal bauen.")
class NativeWorkerTests(contract.WorkerTest):
    def setUp(self):
        super().setUp()
        self.encode = RustMqtt()

    def publisher(self, case, **kwargs):
        return super().publisher(case, encode=self.encode, **kwargs)

    def test_stop_or_timeout_during_encoding(self):
        for fault in ("stop", "time", "error"):
            with self.subTest(fault=fault), self.scenario() as case:
                self.snapshot.reset_mock()
                case.add_exchange()
                native = self.encode._publish

                def finish(*args):
                    n = native(*args)
                    if fault == "stop":
                        case.stop()
                    elif fault == "time":
                        case.now += 2
                    else:
                        return -1
                    return n

                current = Mock(return_value=True)
                with patch.object(self.encode, "_publish", side_effect=finish) as calls:
                    stream, = self.drive(self.publisher(case, current=current), case)
                calls.assert_called_once()
                self.snapshot.assert_called_once_with()
                current.assert_not_called()
                self.assertEqual(len(stream.sent), 1)
                self.assert_connect(stream.sent[0])


@unittest.skipUnless(LIBRARY.is_file(), "Optionalen Rust-Codec zuerst lokal bauen.")
class PublishTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.encode = RustMqtt()

    def compare(self, rows, allowed=ADDRESSES):
        actual = self.encode(rows, allowed)
        self.assertEqual(actual, telemetry_packet(rows, allowed))
        return actual

    def test_lengths_order_and_maximum_image(self):
        self.assertEqual(self.compare(()), contract.expected_publish(contract.EMPTY_BODY))
        self.assertEqual(self.compare(contract.ROWS), contract.expected_publish(contract.BODY))
        addresses = sorted(ADDRESSES, reverse=True)
        for size in range(1, 126):
            rows = tuple((a, 65535 - a, 491 * a) for a in addresses[:size])
            packet = self.compare(rows)
            self.assertEqual(bool(packet[1] & 128), size >= 2)
        two = self.compare(((1, 0, 0), (0, 0, 0)))
        self.assertEqual(two[:3], bytes([0x30, 0x81, 1]))
        full = self.compare(tuple((a, 65535, 65535) for a in addresses))
        self.assertEqual(len(full), 5825)

    def test_all_word_values(self):
        for word in range(65536):
            self.compare(((125, word, 65535 - word),))

    def test_held_inputs_and_zero_output_after_runtime_stop(self):
        core = Runtime((5,))
        core.set_program("S5.Q15 := S5.I0;")
        core.set_mode("RUN")
        core.scan({5: 1}, now_ns=0)
        self.assertIn(b'"inputs":1,"outputs":32768', self.compare(core.station_words()))
        core.set_mode("STOP")
        self.assertIn(b'"inputs":1,"outputs":0}', self.compare(core.station_words()))

    def test_invalid_images_and_unreleased_rows(self):
        rows = contract.ROWS
        for bad in (None, [], list(rows), ([5, 0, 0],), ((5, 0),), ((5, 0, 0, 0),), rows * 2,
                    rows * 126, ((True, 1, 1),), ((5.0, 0, 1),), ((5, False, 0),),
                    ((5, 1, True),), ((5, 0, 1.0),), ((5, 1, -1),), ((5, 65536, 0),),
                    ((5, 0, 1 << 100),), ((2, 0, 0),), ((126, 0, 0),), ((-1, 0, 0),)):
            for codec in (telemetry_packet, self.encode):
                with self.subTest(bad=str(bad)[:40]), self.assertRaisesRegex(ValueError, "Stationsabbild"):
                    codec(bad, ADDRESSES)
        with patch.object(self.encode, "_publish") as call:
            with self.assertRaises(ValueError):
                self.encode(rows + ((6, 12, 3),), frozenset({5}))
            call.assert_not_called()

    def test_wrong_header_topic_flags_and_lengths_are_rejected(self):
        good = self.compare(contract.ROWS)
        for result in (-2, -1, 0, 57, 6001, len(good) - 1):
            with patch.object(self.encode, "_publish", return_value=result), self.assertRaises(ValueError):
                self.encode(contract.ROWS, ADDRESSES)
        for index in (0, 1, 3, 5):
            def tamper(image, count, out, capacity):
                wire = bytearray(good)
                wire[index] ^= 1
                out[:len(wire)] = wire
                return len(wire)

            with patch.object(self.encode, "_publish", side_effect=tamper), self.assertRaises(ValueError):
                self.encode(contract.ROWS, ADDRESSES)
