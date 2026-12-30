"""Ein Originalprojekt lokal in STOP empfangen und getrennt im RAM starten. Kein Bus."""

import argparse
from contextlib import nullcontext
from hashlib import sha256
from pathlib import Path
import re
from secrets import token_hex
import shlex
import sys
from typing import Callable, NamedTuple

from profile_transfer import checked_source, send_file
from project_versions import read_regular_file
from runtime import Runtime
from sentinel.monitoring import cycle_snapshot
from sentinel.projects import project_pipe
from sentinel.projects.profile_memory import MemoryInput, schedule
from sentinel.projects.project_store import MAX_FILE_BYTES, decode_project
from sentinel.services.console_output import check_output, write_line
from st_cycle import run_bound


_LANGUAGES = ("ST", "KOP", "FUP", "SFC")


def _validate_target(language, expected):
    if language not in _LANGUAGES or not re.fullmatch(r"[a-f0-9]{64}", expected):
        raise ValueError("Sprache und Projekt-SHA-256 mit 64 kleinen Hexzeichen erforderlich.")


def _checked(raw, language, expected):
    if (type(raw) is not bytes or not 1 <= len(raw) <= MAX_FILE_BYTES
            or sha256(raw).hexdigest() != expected):
        raise ValueError("Projektbytes weichen vom Sollwert ab.")
    core = decode_project(raw)
    bound = core.volatile_project_guard(language, include_engine=False)
    return core, bound


def _command(reader):
    line = reader.readline(4096)
    if not line.endswith("\n") or not line[:-1].isprintable() or not line[:-1]:
        raise ValueError("Vollständiger STOP-Befehl erforderlich.")
    return line[:-1]


def _read(paths):
    return tuple(read_regular_file(path, MAX_FILE_BYTES) for path in paths)


def _receive_pair(paths, expected):
    from mapped_cycle import prepare_project

    # Kein Teilversand bei schon vorher erkennbar unpassendem Paar.
    checked = _read(paths)
    if tuple(sha256(data).hexdigest() for data in checked) != expected:
        raise ValueError("Projekt oder Kanaldatei weicht vom Sollwert ab.")
    reference = prepare_project(*checked)

    def transfer(path, reference):
        def verify(data):
            if type(data) is not bytes or data != reference:
                raise ValueError("Projekt oder Kanaldatei beim Versand geändert.")

        data = send_file(path, MAX_FILE_BYTES, before_send=verify)
        verify(data)
        return data

    # Erst beide vollständigen Sendungen gemeinsam als Angebot zulassen.
    received = tuple(transfer(path, raw) for path, raw in zip(paths, checked))
    return received, _rebuild_pair(received, expected, reference)


def _rebuild_pair(received, expected, reference):
    from mapped_cycle import prepare_project

    project = prepare_project(*received)
    if ((project.digest, project.channel_hash) != expected or project.core is reference.core
            or project.core.addresses != reference.core.addresses
            or project.core.program_text != reference.core.program_text
            or project.plan != reference.plan or project.incoming != reference.incoming
            or project.outgoing != reference.outgoing or project.description != reference.description):
        raise ValueError("Empfangenes E/A-Paar nicht bestätigt.")
    return project


def _single(path, language, expected, project_fd=None):
    def verify_source(raw):
        _checked(raw, language, expected)

    if project_fd is None:
        return send_file(path, MAX_FILE_BYTES, before_send=verify_source)

    # Eigene lokale Referenz, kein Ersatzlesen bei einem Kanalfehler.
    with checked_source(path, MAX_FILE_BYTES, before_send=verify_source) as (_, size, reference):
        raw = project_pipe.receive(project_fd, size)
    if raw != reference:
        raise ValueError("Projektkanal weicht von der lokalen Referenz ab.")
    return raw


def _title(language, expected, core):
    stations = " ".join(f"S{a}" for a in core.addresses)
    return f"{language} empfangen · SHA-256 {expected}\nStationen: {stations}"


class _Replacement(NamedTuple):
    identity: str
    language: str
    expected: str
    raw: bytes
    core: Runtime
    bound: Callable


class _Rejected(ValueError):
    """Nur Fehler des neuen Angebots; weder Konsolen- noch Bestandsfehler."""


