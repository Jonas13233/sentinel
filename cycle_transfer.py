"""Ein Originalprojekt lokal in STOP empfangen und getrennt im RAM starten. Kein Bus."""

import argparse
from hashlib import sha256
from pathlib import Path
import re
from secrets import token_hex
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


def session(path, language, expected, reader, writer, backend=None):
    """Genau ein Angebot, ein flüchtiger Stand und höchstens ein Startversuch."""
    if language not in _LANGUAGES or not re.fullmatch(r"[a-f0-9]{64}", expected):
        raise ValueError("Sprache und Projekt-SHA-256 mit 64 kleinen Hexzeichen erforderlich.")
    check_output(writer)
    path = Path(path)

    def verify_source(raw):
        _checked(raw, language, expected)

    received = send_file(path, MAX_FILE_BYTES, before_send=verify_source)
    core, bound = _checked(received, language, expected)

    def fresh():
        if (not bound(core, reset=True) or core.native_scan_bound
                or core.confirms_start(core.addresses) is not True):
            raise ValueError("Kein unveränderter RAM-Stand in STOP.")

    fresh()
    offer = token_hex(8)
    stations = " ".join(f"S{a}" for a in core.addresses)
    write_line(writer, f"STOP · {language} empfangen · SHA-256 {expected}\nStationen: {stations}"
               "\nNur flüchtiger Speicher · kein RETAIN · kein Bus"
               f"\nNach Prüfung: uebernehmen {offer} oder stop")
    line = _command(reader)
    if line == "stop":
        write_line(writer, "STOP · kein Projekt übernommen.")
        return
    if line != f"uebernehmen {offer}":
        raise ValueError("Übernahme nicht bestätigt.")
    if read_regular_file(path, MAX_FILE_BYTES) != received:
        raise ValueError("Quelle vor Übernahme geändert. Erneut übertragen.")
    fresh()

    # Erst jetzt ist das Angebot angenommen. Die Quelldatei ist kein Teil des
    # installierten Stands; spätere Vergleiche ändern weder bytes noch Kern.
    identity = token_hex(8)
    status = f"STOP · RAM-Stand {identity} · {language} · SHA-256 {expected}"
    write_line(writer, status + f"\nstand · vergleichen {identity} PFAD · stop")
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
        prefix = f"vergleichen {identity} "
        if line.startswith(prefix):
            approval = None
            offline = read_regular_file(Path(line[len(prefix):]), MAX_FILE_BYTES)
            fresh()
            if offline != received:
                write_line(writer, "Abweichung · RAM unverändert · Start gesperrt"
                           f"\nOffline SHA-256 {sha256(offline).hexdigest()}")
                continue
            approval = token_hex(8)
            write_line(writer, f"RAM und Offline-Datei bytegleich · SHA-256 {expected}"
                       f"\nram-start {identity} {approval} TAKT_MS ANZAHL oder stop")
            continue
        prefix = f"ram-start {identity} {approval} "
        if approval is None or not line.startswith(prefix):
            raise ValueError("Passender RAM-Vergleich und eigener Startbefehl erforderlich.")
        period, count = schedule(line[len(prefix):], command="ram-start ID CODE")
        break

    def check_ram():
        if not bound(core, reset=True) or sha256(received).hexdigest() != expected:
            raise ValueError("RAM-Projekt vor dem Lauf geändert.")

    run_bound(core, bound, language, expected, reader, writer, backend, period, count,
              check_source=check_ram)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("language", choices=_LANGUAGES)
    parser.add_argument("expected", metavar="SHA256")
    parser.add_argument("project", type=Path, metavar="PROJEKT")
    parser.add_argument("--rust-scan", action="store_true", help="Zusätzlich automatische Rust-Kernwahl")
    args = parser.parse_args(argv)
    try:
        reader = MemoryInput(sys.stdin)
        backend = None
        if args.rust_scan:
            from sentinel.native.rust_scan import RustScan
            backend = RustScan()
        session(args.project, args.language, args.expected, reader, sys.stdout, backend)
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
