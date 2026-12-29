"""Optionaler Modbus-Codec; nur vollständige, lokale Simulatorabbilder."""

import ctypes

from sentinel.protocols.modbus_read import ModbusProtocolError, reply
from sentinel.native.rust_scan import LIBRARY
from sentinel.native.rust_words import pack_words


_ERRORS = {
    -1: "Unvollständiger Modbus-TCP-Header",
    -2: "Ungültiger Modbus-TCP-Header",
    -3: "Unpassende Modbus-TCP-Länge",
    -4: "Ungültiger Modbus-Funktionscode",
}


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
                image = pack_words(snapshot())
            except Exception:
                image = b"\0"  # Ungültige Zeilenlänge, nicht mit leerer Freigabe verwechseln.
            n = self._reply(adu, len(adu), image, len(image), out, len(out))
        if n in _ERRORS:
            raise ModbusProtocolError(_ERRORS[n])
        if not 9 <= n <= 259:
            raise ModbusProtocolError("Ungültige Antwort des Rust-Modbus-Codecs")
        return out[:n]
