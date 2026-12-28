"""Mischprofil im lokalen RAM. Keine Geräte, kein Start, ein Befehlsleser."""

from dataclasses import dataclass
from hashlib import sha256
import json
from pathlib import Path
import secrets

from dp_profile import MAX_BYTES, ProfileScan, check
import profile_map
from project_store import MAX_FILE_BYTES, parse_project_json
from project_versions import _directory, read_regular_file
from runner_service import Station, _write, canonical_json
from runtime import ScanError


@dataclass(frozen=True, repr=False)
class _Package:
    project: bytes
    channels: bytes
    profile: bytes
    report: str
    review: str

    @classmethod
    def checked(cls, project, channels, profile):
        expected, report, review = profile_map.preview(project, channels)
        if expected != profile:
            raise ValueError("Mischprofil ist nicht der bytegleiche Export dieses Projekts und Kanalplans.")
        # Anders als der generierte Zieltext kann das Original beliebige
        # Kommentare enthalten. Auch Zeilenumbrüche nur als JSON anzeigen.
        original = parse_project_json(project.decode("utf-8"))["program"]
        report = "V2-Quelltext (JSON): " + json.dumps(original, ensure_ascii=True) + "\n" + report
        return cls(project, channels, profile, report, review)


def _read_package(directory):
    # Derselbe geöffnete Ordner für alle drei regulären Endpunkte.
    with _directory(directory) as fd:
        project = read_regular_file("projekt.json", MAX_FILE_BYTES, directory=fd)
        channels = read_regular_file("mischprofil.kanaele.json", MAX_BYTES, directory=fd)
        profile = read_regular_file("mischprofil.shadow.json", MAX_BYTES, directory=fd)
    return project, channels, profile


@dataclass(frozen=True, repr=False)
class _PackageOffer:
    confirmation: str
    directory: Path
    package: _Package


@dataclass(frozen=True, repr=False)
class _PackageJob:
    installation: str
    package: _Package

    # Wie bei der Einzeldatei sind source die tatsächlichen Profilbytes und
    # target das kanonische Dokument. Beim geprüften Export sind sie identisch.
    @property
    def source(self):
        return self.package.profile

    @property
    def target(self):
        return self.package.profile

    def verify(self):
        # Keine Pfade nach der Übernahme: auch vor Ausgabe der Paketzeile
        # nur den unveränderlichen RAM-Stand erneut übersetzen.
        p = self.package
        if _Package.checked(p.project, p.channels, p.profile) != p:
            raise ValueError("RAM-Paket nicht bestätigt. Neu prüfen und übernehmen.")

    def comparison_line(self):
        self.verify()
        p = self.package
        hashes = " ".join(sha256(raw).hexdigest() for raw in (p.project, p.channels, p.profile))
        line = f"SENTINEL-MISCHPAKET 1 {self.installation} {hashes}"
        return f"{line} {sha256(line.encode('ascii')).hexdigest()}"


class ProfileStation(Station):
    @staticmethod
    def _read(path):
        raw = read_regular_file(path, MAX_BYTES)
        # Erst das gesamte Profil und sein Nullbild prüfen; als Ziel zählt
        # das vollständige Dokument einschließlich Reihenfolge und ST-Text.
        preview = check(raw, [])
        return raw, {"target": parse_project_json(raw.decode("utf-8")), "preview": preview}

    def prepare_package(self, directory):
        self.stop()
        directory = Path(directory).absolute()
        package = _Package.checked(*_read_package(directory))
        self._offer = _PackageOffer(secrets.token_hex(8), directory, package)
        return self._offer

    def _recheck(self, offer):
        if not isinstance(offer, _PackageOffer):
            return super()._recheck(offer)
        package = _Package.checked(*_read_package(offer.directory))
        if package != offer.package:
            raise ValueError("Paket oder Prüfergebnis geändert. Erneut prüfen.")
        return _PackageJob(secrets.token_hex(16), package)

    def compare_package(self, directory):
        self.stop()
        job = self.installed
        if not isinstance(job, _PackageJob):
            raise ValueError("Kein vollständiges Paket im RAM. Einzelprofile enthalten keine Quellen.")
        project, channels, profile = _read_package(directory)
        expected, _, _ = profile_map.preview(project, channels)
        if expected != profile:
            # Eine abweichende, aber gültige Einzeldatei nur diagnostizieren.
            # Kein Angebot und nie ein positives Gesamturteil für dieses Paket.
            check(profile, [])
            target = canonical_json(parse_project_json(profile.decode("utf-8")))
            details = _package_comparison(job, project, channels, profile, target).replace("\n", " · ")
            raise ValueError(f"Paket nicht übernehmbar: Profil weicht vom Export ab. {details}")
        return _package_comparison(job, project, channels, profile, expected)

    def select(self, installation):
        job = super().select(installation)
        if isinstance(job, _PackageJob):
            job.verify()
        return job


