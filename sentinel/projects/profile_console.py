"""Mischprofil im lokalen RAM. Keine Geräte, ein Befehlsleser."""

from dataclasses import dataclass, replace
from hashlib import sha256
import json
from pathlib import Path
import secrets
from typing import Optional

from dp_profile import MAX_BYTES, ProfileScan, check, simulate
import profile_map
from sentinel.projects.project_store import MAX_FILE_BYTES, parse_project_json
from sentinel.projects.revision_run import check_revision_hash, valid_revision
from project_versions import (ExportUnconfirmed, PackageRevision, _directory, _export_new,
                              graph_package_files, read_regular_file)
from runner_service import Station, _write, canonical_json
from runtime import ScanError


_PACKAGE_COMMANDS = {
    "paket-pruefen": "V2", "paket-vergleichen": "V2",
    "kop-paket-pruefen": "KOP", "kop-paket-vergleichen": "KOP",
    "fup-paket-pruefen": "FUP", "fup-paket-vergleichen": "FUP",
}


_TRANSFER_COMMANDS = {"v2-empfangen": "V2", "kop-empfangen": "KOP", "fup-empfangen": "FUP"}
_REVISION_COMMANDS = {
    f"{language.lower()}-revision-{action}": language
    for language in ("V2", "KOP", "FUP") for action in ("pruefen", "vergleichen")
}


def _preview(language, project, channels, rust_backend):
    if language == "V2":
        return profile_map.preview(project, channels)
    translate = {"KOP": profile_map.preview_kop, "FUP": profile_map.preview_fup}[language]
    return translate(project, channels, rust_backend=rust_backend)


def _graph_directory(directory):
    if not directory or directory != directory.strip() or not directory.isprintable():
        raise ValueError("Quellordner ohne führende oder abschließende Leerzeichen angeben.")
    return Path(directory)


def _read_graph(directory, language, *, package=False, compare=None):
    names = graph_package_files(language)
    if not package:
        names = names[:2]
    files = []
    try:
        with _directory(directory) as fd:
            for name, limit in names:
                files.append(_graph_file(fd, name, limit))
    except OSError:
        raise ValueError("Quellordner nicht lesbar oder nicht korrekt geschlossen.") from None
    except ValueError as exc:
        if compare is None:
            raise
        # Nur die bis zum Lesefehler geprüften Bytes zuordnen. Kein
        # Übersetzungsurteil und kein erneutes Öffnen über den Pfad.
        details = _package_files(compare, *files).replace("\n", " · ")
        raise ValueError(f"{exc} Ziel nicht geprüft. {details}") from exc
    return tuple(files)


@dataclass(frozen=True, repr=False)
class _Package:
    project: bytes
    channels: bytes
    profile: bytes
    report: str
    review: str
    language: str
    revision: Optional[PackageRevision] = None

    @classmethod
    def from_revision(cls, revision, language, rust_backend):
        digest, files = revision.unpack(language)
        # Die Archivprüfung übersetzt statisch. Zusätzlich dieselbe vollständige
        # Signalbildprüfung wie beim gleichsprachigen Paketordner ausführen.
        package = cls.checked(*files, language, rust_backend)
        label = "Mischpaket" if language == "V2" else f"{language}-Mischpaket"
        header = (f"{language}-Mischpaket · Revision {revision.number:04d} · nur diese Datei geprüft.\n"
                  f"Revisionsdatei SHA-256: {sha256(revision.raw).hexdigest()}\n"
                  f"{label} SHA-256: {digest}\n")
        return replace(package, report=header + package.report, revision=revision)

    @classmethod
    def checked(cls, project, channels, profile, language, rust_backend):
        expected, report, review = _preview(language, project, channels, rust_backend)
        if expected != profile:
            raise ValueError("Mischprofil ist nicht der bytegleiche Export dieses Projekts und Kanalplans.")
        if language == "V2":
            # Kommentare und Zeilenumbrüche nur als JSON anzeigen.
            original = parse_project_json(project.decode("utf-8"))["program"]
            report = "V2-Quelltext (JSON): " + json.dumps(original, ensure_ascii=True) + "\n" + report
        else:
            report = f"{language}-Paket · Grafik und Kanaldatei als Quellen, nur das ST-Profil als Ziel.\n" + report
        return cls(project, channels, profile, report, review, language)


