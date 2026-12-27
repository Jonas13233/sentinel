"""Mischprofil: Standardbytes gegen den DP-Decoder und optional Rust prüfen."""

from typing import NamedTuple

from live_wire import _DiagnosticLink, WireError


OTHER, UNBOUND, WATCHDOG = 1, 2, 3


class Diagnosis(NamedTuple):
    ident: int
    master: int
    b0: int
    b1: int
    b2: int

    def phase(self):
        if self.master == 255 and self.b0 in (0, 2) and self.b1 in (4, 5) and not self.b2:
            return UNBOUND
        if self.master != 255 and not self.b0 and self.b1 == 12 and not self.b2:
            return WATCHDOG
        return OTHER


def _foreign(raw, master):
    return raw[0] & 128 or raw[3] not in (master, 255)


def standard(raw, master, check=None):
    """Genau die ersten sechs DU-Bytes. Kein Nachweis der Herkunft oder Frische."""
    if type(raw) is not bytes or len(raw) != 6 or type(master) is not int or not 0 <= master <= 125:
        raise WireError("Ungültiges Standarddiagnoseformat.")
    b0, b1, b2, owner, high, low = raw
    if _foreign(raw, master):
        raise WireError("Fremde Masterbindung oder Master-Sperre.")
    if not b1 & 4:
        raise WireError("Pflichtbit der Diagnose fehlt.")
    ident = high << 8 | low
    if ident in (0, 65535):
        raise WireError("ungültige Identnummer.")
    result = Diagnosis(ident, owner, b0, b1, b2)
    if check is not None and check(raw, master) != (ident, result.phase()):
        raise WireError("Rust-Gegenprüfung der Standarddiagnose abweichend.")
    return result


class RustDiagnosis:
    """Separat gewählte Gegenprüfung, keine alternative Freigabe."""

    def __init__(self):
        import ctypes
        from rust_scan import LIBRARY

        try:
            self._lib = ctypes.CDLL(str(LIBRARY))
            self._execute = self._lib.sentinel_dp_diagnosis_v1
            self._execute.argtypes = [ctypes.c_uint64, ctypes.c_uint32]
            self._execute.restype = ctypes.c_uint32
        except (OSError, AttributeError) as exc:
            raise ValueError("Rust-Diagnose nicht verfügbar. libsentinel_scan.so neu bauen.") from exc

    def __call__(self, raw, master):
        if type(raw) is not bytes or len(raw) != 6 or type(master) is not int or not 0 <= master <= 125:
            return None
        result = self._execute(int.from_bytes(raw, "big"), master)
        return (result >> 8, result & 255) if result else None


class MixedDiagnosticLink(_DiagnosticLink):
    """Nur für Typabgleich und Mischprofil-Nullversuch, nicht den Live-Prüfstand."""

    _standard_only = False
    diagnosis_check = None

    def _check_receive(self):
        if self._contended or self._serial.in_waiting:
            self._activity("Unerwarteter Empfang während der Sendevorbereitung.")

    def _decode_diag(self, address, f):
        # Die FDL-Nutzdaten sichern, bevor der DP-Decoder den Rahmen erhält.
        du = f.du
        if type(du) not in (bytes, bytearray, list, tuple) or not 6 <= len(du) <= 256:
            raise WireError(f"S{address}: unvollständige oder ungültige Diagnose.")
        try:
            if type(du) in (list, tuple) and any(type(v) is not int for v in du[:6]):
                raise ValueError
            raw = bytes(du[:6])
        except (ValueError, OverflowError) as exc:
            raise WireError(f"S{address}: ungültige Diagnosebytes.") from exc
        if _foreign(raw, self._master):
            self._activity(f"S{address}: Fremde Masterbindung oder Master-Sperre.")
        # Auch eine unzulässige Erweiterung darf die Master-Sperre des
        # Decoders nicht verdecken. Länge vor dem Decoderaufruf festhalten.
        extended = len(du) != 6
        decoded = super()._decode_diag(address, f)
        if self._standard_only and extended:
            raise WireError(f"S{address}: keine reine Standarddiagnose.")
        try:
            result = standard(raw, self._master, self.diagnosis_check)
        except WireError as exc:
            raise WireError(f"S{address}: {exc}") from exc
        fields = decoded.identNumber, decoded.masterAddr, decoded.b0, decoded.b1, decoded.b2
        if (any(type(value) is not int for value in fields) or fields != result
                or self._dp.DpTelegram_SlaveDiag_Con.B1_ONE != 4
                or (self._standard_only and (decoded.B1_ONE != 4 or decoded.B1_WD != 8))):
            raise WireError(f"S{address}: DP-Decoder und Standarddiagnose widersprechen sich.")
        return result