def _comparison(source, target, *, label="Dateibytes"):
    return (label + ": " + ("gleich" if source else "abweichend") +
            "\nPlan und ST: " + ("gleich" if target else "abweichend"))


def _package_comparison(job, project, channels, profile, target):
    comparison = _comparison(job.source == profile, job.target == target, label="Profilbytes")
    if not isinstance(job, _PackageJob):
        return "Bisher nur Einzelprofil, kein Quellenvergleich möglich.\n" + comparison
    source = "gleich" if job.package.project == project else "abweichend"
    mapping = "gleich" if job.package.channels == channels else "abweichend"
    return (f"Vergleich mit RAM-Stand {job.installation}\nV2-Projektbytes: {source}\n"
            f"Kanaldateibytes: {mapping}\n{comparison}")


def _status(job, *, details=False):
    if not job:
        return "STOP · Kein Mischprofil im RAM."
    source, target = sha256(job.source).hexdigest(), sha256(job.target).hexdigest()
    text = (f"STOP · RAM-Stand {job.installation}\n"
            f"Datei SHA-256: {source}\nPlan und ST SHA-256: {target}")
    if isinstance(job, _PackageJob):
        text += f"\nV2-Paket · Prüfsumme für Export: {job.package.review}"
    if details:
        if isinstance(job, _PackageJob):
            text += "\nÜbernommene Vorschau:\n" + job.package.report
            text += "\nKopierzeile für den V2-Paketvergleich:\n" + job.comparison_line()
            text += "\nKopierzeile nur für Zielprofil, kein Vergleich von V2-Projekt und Kanaldatei."
        else:
            text += "\n" + _describe({"target": json.loads(job.target), "preview": check(job.source, [])})
        text += f"\nSENTINEL-MISCHSTAND 1 {job.installation} {source} {target}"
    return text


def _describe(report):
    # Steuerzeichen und bidirektionale Formatzeichen aus fremdem ST nicht
    # vom Terminal ausführen bzw. zur Umordnung der Bestätigung verwenden.
    program = json.dumps(report["target"]["program"], ensure_ascii=True)
    return report["preview"] + "\nST (JSON): " + program


def _graph_file(fd, name, limit):
    try:
        return read_regular_file(name, limit, directory=fd)
    except OSError:
        raise ValueError(f"{name} nicht lesbar.") from None
    except ValueError as exc:
        raise ValueError(f"{name}: {exc}") from exc


def _graph_line(language, job, project, channels, raw):
    # Die ersten drei Hashes gehören zur neuen Übersetzung, nur die
    # letzten beiden zum installierten Stand. Keine Grafik im RAM nötig.
    hashes = " ".join(sha256(data).hexdigest() for data in (project, channels, raw, job.source, job.target))
    line = f"SENTINEL-GRAFIKZIEL 1 {language} {job.installation} {hashes}"
    return f"{line} {sha256(line.encode('ascii')).hexdigest()}"


def _compare_graph(station, command, arg, rust_backend):
    installation, _, directory = arg.partition(" ")
    job = station.select(installation)
    if not directory or directory != directory.strip() or not directory.isprintable():
        raise ValueError("Quellordner ohne führende oder abschließende Leerzeichen angeben.")
    language, stem, preview = {
        "kop-vergleichen": ("KOP", "kontaktplan", profile_map.preview_kop),
        "fup-vergleichen": ("FUP", "funktionsplan", profile_map.preview_fup),
    }[command]
    # Das tatsächliche RAM-Profil neu dekodieren, nicht seine frühere Datei.
    installed = ProfileScan(job.source).document()
    if canonical_json(installed) != job.target:
        raise ValueError("RAM-Ziel passt nicht zum übernommenen Profil. Vergleich abgebrochen.")
    try:
        with _directory(Path(directory)) as fd:
            project = _graph_file(fd, stem + ".json", MAX_FILE_BYTES)
            channels = _graph_file(fd, stem + ".kanaele.json", MAX_BYTES)
    except OSError:
        raise ValueError("Quellordner nicht lesbar oder nicht korrekt geschlossen.") from None
    raw, report, review = preview(project, channels, rust_backend=rust_backend)
    target = json.loads(raw)
    if station.installed is not job:
        raise ValueError("RAM-Stand während des Vergleichs ersetzt. Erneut abgleichen.")
    # Die vollständige Signalbildprüfung betrifft nur die Übersetzung.
    # Auch ein anderer Graph kann denselben ST-Text ergeben.
    different = [name for key, name in (("master", "Master"), ("stations", "Stationsfolge oder Typen"),
                                        ("program", "ST-Text")) if target[key] != installed[key]]
    verdict = _comparison(raw == job.source, raw == job.target, label="Profilbytes")
    if different:
        verdict += "\nAbweichung: " + ", ".join(different)
    message = ("Nur Zielvergleich · keine Aussage zur Herkunft, keine Übernahme oder Freigabe.\n"
               f"{_status(job)}\n{verdict}\n"
               "Signalbildprüfung nur für die neue Übersetzung, nicht für den RAM-Stand:\n"
               f"{report}\nPrüfsumme für Export: {review}\n"
               f"Ende Zielvergleich · RAM-Stand {job.installation}")
    return message, _graph_line(language, job, project, channels, raw)