def _read_package(directory, language, *, compare=None):
    if language != "V2":
        return _read_graph(directory, language, package=True, compare=compare)
    # Derselbe geöffnete Ordner für alle drei regulären Endpunkte.
    with _directory(directory) as fd:
        project = read_regular_file("projekt.json", MAX_FILE_BYTES, directory=fd)
        channels = read_regular_file("mischprofil.kanaele.json", MAX_BYTES, directory=fd)
        profile = read_regular_file("mischprofil.shadow.json", MAX_BYTES, directory=fd)
    return project, channels, profile


@dataclass(frozen=True, repr=False)
class _PackageOffer:
    confirmation: str
    path: Path
    package: _Package
    rust_backend: object
    expected_sha256: Optional[str] = None
    via_channel: bool = False


@dataclass(frozen=True, repr=False)
class _PackageJob:
    installation: str
    package: _Package
    rust_backend: object
    received_sha256: Optional[str] = None
    _graph_binding: Optional[tuple] = None

    def graph_parts(self):
        # Nur Referenzen auf die unveränderlichen Bestandteile des bei der
        # Übernahme vollständig geprüften Pakets. Keine zweite Dateikopie.
        p = self.package
        rev = p.revision
        return (self.installation, p, p.language, p.project, p.channels, p.profile, p.review, p.report,
                rev, rev.number if rev else None, rev.raw if rev else None, self.rust_backend, self.received_sha256)

    def check_graph_binding(self):
        parts = self.graph_parts()
        saved = self._graph_binding
        if (saved is None or len(saved) != len(parts)
                or any(old is not current for old, current in zip(saved, parts))):
            raise ValueError("RAM-Paket nicht bestätigt. Neu prüfen und übernehmen.")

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
        checked = (_Package.from_revision(p.revision, p.language, self.rust_backend) if p.revision is not None else
                   _Package.checked(p.project, p.channels, p.profile, p.language, self.rust_backend))
        if checked != p:
            raise ValueError("RAM-Paket nicht bestätigt. Neu prüfen und übernehmen.")

    def comparison_line(self):
        if self.package.language != "V2":
            raise ValueError("Nur V2-Pakete haben eine V2-Paketzeile.")
        return self._line("SENTINEL-MISCHPAKET 1")

    def graph_package_line(self):
        if self.package.language not in ("KOP", "FUP"):
            raise ValueError("Grafikpaket erforderlich.")
        return self._line(f"SENTINEL-GRAFIKPAKET 1 {self.package.language}")

    def _line(self, prefix):
        self.verify()
        p = self.package
        hashes = " ".join(sha256(raw).hexdigest() for raw in (p.project, p.channels, p.profile))
        line = f"{prefix} {self.installation} {hashes}"
        return f"{line} {sha256(line.encode('ascii')).hexdigest()}"


