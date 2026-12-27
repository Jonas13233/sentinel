"""Optionaler Modbus-Codec; nur vollständige, lokale Simulatorabbilder."""

import ctypes
from itertools import chain
import struct

from modbus_read import ModbusProtocolError, reply
from rust_scan import LIBRARY


_ERRORS = {
    -1: "Unvollständiger Modbus-TCP-Header",
    -2: "Ungültiger Modbus-TCP-Header",
    -3: "Unpassende Modbus-TCP-Länge",
    -4: "Ungültiger Modbus-Funktionscode",
}


def _image(words):
    # Keine implizite Umwandlung von BOOL, __index__ oder fremden Zeilentypen.
    if type(words) is not tuple or len(words) > 125:
        raise ValueError
    for row in words:
        if type(row) is not tuple or len(row) != 3:
            raise ValueError
        address, inputs, outputs = row
        if type(address) is not int or type(inputs) is not int or type(outputs) is not int:
            raise ValueError
    # Ohne Abschneiden: pack weist negative und zu große Werte zurück.
    return struct.pack(f"={3 * len(words)}H", *chain.from_iterable(words))


class RustModbus:
    def __init__(self):
        try:
            self._lib = ctypes.CDLL(str(LIBRARY))
            self._reply = self._lib.sentinel_modbus_reply_v1
            self._reply.argtypes = [ctypes.c_char_p, ctypes.c_size_t, ctypes.c_char_p,
                                    ctypes.c_size_t, ctypes.POINTER(ctypes.c_char), ctypes.c_size_t]
            self._reply.restype = ctypes.c_int
        except (OSError, AttributeError) as exc:
            raise ValueError("Rust-Modbus-Codec nicht verfügbar. libsentinel_scan.so neu bauen.") from exc

    def __call__(self, adu, snapshot):
        # Der Stream liefert ausschließlich echte bytes bis 260 Byte. Bei
        # direkten Python-Aufrufen auch Slice- und Fehlersemantik erhalten.
        if type(adu) is not bytes or len(adu) > 260:
            return reply(adu, snapshot)
        out = ctypes.create_string_buffer(260)
        n = self._reply(adu, len(adu), None, 0, out, len(out))
        if n == 0:
            try:
                image = _image(snapshot())
            except Exception:
                image = b"\0"  # Ungültige Zeilenlänge, nicht mit leerer Freigabe verwechseln.
            n = self._reply(adu, len(adu), image, len(image), out, len(out))
        if n in _ERRORS:
            raise ModbusProtocolError(_ERRORS[n])
        if not 9 <= n <= 259:
            raise ModbusProtocolError("Ungültige Antwort des Rust-Modbus-Codecs")
        return out[:n]