def _replace(line, reader, writer, identity, station, fresh):
    parts = line.split(" ", 4)
    if len(parts) != 5 or parts[1] != identity or not parts[4]:
        raise _Rejected("Aktuelle RAM-ID, Sprache, SHA-256 und Pfad erforderlich.")
    _, _, language, expected, name = parts
    path = Path(name)
    try:
        _validate_target(language, expected)
        raw = _single(path, language, expected)
        core, bound = _checked(raw, language, expected)
        _fresh(core, bound)
        if station is not None and station not in {f"S{a}" for a in core.addresses}:
            raise ValueError("Taktbild-Station fehlt im neuen Projekt.")
    except (OSError, ValueError, RecursionError) as exc:
        raise _Rejected(str(exc)) from exc

    fresh()
    offer = token_hex(8)
    write_line(writer, f"STOP · Wechselangebot · {_title(language, expected, core)}"
               f"\nNach Prüfung: ersetzen {identity} {offer} oder verwerfen oder stop")
    answer = _command(reader)
    fresh()
    if answer == "stop":
        write_line(writer, "STOP · kein RAM-Start.")
        return
    if answer == "verwerfen":
        raise _Rejected("Angebot verworfen.")
    if answer != f"ersetzen {identity} {offer}":
        raise _Rejected("Wechsel nicht bestätigt.")
    try:
        if _read((path,)) != (raw,):
            raise ValueError("Quelle vor Übernahme geändert.")
        _fresh(core, bound)
    except (OSError, ValueError) as exc:
        raise _Rejected(str(exc)) from exc
    new_id = token_hex(8)
    if new_id == identity:
        raise _Rejected("Neue RAM-ID nicht eindeutig.")
    fresh()
    return _Replacement(new_id, language, expected, raw, core, bound)


def session(path, language, expected, reader, writer, backend=None, *, channels=None, rust_io=False,
            rust_clock=False, second=False, station=None, project_fd=None, change=False):
    """Ein flüchtiger Stand. Optionaler Projektwechsel vor RUN und zweiter Kaltlauf."""
    if type(change) is not bool or (change and channels is not None):
        raise ValueError("Projektwechsel nur ausdrücklich und für Einzelprojekte.")
    if type(second) is not bool:
        raise ValueError("Zweiten Kaltlauf ausdrücklich wählen.")
    if station is not None and channels is not None:
        raise ValueError("Taktbild nur für ein Einzelprojekt ohne --kanaele.")
    if project_fd is not None and channels is not None:
        raise ValueError("Getrennter Projektkanal nur für ein Einzelprojekt.")
    _validate_target(language, expected)
    check_output(writer)
    path = Path(path)
    if channels is not None:
        channel_hash, channel_path = channels
        if language != "ST" or not re.fullmatch(r"[a-f0-9]{64}", channel_hash):
            raise ValueError("E/A-Paar nur für ST mit eigener Kanal-SHA-256.")
        paths = (path, Path(channel_path))
        hashes = (expected, channel_hash)
        files, project = _receive_pair(paths, hashes)
        title = "V2-ST und Kanaldatei empfangen · nur Speicher\n" + project.description
        status = f"V2-ST · SHA-256 {expected}\nKanaldatei SHA-256 {channel_hash}"
        core, bound = project.core, project.guard
    else:
        if rust_io:
            raise ValueError("--rust-ea benötigt ein E/A-Paar.")

        paths, hashes = (path,), (expected,)
        files = (_single(path, language, expected, project_fd),)
        core, bound = _checked(files[0], language, expected)
        project = None
        title = _title(language, expected, core)
        status = f"{language} · SHA-256 {expected}"

    if second:
        title += "\nZweiter Kaltlauf nur nach vollständigem Erstlauf und neuem Vergleich"
    identity = _adopt(reader, writer, paths, files, core, bound, title)
    if identity is None:
        return

    def launch(core, bound, project, previous=None):
        def check_ram():
            if previous is not None:
                previous()
            if not bound(core, reset=True) or tuple(sha256(data).hexdigest() for data in files) != hashes:
                raise ValueError("RAM-Stand vor dem Lauf geändert.")

        def fresh():
            if previous is not None:
                previous()
            _fresh(core, bound)

        target = cycle_snapshot.bind(writer, station, core.addresses) if station is not None else nullcontext()
        with target as snapshot:
            details = status
            if station is not None:
                if not callable(snapshot):
                    raise ValueError("Taktbild-Ausgabe fehlt.")
                details += f"\nTaktbild {station} auf Anfrage (Prozessdaten)"
            cycle = _dialog(reader, writer, files, identity, details, fresh, cold=previous is not None,
                            change=change, station=station)
            if cycle is None or isinstance(cycle, _Replacement):
                return cycle
            capture = second and previous is None
            if project is not None:
                return project.run(reader, writer, backend, *cycle, rust_io=rust_io, check_source=check_ram,
                                   rust_clock=rust_clock, capture_stop=capture)
            return run_bound(core, bound, language, expected, reader, writer, backend, *cycle,
                             check_source=check_ram, rust_clock=rust_clock, capture_stop=capture,
                             snapshot=snapshot)

    while True:
        stopped = launch(core, bound, project)
        if not isinstance(stopped, _Replacement):
            break
        # Erst nach der Bestätigung und außerhalb der bisherigen Taktbildbindung.
        identity, language, expected, raw, core, bound = stopped
        files, hashes = (raw,), (expected,)
        status = f"{language} · SHA-256 {expected}"
    if not second or stopped is None:
        return
    # Kein erneutes Senden oder Laden vom ursprünglichen Dateipfad.
    # Der neue Kern wird ausschließlich aus den übernommenen Bytes aufgebaut.
    stopped()
    if project is not None:
        project = _rebuild_pair(files, hashes, project)
        core, bound = project.core, project.guard
    else:
        previous_core = core
        core, bound = _checked(files[0], language, expected)
        if core is previous_core:
            raise ValueError("Kein unabhängiger Kaltstartkern.")
    launch(core, bound, project, stopped)


