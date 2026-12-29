"""Optionaler JSON-Encoder für genau eine festgehaltene Simulator-Zeitreihe."""

import ctypes
from struct import Struct

from sentinel.native.rust_scan import LIBRARY
from sentinel.monitoring.trace_store import CAPACITY, TraceWindow


_HEADER = Struct("<32sBBQ")
_ROW = Struct("<QQQHHB")
_BUFFER = 96 * 1024
_MODE = {"RUN": 1, "STOP": 2}


def _image(window, warning):
    if (type(window) is not TraceWindow or type(warning) is not bool
            or len(window.project_id) != 32 or len(window.entries) > CAPACITY):
        raise ValueError("Ungültiges Aufzeichnungsfenster.")
    address = window.address
    header = _HEADER.pack(window.project_id.encode("ascii"), address, warning, window.discarded)
    parts = [header]
    pack = _ROW.pack
    for seq, time, mode, generation, words in window.entries:
        if mode == "ERROR":
            if time is not None or words is not None:
                raise ValueError("Werte in einer Aufzeichnungslücke.")
            parts.append(pack(seq, 0, generation, 0, 0, 0))
        else:
            _, inputs, outputs = words[address]
            parts.append(pack(seq, time, generation, inputs, outputs, _MODE[mode]))
    return b"".join(parts)


class RustTrace:
    def __init__(self):
        try:
            self._lib = ctypes.CDLL(str(LIBRARY))
            self._encode = self._lib.sentinel_trace_json_v1
            self._encode.argtypes = [ctypes.c_char_p, ctypes.c_size_t,
                                     ctypes.POINTER(ctypes.c_char), ctypes.c_size_t]
            self._encode.restype = ctypes.c_int
        except (OSError, AttributeError) as exc:
            raise ValueError("Rust-Trace-Codec nicht verfügbar. libsentinel_scan.so neu bauen.") from exc

    def __call__(self, window, warning=False):
        image = _image(window, warning)
        out = ctypes.create_string_buffer(_BUFFER)
        n = self._encode(image, len(image), out, len(out))
        if not 0 < n <= _BUFFER:
            raise ValueError("Rust-Trace-Codec hat die Aufzeichnung abgewiesen.")
        body = out[:n]
        prefix = (f'{{"version": 1, "project_id": "{window.project_id}", "address": {window.address}, '
                  f'"capacity": {CAPACITY}, "discarded": {window.discarded}, "samples": [').encode("ascii")
        suffix = b'], "recorder_error": true}' if warning else b']}'
        # Ein Objekt je Tick plus Hülle; V1 enthält keine freien Textfelder.
        if (not body.startswith(prefix) or not body.endswith(suffix)
                or body.count(b"{") != 1 + len(window.entries) or b"\0" in body):
            raise ValueError("Rust-Antwort passt nicht zum Aufzeichnungsfenster.")
        return body
