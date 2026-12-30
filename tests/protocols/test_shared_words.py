"""One offline S125 scan as a shared reference for all three wire adapters."""

import struct
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, call

from runtime import Runtime, ScanError
from sentinel.native.rust_modbus import RustModbus
from sentinel.native.rust_mqtt import RustMqtt
from sentinel.native.rust_scan import LIBRARY, RustScan
from sentinel.protocols import modbus_read, mqtt_publish, opcua_read
from server import _opcua_callbacks, _word_callbacks
from tests.protocols import test_modbus_read as modbus_double
from tests.protocols import test_mqtt_publish as mqtt_double
from tests.protocols import test_opcua_read as opcua_double


# FC04, zero-based register 250 (IW), quantity 2 (through QW at 251).
FC04_REQUEST = bytes.fromhex("12 34 00 00 00 06 FF 04 00 FA 00 02")
FC04_RUN = bytes.fromhex("12 34 00 00 00 07 FF 04 04 FF FF 80 01")
FC04_STOP = bytes.fromhex("12 34 00 00 00 07 FF 04 04 FF FF 00 00")

# MQTT 3.1.1 PUBLISH, QoS 0, no retain, 27-byte topic, 73/69-byte payload.
PUBLISH_RUN = (
    b"\x30\x66\x00\x1bsentinel/simulator/v1/words"
    b'{"version":1,"stations":[{"address":125,"inputs":65535,"outputs":32769}]}'
)
PUBLISH_STOP = (
    b"\x30\x62\x00\x1bsentinel/simulator/v1/words"
    b'{"version":1,"stations":[{"address":125,"inputs":65535,"outputs":0}]}'
)


