"""Optionale FDL-Prüfungen und Vorbereitung von Diagnose, Einrichtung und Null-DX ohne Transport."""

import ctypes


def _equal(field, expected):
    return type(field) in (bytes, bytearray) and field == expected


class RustDXInput:
    """Dekodiert einen einzelnen SD2-Dateneingang, ohne DP-Plan oder Transport."""

    def __init__(self):
        from sentinel.native.rust_scan import LIBRARY

        try:
            self._lib = ctypes.CDLL(str(LIBRARY))
            self._execute = self._lib.sentinel_fdl_dx_input_v1
            self._execute.argtypes = [ctypes.c_char_p, ctypes.c_size_t, ctypes.c_uint32, ctypes.c_uint32]
            self._execute.restype = ctypes.c_uint64
        except (OSError, AttributeError) as exc:
            raise ValueError("Rust-DX-Empfang nicht verfügbar. libsentinel_scan.so neu bauen.") from exc

    def __call__(self, raw, master, station):
        if (type(raw) is not bytes or len(raw) not in (11, 13)
                or any(type(a) is not int or not 0 <= a <= 125 for a in (master, station))
                or master == station):
            return None
        result = self._execute(raw, len(raw), master, station)
        width = len(raw) - 9
        if type(result) is not int or result >> 32 != width:
            return None
        value = result & 0xffffffff
        if value >= 1 << (8 * width):
            return None
        return value.to_bytes(width, "little")


class RustDiagRequest:
    """Prüft nur die geplante Diagnoseanforderung, liefert nie Sendebytes."""

    def __init__(self):
        from sentinel.native.rust_scan import LIBRARY

        try:
            self._lib = ctypes.CDLL(str(LIBRARY))
            self._execute = self._lib.sentinel_fdl_diag_request_v1
            self._execute.argtypes = [ctypes.c_char_p, ctypes.c_size_t] + [ctypes.c_uint32] * 3
            self._execute.restype = ctypes.c_uint32
        except (OSError, AttributeError) as exc:
            raise ValueError("Rust-Diagnoseanfrageprüfung nicht verfügbar. libsentinel_scan.so neu bauen.") from exc

    def __call__(self, raw, master, station, fc):
        if (type(raw) is not bytes or len(raw) != 11
                or any(type(v) is not int or not 0 <= v <= 255 for v in (master, station, fc))):
            return False
        result = self._execute(raw, len(raw), master, station, fc)
        return type(result) is int and result == 1


class RustDiagPlan:
    """Drei feste Slave_Diag pro Station, kein Transport und keine FC-Fortschaltung."""

    def __init__(self):
        from sentinel.native.rust_scan import LIBRARY

        try:
            self._lib = ctypes.CDLL(str(LIBRARY))
            self._execute = self._lib.sentinel_fdl_diag_plan_v1
            self._execute.argtypes = [ctypes.c_uint32] * 2 + [ctypes.POINTER(ctypes.c_ubyte), ctypes.c_size_t]
            self._execute.restype = ctypes.c_size_t
        except (OSError, AttributeError) as exc:
            raise ValueError("Rust-Diagnoseplan nicht verfügbar. libsentinel_scan.so neu bauen.") from exc

    def __call__(self, master, station):
        if any(type(a) is not int or not 0 <= a <= 125 for a in (master, station)) or master == station:
            raise ValueError("Ungültige Adresse für den Rust-Diagnoseplan.")
        buffer = (ctypes.c_ubyte * 33)()
        result = self._execute(master, station, buffer, len(buffer))
        if type(result) is not int or result != len(buffer):
            raise ValueError("Rust-Diagnoseplan unvollständig.")
        return bytes(buffer)


class RustSetup:
    """Prüft Set_Prm und Chk_Cfg unabhängig anhand von Dienst und Identnummer."""

    def __init__(self):
        from sentinel.native.rust_scan import LIBRARY

        try:
            self._lib = ctypes.CDLL(str(LIBRARY))
            self._execute = self._lib.sentinel_fdl_setup_v1
            self._execute.argtypes = [ctypes.c_char_p, ctypes.c_size_t] + [ctypes.c_uint32] * 5
            self._execute.restype = ctypes.c_uint32
        except (OSError, AttributeError) as exc:
            raise ValueError("Rust-Einrichtungsprüfung nicht verfügbar. libsentinel_scan.so neu bauen.") from exc

    def __call__(self, raw, master, station, fc, dsap, ident):
        if (type(raw) is not bytes or len(raw) not in (13, 23)
                or type(ident) is not int or not 0 <= ident <= 65535
                or any(type(v) is not int or not 0 <= v <= 255 for v in (master, station, fc, dsap))):
            return False
        result = self._execute(raw, len(raw), master, station, fc, dsap, ident)
        return type(result) is int and result == 1


class RustSetupPlan:
    """Ein festes Set_Prm/Chk_Cfg-Paar je Station. Kein Zugriff auf den Bus."""

    def __init__(self):
        from sentinel.native.rust_scan import LIBRARY

        try:
            self._lib = ctypes.CDLL(str(LIBRARY))
            self._execute = self._lib.sentinel_fdl_setup_plan_v1
            self._execute.argtypes = [ctypes.c_uint32] * 3 + [ctypes.POINTER(ctypes.c_ubyte), ctypes.c_size_t]
            self._execute.restype = ctypes.c_size_t
        except (OSError, AttributeError) as exc:
            raise ValueError("Rust-Einrichtungsplan nicht verfügbar. libsentinel_scan.so neu bauen.") from exc

    def __call__(self, master, station, ident):
        if (any(type(a) is not int or not 0 <= a <= 125 for a in (master, station))
                or master == station or type(ident) is not int or ident not in (21, 23)):
            raise ValueError("Ungültige Adresse oder Identnummer für den Rust-Einrichtungsplan.")
        buffer = (ctypes.c_ubyte * 36)()
        result = self._execute(master, station, ident, buffer, len(buffer))
        if type(result) is not int or result != len(buffer):
            raise ValueError("Rust-Einrichtungsplan unvollständig.")
        return bytes(buffer)


