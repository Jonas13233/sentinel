"""Unabhängige Prüfung eines abgeschlossenen Speicher-Scans am absoluten Zeitraster."""

import ctypes

from runtime import ScanError
from sentinel.native.rust_scan import LIBRARY


def bind_window(period, count):
    """In STOP binden. Das Intervallende ist relativ zum ersten Start."""
    try:
        verify = ctypes.CDLL(str(LIBRARY)).sentinel_scan_window_v1
        verify.argtypes = [ctypes.c_uint64] * 7
        verify.restype = ctypes.c_uint64
    except (OSError, AttributeError) as exc:
        raise ValueError("Rust-Taktprüfung nicht verfügbar. libsentinel_scan.so neu bauen.") from exc

    def window(ready, first, number, start, finish):
        args = ready, first, period, count, number, start, finish
        if not all(type(v) is int and 0 <= v < 1 << 64 for v in args):
            raise ScanError("Ungültige Daten für Rust-Taktprüfung.")
        try:
            offset = verify(*args)
        except Exception as exc:
            raise ScanError("Rust-Taktprüfung fehlgeschlagen.") from exc
        if type(offset) is not int or offset <= 0:
            raise ScanError("Speichertakt nicht durch Rust bestätigt.")
        return first + offset

    return window