class SharedWordsTest(mqtt_double.OfflineTest):
    def setUp(self):
        super().setUp()
        self.replace(threading.Thread, "start", new=mqtt_double.forbidden)
        self.runtime = Runtime((125,))
        self.runtime.set_program("S125.Q0 := S125.I0; S125.Q15 := S125.I15;")

    def bind_native(self):
        backend = RustScan(force=True)
        execute = self.replace(backend, "_execute", wraps=backend._execute)
        self.assertTrue(self.runtime.enable_rust_scan(backend))
        execute.reset_mock()  # The STOP binding probe is not a RUN scan.
        return execute

    def test_s125_scan_and_stop_feed_all_three_adapters(self):
        self.check_adapters(modbus_read.reply, mqtt_publish.telemetry_packet)

    @unittest.skipUnless(LIBRARY.is_file(), "Optionalen Rust-Kern zuerst lokal bauen.")
    def test_native_scan_and_codecs_use_the_same_run_and_stop_vectors(self):
        execute = self.bind_native()
        codec, encode = RustModbus(), RustMqtt()
        reply = self.replace(codec, "_reply", wraps=codec._reply)
        publish = self.replace(encode, "_publish", wraps=encode._publish)
        self.check_adapters(codec, encode)
        execute.assert_called_once()
        # FC04 asks for a snapshot before encoding it, once for each state.
        run, stop = (struct.pack("=3H", 125, 65535, qw) for qw in (32769, 0))
        self.assertEqual([c.args[2] for c in reply.call_args_list], [None, run, None, stop])
        self.assertEqual([c.args[0] for c in publish.call_args_list], [run, stop])

    @unittest.skipUnless(LIBRARY.is_file(), "Optionalen Rust-Kern zuerst lokal bauen.")
    def test_native_scan_error_retires_all_in_flight_samples_even_after_run(self):
        execute = self.bind_native()
        runtime = self.runtime
        runtime.set_mode("RUN")
        self.assertEqual(runtime.scan({125: 65535}, now_ns=20_000_000), {125: 32769})
        host = SimpleNamespace(runtime=runtime, lock=threading.Lock(), _ready=threading.Event())
        host._ready.set()
        stop = threading.Event()
        stations = (125,)
        mb_read, mb_current = _word_callbacks(host, stations, stop.is_set, handoff=True)
        mq_read, mq_current = _word_callbacks(host, stations, stop.is_set, handoff=True)
        ua_read, ua_current = _opcua_callbacks(host, stations, stop.is_set)

        # Pause all three workers after capture. OPC UA already began its batch.
        mb_old, mq_old, ua_old = mb_read(), mq_read(), ua_read()
        self.assertEqual((mb_old, mq_old, ua_old), (((125, 65535, 32769),),) * 3)
        batch = ua_current()
        self.assertTrue(batch())
        generation = runtime.stop_generation
        execute.return_value = 2  # Inject a rejected ABI call, not a second successful scan.
        with host.lock:
            with self.assertRaises(ScanError):
                runtime.scan({125: 0}, now_ns=40_000_000)
            self.assertEqual((runtime.mode, runtime.stop_generation), ("STOP", generation + 1))
            self.assertEqual(runtime.station_words(), ((125, 65535, 0),))
            runtime.set_mode("RUN")  # Same mode as before; only the generation differs.

        self.assertFalse(batch())
        self.assertEqual(ua_read(), ((125, 65535, 0),))
        fresh_batch = ua_current()
        self.assertTrue(fresh_batch())
        self.assertFalse(batch())

        # Both codecs must finish the old packet before the host refuses handoff.
        codec, encode = Mock(wraps=RustModbus()), Mock(wraps=RustMqtt())
        mb_check, mq_check = Mock(wraps=mb_current), Mock(wraps=mq_current)
        client = modbus_double.Client(FC04_REQUEST)
        modbus_read.serve_client(client, lambda: mb_old, stop, clock=client.clock, codec=codec, current=mb_check)
        codec.assert_called_once()
        mb_check.assert_called_once_with()
        self.assertEqual(client.sent, [])
        fresh = modbus_double.Client(FC04_REQUEST)
        modbus_read.serve_client(fresh, mb_read, stop, clock=fresh.clock, codec=codec, current=mb_current)
        self.assertEqual(fresh.sent, [FC04_STOP])

        broker = mqtt_double.Scenario()
        broker.add_exchange()
        broker.add_exchange()
        snapshot = Mock(return_value=mq_old)
        publisher = mqtt_publish.MqttPublisher(
            mqtt_double.PORT, stations, snapshot, socket_factory=broker.socket,
            encode=encode, current=mq_check,
        )
        try:
            self.assertTrue(publisher._publish_once(clock=broker.clock))
            encode.assert_called_once_with(mq_old, frozenset(stations))
            mq_check.assert_called_once_with()
            snapshot.side_effect = mq_read
            self.assertTrue(publisher._publish_once(clock=broker.clock))
        finally:
            publisher.close()
        self.assertEqual([s.sent[1:] for s in broker.streams],
                         [[mqtt_double.DISCONNECT], [PUBLISH_STOP, mqtt_double.DISCONNECT]])
        self.assertEqual(execute.call_count, 2)
        self.assertEqual(runtime.mode, "RUN")
        self.assertEqual(runtime.station_words(), ((125, 65535, 0),))

    def check_adapters(self, codec, encode):
        runtime = self.runtime
        runtime.set_mode("RUN")
        self.assertEqual(runtime.scan({125: 65535}, now_ns=20_000_000), {125: 32769})
        self.assertEqual(runtime.mode, "RUN")
        running = runtime.station_words()
        self.assertEqual(running, ((125, 65535, 32769),))

        # STOP clears the commanded QW immediately, without a second scan.
        runtime.set_mode("STOP")
        stopped = runtime.station_words()
        self.assertEqual(stopped, ((125, 65535, 0),))

        # Replay the same detached samples in each adapter, never rescan.
        with self.subTest(protocol="Modbus TCP"):
            client = modbus_double.Client(FC04_REQUEST * 2)
            snapshot = Mock(side_effect=(running, stopped))
            modbus_read.serve_client(client, snapshot, threading.Event(), clock=client.clock, codec=codec)
            self.assertEqual(client.sent, [FC04_RUN, FC04_STOP])
            self.assertEqual(snapshot.call_args_list, [call(), call()])

        with self.subTest(protocol="MQTT 3.1.1"):
            broker = mqtt_double.Scenario()
            broker.add_exchange()
            broker.add_exchange()
            snapshot = Mock(side_effect=(running, stopped))
            publisher = mqtt_publish.MqttPublisher(
                mqtt_double.PORT, (125,), snapshot, socket_factory=broker.socket, encode=encode,
            )
            try:
                self.assertTrue(publisher._publish_once(clock=broker.clock))
                self.assertTrue(publisher._publish_once(clock=broker.clock))
            finally:
                publisher.close()
            self.assertEqual([stream.sent[1:] for stream in broker.streams],
                             [[PUBLISH_RUN, b"\xe0\x00"], [PUBLISH_STOP, b"\xe0\x00"]])
            self.assertEqual(snapshot.call_args_list, [call(), call()])

        with self.subTest(protocol="OPC UA"):
            self.report = Mock()
            sdk = opcua_double.Scenario(self, [(running, True), (stopped, True)], stations=(125,))
            reader = sdk.reader(opcua_read)
            try:
                opcua_double.run_immediately(reader._serve(sdk.make_server, opcua_double.UA, sdk.sleep))
            finally:
                reader.close()
            # good() constructs the SDK double's UInt16 DataValue with status Good.
            good = opcua_double.good
            self.assertEqual(sdk.frames, [
                {"S125.IW": good(65535), "S125.QW": good(32769)},
                {"S125.IW": good(65535), "S125.QW": good(0)},
            ])
            self.report.assert_not_called()
