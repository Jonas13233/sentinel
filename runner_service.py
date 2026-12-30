"""Lokale Bedienkonsole für einen flüchtigen, getrennten DP-Projektstand in STOP."""

from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import secrets
import shlex
import sys
from typing import NamedTuple

from sentinel.services.console_output import write_line as _write
from sentinel.projects.project_store import canonical_json
from sentinel.profibus.hardware_report import read_hardware_report
from project_versions import ExportUnconfirmed, _export_new, read_regular_file
from runner_preview import MAX_MAP_BYTES, compare_original, format_report, preview


_FILENAME = "runner-v1.json"


class Installation(NamedTuple):
    installation: str
    source: bytes
    target: bytes


class _Offer(NamedTuple):
    confirmation: str
    path: Path
    source: bytes
    checked: bytes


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

    def select(self, installation):
        if self._offer is not None:
            self.stop()
            raise ValueError("Offene Übernahme verworfen. RAM-Stand erneut abgleichen.")
        self.stop()
        job = self.installed
        if not job or job.installation != installation:
            raise ValueError("RAM-Stand fehlt oder wurde ersetzt. Mit stand erneut abgleichen.")
        return job


def _checked_report(job):
    # Die übernommene Quelle, nicht eine später geänderte Datei, erneut
    # übersetzen. preview prüft mit dem V1-Decoder auch die Befehlsfolge.
    report = preview(job.source)
    if canonical_json(report["target"]) != job.target:
        raise ValueError("V1-Ziel passt nicht zur übernommenen Zuordnung. Erneut prüfen.")
    return report


def _export_target(station, arg):
    installation, _, directory = arg.partition(" ")
    job = station.select(installation)
    if not directory or directory != directory.strip() or not directory.isprintable():
        raise ValueError("Zielordner ohne führende oder abschließende Leerzeichen angeben.")
    report = _checked_report(job)
    result = _status(job) + "\n" + format_report(report)
    try:
        _export_new(Path(directory), _FILENAME, job.target)
    except OSError as exc:
        raise ValueError("Lokaler Export fehlgeschlagen. Zielordner prüfen.") from exc
    return result


def _status(job):
    if not job:
        return "STOP · Kein Projekt im RAM."
    return (f"STOP · RAM-Stand {job.installation}\n"
            f"Zuordnungsdatei SHA-256: {hashlib.sha256(job.source).hexdigest()}\n"
            f"Runner-Ziel SHA-256: {hashlib.sha256(job.target).hexdigest()}")


def _compare_dp(job, path):
    if not job:
        raise ValueError("Noch kein Projekt im RAM.")
    if not path or path != path.strip() or not path.isprintable():
        raise ValueError("dp-vergleichen PFAD zur lokalen Runner-Meldung")
    target = _checked_report(job)["target"]
    expected = hashlib.sha256(job.target).hexdigest()
    status = _status(job)
    # Erst nach der Übersetzung lesen. Keine Meldung oder Freigabe zwischenspeichern.
    report = read_hardware_report(Path(path))
    if "target_sha256" not in report:
        raise ValueError("Kein aktueller V1-Zielstand gemeldet. Vergleich nicht bestätigt.")
    stamp = datetime.fromtimestamp(report["timestamp"], timezone.utc).isoformat(timespec="milliseconds")
    ordered = [row["address"] for row in report["stations"]] == target["addresses"]
    digest = report["target_sha256"] == expected
    return "\n".join((
        status,
        f"DP-Meldung (UTC): {stamp.removesuffix('+00:00')}Z · Alter beim Lesen: {report['age_ms']} ms",
        "Sollausgänge laut Meldung freigegeben: " + ("ja" if report["active"] else "nein"),
        "Stationsfolge: " + ("gleich" if ordered else "abweichend"),
        "Zielprüfsumme: " + ("gleich" if digest else "abweichend"),
        "V1-Ziel: " + ("gleich" if ordered and digest else "abweichend"),
        "Momentaufnahme · kein RUN- oder Abschaltnachweis, keine Gerätefreigabe.",
    ))


