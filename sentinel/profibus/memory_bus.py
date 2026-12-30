"""Mischprofil mit vorgegebenen FDL-Paaren und virtueller Uhr, ohne Port oder Treiber."""

import argparse
from contextlib import nullcontext
from hashlib import sha256
import sys

from dp_profile import MAX_BYTES, ProfileScan
from dp_shadow import _ShadowLink, _confirm_stop, _prepare_diag, _prepare_dx, _prepare_setup
from project_versions import read_regular_file
from sentinel.monitoring.mapped_probe import report_lines
from sentinel.native.rust_fdl import (RustDiagPlan, RustDiagRequest, RustDXInput, RustDXPlan,
                                      RustFDL, RustSetup, RustSetupPlan, RustZeroDX)
from sentinel.native.rust_scan import RustScan
from sentinel.profibus.dp_diagnosis import RustDiagnosis, _Reply, _foreign, standard
from sentinel.profibus.live_wire import _GUARD, _Stop, WireError
from sentinel.profibus.shadow_events import reason
from sentinel.profibus.shadow_mapped import ShadowMapped
from sentinel.profibus.shadow_sfc import ShadowSfc
from sentinel.projects.project_store import parse_project_json
from sentinel.services.console_output import write_line
from runtime import ScanError


_LIMIT = 128 * 1024


def _octets(value, size):
    if type(value) is str and len(value) <= 2 * size:
        data = bytes.fromhex(value)
        if data.hex() == value:
            return data
    raise ValueError("Kompakte Hexbytes in Kleinbuchstaben erforderlich.")


def _script(raw, profile):
    if type(raw) is not bytes or not 0 < len(raw) <= _LIMIT:
        raise ValueError("Speicherbus benötigt 1 Byte bis 128 KiB.")
    try:
        doc = parse_project_json(raw.decode("utf-8"))
    except (ValueError, RecursionError) as exc:
        raise ValueError("Ungültiges Speicherbus-JSON.") from exc
    if (type(doc) is not dict or set(doc) != {"format", "version", "profile_sha256", "rounds", "pairs"}
            or doc["format"] != "sentinel-memory-bus" or type(doc["version"]) is not int
            or doc["version"] != 1 or doc["profile_sha256"] != sha256(profile).hexdigest()
            or type(doc["rounds"]) is not int or not 1 <= doc["rounds"] <= 256
            or type(doc["pairs"]) is not list or not 1 <= len(doc["pairs"]) <= 3 * (9 + doc["rounds"])):
        raise ValueError("Speicherbusformat, Profilstand oder Rundenzahl unpassend.")
    pairs = []
    for n, row in enumerate(doc["pairs"], 1):
        try:
            if (type(row) is not list or len(row) != 3 or type(row[1]) is not int
                    or not 1 <= row[1] <= 1_000_000):
                raise ValueError
            pairs.append((_octets(row[0], 23), row[1], _octets(row[2], 17)))
        except ValueError as exc:
            raise ValueError(f"Ungültiges Speicherbuspaar {n}.") from exc
    return doc["rounds"], tuple(pairs)


class _Tape:
    """Nur der unveränderte Auftrag kann genau die nächste Antwort auswählen."""

    def __init__(self, pairs):
        self.pairs = pairs
        self.index = 0
        self.pending = None
        self.us = 0

    @property
    def in_waiting(self):
        return int(self.pending is not None)

    def write(self, raw):
        if self.pending is not None or self.index >= len(self.pairs):
            raise WireError(f"Paar {self.index + 1} fehlt oder Vorgänger noch offen.")
        expected, delay, reply = self.pairs[self.index]
        if type(raw) is not bytes or expected != raw:
            raise WireError(f"Anfrage in Paar {self.index + 1} weicht ab.")
        self.index += 1
        self.pending = delay, reply
        return len(raw)


class _Frame:
    """Nur E5 und die beiden benötigten SD2-Formate. Rust prüft das Original separat."""

    SD4, FC_REQ, FC_STYPE_MASK = 0xDC, 0x40, 0x30

    @staticmethod
    def getSizeFromRaw(raw):
        if raw == b"\xe5":
            return 1
        if len(raw) >= 4 and raw[0] == raw[3] == 0x68 and raw[1] == raw[2]:
            return raw[1] + 6
        raise WireError("Kein eindeutiger E5- oder SD2-Rahmen.")

    @staticmethod
    def fromRawData(raw):
        if raw == b"\xe5":
            return _Reply(0xe5, None, None, None, b"", b"", None)
        if raw[-1] != 0x16 or sum(raw[4:-2]) % 256 != raw[-2] or raw[6] != 8:
            raise WireError("FCS, Rahmenende oder Steuerfeld falsch.")
        da, sa = raw[4:6]
        if len(raw) == 17 and da & sa & 128 and raw[7:9] == b"\x3e\x3c":
            return _Reply(0x68, da & 127, sa & 127, 8, b"\x3e", b"\x3c", bytes(raw[9:-2]))
        if len(raw) in (11, 13) and not (da | sa) & 128:
            return _Reply(0x68, da, sa, 8, b"", b"", bytes(raw[7:-2]))
        raise WireError("Keine Standarddiagnose oder DX-Eingangsdaten.")