class RustDXPlan:
    """Ein fester Block mit drei Nullanforderungen je Station. Kein Gerätezugriff."""

    def __init__(self):
        from sentinel.native.rust_scan import LIBRARY

        try:
            self._lib = ctypes.CDLL(str(LIBRARY))
            self._execute = self._lib.sentinel_fdl_zero_plan_v1
            self._execute.argtypes = [ctypes.c_uint32] * 3 + [ctypes.POINTER(ctypes.c_ubyte), ctypes.c_size_t]
            self._execute.restype = ctypes.c_size_t
        except (OSError, AttributeError) as exc:
            raise ValueError("Rust-DX-Plan nicht verfügbar. libsentinel_scan.so neu bauen.") from exc

    def __call__(self, master, station, width):
        if (any(type(a) is not int or not 0 <= a <= 125 for a in (master, station))
                or master == station or type(width) is not int or width not in (0, 2)):
            raise ValueError("Ungültige Adresse oder Ausgangsbreite für den Rust-DX-Plan.")
        length = 18 if width == 0 else 33
        buffer = (ctypes.c_ubyte * length)()
        result = self._execute(master, station, width, buffer, length)
        if type(result) is not int or result != length:
            raise ValueError("Rust-DX-Plan unvollständig.")
        return bytes(buffer)


class RustZeroDX:
    """Nur Gegenprüfung eines schon vorliegenden Puffers, niemals eine Sendefunktion."""

    def __init__(self):
        from sentinel.native.rust_scan import LIBRARY

        try:
            self._lib = ctypes.CDLL(str(LIBRARY))
            self._execute = self._lib.sentinel_fdl_zero_dx_v1
            self._execute.argtypes = [ctypes.c_char_p, ctypes.c_size_t] + [ctypes.c_uint32] * 4
            self._execute.restype = ctypes.c_uint32
        except (OSError, AttributeError) as exc:
            raise ValueError("Rust-Nullprüfung nicht verfügbar. libsentinel_scan.so neu bauen.") from exc

    def __call__(self, raw, master, station, fc, width):
        if (type(raw) is not bytes or len(raw) not in (6, 11)
                or any(type(v) is not int or not 0 <= v <= 255 for v in (master, station, fc, width))):
            return False
        result = self._execute(raw, len(raw), master, station, fc, width)
        return type(result) is int and result == 1


class RustFDL:
    def __init__(self):
        from sentinel.native.rust_scan import LIBRARY

        try:
            self._lib = ctypes.CDLL(str(LIBRARY))
            self._prefix = self._lib.sentinel_fdl_prefix_v1
            self._prefix.argtypes = [ctypes.c_char_p, ctypes.c_size_t]
            self._prefix.restype = ctypes.c_int32
            self._execute = self._lib.sentinel_fdl_reply_v1
            self._execute.argtypes = [ctypes.c_char_p, ctypes.c_size_t, ctypes.c_uint32, ctypes.c_uint32]
            self._execute.restype = ctypes.c_uint32
        except (OSError, AttributeError) as exc:
            raise ValueError("Rust-FDL-Prüfung nicht verfügbar. libsentinel_scan.so neu bauen.") from exc

    def prefix(self, raw, size):
        """Unabhängige Größenangabe für genau den bisherigen Empfang."""
        if type(raw) is not bytes or not 1 <= len(raw) <= 255 or type(size) is not int:
            return False
        result = self._prefix(raw, len(raw))
        if type(result) is not int or result != size:
            return False
        if result == -1:
            return len(raw) < 3 and raw[0] == 0x68
        return len(raw) <= result <= 255

    def __call__(self, raw, master, station, frame):
        """Rust bestimmt die Feldgrenzen direkt aus dem unveränderten Empfang."""
        if (type(raw) is not bytes or not 1 <= len(raw) <= 255
                or type(master) is not int or not 0 <= master <= 125
                or type(station) is not int or not 0 <= station <= 125 or station == master):
            return False
        # Explizite Länge auch bei Nullbytes. Kein Zeiger bleibt im Kern.
        result = self._execute(raw, len(raw), master, station)
        if type(result) is not int or not 0 < result <= 0xffffffff:
            return False
        sd, fc, dae, sae = result.to_bytes(4, "big")
        if type(frame.sd) is not int or frame.sd != sd or sd != raw[0]:
            return False
        if sd == 0xe5:
            return (raw == b"\xe5" and not (fc or dae or sae)
                    and frame.da is frame.sa is frame.fc is frame.du is None
                    and _equal(frame.dae, b"") and _equal(frame.sae, b""))
        if (type(frame.da) is not int or frame.da != master or type(frame.sa) is not int or frame.sa != station
                or type(frame.fc) is not int or frame.fc != fc):
            return False
        start = 7 if sd == 0x68 else 4
        end = start + dae + sae
        if (end > len(raw) - 2 or not _equal(frame.dae, raw[start:start + dae])
                or not _equal(frame.sae, raw[start + dae:end])):
            return False
        if sd == 0x10:
            return frame.du is None and len(raw) == 6
        return sd in (0x68, 0xa2) and _equal(frame.du, raw[end:-2])
