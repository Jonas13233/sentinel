"""Mischprofil: Standardbytes gegen den DP-Decoder und optional Rust prüfen."""

from typing import NamedTuple, Optional

from sentinel.profibus.live_wire import _DiagnosticLink, WireError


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
        from sentinel.native.rust_scan import LIBRARY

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


class _Reply(NamedTuple):
    sd: int
    da: Optional[int]
    sa: Optional[int]
    fc: Optional[int]
    dae: bytes
    sae: bytes
    du: Optional[bytes]


def _octets(data):
    if type(data) not in (bytes, bytearray) or len(data) > 246:
        raise ValueError("Ungültiges FDL-Datenfeld.")
    return bytes(data)


def matches_sd2(raw, master, station, fc, dsap, size):
    """Genau ein SD2-Auftrag mit einem DSAP und SSAP MS0; DU prüft der Dienst."""
    if (type(raw) is not bytes or len(raw) != size or size not in (11, 13, 23)
            or type(station) is not int or type(master) is not int
            or not 0 <= station <= 125 or not 0 <= master <= 125 or station == master
            or type(fc) is not int or fc not in (0x6D, 0x5D, 0x7D)):
        return False
    return (raw[0] == raw[3] == 0x68 and raw[1] == raw[2] == size - 6
            and raw[4] == (station | 128) and raw[5] == (master | 128)
            and raw[6] == fc and raw[7] == dsap and raw[8] == 62
            and sum(raw[4:-2]) % 256 == raw[-2] and raw[-1] == 0x16)


class _DiagRequest(NamedTuple):
    """Erwartung aus Plan und FC-Zustand, nicht aus dem Telegrammobjekt."""

    da: int
    master: int
    fc: int
    native: object

    service = "Slave_Diag"
    purpose = "Diagnoseanforderung"
    sizes = (11,)

    def accepts(self, raw):
        if not matches_sd2(raw, self.master, self.da, self.fc, 60, 11):
            return False
        if self.native is not None:
            try:
                valid = self.native(raw, self.master, self.da, self.fc)
            except Exception as exc:
                raise WireError(f"S{self.da}: Rust-Prüfung der Diagnoseanforderung fehlgeschlagen.") from exc
            if valid is not True:
                raise WireError(f"S{self.da}: Diagnoseanforderung nicht durch Rust bestätigt.")
        return True


class MixedDiagnosticLink(_DiagnosticLink):
    """Nur für Typabgleich und Mischprofil-Nullversuch, nicht den Live-Prüfstand."""

    _standard_only = False
    diagnosis_check = None
    fdl_check = None
    diag_request_check = None

    def __init__(self, port, plan):
        super().__init__(port)
        self._plan = plan
        self._master = plan.master

    def _write_guard(self, latest):
        super()._write_guard(latest)
        # Auch Verkehr während der STOP-/Fristabfrage berücksichtigen.
        if self._contended or self._serial.in_waiting:
            self._activity("Unerwarteter Empfang während der Sendevorbereitung.")
        if self._cycle_write_cancel is not None:
            self._stop(self._cycle_write_cancel)

    def _diag_expectation(self, address):
        if type(address) is not int or address not in self._plan.addresses:
            raise WireError("Diagnoseziel nicht im Prüfplan.")
        return _DiagRequest(address, self._plan.master, self._fc.get(address, 0x6D), self.diag_request_check)

    def _reply_size(self, raw, address):
        check = self.fdl_check
        if check is None:
            return super()._reply_size(raw, address)
        try:
            size = super()._reply_size(raw, address)
            matches = check.prefix(raw, size)
        except Exception as exc:
            raise WireError(f"S{address}: FDL-Längenprüfung fehlgeschlagen.") from exc
        if matches is not True:
            raise WireError(f"S{address}: FDL-Länge nicht durch Rust bestätigt.")
        return size

    def _frames(self, raw, address):
        check = self.fdl_check
        if check is None:
            return super()._frames(raw, address)
        # Dem bisherigen Decoder nur eine Arbeitskopie geben. Das Original
        # bleibt auch für die Empfangssperre in _exchange unangetastet.
        image = bytes(raw)
        try:
            decoded = super()._frames(bytearray(image), address)
            # Nur die tatsächlich gegengeprüften Felder an DP weitergeben,
            # keine veränderlichen Puffer des Decoders.
            frame = _Reply(decoded.sd, decoded.da, decoded.sa, decoded.fc, _octets(decoded.dae),
                           _octets(decoded.sae), None if decoded.du is None else _octets(decoded.du))
            matches = check(image, self._master, address, frame)
        except WireError:
            raise
        except Exception as exc:
            raise WireError(f"S{address}: Rust-FDL-Prüfung fehlgeschlagen.") from exc
        if matches is not True:
            raise WireError(f"S{address}: FDL-Empfang nicht durch Rust bestätigt.")
        return frame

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