class _MemoryFDL:
    FdlTelegram = _Frame
    FdlError = WireError


class _MemorySfc(ShadowSfc):
    """Dateiabgleich und Ergebnisfreigabe nur für die synthetische Folge."""

    def __init__(self, paths, scan, rounds, backend):
        self._paths = tuple(paths)
        super().__init__(self._paths, scan, rounds, backend)

    def check_files(self):
        hashes = tuple(sha256(read_regular_file(path, MAX_BYTES)).hexdigest() for path in self._paths)
        if hashes != (self._source, self._mapping):
            raise WireError("SFC-Projekt oder Kanaldatei vor der ersten Anfrage geändert.")

    def confirm(self, trace):
        super().confirm(trace)
        if not self._job.core.sfc_table_bound:
            raise WireError("Rust-Schritttabelle nicht mehr gebunden.")

    def discard_finished(self):
        self._records.clear()
        if self._state == "finished":
            # SfcCycle.stop() lässt regulär abgeschlossene Folgen lesbar.
            # Hier kann aber auch die gemeinsame Abschlussprüfung scheitern.
            self._state = "discarded"
            self._samples.clear()
            try:
                self._job._confirm_stop()
            except ScanError:
                self._job._stop()


class _MemoryLink(_ShadowLink):
    """Erbt Phasenfolge, Auftragsprüfung, Empfangsabgleich, Fristen und STOP."""

    _dp = None
    _fdl = _MemoryFDL

    def __init__(self, scan, pairs):
        super().__init__(None, scan, dx_input=RustDXInput())
        self._serial = _Tape(pairs)
        self._failure = None
        self.fdl_check = RustFDL()
        self.diagnosis_check = RustDiagnosis()
        self.diag_request_check = RustDiagRequest()
        self.setup_check = RustSetup()
        self.zero_check = RustZeroDX()
        if not all(map(callable, (self._dx_input, self.fdl_check, self.diagnosis_check,
                                  self.diag_request_check, self.setup_check, self.zero_check))):
            raise ValueError("Rust-Prüfungen nicht vollständig verfügbar.")
        self.dx_plan = _prepare_dx(scan.plan, RustDXPlan(), self.zero_check)

    def __enter__(self):
        raise WireError("Der Speicherbus öffnet keinen Port.")

    def _mark(self, phase, *, error=None, **details):
        # Der Abschluss kann selbst scheitern. Die erste Ursache dabei nicht verlieren.
        if error is not None and self._failure is None:
            self._failure = (error, f"{phase} bei {self._serial.us} µs: {reason(error)}")

    def _now(self):
        self._last = self._serial.us * 1000
        return self._last

    def _rx_now(self):
        return self._serial.us / 1_000_000

    def _read_window(self, duration, *, cancel=None, data=None, address=None, diagnostic=False):
        tape = self._serial
        window = round(duration * 1_000_000)
        if data is None:
            self._stop(cancel)
            if tape.pending is not None:
                self._activity("Offene Antwort vor Ruhephase.")
            tape.us += window
            return
        delay, raw = tape.pending
        tape.pending = None
        if not raw:
            tape.us += window
            return
        # Eine unteilbare Antwort, kein Nachreichen einzelner Diagnosebytes.
        tape.us += delay
        data.extend(raw)
        if delay >= window:
            self._activity(f"Paar {tape.index}: Antwortfenster abgelaufen.")
        if len(raw) not in (1, 11, 13, 17) or self._reply_size(raw, address) != len(raw):
            raise WireError(f"Paar {tape.index}: falsche Rahmenlänge.")
        guard = round(_GUARD * 1_000_000)
        tape.us += guard if diagnostic else min(guard, window - delay)

    def _decode_diag(self, address, frame):
        if frame.dae != b"\x3e" or frame.sae != b"\x3c":
            raise WireError(f"S{address}: Standarddiagnose fehlt.")
        if _foreign(frame.du, self._master):
            self._activity(f"S{address}: Fremde Masterbindung oder Master-Sperre.")
        return standard(frame.du, self._master, self.diagnosis_check)

    def replay(self, rounds, *, probe=None):
        diag = _prepare_diag(self._plan, RustDiagPlan(), self.diag_request_check)
        setup = _prepare_setup(self._plan, RustSetupPlan(), self.setup_check)
        if probe is not None:
            probe.check_files()
            probe.ready(self._scan, rounds)
            self.companion = probe
        try:
            with (probe if probe is not None else nullcontext()):
                trace = self.run(rounds, lambda: False, setup_plan=setup, diag_plan=diag)
        except (WireError, ScanError, _Stop) as exc:
            if self._failure is None:
                raise
            first, message = self._failure
            if exc is not first:
                message += f" · {reason(exc)}"
            raise WireError(message) from exc
        tape = self._serial
        if (tape.index != len(tape.pairs) or tape.pending is not None
                or tape.index != len(self._stations) * (rounds + 9) or trace.count != rounds):
            raise WireError("Folge nicht vollständig oder überzählige Paare.")
        report = trace.report()
        if probe is not None:
            if isinstance(probe, _MemorySfc):
                probe.confirm(trace)
                lines = probe._report_lines()
            else:
                lines = report_lines(probe.confirmed_rows())
            report = "\n".join((report, probe.describe(), *lines))
            # Auch nach der Formatierung die ganze Folge samt STOP prüfen,
            # nicht nur das letzte E/A-Bild.
            probe.confirm(trace)
        _confirm_stop(self._scan, trace=trace)
        return "\n".join((
            "OFFLINE · Speicherbus · virtuelle Zeit · keine Hardware",
            f"{tape.index} Paare · zweimal Typabgleich · Set_Prm/Chk_Cfg · Watchdog · zwei Nullvorrunden",
            report,
            "Kern-STOP · beide Abschlussrunden bestätigt · nur Speicher",
        ))


