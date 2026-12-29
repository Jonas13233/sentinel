"""Bytevergleich und Zeit-/STOP-Grenzen, ohne Netzwerk."""

import unittest
from unittest.mock import Mock, patch

from tests.protocols import test_modbus_read as contract
from sentinel.protocols.modbus_read import ModbusProtocolError, ModbusReader, reply
from sentinel.native.rust_modbus import LIBRARY, RustModbus


@unittest.skipUnless(LIBRARY.is_file(), "Optionalen Rust-Codec zuerst lokal bauen.")
class NativeReplyTests(contract.ReplyTests):
    @classmethod
    def setUpClass(cls):
        cls.codec = RustModbus()

    def compare(self, frame, rows):
        def answer(codec):
            reads = 0

            def snapshot():
                nonlocal reads
                reads += 1
                return rows

            try:
                result = codec(frame, snapshot)
            except ModbusProtocolError as exc:
                result = exc.args
            return result, reads

        self.assertEqual(answer(self.codec), answer(reply), frame)

    def test_all_register_starts_and_overflow(self):
        for start in range(65536):
            self.compare(contract.read_request(start, 2), contract.WORDS)

    def test_all_counts_and_function_bytes(self):
        rows = tuple((s, 65535 - s, s * 511) for s in reversed(range(126)) if s != 2)
        for value in range(256):
            self.compare(contract.read_request(7, value, unit=value), rows)
            self.compare(contract.adu(bytes([value, 0, 7, 0, 2])), rows)
        for n in (1, 125):
            for start in (0, 3, 6, 126, 127, 128, 250, 251, 252, 65535):
                self.compare(contract.read_request(start, n), rows)
        for bad in ((), None, rows + ((3, 0, 0),), ((65535, 1, 2),), ((4, 1 << 100, 1),)):
            self.compare(contract.REFERENCE_REQUEST, bad)

    def test_malformed_bytes_and_lengths(self):
        class DifferentUnit(bytes):
            def __getitem__(self, key):
                if key == slice(6, 8):
                    return bytes((9, 4))
                return super().__getitem__(key)

        self.compare(DifferentUnit(contract.REFERENCE_REQUEST), contract.WORDS)
        self.compare(bytes(261), ())
        for n in range(262):
            frame = contract.REFERENCE_REQUEST
            self.compare((frame[:4] + n.to_bytes(2, "big") + frame[6:]).ljust(n + 6, b"\0"), ())
        for frame in (None, bytearray(contract.REFERENCE_REQUEST), "abc", b""):
            self.compare(frame, ())

    def test_bad_abi_result_does_not_retry_or_send(self):
        for code in (-5, 0, 8, 260):
            snapshot = Mock(return_value=contract.WORDS)
            with patch.object(self.codec, "_reply", side_effect=[0, code]) as call:
                with self.assertRaises(ModbusProtocolError):
                    self.codec(contract.REFERENCE_REQUEST, snapshot)
                self.assertEqual(call.call_count, 2)
                snapshot.assert_called_once_with()


@unittest.skipUnless(LIBRARY.is_file(), "Optionalen Rust-Codec zuerst lokal bauen.")
class NativeStreamTests(contract.StreamTests):
    @classmethod
    def setUpClass(cls):
        cls.codec = RustModbus()

    def test_reader_dispatches_to_selected_codec(self):
        client = contract.Client(contract.REFERENCE_REQUEST)
        listener = contract.Listener([], clients=((client, ("127.0.0.1", 40001)),))
        codec = Mock(wraps=self.codec)
        snapshot = Mock(return_value=contract.WORDS)
        reader = ModbusReader(15020, snapshot, codec=codec, socket_factory=lambda *_: listener,
                              report=lambda _: None)
        try:
            reader.start()
            self.assertTrue(listener.idle.wait(1))
        finally:
            reader.close()
        codec.assert_called_once_with(contract.REFERENCE_REQUEST, snapshot)
        self.assertEqual(client.sent, [contract.REFERENCE_REPLY])
        self.assertTrue(client.closed)
        self.assertTrue(listener.closed.is_set())
