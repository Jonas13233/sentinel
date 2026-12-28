"""Lokaler DP-Typabgleich. Ohne --port nur Plananzeige oder Offline-Vergleich."""

import argparse
from hashlib import sha256
from pathlib import Path
import re
import secrets
import signal
import sys
from typing import NamedTuple

from dp_diagnosis import MixedDiagnosticLink, RustDiagnosis, standard
from dp_profile import MAX_BYTES, ProfileScan
from live_wire import _pinned_port, _Stop, WireError
from project_store import parse_project_json
from project_versions import read_regular_file
from runner_service import canonical_json


class Observation(NamedTuple):
    address: int
    expected: int
    seen: tuple

    def result(self):
        ids = {value[0] for value in self.seen if value is not None}
        if not ids:
            return "Keine Antwort"
        if len(ids) != 1:
            return "Wechselnde Identnummer"
        if self.expected not in ids:
            return "Abweichende Identnummer"
        if None in self.seen:
            return "Nur eine passende Beobachtung"
        return "Identnummer in beiden Antwortfenstern passend"

    def matches(self):
        return len(self.seen) == 2 and all(value is not None and value[0] == self.expected for value in self.seen)


class _ProfileLink(MixedDiagnosticLink):
    """Genau zwei Diagnoserunden, kein Suchlauf außerhalb des Plans."""

    def __init__(self, port, plan):
        super().__init__(port, plan)
        self._used = False

    def identify(self, cancel):
        with self._exclusive():
            if self._used:
                raise WireError("Diagnoseversuch bereits beendet.")
            self._used = True
            self._cycle_write_cancel = cancel
            try:
                self._start(cancel)
                seen = {a: [] for a in self._plan.addresses}
                for _ in range(2):
                    for address in seen:
                        self._stop(cancel)
                        diag = self._diag(address)
                        self._stop(cancel)
                        seen[address].append(diag)
                return tuple(Observation(a, layout.ident, tuple(seen[a]))
                             for a, layout in self._plan.stations)
            finally:
                self._cycle_write_cancel = None


def _describe(value):
    if value is None:
        return "Timeout"
    ident, master, b0, b1, b2 = value
    return f"0x{ident:04X} Master={master:02X} Status={b0:02X} {b1:02X} {b2:02X}"


def _standard(value):
    if value is None:
        return "-"
    ident, master, b0, b1, b2 = value
    return bytes((b0, b1, b2, master, ident >> 8, ident & 255)).hex().upper()


def _hashes(raw):
    plan = canonical_json(parse_project_json(raw.decode("utf-8")))
    return sha256(raw).hexdigest(), sha256(plan).hexdigest()


def _comparison_line(raw, rows):
    """Nur die sechs Standardbytes je Beobachtung, nach Abschluss beider Runden."""
    fields = [f"S{row.address}=" + "/".join(map(_standard, row.seen)) for row in rows]
    return " ".join(["SENTINEL-MISCHDIAG", "1", *_hashes(raw), *fields])


def replay(raw, record, check=None):
    """Nur vollständige Vergleichszeilen an den neu geprüften Plan binden."""
    plan = ProfileScan(raw).plan
    invalid = "Vollständige Vergleichszeile des Typabgleichs erforderlich."
    if type(record) is not bytes or not record.isascii() or not 1 <= len(record) <= 1200:
        raise ValueError(invalid)
    fields = re.sub(r"\r?\n\Z", "", record.decode("ascii")).split(" ")
    if (len(fields) != 4 + len(plan.stations) or fields[:2] != ["SENTINEL-MISCHDIAG", "1"]
            or not all(re.fullmatch("[0-9a-f]{64}", digest) for digest in fields[2:4])):
        raise ValueError(invalid)
    source, target = _hashes(raw)
    if target != fields[3]:
        raise ValueError("Plan oder ST weichen vom Typabgleich ab. Keine Stationszuordnung.")
    rows = []
    for (address, layout), field in zip(plan.stations, fields[4:]):
        match = re.fullmatch(f"S{address}=" + r"(-|[0-9A-F]{12})/(-|[0-9A-F]{12})", field)
        if not match:
            raise ValueError(invalid)
        try:
            seen = tuple(None if v == "-" else standard(bytes.fromhex(v), plan.master, check)
                         for v in match.groups())
        except WireError as exc:
            raise WireError(f"S{address}: {exc}") from exc
        rows.append(Observation(address, layout.ident, seen))
    return source == fields[2], tuple(rows)


def _report(raw, rows, *, historical=False):
    for row in rows:
        readings = " / ".join(map(_describe, row.seen))
        print(f"S{row.address} erwartet 0x{row.expected:04X}: {readings} · {row.result()}")
    print("Nur Typabgleich. Kein Nachweis für Betriebsbereitschaft, eindeutige Belegung oder sichere Ausgänge.")
    print("Verspätete doppelte Antworten sind nicht sicher unterscheidbar.")
    if not historical:
        print(_comparison_line(raw, rows))