def replay(profile, script, *, ea_probe=None, sfc_probe=None):
    if ea_probe is not None and sfc_probe is not None:
        raise ValueError("Nur eine Nebenrechnung pro Speicherbusfolge.")
    backend = RustScan(force=True)
    scan = ProfileScan(profile, rust_backend=backend)
    if not scan.native or not scan.native_inputs or len(scan.plan.stations) > 3:
        raise ValueError("Nativer Mischprofilscan mit 1–3 Stationen erforderlich.")
    rounds, pairs = _script(script, profile)
    link = _MemoryLink(scan, pairs)
    paths = ea_probe if sfc_probe is None else sfc_probe
    if paths is None:
        return link.replay(rounds)
    if not isinstance(paths, (tuple, list)) or len(paths) != 2:
        raise ValueError("Genau ein Original und eine Kanaldatei erforderlich.")
    if sfc_probe is not None:
        probe = _MemorySfc(paths, scan, rounds, backend)
    else:
        probe = ShadowMapped(paths, scan, rounds, backend, rust_io=True)
    try:
        if not probe._native:
            raise WireError("Rust-Kern der Nebenrechnung nicht gebunden. Kein Ersatzlauf.")
        return link.replay(rounds, probe=probe)
    except BaseException:
        probe.discard_finished()
        raise


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("profil")
    parser.add_argument("folge")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--ea-probe", nargs=2, action="append", metavar=("PROJEKT", "KANALDATEI"),
                       help="V2-ST-Original mit Rust-Kern und Rust-E/A getrennt auf denselben Bildern prüfen")
    group.add_argument("--sfc-probe", nargs=2, action="append", metavar=("PROJEKT", "KANALDATEI"),
                       help="V5-Schrittkette mit Rust-Schritttabelle auf denselben Bildern prüfen")
    args = parser.parse_args()
    if args.ea_probe and len(args.ea_probe) != 1:
        parser.error("--ea-probe nur einmal angeben.")
    if args.sfc_probe and len(args.sfc_probe) != 1:
        parser.error("--sfc-probe nur einmal angeben.")
    try:
        profile = read_regular_file(args.profil, MAX_BYTES)
        script = read_regular_file(args.folge, _LIMIT)
        write_line(sys.stdout, replay(profile, script, ea_probe=args.ea_probe[0] if args.ea_probe else None,
                                      sfc_probe=args.sfc_probe[0] if args.sfc_probe else None))
    except (ValueError, OSError, WireError, ScanError, _Stop, KeyboardInterrupt) as exc:
        detail = reason(WireError(str(exc))) if isinstance(exc, ValueError) else reason(exc)
        print(f"Speicherbus abgebrochen: {detail}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