class ProfileStation(Station):
    @staticmethod
    def _read(path):
        raw = read_regular_file(path, MAX_BYTES)
        # Erst das gesamte Profil und sein Nullbild prüfen; als Ziel zählt
        # das vollständige Dokument einschließlich Reihenfolge und ST-Text.
        preview = check(raw, [])
        return raw, {"target": parse_project_json(raw.decode("utf-8")), "preview": preview}

    def prepare_package(self, directory, language="V2", rust_backend=None):
        self.stop()
        directory = Path(directory).absolute()
        package = _Package.checked(*_read_package(directory, language), language, rust_backend)
        self._offer = _PackageOffer(secrets.token_hex(8), directory, package, rust_backend)
        return self._offer

    def prepare_revision(self, path, language="V2", rust_backend=None, *, read=None, expected=None):
        self.stop()
        path = _revision_path(path)
        if expected is not None and not valid_revision(language, expected):
            raise ValueError("V2, KOP oder FUP und Soll-SHA-256 mit 64 kleinen Hexzeichen angeben.")
        revision = PackageRevision.read(path) if read is None else read(path)
        if expected is not None:
            check_revision_hash(revision, expected)
        package = _Package.from_revision(revision, language, rust_backend)
        if read is None and expected is not None:
            _confirm_revision(path, revision)
        self._offer = _PackageOffer(secrets.token_hex(8), path, package, rust_backend, expected, read is not None)
        return self._offer

    def _recheck(self, offer):
        if not isinstance(offer, _PackageOffer):
            return super()._recheck(offer)
        language = offer.package.language
        if offer.package.revision is not None:
            revision = PackageRevision.read(offer.path)
            if offer.expected_sha256 is not None:
                if revision != offer.package.revision:
                    raise ValueError("Paket oder Prüfergebnis geändert. Erneut prüfen.")
                check_revision_hash(revision, offer.expected_sha256)
            package = _Package.from_revision(revision, language, offer.rust_backend)
        else:
            package = _Package.checked(*_read_package(offer.path, language), language, offer.rust_backend)
        if package != offer.package:
            raise ValueError("Paket oder Prüfergebnis geändert. Erneut prüfen.")
        # Der direkte Sollvergleich ist kein Empfang und verleiht kein Sicherungsrecht.
        received = offer.expected_sha256 if offer.via_channel else None
        job = _PackageJob(secrets.token_hex(16), package, offer.rust_backend, received)
        if package.revision is not None:
            _confirm_revision(offer.path, package.revision)
        if language in ("KOP", "FUP"):
            job = replace(job, _graph_binding=job.graph_parts())
        return job

    def compare_package(self, directory, language="V2"):
        self.stop()
        job = self.installed
        if not isinstance(job, _PackageJob):
            raise ValueError("Kein vollständiges Paket im RAM. Einzelprofile enthalten keine Quellen.")
        if job.package.language != language:
            raise ValueError(f"{job.package.language}-Paket im RAM, kein {language}-Paket.")
        job.verify()
        project, channels, profile = _read_package(directory, language, compare=job)
        try:
            expected, _, _ = _preview(language, project, channels, job.rust_backend)
        except (ValueError, ScanError) as exc:
            if language == "V2":
                raise
            details = _package_files(job, project, channels, profile).replace("\n", " · ")
            raise ValueError(f"Paket nicht übernehmbar: Übersetzung nicht bestätigt. {details} · {exc}") from exc
        if self.installed is not job:
            raise ValueError("RAM-Stand während des Vergleichs ersetzt. Erneut abgleichen.")
        if expected != profile:
            if language != "V2":
                details = _package_files(job, project, channels, profile).replace("\n", " · ")
                result = "gleich" if expected == job.target else "abweichend"
                raise ValueError(f"Paket nicht übernehmbar: Profil weicht vom Export ab. {details} · "
                                 f"Neu übersetztes Ziel gegen RAM: {result}")
            # Eine abweichende, aber gültige Einzeldatei nur diagnostizieren.
            # Kein Angebot und nie ein positives Gesamturteil für dieses Paket.
            check(profile, [])
            target = canonical_json(parse_project_json(profile.decode("utf-8")))
            details = _package_comparison(job, project, channels, profile, target, language).replace("\n", " · ")
            raise ValueError(f"Paket nicht übernehmbar: Profil weicht vom Export ab. {details}")
        return _package_comparison(job, project, channels, profile, expected, language)

    def signal_probe(self, installation, language, signals):
        if language == "V2":
            job = self.select(installation, require_v2=True)
        else:
            # Nur die Einzelprobe, niemals eine Freigabe oder Rückgabe des Jobs.
            # select() prüft für den Busstart weiterhin sämtliche Masken.
            job = super().select(installation)
            if (language not in ("KOP", "FUP") or not isinstance(job, _PackageJob)
                    or job.package.language != language):
                raise ValueError(f"Signalprobe benötigt ein vollständiges {language}-Paket im RAM.")
            job.check_graph_binding()
        if not signals:
            raise ValueError("Eingangssymbole oder - für alle Eingänge 0 angeben.")
        active = [] if signals == "-" else signals.split(" ")
        p = job.package
        report = profile_map.probe_package(p.project, p.channels, job.target, p.review, active,
                                           rust_backend=job.rust_backend, language=language)
        result = _status(job) + "\n" + report
        if language != "V2":
            job.check_graph_binding()
        if self.installed is not job:
            raise ValueError("RAM-Stand während der Signalprobe ersetzt. Erneut abgleichen.")
        return result

    def simulate(self, installation, sequence, rust_backend):
        job = super().select(installation)
        report = simulate(job.source, job.target, sequence, verify=lambda: self._verify(job),
                          rust_backend=rust_backend)
        if self.installed is not job:
            raise ValueError("RAM-Stand während der Simulation ersetzt. Erneut abgleichen.")
        return _status(job) + "\n" + report

    def select(self, installation, *, require_v2=False):
        job = super().select(installation)
        if require_v2 and (not isinstance(job, _PackageJob) or job.package.language != "V2"):
            raise ValueError("Signalprobe benötigt ein vollständiges V2-Paket im RAM.")
        self._verify(job)
        return job

    def _verify(self, job):
        if isinstance(job, _PackageJob):
            job.verify()
        if self.installed is not job:
            raise ValueError("RAM-Stand während der Prüfung ersetzt. Erneut abgleichen.")


