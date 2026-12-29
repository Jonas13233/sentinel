"""Ein Originalprojekt lokal in STOP empfangen und getrennt im RAM starten. Kein Bus."""

import argparse
from hashlib import sha256
from pathlib import Path
import re
from secrets import token_hex
import shlex
import sys

from profile_transfer import send_file
from project_versions import read_regular_file
from sentinel.projects.profile_memory import MemoryInput, schedule
from sentinel.projects.project_store import MAX_FILE_BYTES, decode_project
from sentinel.services.console_output import check_output, write_line
from st_cycle import run_bound


_LANGUAGES = ("ST", "KOP", "FUP", "SFC")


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
    project = prepare_project(*received)
    if ((project.digest, project.channel_hash) != expected or project.core is reference.core
            or project.core.addresses != reference.core.addresses
            or project.core.program_text != reference.core.program_text
            or project.plan != reference.plan or project.incoming != reference.incoming
            or project.outgoing != reference.outgoing or project.description != reference.description):
        raise ValueError("Empfangenes E/A-Paar nicht bestätigt.")
    return received, project


def session(path, language, expected, reader, writer, backend=None, *, channels=None, rust_io=False,
            rust_clock=False):
    """Genau ein Angebot, ein flüchtiger Stand und höchstens ein Startversuch."""
    if language not in _LANGUAGES or not re.fullmatch(r"[a-f0-9]{64}", expected):
        raise ValueError("Sprache und Projekt-SHA-256 mit 64 kleinen Hexzeichen erforderlich.")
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
        cycle = _dialog(reader, writer, paths, files, project.core, project.guard, title, status)
        if cycle is None:
            return

        def check_pair():
            if (not project.guard(project.core, reset=True)
                    or tuple(sha256(data).hexdigest() for data in files) != hashes):
                raise ValueError("RAM-Paar vor dem Lauf geändert.")

        project.run(reader, writer, backend, *cycle, rust_io=rust_io, check_source=check_pair,
                    rust_clock=rust_clock)
        return
    if rust_io:
        raise ValueError("--rust-ea benötigt ein E/A-Paar.")

    def verify_source(raw):
        _checked(raw, language, expected)

    received = send_file(path, MAX_FILE_BYTES, before_send=verify_source)
    core, bound = _checked(received, language, expected)
    stations = " ".join(f"S{a}" for a in core.addresses)
    title = f"{language} empfangen · SHA-256 {expected}\nStationen: {stations}"
    cycle = _dialog(reader, writer, (path,), (received,), core, bound, title, f"{language} · SHA-256 {expected}")
    if cycle is None:
        return

    def check_ram():
        if not bound(core, reset=True) or sha256(received).hexdigest() != expected:
            raise ValueError("RAM-Projekt vor dem Lauf geändert.")

    run_bound(core, bound, language, expected, reader, writer, backend, *cycle, check_source=check_ram,
              rust_clock=rust_clock)


def _dialog(reader, writer, paths, files, core, bound, title, details):
    pair = len(files) == 2
    compare = "ea-vergleichen" if pair else "vergleichen"
    arguments = "PROJEKTPFAD KANALPFAD" if pair else "PFAD"
    start = "ea-ram-start" if pair else "ram-start"

    def fresh():
        if (not bound(core, reset=True) or core.native_scan_bound
                or core.confirms_start(core.addresses) is not True):
            raise ValueError("Kein unveränderter RAM-Stand in STOP.")

    fresh()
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
    fresh()

    # Erst jetzt ist das Angebot angenommen. Die Quelldatei ist kein Teil des
    # installierten Stands; spätere Vergleiche ändern weder bytes noch Kern.
    identity = token_hex(8)
    status = f"STOP · RAM-Stand {identity} · {details}"
    write_line(writer, status + f"\nstand · {compare} {identity} {arguments} · stop")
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
            approval = token_hex(8)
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
    parser.add_argument("--rust-scan", action="store_true", help="Zusätzlich automatische Rust-Kernwahl")
    parser.add_argument("--kanaele", action="append", nargs=2, metavar=("KANAL_SHA256", "KANALDATEI"),
                        help="Zusammen mit dem V2-ST-Original als E/A-Paar empfangen")
    parser.add_argument("--rust-ea", action="store_true", help="E/A-Paar mit Rust-Zuordnung ausführen")
    parser.add_argument("--rust-takt", action="count", default=0,
                        help="Zusätzlich das Zeitfenster jedes Scans mit Rust prüfen")
    args = parser.parse_args(argv)
    if args.rust_takt > 1:
        parser.error("--rust-takt nur einmal angeben.")
    if args.kanaele and (args.language != "ST" or len(args.kanaele) != 1):
        parser.error("--kanaele nur einmal und nur für ST verwenden.")
    if args.rust_ea and not args.kanaele:
        parser.error("--rust-ea benötigt --kanaele.")
    try:
        reader = MemoryInput(sys.stdin)
        backend = None
        if args.rust_scan:
            from sentinel.native.rust_scan import RustScan
            backend = RustScan()
        session(args.project, args.language, args.expected, reader, sys.stdout, backend,
                channels=args.kanaele[0] if args.kanaele else None, rust_io=args.rust_ea,
                rust_clock=bool(args.rust_takt))
        return 0
    except (OSError, ValueError, RuntimeError, RecursionError, KeyboardInterrupt) as exc:
        reason = "Abbruch" if isinstance(exc, KeyboardInterrupt) else str(exc)
        try:
            write_line(sys.stderr, "RAM-Sitzung fehlgeschlagen: "
                       + "".join(c if c.isprintable() else "?" for c in reason[:400]))
        except (OSError, ValueError):
            pass
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
