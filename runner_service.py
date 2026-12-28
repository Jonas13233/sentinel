"""Lokale Bedienkonsole für einen flüchtigen, getrennten DP-Projektstand in STOP."""

import hashlib
import json
from pathlib import Path
import secrets
import sys
from typing import NamedTuple

from project_versions import read_regular_file
from runner_preview import MAX_MAP_BYTES, format_report, preview


class Installation(NamedTuple):
    installation: str
    source: bytes
    target: bytes


class _Offer(NamedTuple):
    confirmation: str
    path: Path
    source: bytes
    checked: bytes


def canonical_json(data):
    return json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def _read(path):
    raw = read_regular_file(path, MAX_MAP_BYTES)
    return raw, preview(raw)


def _compare(job, raw, report):
    return raw == job.source, canonical_json(report["target"]) == job.target


class Station:
    """Ein einziger Befehlsleser; keine Nebenläufigkeit, kein Bus und kein RUN."""

    _read = staticmethod(_read)

    def __init__(self):
        self._installed = None
        self._offer = None

    @property
    def installed(self):
        return self._installed

    def stop(self):
        self._offer = None

    def prepare(self, path):
        self.stop()
        path = Path(path).absolute()
        raw, report = self._read(path)
        key = secrets.token_hex(8)
        self._offer = _Offer(key, path, raw, canonical_json(report))
        job = self.installed
        return {"confirmation": key, "report": report, "sha256": hashlib.sha256(raw).hexdigest(),
                "replaces": job.installation if job else None,
                "comparison": _compare(job, raw, report) if job else None}

    def install(self, confirmation):
        offer = self._offer
        self.stop()
        if not offer or type(confirmation) is not str or confirmation != offer.confirmation:
            raise ValueError("Keine passende offene Prüfung. Erneut prüfen.")
        # Erst nach der vollständigen zweiten Prüfung den einzigen Stand austauschen.
        job = self._recheck(offer)
        self._installed = job
        return job

    def _recheck(self, offer):
        raw, report = self._read(offer.path)
        if raw != offer.source or canonical_json(report) != offer.checked:
            raise ValueError("Datei oder Prüfergebnis geändert. Erneut prüfen.")
        return Installation(secrets.token_hex(16), raw, canonical_json(report["target"]))

    def compare(self, path):
        self.stop()
        job = self._installed
        if not job:
            raise ValueError("Noch kein Projekt im RAM.")
        return _compare(job, *self._read(path))


def _status(job):
    if not job:
        return "STOP · Kein Projekt im RAM."
    return (f"STOP · RAM-Stand {job.installation}\n"
            f"Zuordnungsdatei SHA-256: {hashlib.sha256(job.source).hexdigest()}\n"
            f"Runner-Ziel SHA-256: {hashlib.sha256(job.target).hexdigest()}")


def _comparison(source, target):
    return ("Zuordnungsdatei: " + ("gleich" if source else "abweichend") +
            "\nRunner-Ziel: " + ("gleich" if target else "abweichend"))


def _command(station, line):
    command, _, arg = line.partition(" ")
    if command == "uebernehmen":
        return "Übernommen · " + _status(station.install(arg))
    station.stop()
    if command == "pruefen" and arg:
        proposal = station.prepare(Path(arg))
        replacement = "Kein Projekt im RAM."
        if proposal["replaces"]:
            replacement = (f'Ersetzt RAM-Stand {proposal["replaces"]} nur bei Bestätigung.\n'
                           + _comparison(*proposal["comparison"]))
        return (format_report(proposal["report"]) +
                f'Zuordnungsdatei SHA-256: {proposal["sha256"]}\n'
                f'{replacement}\n'
                f'Nur nach Abgleich in den RAM übernehmen: uebernehmen {proposal["confirmation"]}')
    if command == "vergleichen" and arg:
        return _comparison(*station.compare(Path(arg)))
    if line in ("stand", "stop"):
        job = station.installed
        status = _status(job)
        if line == "stand" and job:
            target = json.loads(job.target)
            addresses = ", ".join(map(str, target["addresses"]))
            status += f'\nDP-Stationen: {addresses}\n{target["program"]}'
        return status
    raise ValueError("Unbekannter Befehl oder fehlendes Argument.")


def serve(reader, writer):
    """Textbefehle nur über die lokale Prozesseingabe; bei EOF nichts persistieren."""
    station = Station()
    print("DP-Projektkonsole · STOP · Nur RAM, kein Bus, kein Start.\n"
          "pruefen PFAD | uebernehmen CODE | vergleichen PFAD | stand | stop | ende",
          file=writer, flush=True)
    while True:
        line = reader.readline(4097)
        if len(line) > 4096:
            # Niemals den Rest einer zu langen Zeile als nächsten Befehl verarbeiten.
            print("Befehl zu lang. Sitzung beendet.", file=writer, flush=True)
            return 1
        if not line or line.rstrip("\r\n") == "ende":
            return 0
        if not line.endswith("\n"):
            print("Unvollständiger Befehl. Sitzung beendet.", file=writer, flush=True)
            return 1
        try:
            result = _command(station, line.removesuffix("\n").removesuffix("\r"))
        except OSError:
            result = "Abgelehnt: Lokale Zuordnungsdatei nicht lesbar."
        except ValueError as exc:
            # Keine Steuerzeichen aus Dateiinhalten an die Konsole reichen.
            message = "".join(c if c.isprintable() else "?" for c in str(exc)[:400])
            result = f"Abgelehnt: {message}"
        print(result, file=writer, flush=True)


def main():
    if len(sys.argv) != 1:
        print("Aufruf: python3 -B runner_service.py", file=sys.stderr)
        return 2
    try:
        return serve(sys.stdin, sys.stdout)
    except KeyboardInterrupt:
        return 130
    except (OSError, UnicodeError):
        return 1


if __name__ == "__main__":
    sys.exit(main())