def _comparison(source, target, *, label="Dateibytes"):
    return (label + ": " + ("gleich" if source else "abweichend") +
            "\nPlan und ST: " + ("gleich" if target else "abweichend"))


def _package_files(job, project=None, channels=None, profile=None):
    def label(data, original):
        if data is None:
            return "nicht geprüft"
        return "gleich" if data == original else "abweichend"

    p = job.package
    return (f"Vergleich mit RAM-Stand {job.installation}\n"
            f"{p.language}-Projektbytes: {label(project, p.project)}\n"
            f"Kanaldateibytes: {label(channels, p.channels)}\n"
            f"Profilbytes: {label(profile, p.profile)}")


def _package_comparison(job, project, channels, profile, target, language):
    if isinstance(job, _PackageJob) and job.package.language == language:
        plan = "gleich" if job.target == target else "abweichend"
        return _package_files(job, project, channels, profile) + "\nPlan und ST: " + plan
    comparison = _comparison(job.source == profile, job.target == target, label="Profilbytes")
    if not isinstance(job, _PackageJob):
        return "Bisher nur Einzelprofil, kein Quellenvergleich möglich.\n" + comparison
    return (f"Achtung: {language}-Paket ersetzt {job.package.language}-Paket. "
            "Nur Zielvergleich, kein Quellenvergleich.\n" + comparison)


def _status(job, *, details=False, copies=None):
    if not job:
        return "STOP · Kein Mischprofil im RAM."
    source, target = sha256(job.source).hexdigest(), sha256(job.target).hexdigest()
    text = (f"STOP · RAM-Stand {job.installation}\n"
            f"Datei SHA-256: {source}\nPlan und ST SHA-256: {target}")
    if isinstance(job, _PackageJob):
        label = "V2-Paket" if job.package.language == "V2" else job.package.language + "-RAM-Paket"
        if job.package.revision is not None:
            label += f" · Revision {job.package.revision.number:04d}"
        text += f"\n{label} · Prüfsumme für Export: {job.package.review}"
    if details:
        stand = f"SENTINEL-MISCHSTAND 1 {job.installation} {source} {target}"
        if isinstance(job, _PackageJob):
            text += "\nÜbernommene Vorschau:\n" + job.package.report
            if job.package.language == "V2":
                text += "\nKopierzeile für den V2-Paketvergleich:\n" + job.comparison_line()
            else:
                copy = ("Kopierzeile für den Grafikpaketvergleich · kein Live-Stand:\n" +
                        job.graph_package_line() + "\n\nNächste Zeile: nur Zielprofil, kein Quellenvergleich.\n" + stand)
                if copies is not None:
                    copies.append(copy)
                    return text
                return text + "\n" + copy
            text += f"\nKopierzeile nur für Zielprofil, kein Vergleich von {job.package.language}-Projekt und Kanaldatei."
        else:
            text += "\n" + _describe({"target": json.loads(job.target), "preview": check(job.source, [])})
        text += "\n" + stand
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
    directory = _graph_directory(directory)
    language = command.partition("-")[0].upper()
    # Das tatsächliche RAM-Profil neu dekodieren, nicht seine frühere Datei.
    installed = ProfileScan(job.source).document()
    if canonical_json(installed) != job.target:
        raise ValueError("RAM-Ziel passt nicht zum übernommenen Profil. Vergleich abgebrochen.")
    project, channels = _read_graph(directory, language)
    raw, report, review = _preview(language, project, channels, rust_backend)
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
    origin = "Neue Übersetzung · " if isinstance(job, _PackageJob) and job.package.language != "V2" else ""
    message = ("Nur Zielvergleich · keine Aussage zur Herkunft, keine Übernahme oder Freigabe.\n"
               f"{_status(job)}\n{verdict}\n"
               "Signalbildprüfung nur für die neue Übersetzung, nicht für den RAM-Stand:\n"
               f"{report}\n{origin}Prüfsumme für Export: {review}\n"
               f"Ende Zielvergleich · RAM-Stand {job.installation}")
    return message, _graph_line(language, job, project, channels, raw)