def _fresh(core, bound):
    if (not bound(core, reset=True) or core.native_scan_bound
            or core.confirms_start(core.addresses) is not True):
        raise ValueError("Kein unveränderter RAM-Stand in STOP.")


def _adopt(reader, writer, paths, files, core, bound, title):
    _fresh(core, bound)
    offer = token_hex(8)
    write_line(writer, f"STOP · {title}"
               "\nNur flüchtiger Speicher · kein RETAIN · kein Bus"
               f"\nNach Prüfung: uebernehmen {offer} oder stop")
    line = _command(reader)
    if line == "stop":
        write_line(writer, "STOP · kein Projekt übernommen.")
        return
    if line != f"uebernehmen {offer}":
        raise ValueError("Übernahme nicht bestätigt.")
    if _read(paths) != files:
        raise ValueError("Quelle vor Übernahme geändert. Erneut übertragen.")
    _fresh(core, bound)

    # Erst jetzt ist das Angebot angenommen. Die Quelldatei ist kein Teil des
    # installierten Stands; spätere Vergleiche ändern weder bytes noch Kern.
    return token_hex(8)


def _dialog(reader, writer, files, identity, details, fresh, *, cold, change, station):
    fresh()
    pair = len(files) == 2
    prefix = "ea-" if pair else ""
    compare = prefix + ("kalt-vergleichen" if cold else "vergleichen")
    arguments = "PROJEKTPFAD KANALPFAD" if pair else "PFAD"
    start = prefix + ("kalt-start" if cold else "ram-start")
    status = f"STOP · RAM-Stand {identity} · {details}"
    if cold:
        status += "\nZweiter Kaltlauf · frischer Kern · erneuter Vergleich erforderlich"
    elif change:
        status += f"\nProjektwechsel lokal: wechseln {identity} SPRACHE SHA256 PFAD"
    prompt = status + f"\nstand · {compare} {identity} {arguments} · stop"
    write_line(writer, prompt)
    approval = None
    while True:
        line = _command(reader)
        fresh()
        if line == "stop":
            write_line(writer, "STOP · kein RAM-Start.")
            return
        if line == "stand":
            write_line(writer, status)
            continue
        if change and not cold and line.partition(" ")[0] == "wechseln":
            approval = None
            try:
                return _replace(line, reader, writer, identity, station, fresh)
            except _Rejected as exc:
                fresh()
                reason = "".join(c if c.isprintable() else "?" for c in str(exc)[:400])
                write_line(writer, f"Wechsel abgelehnt: {reason}\nRAM unverändert · Start gesperrt\n{prompt}")
                continue
        prefix = f"{compare} {identity} "
        if line.startswith(prefix):
            approval = None
            arg = line[len(prefix):]
            if pair:
                try:
                    names = shlex.split(arg)
                except ValueError:
                    raise ValueError("Ungültige Pfadangabe für das E/A-Paar.") from None
                if len(names) != 2 or not all(names):
                    raise ValueError("Projektpfad und Kanalpfad erforderlich.")
                offline = _read(tuple(map(Path, names)))
            else:
                offline = _read((Path(arg),))
            fresh()
            if offline != files:
                labels = ("Projekt", "Kanaldatei") if pair else ("Offline",)
                differences = [f"{label} SHA-256 {sha256(actual).hexdigest()}"
                               for label, actual, installed in zip(labels, offline, files) if actual != installed]
                write_line(writer, "Abweichung · RAM unverändert · Start gesperrt\n" + "\n".join(differences))
                continue
            # Getrennte Befehle und disjunkte Codelängen für beide Läufe.
            approval = token_hex(16 if cold else 8)
            result = ("Projekt und Kanaldatei bytegleich mit RAM\n" + details if pair else
                      f"RAM und Offline-Datei bytegleich · SHA-256 {sha256(files[0]).hexdigest()}")
            write_line(writer, result + f"\n{start} {identity} {approval} TAKT_MS ANZAHL oder stop")
            continue
        prefix = f"{start} {identity} {approval} "
        if approval is None or not line.startswith(prefix):
            raise ValueError("Passender RAM-Vergleich und eigener Startbefehl erforderlich.")
        return schedule(line[len(prefix):], command=f"{start} ID CODE")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("language", choices=_LANGUAGES)
    parser.add_argument("expected", metavar="SHA256")
    parser.add_argument("project", type=Path, metavar="PROJEKT")
    channel = parser.add_mutually_exclusive_group()
    channel.add_argument("--senden", action="count", default=0,
                         help="Nur ein geprüftes Einzelprojekt an eine anonyme Pipe auf stdout senden")
    channel.add_argument("--projekt-fd", type=int, action="append", metavar="FD",
                         help="Einzelprojekt auf eigener Pipe empfangen, PROJEKT als lokale Referenz prüfen")
    parser.add_argument("--projektwechsel", action="count", default=0,
                        help="Vor dem ersten Start lokale Einzelprojekte in STOP ersetzen dürfen")
    parser.add_argument("--rust-scan", action="store_true", help="Zusätzlich automatische Rust-Kernwahl")
    parser.add_argument("--kanaele", action="append", nargs=2, metavar=("KANAL_SHA256", "KANALDATEI"),
                        help="Zusammen mit dem V2-ST-Original als E/A-Paar empfangen")
    parser.add_argument("--rust-ea", action="store_true", help="E/A-Paar mit Rust-Zuordnung ausführen")
    parser.add_argument("--rust-takt", action="count", default=0,
                        help="Zusätzlich das Zeitfenster jedes Scans mit Rust prüfen")
    parser.add_argument("--zweiter-kaltlauf", action="count", default=0,
                        help="Nach Erreichen der Scananzahl einen neuen Vergleich und Kaltstart anbieten")
    parser.add_argument("--taktbild", action="append", metavar="STATION",
                        help="Ohne --kanaele: mit stand zwischen den Scans z. B. S5 beobachten")
    args = parser.parse_args(argv)
    if args.projektwechsel and (args.projektwechsel != 1 or args.kanaele or args.senden):
        parser.error("--projektwechsel nur einmal und ohne --kanaele oder --senden verwenden.")
    if args.senden and (args.senden != 1 or args.kanaele or args.rust_ea or args.rust_scan
                        or args.rust_takt or args.zweiter_kaltlauf or args.taktbild):
        parser.error("--senden nur einmal und ohne weitere Optionen verwenden.")
    if args.projekt_fd and (len(args.projekt_fd) != 1 or args.kanaele or not 3 <= args.projekt_fd[0] <= 0x7fffffff):
        parser.error("--projekt-fd nur einmal, ab 3 und ohne --kanaele verwenden.")
    if args.taktbild and (args.kanaele or len(args.taktbild) != 1):
        parser.error("--taktbild nur einmal und ohne --kanaele verwenden. Vorläufige Taktbilder verwerfen.")
    if args.zweiter_kaltlauf > 1:
        parser.error("--zweiter-kaltlauf nur einmal angeben.")
    if args.rust_takt > 1:
        parser.error("--rust-takt nur einmal angeben.")
    if args.kanaele and (args.language != "ST" or len(args.kanaele) != 1):
        parser.error("--kanaele nur einmal und nur für ST verwenden.")
    if args.rust_ea and not args.kanaele:
        parser.error("--rust-ea benötigt --kanaele.")
    try:
        if args.senden:
            _validate_target(args.language, args.expected)
            raw = _single(args.project, args.language, args.expected)
            _checked(raw, args.language, args.expected)
            project_pipe.send(raw)
            return 0
        reader = MemoryInput(sys.stdin)
        backend = None
        if args.rust_scan:
            from sentinel.native.rust_scan import RustScan
            backend = RustScan()
        session(args.project, args.language, args.expected, reader, sys.stdout, backend,
                channels=args.kanaele[0] if args.kanaele else None, rust_io=args.rust_ea,
                rust_clock=bool(args.rust_takt), second=bool(args.zweiter_kaltlauf),
                station=args.taktbild[0] if args.taktbild else None,
                project_fd=args.projekt_fd[0] if args.projekt_fd else None,
                change=bool(args.projektwechsel))
        return 0
    except (OSError, ValueError, RuntimeError, RecursionError, KeyboardInterrupt) as exc:
        reason = "Abbruch" if isinstance(exc, KeyboardInterrupt) else str(exc)
        try:
            safe = "".join(c if c.isprintable() else "?" for c in reason[:400])
            if args.taktbild:
                safe += " Vorläufige Taktbilder verwerfen."
            prefix = "Projektversand" if args.senden else "RAM-Sitzung"
            write_line(sys.stderr, prefix + " fehlgeschlagen: " + safe)
        except (OSError, ValueError):
            pass
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