def _comparison(source, target):
    return ("Zuordnungsdatei: " + ("gleich" if source else "abweichend") +
            "\nRunner-Ziel: " + ("gleich" if target else "abweichend"))


def _command(station, line):
    command, _, arg = line.partition(" ")
    if command == "uebernehmen":
        return "Übernommen · " + _status(station.install(arg))
    if command == "exportieren":
        return _export_target(station, arg)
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
    if command == "dp-vergleichen":
        return _compare_dp(station.installed, arg)
    if command == "original-vergleichen":
        job = station.installed
        if not job:
            raise ValueError("Noch kein Projekt im RAM.")
        try:
            files = shlex.split(arg)
        except ValueError:
            raise ValueError("Ungültige Pfadangabe für den Originalvergleich.") from None
        if len(files) != 4 or not all(files):
            raise ValueError("original-vergleichen PROJEKT SOLL_SHA256 FESTPLAN LINKS")
        result = compare_original(job.source, *files, installed_target=job.target)
        return _status(job) + "\n" + result.describe()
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
    """Lokale Prozesseingabe; nur ein expliziter Export schreibt eine Datei."""
    station = Station()
    exit_code = 0
    print("DP-Projektkonsole · STOP · Flüchtiger RAM-Stand, kein Bus, kein Start.\n"
          "pruefen PFAD | uebernehmen CODE | vergleichen PFAD | stand | stop | ende\n"
          "original-vergleichen PROJEKT SOLL_SHA256 FESTPLAN LINKS | dp-vergleichen PFAD\n"
          f"exportieren STAND ORDNER · nur neue {_FILENAME}, bei fehlender Bestätigung Ziel prüfen.",
          file=writer, flush=True)
    while True:
        line = reader.readline(4097)
        if len(line) > 4096:
            # Niemals den Rest einer zu langen Zeile als nächsten Befehl verarbeiten.
            print("Befehl zu lang. Sitzung beendet.", file=writer, flush=True)
            return 1
        if not line or line.rstrip("\r\n") == "ende":
            return exit_code
        if not line.endswith("\n"):
            print("Unvollständiger Befehl. Sitzung beendet.", file=writer, flush=True)
            return 1
        line = line.removesuffix("\n").removesuffix("\r")
        exporting = line.partition(" ")[0] == "exportieren"
        try:
            result = _command(station, line)
        except ExportUnconfirmed as exc:
            _write(writer, f"Export nicht bestätigt: {exc} Sitzung beendet.")
            return 130 if isinstance(exc.__cause__, KeyboardInterrupt) else 1
        except OSError:
            result = ("Abgelehnt: Datei des Originalvergleichs nicht lesbar."
                      if line.startswith("original-vergleichen ") else "Abgelehnt: Lokale Zuordnungsdatei nicht lesbar.")
        except ValueError as exc:
            # Keine Steuerzeichen aus Dateiinhalten an die Konsole reichen.
            message = "".join(c if c.isprintable() else "?" for c in str(exc)[:400])
            result = f"Abgelehnt: {message}"
        else:
            _write(writer, result)
            if exporting:
                _write(writer, f"{_FILENAME} neu angelegt. Kein Start, keine Gerätefreigabe.")
            continue
        if exporting:
            exit_code = 1
        _write(writer, result)


def main():
    if len(sys.argv) != 1:
        print("Aufruf: python3 -B runner_service.py", file=sys.stderr)
        return 2
    try:
        return serve(sys.stdin, sys.stdout)
    except (KeyboardInterrupt, OSError, ValueError) as exc:
        print("Sitzung abgebrochen. Bei Export kann die Datei bereits vorliegen. Ziel prüfen.",
              file=sys.stderr)
        return 130 if isinstance(exc, KeyboardInterrupt) else 1


if __name__ == "__main__":
    sys.exit(main())