def _revision_path(value):
    name = str(value)
    if (not name or name != name.strip() or not name.isprintable()
            or name.rpartition("/")[2] != Path(name).name):
        raise ValueError("Revisionsdatei ohne führende oder abschließende Leerzeichen angeben.")
    return Path(name).absolute()


def _confirm_revision(path, revision):
    # Nach der Neuübersetzung nochmals die exakten Transportbytes abgleichen.
    # Das sperrt die Datei nicht gegen spätere Änderungen.
    if PackageRevision.read(path) != revision:
        raise ValueError("Revisionsdatei während der Prüfung geändert. Erneut prüfen.")


def _revision_comparison(job, package):
    if job.package.revision is None:
        return "Revisionsbytes: nicht vergleichbar (Ordnerübernahme)."
    same = job.package.revision == package.revision
    return "Revisionsbytes: " + ("gleich" if same else "abweichend")


def _compare_revision(station, arg, language, rust_backend):
    installation, _, path = arg.partition(" ")
    job = station.select(installation)
    if not isinstance(job, _PackageJob) or job.package.language != language:
        raise ValueError(f"Vollständiges {language}-Paket im RAM erforderlich.")
    path = _revision_path(path)
    package = _Package.from_revision(PackageRevision.read(path), language, rust_backend)
    _confirm_revision(path, package.revision)
    if station.installed is not job:
        raise ValueError("RAM-Stand während des Vergleichs ersetzt. Erneut abgleichen.")
    details = _package_comparison(job, package.project, package.channels, package.profile, package.profile, language)
    return (f"{language}-Revision {package.revision.number:04d} · nur Vergleich, keine Übernahme.\n"
            f"{details}\n{_revision_comparison(job, package)}")


def _save_received(station, arg):
    identity, _, rest = arg.partition(" ")
    digest, _, destination = rest.partition(" ")
    job = station.select(identity)  # Verwirft offene Angebote; prüft das RAM-Paket neu.
    if not isinstance(job, _PackageJob) or job.received_sha256 is None or job.package.revision is None:
        raise ValueError("Übernommene Einzelrevision aus dem Projektkanal erforderlich.")
    package = job.package
    revision = package.revision
    expected = job.received_sha256
    if not digest.isascii() or digest.lower() != expected or sha256(revision.raw).hexdigest() != expected:
        raise ValueError("SHA-256 stimmt nicht mit dem bestätigten Empfang überein.")
    name = f"{revision.number:04d}.sentinel-rev"
    directory = Path(destination).absolute()
    compare = f"{package.language.lower()}-revision-vergleichen {identity} {directory / name}\n"
    if (not destination or destination != destination.strip() or not str(directory).isprintable()
            or len(compare.encode("utf-8")) > 4096):
        raise ValueError("Kurzen, druckbaren Zielordner ohne äußere Leerzeichen angeben.")

    def current():
        if (station.installed is not job or job.installation != identity or job.package is not package
                or package.revision is not revision or job.received_sha256 != expected):
            raise ValueError("RAM-Stand während der Sicherung geändert.")

    message = (f"STOP · RAM-Stand {identity} · {package.language} · {name}\n"
               f"Revisionsdatei SHA-256: {expected}\nEmpfang gesichert · keine automatische Übernahme.")
    try:
        _export_new(directory, name, revision.raw, require_empty=True, before_link=current)
    except OSError as exc:
        raise ValueError("Sicherung fehlgeschlagen. Privaten Zielordner prüfen.") from exc
    try:
        current()
    except ValueError as exc:
        raise ExportUnconfirmed("RAM-Stand nach Veröffentlichung nicht bestätigt.") from exc
    return message


