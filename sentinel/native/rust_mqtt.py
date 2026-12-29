"""Optionaler Rust-Encoder nur für das feste Simulator-PUBLISH."""

import ctypes
import struct

from sentinel.protocols.mqtt_publish import TOPIC, utf8_field
from sentinel.native.rust_scan import LIBRARY
from sentinel.native.rust_words import pack_words


_CAPACITY = 6000
_TOPIC_FIELD = utf8_field(TOPIC)


class RustMqtt:
    def __init__(self):
        try:
            self._lib = ctypes.CDLL(str(LIBRARY))
            self._publish = self._lib.sentinel_mqtt_publish_v1
            self._publish.argtypes = [ctypes.c_char_p, ctypes.c_size_t,
                                      ctypes.POINTER(ctypes.c_char), ctypes.c_size_t]
            self._publish.restype = ctypes.c_int
        except (OSError, AttributeError) as exc:
            raise ValueError("Rust-MQTT-Codec nicht verfügbar. libsentinel_scan.so neu bauen.") from exc

    def __call__(self, rows, stations):
        if type(stations) is not frozenset or not stations:
            raise ValueError("Ungültige MQTT-Stationsfreigabe")
        try:
            image = pack_words(rows, allowed=stations)
        except (struct.error, ValueError, OverflowError) as exc:
            raise ValueError("Ungültiges MQTT-Stationsabbild") from exc
        out = ctypes.create_string_buffer(_CAPACITY)
        n = self._publish(image, len(image), out, len(out))
        if n == -2:
            raise ValueError("Ungültiges MQTT-Stationsabbild")
        if not 58 <= n <= _CAPACITY:
            raise ValueError("Ungültige Antwort des Rust-MQTT-Codecs")
        packet = out[:n]
        offset = 3 if packet[1] & 128 else 2
        remaining = packet[1] if offset == 2 else (packet[1] & 127) + (packet[2] << 7)
        if (packet[0] != 0x30 or remaining != n - offset or (offset == 3 and remaining < 128)
                or not packet.startswith(_TOPIC_FIELD, offset)):
            raise ValueError("Ungültige Antwort des Rust-MQTT-Codecs")
        return packet