def _command(station, line, rust_backend=None, *, copies=None):
    command, _, arg = line.partition(" ")
    if command == "uebernehmen":
        return _status(station.install(arg))
    if command in ("kop-vergleichen", "fup-vergleichen"):
        message, copy = _compare_graph(station, command, arg, rust_backend)
        if copies is not None:
            copies.append(copy)
        return message
    station.stop()
    if command == "paket-pruefen" and arg:
        offer = station.prepare_package(arg)
        job = station.installed
        replacement = "Kein Mischprofil im RAM."
        if job:
            p = offer.package
            replacement = (f"Ersetzt RAM-Stand {job.installation} nur bei Bestätigung.\n"
                           + _package_comparison(job, p.project, p.channels, p.profile, p.profile))
        return (f"{offer.package.report}\nPrüfsumme für Export: {offer.package.review}\n"
                f"{replacement}\nNach Abgleich: uebernehmen {offer.confirmation}")
    if command == "paket-vergleichen" and arg:
        return station.compare_package(Path(arg))
    if command == "pruefen" and arg:
        proposal = station.prepare(Path(arg))
        replacement = "Kein Mischprofil im RAM."
        if proposal["replaces"]:
            replacement = (f'Ersetzt RAM-Stand {proposal["replaces"]} nur bei Bestätigung.\n'
                           + _comparison(*proposal["comparison"]))
            if isinstance(station.installed, _PackageJob):
                replacement += "\nAchtung: Einzelprofil ersetzt das Paket ohne Quellprojekt und Kanaldatei."
        return (f'{_describe(proposal["report"])}\nDatei SHA-256: {proposal["sha256"]}\n'
                f'{replacement}\nNach Abgleich: uebernehmen {proposal["confirmation"]}')
    if command == "vergleichen" and arg:
        note = "Nur Zielprofil, kein Quellenvergleich.\n" if isinstance(station.installed, _PackageJob) else ""
        return note + _comparison(*station.compare(Path(arg)))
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
    if reader is None or writer is None:
        raise OSError("Konsoleneingabe oder -ausgabe fehlt.")
    _write(writer, "Mischprofil · STOP · Nur RAM, keine automatische Übertragung.\n"
           "paket-pruefen ORDNER | paket-vergleichen ORDNER\n"
           "kop-vergleichen ID ORDNER | fup-vergleichen ID ORDNER\n"
           "pruefen PFAD | uebernehmen CODE | vergleichen PFAD | stand | stop | probe ID S…:HEX … | ende")
    if allow_shadow:
        _write(writer, "nulllauf ID → getrennter einmaliger Startdialog, danach Sitzungsende.")
    while True:
        line = reader.readline(4097)
        if not line:
            return None
        if len(line) > 4096 or not line.endswith("\n"):
            raise ValueError("Befehl zu lang oder unvollständig. Sitzung beendet.")
        line = line.removesuffix("\n").removesuffix("\r")
        if line == "ende":
            return None
        copies = []
        try:
            if allow_shadow and line.startswith("nulllauf "):
                return station.select(line.partition(" ")[2])
            message = _command(station, line, rust_backend, copies=copies)
        except OSError:
            message = "Abgelehnt: Lokale Profildatei oder Paket nicht lesbar."
        except (ValueError, ScanError) as exc:
            message = "Abgelehnt: " + "".join(c if c.isprintable() else "?" for c in str(exc)[:400])
        _write(writer, message)
        # Erst nach vollständigem Schreiben und Flush des Berichts.
        for copy in copies:
            _write(writer, "Kopierzeile für das Engineering · kein Live-Stand:\n" + copy)