def _command(station, line, rust_backend=None, *, copies=None, receive=None):
    command, _, arg = line.partition(" ")
    if command == "uebernehmen":
        return _status(station.install(arg))
    if command == "empfang-sichern" and receive is not None:
        return _save_received(station, arg)
    if command == "simuliere":
        identity, _, sequence = arg.partition(" ")
        return station.simulate(identity, sequence, rust_backend)
    if command in ("v2-probe", "kop-probe", "fup-probe"):
        language = command.partition("-")[0].upper()
        identity, _, signals = arg.partition(" ")
        return station.signal_probe(identity, language, signals)
    if command in ("kop-vergleichen", "fup-vergleichen"):
        message, copy = _compare_graph(station, command, arg, rust_backend)
        if copies is not None:
            copies.append("Kopierzeile für das Engineering · kein Live-Stand:\n" + copy)
        return message
    revision = _REVISION_COMMANDS.get(command)
    if revision and command.endswith("-vergleichen"):
        return _compare_revision(station, arg, revision, rust_backend)
    station.stop()
    language = _PACKAGE_COMMANDS.get(command)
    transfer = _TRANSFER_COMMANDS.get(command) if receive is not None else None
    if transfer:
        digest, _, path = arg.partition(" ")
        offer = station.prepare_revision(path, transfer, rust_backend, read=lambda file: receive(file, digest),
                                         expected=digest.lower())
    elif command == "revision-pruefen":
        kind, _, rest = arg.partition(" ")
        digest, _, path = rest.partition(" ")
        offer = station.prepare_revision(path, kind, rust_backend, expected=digest)
    elif revision:
        offer = station.prepare_revision(arg, revision, rust_backend)
    elif language and arg:
        directory = Path(arg) if language == "V2" else _graph_directory(arg)
        if command.endswith("-vergleichen"):
            return station.compare_package(directory, language)
        offer = station.prepare_package(directory, language, rust_backend)
    else:
        offer = None
    if offer is not None:
        job = station.installed
        replacement = "Kein Mischprofil im RAM."
        p = offer.package
        if job:
            replacement = (f"Ersetzt RAM-Stand {job.installation} nur bei Bestätigung.\n"
                           + _package_comparison(job, p.project, p.channels, p.profile, p.profile, p.language))
            if isinstance(job, _PackageJob) and job.package.language == p.language:
                if p.revision is not None:
                    replacement += "\n" + _revision_comparison(job, p)
                elif job.package.revision is not None:
                    replacement += "\nAchtung: Ordnerübernahme ersetzt auch die Revisionsdatei im RAM."
        origin = ""
        if offer.expected_sha256 is not None:
            source = "Empfang" if offer.via_channel else "Revisionsdatei"
            origin = f"{p.language}-{source} mit Soll-SHA-256 geprüft · noch nicht übernommen.\n"
        return (f"{origin}{p.report}\nPrüfsumme für Export: {p.review}\n"
                f"{replacement}\nNach Abgleich: uebernehmen {offer.confirmation}")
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
        job = station.installed
        pending = [] if copies is not None else None
        result = _status(job, details=line == "stand", copies=pending)
        if station.installed is not job:
            raise ValueError("RAM-Stand während der Prüfung ersetzt. Erneut abgleichen.")
        if copies is not None:
            copies.extend(pending)
        return result
    raise ValueError("Unbekannter Befehl oder fehlendes Argument.")