def _probe(port, plan, *, check=None, fdl=None, diag_request=None):
    stopped = False

    def stop(signum, frame):
        nonlocal stopped
        stopped = True

    def cancelled():
        return stopped

    previous = {}
    try:
        for sig in (signal.SIGINT, signal.SIGTERM):
            previous[sig] = signal.signal(sig, stop)
        if stopped:
            raise _Stop()
        with _pinned_port(port) as pinned:
            if stopped:
                raise _Stop()
            link = _ProfileLink(pinned, plan)
            link.diagnosis_check = check
            link.fdl_check = fdl
            link.diag_request_check = diag_request
            link._open_cancel = cancelled
            with link:
                rows = link.identify(cancelled)
    finally:
        for sig, old in previous.items():
            signal.signal(sig, old)
    if stopped:
        raise _Stop()
    return rows


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("profile", type=Path, help="Lokales sentinel-dp-shadow-Profil")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--port", type=Path, action="append", help="Aktive Diagnose nach Bestätigung am Terminal")
    mode.add_argument("--replay", type=Path, action="append", help="Historische Vergleichszeile offline prüfen")
    parser.add_argument("--rust-diagnosis", action="store_true", help="Standarddiagnose zusätzlich mit Rust prüfen")
    parser.add_argument("--rust-fdl", action="store_true", help="FDL-Antworten zusätzlich mit Rust prüfen")
    parser.add_argument("--rust-diag-request", action="store_true",
                        help="Serialisierte Slave_Diag-Anfragen zusätzlich mit Rust prüfen")
    args = parser.parse_args(argv)
    if args.rust_fdl and args.replay is not None:
        parser.error("--replay enthält keine FDL-Rahmen für --rust-fdl.")
    if args.rust_diag_request and args.replay is not None:
        parser.error("--replay enthält keine Diagnoseanforderungen für --rust-diag-request.")
    try:
        raw = read_regular_file(args.profile, MAX_BYTES)
        fdl = None
        if args.rust_fdl:
            from rust_fdl import RustFDL
            fdl = RustFDL()
            print("Rust-FDL-Prüfung geladen.")
        diag_request = None
        if args.rust_diag_request:
            from rust_fdl import RustDiagRequest
            diag_request = RustDiagRequest()
            print("Rust-Prüfung der Diagnoseanforderungen geladen.")
        check = RustDiagnosis() if args.rust_diagnosis else None
        if check is not None:
            print("Rust-Gegenprüfung der Standarddiagnose gewählt.")
        if args.replay is not None:
            if len(args.replay) != 1:
                parser.error("Genau eine Vergleichsdatei erforderlich.")
            same, rows = replay(raw, read_regular_file(args.replay[0], 1200), check)
            print("Historische Kopie · nicht authentifiziert · kein Adapter geöffnet.")
            print("Plan und ST: gleich · Profildatei: " + ("gleich" if same else "abweichend"))
            _report(raw, rows, historical=True)
            return 0 if all(row.matches() for row in rows) else 1
        plan = ProfileScan(raw).plan
        print(f"Sollplan · Master {plan.master} · 19200 Baud 8E1")
        for a, layout in plan.stations:
            print(f"S{a} erwartet 0x{layout.ident:04X}")
        if args.port is None:
            print("Nur Plananzeige. Kein Adapter geöffnet, keine Station abgefragt.")
            return 0
        if len(args.port) != 1 or not args.port[0].is_absolute():
            parser.error("Genau ein absoluter Adapterpfad erforderlich.")
        port = args.port[0]
        if not sys.stdin.isatty() or not sys.stdout.isatty():
            parser.error("Die aktive Diagnose benötigt eine lokale Terminalbestätigung.")
        print(f"Adapter: {str(port)!r}")
        print("AKTIVER BUSZUGRIFF: zweimal Slave_Diag pro Planadresse. Keine Parametrierung oder E/A.")
        print("Nur mit Freigabe, bestätigtem Adapter, isoliertem Prüfstand, freier Masteradresse,")
        print("getrennten Lasten, unabhängiger Abschaltung und ohne weiteren Master oder Live-Dienst.")
        # Frischer Dialog pro Aufruf für den angezeigten, nicht erneut geladenen Plan und Port.
        confirmation = f"DIAGNOSE M{plan.master} " + " ".join(f"S{a}" for a in plan.addresses)
        confirmation += " " + secrets.token_hex(4)
        if input(f"Zum Bestätigen exakt eingeben: {confirmation}\n") != confirmation:
            print("Abgebrochen. Kein Adapter geöffnet.", file=sys.stderr)
            return 1
        rows = _probe(port, plan, check=check, fdl=fdl, diag_request=diag_request)
    except (KeyboardInterrupt, EOFError, _Stop):
        print("Diagnose abgebrochen, kein vollständiger Befund.", file=sys.stderr)
        return 1
    except (ImportError, OSError, ValueError, WireError) as exc:
        print(f"Diagnose nicht möglich: {exc}", file=sys.stderr)
        return 1
    _report(raw, rows)
    return 0 if all(row.matches() for row in rows) else 1


if __name__ == "__main__":
    sys.exit(main())
