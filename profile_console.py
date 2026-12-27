"""Mischprofil im lokalen RAM. Keine Geräte, kein Start, ein Befehlsleser."""

from hashlib import sha256
import json
from pathlib import Path

from dp_profile import MAX_BYTES, check
from project_store import parse_project_json
from project_versions import read_regular_file
from runner_service import Station
from runtime import ScanError


class ProfileStation(Station):
    @staticmethod
    def _read(path):
        raw = read_regular_file(path, MAX_BYTES)
        # Erst das gesamte Profil und sein Nullbild prüfen; als Ziel zählt
        # das vollständige Dokument einschließlich Reihenfolge und ST-Text.
        preview = check(raw, [])
        return raw, {"target": parse_project_json(raw.decode("utf-8")), "preview": preview}

    def select(self, installation):
        if self._offer is not None:
            self.stop()
            raise ValueError("Offene Übernahme verworfen. RAM-Stand erneut abgleichen.")
        self.stop()
        job = self.installed
        if not job or job.installation != installation:
            raise ValueError("RAM-Stand fehlt oder wurde ersetzt. Mit stand erneut abgleichen.")
        return job


def _comparison(source, target):
    return ("Dateibytes: " + ("gleich" if source else "abweichend") +
            "\nPlan und ST: " + ("gleich" if target else "abweichend"))


def _status(job, *, details=False):
    if not job:
        return "STOP · Kein Mischprofil im RAM."
    source, target = sha256(job.source).hexdigest(), sha256(job.target).hexdigest()
    text = (f"STOP · RAM-Stand {job.installation}\n"
            f"Datei SHA-256: {source}\nPlan und ST SHA-256: {target}")
    if details:
        text += "\n" + _describe({"target": json.loads(job.target), "preview": check(job.source, [])})
        text += f"\nSENTINEL-MISCHSTAND 1 {job.installation} {source} {target}"
    return text


def _describe(report):
    # Steuerzeichen und bidirektionale Formatzeichen aus fremdem ST nicht
    # vom Terminal ausführen bzw. zur Umordnung der Bestätigung verwenden.
    program = json.dumps(report["target"]["program"], ensure_ascii=True)
    return report["preview"] + "\nST (JSON): " + program


def _command(station, line, rust_backend=None):
    command, _, arg = line.partition(" ")
    if command == "uebernehmen":
        return _status(station.install(arg))
    station.stop()
    if command == "pruefen" and arg:
        proposal = station.prepare(Path(arg))
        replacement = "Kein Mischprofil im RAM."
        if proposal["replaces"]:
            replacement = (f'Ersetzt RAM-Stand {proposal["replaces"]} nur bei Bestätigung.\n'
                           + _comparison(*proposal["comparison"]))
        return (f'{_describe(proposal["report"])}\nDatei SHA-256: {proposal["sha256"]}\n'
                f'{replacement}\nNach Abgleich: uebernehmen {proposal["confirmation"]}')
    if command == "vergleichen" and arg:
        return _comparison(*station.compare(Path(arg)))
    if command == "probe":
        identity, _, samples = arg.partition(" ")
        job = station.select(identity)
        inputs = samples.split()
        if not inputs:
            raise ValueError("Probe benötigt für jede Station explizite Eingangsbytes.")
        return _status(job) + "\n" + check(job.source, inputs, rust_backend=rust_backend)
    if line in ("stand", "stop"):
        return _status(station.installed, details=line == "stand")
    raise ValueError("Unbekannter Befehl oder fehlendes Argument.")


def select_profile(reader, writer, *, allow_shadow=False, rust_backend=None):
    """Liefert höchstens einmal einen Stand für den getrennten Bestätigungsdialog."""
    station = ProfileStation()
    print("Mischprofil · STOP · Nur RAM, keine automatische Übertragung.\n"
          "pruefen PFAD | uebernehmen CODE | vergleichen PFAD | stand | stop | probe ID S…:HEX … | ende",
          file=writer, flush=True)
    if allow_shadow:
        print("nulllauf ID → getrennter einmaliger Startdialog, danach Sitzungsende.", file=writer, flush=True)
    while True:
        line = reader.readline(4097)
        if not line:
            return None
        if len(line) > 4096 or not line.endswith("\n"):
            raise ValueError("Befehl zu lang oder unvollständig. Sitzung beendet.")
        line = line.removesuffix("\n").removesuffix("\r")
        if line == "ende":
            return None
        try:
            if allow_shadow and line.startswith("nulllauf "):
                return station.select(line.partition(" ")[2])
            message = _command(station, line, rust_backend)
        except OSError:
            message = "Abgelehnt: Lokale Profildatei nicht lesbar."
        except (ValueError, ScanError) as exc:
            message = "Abgelehnt: " + "".join(c if c.isprintable() else "?" for c in str(exc)[:400])
        print(message, file=writer, flush=True)