def select_profile(reader, writer, *, allow_shadow=False, rust_backend=None, receive=None, memory=False,
                   rust_clock=False):
    """Liefert höchstens einmal einen Stand für den getrennten Bestätigungsdialog."""
    if rust_clock and not memory:
        raise ValueError("Rust-Taktprüfung nur im Speicherbetrieb.")
    if memory and (allow_shadow or receive is not None):
        raise ValueError("Speicherlauf nur in der getrennten Offline-Konsole.")
    station = ProfileStation()
    if reader is None or writer is None:
        raise OSError("Konsoleneingabe oder -ausgabe fehlt.")
    scope = "Nur RAM, keine automatische Übertragung." if receive is None else (
        "Übernahme nur in den RAM. Sicherung nur auf eigenen Befehl.")
    probes = ("pruefen PFAD | uebernehmen CODE | vergleichen PFAD | stand | stop | ende" if memory else
              "v2-probe ID SYMBOL … (auch @S5.I0 für zugeordneten Quelleingang) | v2-probe ID - (alle Eingänge 0)\n"
              "kop-probe ID SYMBOL … | fup-probe ID SYMBOL … (auch @S5.I0 oder - wie bei v2-probe)\n"
              "simuliere ID TAKT_MS BILD | BILD … (vollständige S…:HEX-Bilder, nur Speicher)\n"
              "pruefen PFAD | uebernehmen CODE | vergleichen PFAD | stand | stop | probe ID S…:HEX … | ende")
    _write(writer, f"Mischprofil · STOP · {scope}\n"
           "paket-pruefen ORDNER | paket-vergleichen ORDNER\n"
           "revision-pruefen SPRACHE SHA256 PFAD · V2, KOP oder FUP · Sollwert der ganzen Datei\n"
           "v2-revision-pruefen PFAD | v2-revision-vergleichen ID PFAD\n"
           "kop-revision-pruefen PFAD | kop-revision-vergleichen ID PFAD\n"
           "fup-revision-pruefen PFAD | fup-revision-vergleichen ID PFAD\n"
           "kop-paket-pruefen ORDNER | kop-paket-vergleichen ORDNER\n"
           "fup-paket-pruefen ORDNER | fup-paket-vergleichen ORDNER\n"
           "kop-vergleichen ID ORDNER | fup-vergleichen ID ORDNER\n" + probes)
    if receive is not None:
        if allow_shadow:
            raise ValueError("Projektkanal nur in der reinen STOP-Konsole erlaubt.")
        _write(writer, "v2-empfangen SHA256 PFAD · eigener lokaler Projektkanal · kein Start möglich.\n"
               "kop-empfangen SHA256 PFAD | fup-empfangen SHA256 PFAD · nur geprüfte Einzelrevisionen\n"
               "empfang-sichern ID SHA256 ORDNER · nur in einen leeren privaten Ordner")
    if memory:
        if rust_clock:
            _write(writer, "Rust-Taktprüfung gewählt · nur takt-start, kein manueller Speicherlauf.")
        else:
            _write(writer, "speicher-start ID → ein Speicherlauf mit bild und stop, danach Sitzungsende.")
        _write(writer, "takt-start ID TAKT_MS ANZAHL → zyklisch ab erstem bild, stop jederzeit, kein Bus.")
    if allow_shadow:
        _write(writer, "nulllauf ID → getrennter einmaliger Startdialog, danach Sitzungsende.")
    while True:
        line = reader.readline(4097)
        if not line:
            return None
        if len(line) > 4096 or not line.endswith("\n"):
            raise ValueError("Befehl zu lang oder unvollständig. Sitzung beendet.")
        # Wie im Dienst: Am Linux-Zeilenlimit könnte das Terminal bereits
        # weitere Bilder verworfen haben. Nicht ein gültiges Präfix ausführen.
        if line.startswith("simuliere ") and (len(line) >= 4096 or not line.isascii()):
            raise ValueError("Simulation benötigt eine ASCII-Zeile unter 4096 Byte. Sitzung beendet.")
        line = line.removesuffix("\n").removesuffix("\r")
        if line == "ende":
            return None
        if memory and line.partition(" ")[0] in ("speicher-start", "takt-start"):
            # Auch ein abgelehnter Start beendet diese Sitzung. Keine
            # Folgezeile als neuen Auftrag oder Übernahme auslegen.
            from sentinel.projects.profile_memory import run
            command, _, identity = line.partition(" ")
            cycle = None
            if command == "takt-start":
                identity, _, cycle = identity.partition(" ")
            run(station, identity, reader, writer, rust_backend, cycle=cycle, rust_clock=rust_clock)
            return None
        copies = []
        previous = station.installed
        writing = False
        try:
            if allow_shadow and line.startswith("nulllauf "):
                return station.select(line.partition(" ")[2])
            if memory and line.partition(" ")[0] in ("simuliere", "probe", "v2-probe", "kop-probe", "fup-probe"):
                raise ValueError("Für Einzelproben und Bildfolgen --console verwenden.")
            message = _command(station, line, rust_backend, copies=copies, receive=receive)
            writing = True
            _write(writer, message)
            # Erst nach vollständigem Schreiben und Flush des Berichts.
            for copy in copies:
                _write(writer, copy)
        except BaseException as exc:
            # Genau ein Befehlsleser. Kein Folgebefehl darf einen Wechsel
            # ohne vollständige Bestätigung sehen. Ausgabefehler beenden die Sitzung.
            if line.startswith("uebernehmen "):
                station._installed = previous
            station.stop()
            if receive is not None and line.startswith("empfang-sichern ") and (
                    writing or isinstance(exc, (ExportUnconfirmed, KeyboardInterrupt))):
                raise RuntimeError("Sicherung nicht bestätigt. Datei kann bereits vorliegen. Ziel prüfen.") from exc
            if writing:
                raise
            if isinstance(exc, OSError):
                message = "Abgelehnt: Lokale Profildatei oder Paket nicht lesbar."
            elif isinstance(exc, (ValueError, ScanError)):
                message = "Abgelehnt: " + "".join(c if c.isprintable() else "?" for c in str(exc)[:400])
            else:
                raise
            _write(writer, message)
