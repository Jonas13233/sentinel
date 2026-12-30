"""Lokaler DP-Typabgleich. Ohne --port nur Plananzeige oder Offline-Vergleich."""

import argparse
from hashlib import sha256
from pathlib import Path
import re
import secrets
import signal
import sys
from typing import NamedTuple

from sentinel.services.console_output import check_output, write_line
from sentinel.profibus.dp_diagnosis import MixedDiagnosticLink, RustDiagnosis, standard
from dp_profile import MAX_BYTES, ProfileScan, _plan
from sentinel.profibus.live_wire import _pinned_port, _Stop, WireError
from sentinel.projects.project_store import parse_project_json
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
    """Zwei Prüfrunden, nur bei einer Einzelstation optional fünf Voranfragen."""

    def __init__(self, port, plan):
        super().__init__(port, plan)
        self._used = False
        self.recording = None

    def _decode_diag(self, address, f):
        if self.recording is None:
            return super()._decode_diag(address, f)
        # _frames hat die unveränderlichen Bytes gegen den Empfang geprüft.
        du = f.du
        if self.fdl_check is not self.recording.fdl or type(du) is not bytes:
            raise WireError(f"S{address}: Keine gesicherte Diagnosekopie.")
        result = super()._decode_diag(address, f)
        self.recording.observe(address, du)
        return result

    def identify(self, cancel, *, warmup=None):
        with self._exclusive():
            if self._used:
                raise WireError("Diagnoseversuch bereits beendet.")
            self._used = True
            if warmup is not None and (type(warmup) is not list or warmup
                                       or len(self._plan.stations) != 1 or self.recording is not None):
                raise WireError("Vorlauf nur für eine Einzelstation ohne Aufzeichnung.")
            self._cycle_write_cancel = cancel
            try:
                self._start(cancel)
                seen = {a: [] for a in self._plan.addresses}
                lead = 5 if warmup is not None else 0
                for index in range(lead + 2):
                    if self.recording is not None:
                        self.recording.begin()
                    for address in seen:
                        self._stop(cancel)
                        diag = self._diag(address)
                        self._stop(cancel)
                        if lead and diag is not None and diag.ident != self._plan.stations[0][1].ident:
                            raise WireError(f"S{address}: Unerwartete Identnummer 0x{diag.ident:04X} "
                                            f"bei Anfrage {index + 1}.")
                        if diag is None and self.recording is not None:
                            self.recording.observe(address, None)
                        seen[address].append(diag)
                if lead:
                    # Kein Vorlaufergebnis kann eine fehlende Kontrollantwort ersetzen.
                    warmup.extend(seen[self._plan.addresses[0]][:lead])
                return tuple(Observation(a, layout.ident, tuple(seen[a][lead:]))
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


def _report(raw, rows, *, historical=False, emit=print):
    for row in rows:
        readings = " / ".join(map(_describe, row.seen))
        emit(f"S{row.address} erwartet 0x{row.expected:04X}: {readings} · {row.result()}")
    emit("Nur Typabgleich. Kein Nachweis für Betriebsbereitschaft, eindeutige Belegung oder sichere Ausgänge.")
    emit("Verspätete doppelte Antworten sind nicht sicher unterscheidbar.")
    if not historical and raw is not None:
        emit(_comparison_line(raw, rows))


def _probe(port, plan, *, check=None, fdl=None, diag_request=None, recording=None, warmup=None):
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
            link.recording = recording
            link.fdl_check = recording.fdl if recording is not None else fdl
            link.diag_request_check = diag_request
            link._open_cancel = cancelled
            with link:
                rows = link.identify(cancelled) if warmup is None else link.identify(cancelled, warmup=warmup)
    finally:
        for sig, old in previous.items():
            signal.signal(sig, old)
    if stopped:
        raise _Stop()
    return rows


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("profile", type=Path, nargs="?", help="Lokales sentinel-dp-shadow-Profil")
    parser.add_argument("--einzelstation", action="append", nargs=3, metavar=("MASTER", "ADRESSE", "IDENT"),
                        help="Statt Profil nur ein Diagnoseziel, dezimal, ohne ST oder Prozessdaten")
    parser.add_argument("--autobaud-vorlauf", action="count", default=0,
                        help="Nur Einzelstation: fünf zusätzliche Slave_Diag vor den zwei Prüfrunden")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--port", type=Path, action="append", help="Aktive Diagnose nach Bestätigung am Terminal")
    mode.add_argument("--replay", type=Path, action="append", help="Historische Vergleichszeile offline prüfen")
    parser.add_argument("--dpdiag", type=Path, action="append", metavar="ORDNER",
                        help="Mit --port beide Runden als typabgleich.dpdiag sichern (Rust-FDL und Blockprüfung)")
    parser.add_argument("--rust-diagnosis", action="store_true", help="Standarddiagnose zusätzlich mit Rust prüfen")
    parser.add_argument("--rust-fdl", action="store_true", help="FDL-Antworten zusätzlich mit Rust prüfen")
    parser.add_argument("--rust-diag-request", action="store_true",
                        help="Serialisierte Slave_Diag-Anfragen zusätzlich mit Rust prüfen")
    args = parser.parse_args(argv)
    if args.autobaud_vorlauf and (args.autobaud_vorlauf != 1 or not args.einzelstation):
        parser.error("--autobaud-vorlauf nur einmal und nur mit --einzelstation.")
    if args.einzelstation:
        if (len(args.einzelstation) != 1 or args.profile is not None or args.replay or args.dpdiag
                or not all(re.fullmatch(r"0|[1-9][0-9]{0,2}", v) for v in args.einzelstation[0])):
            parser.error("--einzelstation einmal mit drei Dezimalzahlen, ohne Profil, --replay oder --dpdiag.")
    elif args.profile is None:
        parser.error("Prüfprofil oder --einzelstation erforderlich.")
    if args.dpdiag is not None and (len(args.dpdiag) != 1 or args.port is None):
        parser.error("--dpdiag genau einmal und nur mit --port angeben.")
    if args.rust_fdl and args.replay is not None:
        parser.error("--replay enthält keine FDL-Rahmen für --rust-fdl.")
    if args.rust_diag_request and args.replay is not None:
        parser.error("--replay enthält keine Diagnoseanforderungen für --rust-diag-request.")
    output = sys.stdout

    def emit(text):
        if args.dpdiag is None:
            print(text)
        else:
            write_line(output, text)

    try:
        if args.dpdiag is not None:
            check_output(output)
        if args.einzelstation:
            master, address, ident = map(int, args.einzelstation[0])
            plan = _plan(master, [{"address": address, "ident": ident}])
            raw = None  # Kein Profil, keine Vergleichszeile für einen ST-Stand.
        else:
            raw = read_regular_file(args.profile, MAX_BYTES)
        fdl = None
        if args.rust_fdl and args.dpdiag is None:
            from sentinel.native.rust_fdl import RustFDL
            fdl = RustFDL()
            print("Rust-FDL-Prüfung geladen.")
        diag_request = None
        if args.rust_diag_request:
            from sentinel.native.rust_fdl import RustDiagRequest
            diag_request = RustDiagRequest()
            emit("Rust-Prüfung der Diagnoseanforderungen geladen.")
        check = RustDiagnosis() if args.rust_diagnosis else None
        if check is not None:
            emit("Rust-Gegenprüfung der Standarddiagnose gewählt.")
        if args.replay is not None:
            if len(args.replay) != 1:
                parser.error("Genau eine Vergleichsdatei erforderlich.")
            same, rows = replay(raw, read_regular_file(args.replay[0], 1200), check)
            print("Historische Kopie · nicht authentifiziert · kein Adapter geöffnet.")
            print("Plan und ST: gleich · Profildatei: " + ("gleich" if same else "abweichend"))
            _report(raw, rows, historical=True)
            return 0 if all(row.matches() for row in rows) else 1
        if raw is not None:
            plan = ProfileScan(raw).plan
        else:
            emit("Einzelstation · nur Typabgleich ohne ST und ohne Prozessdaten")
        emit(f"Sollplan · Master {plan.master} · 19200 Baud 8E1")
        for a, layout in plan.stations:
            emit(f"S{a} erwartet 0x{layout.ident:04X}")
        if args.autobaud_vorlauf:
            emit("AutoBaud-Vorlauf: 5 Voranfragen + 2 Kontrollabfragen · feste Baudrate")
        if args.port is None:
            print("Nur Plananzeige. Kein Adapter geöffnet, keine Station abgefragt.")
            return 0
        if len(args.port) != 1 or not args.port[0].is_absolute():
            parser.error("Genau ein absoluter Adapterpfad erforderlich.")
        port = args.port[0]
        if sys.stdin is None or not sys.stdin.isatty() or output is None or not output.isatty():
            parser.error("Die aktive Diagnose benötigt eine lokale Terminalbestätigung.")
        recording = None
        if args.dpdiag is not None:
            from sentinel.profibus.dp_recording import Recording
            recording = Recording(args.dpdiag[0])
            emit(f"Aufzeichnung mit Rust-FDL und Blockprüfung: {str(recording.path)!r}")
            emit("Export auch bei Timeout oder Typabweichung. Nicht unterstützte Diagnoseblöcke oder")
            emit("mehr als 16384 Einzelmeldungen verhindern den Export. Abschluss und Exitcode prüfen.")
        emit(f"Adapter: {str(port)!r}")
        if args.autobaud_vorlauf:
            emit("AKTIVER BUSZUGRIFF: siebenmal Slave_Diag an eine Adresse. Keine Parametrierung oder E/A.")
        else:
            emit("AKTIVER BUSZUGRIFF: zweimal Slave_Diag pro Planadresse. Keine Parametrierung oder E/A.")
        emit("Nur mit Freigabe, bestätigtem Adapter, isoliertem Prüfstand, freier Masteradresse,")
        emit("getrennten Lasten, unabhängiger Abschaltung und ohne weiteren Master oder Live-Dienst.")
        # Frischer Dialog pro Aufruf für den angezeigten, nicht erneut geladenen Plan und Port.
        confirmation = f"DIAGNOSE M{plan.master} " + " ".join(f"S{a}" for a in plan.addresses)
        if args.einzelstation:
            confirmation += " EINZEL"
        if args.autobaud_vorlauf:
            confirmation += " VORLAUF5"
        if recording is not None:
            confirmation += " DPDIAG"
        confirmation += " " + secrets.token_hex(4)
        prompt = f"Zum Bestätigen exakt eingeben: {confirmation}"
        if recording is not None:
            emit(prompt)
            answer = input()
        else:
            answer = input(prompt + "\n")
        if answer != confirmation:
            print("Abgebrochen. Kein Adapter geöffnet.", file=sys.stderr)
            return 1
        if recording is not None:
            recording.prepare()
        warmup = [] if args.autobaud_vorlauf else None
        rows = _probe(port, plan, check=check, fdl=fdl, diag_request=diag_request,
                      recording=recording, warmup=warmup)
        if warmup is not None:
            for number, result in enumerate(warmup, 1):
                emit(f"Vorlauf {number}/5 · {_describe(result)}")
            emit("Typabgleich nur aus den beiden Kontrollabfragen:")
        if recording is not None:
            _report(raw, rows, emit=emit)
            matched = all(row.matches() for row in rows)
            try:
                data = recording.encode(plan, rows)
                recording.publish(data)
                emit(f"Aufzeichnung gespeichert: {recording.name} · SHA-256 {sha256(data).hexdigest()}")
            except (OSError, ValueError, KeyboardInterrupt) as exc:
                print(f"Aufzeichnung nicht bestätigt. Ziel vor erneutem Versuch prüfen. {exc}", file=sys.stderr)
                return 1
            return 0 if matched else 3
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
