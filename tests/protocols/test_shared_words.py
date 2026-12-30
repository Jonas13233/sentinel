"""One offline S125 scan as a shared reference for all three wire adapters."""

import threading
from unittest.mock import Mock, call

from runtime import Runtime
from sentinel.protocols import modbus_read, mqtt_publish, opcua_read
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
    def test_s125_scan_and_stop_feed_all_three_adapters(self):
        self.replace(threading.Thread, "start", new=mqtt_double.forbidden)
        runtime = Runtime((125,))
        runtime.set_program("S125.Q0 := S125.I0; S125.Q15 := S125.I15;")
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
            modbus_read.serve_client(client, snapshot, threading.Event(), clock=client.clock)
            self.assertEqual(client.sent, [FC04_RUN, FC04_STOP])
            self.assertEqual(snapshot.call_args_list, [call(), call()])

        with self.subTest(protocol="MQTT 3.1.1"):
            broker = mqtt_double.Scenario()
            broker.add_exchange()
            broker.add_exchange()
            snapshot = Mock(side_effect=(running, stopped))
            publisher = mqtt_publish.MqttPublisher(
                mqtt_double.PORT, (125,), snapshot, socket_factory=broker.socket,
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
