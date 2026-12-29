"""Lokale Versionen von Simulator- und Bedienprojekten, DP-Mischprofilen und Paketen ohne Server oder RUN."""

import argparse
import errno
import hashlib
import json
import os
import re
import secrets
import shutil
import stat
import subprocess
import sys
import unicodedata
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, NamedTuple, Optional

from sentinel.services.console_output import check_output, write_line
from sentinel.projects.project_store import MAX_FILE_BYTES, decode_project, project_of

_MAX_REVISIONS = 256
_MAX_CONTAINER = 512 * 1024
_FORMAT = "sentinel-project-revision"
_FIELDS = {"format", "version", "number", "created_utc", "label", "source", "sha256", "checksum"}
_REV_NAME = re.compile(r"([0-9]{4})\.sentinel-rev")
_TEMP_NAME = re.compile(r"\.sentinel-tmp-[0-9a-f]{24}")
_HEX = re.compile(r"[0-9a-f]{64}")
_UTC = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]+)?Z")


class _Error(ValueError):
    pass


class _Published(_Error):
    """Der Zielname existiert bereits aufgrund dieses Schreibvorgangs."""


class _Publication:
    # Schon beim Link setzen, nicht erst bei der Rückkehr aus _publish.
    def __init__(self):
        self.name = None
        self.uncertain = False


def _io_hint(exc):
    return {
        errno.ENOENT: "Datei oder Ordner fehlt.",
        errno.ENOTDIR: "Ordner erwartet; symbolische Links am Endpunkt sind nicht erlaubt.",
        errno.ELOOP: "Symbolische Links am Endpunkt sind nicht erlaubt.",
        errno.EEXIST: "Ziel existiert bereits; nichts wurde ersetzt.",
        errno.EACCES: "Zugriff verweigert.",
        errno.EPERM: "Dateisystemoperation nicht erlaubt.",
        errno.ENOSPC: "Nicht genügend Platz im Dateisystem.",
        errno.EROFS: "Dateisystem ist schreibgeschützt.",
    }.get(exc.errno, f"Dateisystemfehler ({errno.errorcode.get(exc.errno, exc.errno)}).")


def _endpoint(value):
    if not value or "\0" in value:
        raise _Error("Ein gültiger Pfad ist erforderlich.")
    path = Path(value)
    if path == Path("."):
        path = Path.cwd()
    if path.name in ("", ".."):
        raise _Error("Pfad muss einen benannten Endpunkt haben.")
    return path


@contextmanager
def _directory(path, *, dir_fd=None, parent=False):
    flags = os.O_RDONLY | os.O_DIRECTORY | (0 if parent else os.O_NOFOLLOW)
    fd = os.open(path, flags, dir_fd=dir_fd)
    try:
        yield fd
    finally:
        os.close(fd)


def _path_flags():
    if sys.platform != "linux" or not hasattr(os, "O_PATH"):
        raise _Error("Sicherer Dateizugriff erfordert Linux mit O_PATH.")
    return os.O_PATH | os.O_NOFOLLOW


@contextmanager
def open_regular_file(name, limit, *, directory=None):
    """Hält genau den geprüften regulären Endpunkt bis zum Abschluss offen."""
    # O_PATH öffnet nicht zum Lesen. Das erneute Öffnen setzt ein echtes,
    # vertrauenswürdiges procfs unter /proc voraus; niemals den Namen erneut öffnen.
    pinned = os.open(name, _path_flags(), dir_fd=directory)
    try:
        before = os.fstat(pinned)
        if not stat.S_ISREG(before.st_mode):
            raise _Error("Reguläre Datei ohne symbolischen Link erforderlich.")
        try:
            fd = os.open(f"/proc/self/fd/{pinned}", os.O_RDONLY)
        except OSError as exc:
            raise _Error(f"Sichere Leseöffnung über /proc/self/fd fehlgeschlagen: {_io_hint(exc)}") from None
        try:
            opened = os.fstat(fd)
            if not stat.S_ISREG(opened.st_mode) or not os.path.samestat(before, opened):
                raise _Error("Geöffnete Datei entspricht nicht dem geprüften regulären Objekt.")
            if opened.st_size > limit:
                raise _Error(f"Datei überschreitet {limit // 1024} KiB.")
            yield fd, opened
        finally:
            os.close(fd)
    finally:
        os.close(pinned)


def read_regular_file(name, limit, *, directory=None):
    """Liest nur einen geprüften regulären Endpunkt, auch bei atomarem Dateitausch."""
    with open_regular_file(name, limit, directory=directory) as (fd, _):
        with os.fdopen(fd, "rb", closefd=False) as file:
            raw = file.read(limit + 1)
        if len(raw) <= limit:
            return raw
    raise _Error(f"Datei überschreitet {limit // 1024} KiB.")


class ExportUnconfirmed(ValueError):
    """Der Exportname könnte bereits sichtbar sein. Nicht erneut schreiben."""


def _export_new(directory, name, raw, *, require_empty=False, before_link=None, expected_dir=None):
    """Geprüften Inhalt in einem privaten Ordner ohne Ersetzen veröffentlichen."""
    if not name or Path(name).name != name or name == "..":
        raise ValueError("Ein einfacher Exportdateiname ist erforderlich.")
    if not hasattr(os, "O_TMPFILE") or os.link not in os.supports_follow_symlinks:
        raise ValueError("Export erfordert Linux mit O_TMPFILE und Hardlinks über procfs.")

    def check_directory(dest):
        current = os.stat(directory, follow_symlinks=False)
        if expected_dir is not None and not os.path.samestat(current, os.fstat(expected_dir)):
            raise ValueError("Zielordner seit dem Start ausgetauscht.")
        if (not os.path.samestat(current, os.fstat(dest)) or current.st_uid != os.geteuid()
                or stat.S_IMODE(current.st_mode) != 0o700):
            raise ValueError("Eigener privater Zielordner mit Modus 0700 erforderlich.")

    uncertain = False
    try:
        with _directory(directory) as dest:
            check_directory(dest)
            try:
                fd = os.open(".", os.O_TMPFILE | os.O_RDWR, 0o600, dir_fd=dest)
            except OSError as exc:
                raise ValueError("Unbenannte Datei im Zielordner nicht möglich (O_TMPFILE).") from exc
            with os.fdopen(fd, "w+b") as output:
                os.fchmod(fd, 0o600)
                output.write(raw)
                output.flush()
                os.fsync(fd)
                info = os.fstat(fd)
                if (stat.S_IMODE(info.st_mode) != 0o600 or info.st_nlink != 0
                        or os.pread(fd, len(raw) + 1, 0) != raw):
                    raise ValueError("Dateiinhalt oder Zugriffsrechte nicht bestätigt.")
                if before_link is not None:
                    before_link()
                check_directory(dest)
                if require_empty:
                    # Parallele Einzelrevisionen (auch mit anderer Nummer) ausschließen.
                    # Das Schließen des Ordner-FDs nach der Rückleseprüfung gibt frei.
                    import fcntl

                    try:
                        fcntl.flock(dest, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    except OSError as exc:
                        raise ValueError("Zielordner für Einzelrevision nicht exklusiv sperrbar.") from exc
                    with os.scandir(dest) as entries:
                        if next(entries, None) is not None:
                            raise ValueError("Leerer Zielordner für die Einzelrevision erforderlich.")
                uncertain = True
                try:
                    os.link(f"/proc/self/fd/{fd}", name, dst_dir_fd=dest, follow_symlinks=True)
                except FileExistsError:
                    uncertain = False
                    raise ValueError(f"{name} existiert bereits; nichts wurde ersetzt.") from None
                os.fsync(dest)
                linked = os.fstat(fd)
            # Nach dem Schließen über den veröffentlichten Namen rücklesen.
            if read_regular_file(name, len(raw), directory=dest) != raw:
                raise ValueError("Exportinhalt geändert.")
            current = os.stat(name, dir_fd=dest, follow_symlinks=False)
            if (not os.path.samestat(linked, current) or current.st_nlink != 1
                    or current.st_size != len(raw) or current.st_mtime_ns != linked.st_mtime_ns
                    or current.st_ctime_ns != linked.st_ctime_ns
                    or current.st_uid != os.geteuid() or stat.S_IMODE(current.st_mode) != 0o600):
                raise ValueError("Exportziel geändert.")
            if require_empty:
                # Fremde Schreiber müssen die kooperative Sperre nicht beachten.
                with os.scandir(dest) as entries:
                    entry = next(entries, None)
                    if entry is None or entry.name != name or next(entries, None) is not None:
                        raise ValueError("Zielordner enthält nicht genau die Einzelrevision.")
            check_directory(dest)
    except (OSError, ValueError, KeyboardInterrupt) as exc:
        if uncertain:
            raise ExportUnconfirmed("Zieldatei kann bereits vorliegen. Dauerhaftigkeit nicht bestätigt. "
                                    "Vor erneutem Versuch prüfen.") from exc
        raise


def _same_entry(directory, name, identity):
    try:
        return os.path.samestat(identity, os.stat(name, dir_fd=directory, follow_symlinks=False))
    except FileNotFoundError:
        return False


@contextmanager
def _created_directory(parent, name, result, *, archive=False):
    try:
        os.mkdir(name, mode=0o700, dir_fd=parent)
    except FileExistsError:
        if not archive:
            raise _Error("Restore-Ziel existiert bereits; nichts wurde ersetzt.") from None
        with _directory(name, dir_fd=parent) as directory:
            yield directory  # Ein anderer save hat das Archiv angelegt.
        return

    identity = None
    keep = False
    with ExitStack() as opened:
        try:
            pinned = os.open(name, _path_flags() | os.O_DIRECTORY, dir_fd=parent)
            opened.callback(os.close, pinned)
            identity = os.fstat(pinned)
            if stat.S_IMODE(identity.st_mode) != 0o700:
                raise _Error("Neu angelegter Ordner hat nicht Modus 0700 (umask oder Dateisystem prüfen).")
            directory = opened.enter_context(_directory(".", dir_fd=pinned))
            keep = archive  # Ein benutzbares Archiv bleibt auch ohne neue Revision bestehen.
            yield directory
        except (OSError, _Error, KeyboardInterrupt):
            if not keep and not result.name and not result.uncertain:
                try:
                    # Die Verzeichnisstruktur muss zwischen Prüfung und rmdir stabil bleiben.
                    if identity is not None and _same_entry(parent, name, identity):
                        os.rmdir(name, dir_fd=parent)
                except (OSError, KeyboardInterrupt):
                    identity = None
                if identity is None:
                    print("Warnung: Bereinigung des neu angelegten Ordners nicht bestätigt.", file=sys.stderr)
            raise


def _within_directory(directory, archive):
    # Auf den geöffneten Verzeichnissen prüfen, auch bei Symlinks im Elternpfad.
    # Bewegte Strukturen oder separat eingehängte Archiv-Unterordner deckt dies nicht ab.
    target = os.fstat(archive)
    flags = _path_flags() | os.O_DIRECTORY
    current = os.dup(directory)
    try:
        while True:
            here = os.fstat(current)
            if os.path.samestat(here, target):
                return True
            parent = os.open("..", flags, dir_fd=current)
            try:
                if os.path.samestat(here, os.fstat(parent)):
                    return False
                current, parent = parent, current
            finally:
                os.close(parent)
    finally:
        os.close(current)


def _label(value, *, trim=False):
    forbidden = {"Cc", "Cf", "Cs", "Zl", "Zp"}
    if not isinstance(value, str) or any(unicodedata.category(char) in forbidden for char in value):
        raise _Error("Label darf keine Steuerzeichen, Zeilenumbrüche oder Surrogate enthalten.")
    stripped = value.strip()
    if not 1 <= len(stripped) <= 80 or (not trim and stripped != value):
        raise _Error("Label muss getrimmt 1 bis 80 Zeichen lang sein.")
    return stripped


def _project_version(raw):
    if len(raw) > MAX_FILE_BYTES:
        raise _Error("Projektdatei überschreitet 64 KiB.")
    try:
        decode_project(raw)
        # Die Versionsangabe aus dem geprüften Original übernehmen, nicht aus Runtime ableiten.
        return "V" + str(json.loads(raw.decode("utf-8"))["version"])
    except (ValueError, RecursionError, OverflowError):
        raise _Error("Kein gültiges UTF-8-Simulatorprojekt V1 bis V5.") from None


def _mixed_version(raw):
    from dp_profile import ProfileScan
    try:
        # Der strikte V1-Parser prüft das ST im STOP mit den tatsächlichen
        # Portbreiten des Entwurfs. Keinen Scan, keine Adapteröffnung.
        ProfileScan(raw)
    except (ValueError, RecursionError, OverflowError):
        raise _Error("Kein gültiges UTF-8-Mischprofil sentinel-dp-shadow V1.") from None
    return "Mischprofil V1"


def _bundle_bytes(files, kind):
    if type(files) is not dict or files.keys() != kind.files.keys():
        raise _Error(f"{kind.filename} benötigt genau: {', '.join(kind.files)}.")
    for name, limit in kind.files.items():
        if not isinstance(files[name], str) or len(files[name].encode("utf-8")) > limit:
            raise _Error(f"{name}: UTF-8-Text bis {limit // 1024} KiB erforderlich.")
    return _canonical(files)


def _read_bundle(parent, name, kind):
    with _directory(name, dir_fd=parent) as directory:
        files = {}
        for filename, limit in kind.files.items():
            try:
                files[filename] = read_regular_file(filename, limit, directory=directory).decode("utf-8")
            except UnicodeDecodeError:
                raise _Error(f"{filename}: Ungültiges UTF-8.") from None
            except (OSError, _Error) as exc:
                detail = _io_hint(exc) if isinstance(exc, OSError) else str(exc)
                raise _Error(f"{filename}: {detail}") from None
        return _bundle_bytes(files, kind)


def _bundle_version(raw):
    files = json.loads(raw)
    try:
        runtime = decode_project(files["projekt.json"].encode("utf-8"))
        project = project_of(runtime)
        if "graph" in project or not project.get("symbols") or runtime.retained_values():
            raise ValueError
        payload = _canonical(dict(project=project, picture=files["bild.hmi.json"], book=files["werte.recipes.json"]))
    except (ValueError, RecursionError, OverflowError):
        raise _Error("projekt.json: Symbolisches V2-ST-Projekt ohne RETAIN erforderlich.") from None
    # Keine zweite Implementierung der HMI- und Rezeptregeln. Nur der feste,
    # mitgelieferte Prüfer erhält die bereits gelesenen Daten, niemals einen Quellpfad.
    node = shutil.which("node")
    if not node or not os.path.isabs(node):
        raise _Error("Bedienprojekte benötigen lokales Node.js ab 22 im absoluten Suchpfad.")
    helper = Path(__file__).resolve().with_name("check_operator_bundle.cjs")
    try:
        check = subprocess.run([node, "--no-addons", "--no-global-search-paths", "--max-old-space-size=128",
                                str(helper)], input=payload, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                               cwd=helper.parent, env={}, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        raise _Error("Lokale Prüfung des Bedienprojekts nicht abgeschlossen.") from None
    if check.returncode != 0 or check.stdout != b"OK":
        raise _Error({
            10: "Ungültiges HMI-Bild.",
            11: "HMI-Bild passt nicht zum geladenen Projekt.",
            12: "Ungültige Rezeptdatei.",
            13: "Rezeptdatei passt nicht zum geladenen Projekt.",
        }.get(check.returncode, "Lokale Modellprüfung fehlgeschlagen (Node.js ab 22 und Prüfer erforderlich)."))
    return "Bedienprojekt V2"


def _package_version(raw):
    from profile_map import export_bytes
    files = json.loads(raw)
    try:
        expected = export_bytes(files["projekt.json"].encode(), files["mischprofil.kanaele.json"].encode())
    except (ValueError, RecursionError, OverflowError):
        # Keine ST-Texte oder frei gewählten Symbolnamen im Terminal ausgeben.
        raise _Error("V2-Projekt oder Kanalzuordnung ungültig. Projektbindung und Übersetzung prüfen.") from None
    if files["mischprofil.shadow.json"].encode() != expected:
        raise _Error("mischprofil.shadow.json: Kein bytegleicher Export von Projekt und Kanaldatei.")
    return "V2-Mischpaket"


class _Kind(NamedTuple):
    format: str
    filename: str
    validate: Callable[[bytes], str]
    limit: int = _MAX_CONTAINER
    files: Optional[dict] = None  # Nur fest vorgegebene Namen und Größen, nie Pfade aus dem Archiv.


_SIMULATOR = _Kind(_FORMAT, "projekt.json", _project_version)
_MIXED = _Kind("sentinel-dp-shadow-revision", "mischprofil.shadow.json", _mixed_version)
_BUNDLE = _Kind("sentinel-operator-revision", "Bedienprojekt", _bundle_version, 5 * 1024 * 1024,
                {"projekt.json": MAX_FILE_BYTES, "bild.hmi.json": 1 << 20, "werte.recipes.json": 1 << 20})
_PACKAGE = _Kind("sentinel-dp-package-revision", "Mischpaket", _package_version,
                 files={"projekt.json": MAX_FILE_BYTES, "mischprofil.kanaele.json": 65536,
                        "mischprofil.shadow.json": 65536})


def graph_package_files(language):
    """Nur feste Namen, gemeinsam für STOP-Konsole und Versionsarchiv."""
    stems = {"KOP": "kontaktplan", "FUP": "funktionsplan"}
    if language not in stems:
        raise ValueError("KOP oder FUP für das Grafikpaket erforderlich.")
    stem = stems[language]
    return ((stem + ".json", MAX_FILE_BYTES), (stem + ".kanaele.json", 65536),
            ("mischprofil.shadow.json", 65536))


def _graph_kind(language):
    files = dict(graph_package_files(language))
    project, channels, target = files

    def validate(raw):
        from profile_map import graph_export_bytes
        source = json.loads(raw)
        try:
            expected = graph_export_bytes(source[project].encode(), source[channels].encode(), language)
        except (ValueError, RecursionError, OverflowError):
            raise _Error(f"{language}-Projekt oder Kanalzuordnung ungültig. "
                         "Projektbindung und Übersetzung prüfen.") from None
        if source[target].encode() != expected:
            raise _Error(f"{target}: Kein bytegleicher Export von Projekt und Kanaldatei.")
        return f"{language}-Mischpaket"

    return _Kind(f"sentinel-dp-{language.lower()}-package-revision", f"{language}-Mischpaket",
                 validate, files=files)


_KOP_PACKAGE = _graph_kind("KOP")
_FUP_PACKAGE = _graph_kind("FUP")


_SFC_PROJECT = "schrittkette.json"
_SFC_CHANNELS = "schrittkette.kanaele.json"


def _sfc_version(raw):
    from sfc_profile import validate_pair

    files = json.loads(raw)
    try:
        validate_pair(files[_SFC_PROJECT].encode(), files[_SFC_CHANNELS].encode())
    except (ValueError, RecursionError, OverflowError):
        # Keine frei gewählten Schritt- oder Symbolnamen im Terminal.
        raise _Error("SFC V5 oder Kanalzuordnung ungültig. Originaldateien und Projektbindung prüfen.") from None
    return "SFC V5 mit Kanaldatei"


_SFC_PAIR = _Kind("sentinel-sfc-pair-revision", "SFC-Paar", _sfc_version,
                  files={_SFC_PROJECT: MAX_FILE_BYTES, _SFC_CHANNELS: 65536})


def _canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def _sha(raw):
    return hashlib.sha256(raw).hexdigest()


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise _Error("Doppelter JSON-Schlüssel im Container.")
        result[key] = value
    return result


def _invalid_number(_text):
    raise _Error("Ungültiger Zahlwert im Container.")


def _small_int(text):
    return int(text) if len(text) <= 3 else _invalid_number(text)


def _utc(value):
    if not isinstance(value, str) or not _UTC.fullmatch(value):
        raise _Error("Ungültige UTC-Zeit im Container.")
    try:
        datetime.fromisoformat(value[:19])
    except ValueError:
        raise _Error("Ungültige UTC-Zeit im Container.") from None


def _filename(number):
    return f"{number:04d}.sentinel-rev"


def _read_revision(directory, number, kind):
    try:
        raw = read_regular_file(_filename(number), kind.limit, directory=directory)
        return _decode_revision(raw, number, kind)
    except (OSError, _Error) as exc:
        detail = _io_hint(exc) if isinstance(exc, OSError) else str(exc)
        raise _Error(f"Revision {number:04d}: {detail}") from None


def _decode_revision(raw, number, kind):
    try:
        record = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_object,
                            parse_int=_small_int, parse_float=_invalid_number,
                            parse_constant=_invalid_number)
    except (json.JSONDecodeError, UnicodeDecodeError, RecursionError):
        raise _Error("Ungültiges UTF-8-JSON im Container.") from None
    if (type(record) is not dict or record.keys() != _FIELDS or record["format"] != kind.format
            or type(record["version"]) is not int or record["version"] != 1
            or type(record["number"]) is not int or record["number"] != number):
        raise _Error("Ungültiges Containerformat, falsche Version oder Nummer.")
    _utc(record["created_utc"])
    _label(record["label"])
    for field in ("checksum", "sha256"):
        if not isinstance(record[field], str) or not _HEX.fullmatch(record[field]):
            raise _Error("Ungültige Prüfsumme im Container.")
    if not kind.files and not isinstance(record["source"], str):
        raise _Error("Quellprojekt im Container muss UTF-8-Text sein.")
    try:
        source = (_bundle_bytes(record["source"], kind) if kind.files
                  else record["source"].encode("utf-8"))
    except UnicodeEncodeError:
        raise _Error("Ungültiger Unicode-Text im Container.") from None
    checksum = record.pop("checksum")
    if _sha(_canonical(record)) != checksum:
        raise _Error("Container-Prüfsumme stimmt nicht.")
    if _sha(source) != record["sha256"]:
        raise _Error("SHA-256 des Quellprojekts stimmt nicht.")
    return record, source, kind.validate(source)


@dataclass(frozen=True, repr=False)
class PackageRevision:
    """Einzelne Transportdatei. Erst unpack() prüft Inhalt und gewählte Paketart."""

    number: int
    raw: bytes

    @staticmethod
    def file_number(path):
        match = _REV_NAME.fullmatch(path.name)
        if not match or not 1 <= int(match[1]) <= _MAX_REVISIONS:
            raise _Error("Paketdatei 0001.sentinel-rev bis 0256.sentinel-rev erforderlich.")
        return int(match[1])

    @classmethod
    def read(cls, path):
        path = Path(path)
        number = cls.file_number(path)
        with _directory(path.parent) as directory:
            raw = read_regular_file(path.name, _MAX_CONTAINER, directory=directory)
        return cls(number, raw)

    def unpack(self, language="V2"):
        # Nur die explizite Auswahl bestimmt das Schema, nie der Dateiinhalt.
        kind = {"V2": _PACKAGE, "KOP": _KOP_PACKAGE, "FUP": _FUP_PACKAGE}.get(language)
        if kind is None:
            raise _Error("V2, KOP oder FUP für die Paketrevision erforderlich.")
        if (type(self.number) is not int or not 1 <= self.number <= _MAX_REVISIONS
                or type(self.raw) is not bytes or not 0 < len(self.raw) <= kind.limit):
            raise _Error(f"Ungültige {language}-Paketrevision.")
        record, _, _ = _decode_revision(self.raw, self.number, kind)
        files = tuple(record["source"][name].encode("utf-8") for name in kind.files)
        return record["sha256"], files


def _archive_metadata(directory, kind):
    numbers = set()
    with os.scandir(directory) as entries:
        for entry in entries:
            match = _REV_NAME.fullmatch(entry.name)
            if not match:
                if _TEMP_NAME.fullmatch(entry.name):
                    raise _Error("Temporärer Archiveintrag: Schreibvorgang läuft oder wurde unterbrochen.")
                raise _Error("Archiv enthält Fremdeinträge.")
            number = int(match[1])
            if not 1 <= number <= _MAX_REVISIONS:
                raise _Error(f"Revision {number:04d}: Nummer außerhalb 0001 bis 0256.")
            numbers.add(number)
    metadata = []
    for number in range(1, max(numbers, default=0) + 1):
        if number not in numbers:
            raise _Error(f"Revision {number:04d} fehlt: Archiv ist lückenhaft.")
        record, _, version = _read_revision(directory, number, kind)
        metadata.append((f"{number:04d}", record["created_utc"], record["label"],
                         version, record["sha256"]))
    return metadata


def _publish(directory, parent, name, data, result):
    """Kein Ersetzen; nach dem Hardlink den veröffentlichten Namen nie entfernen."""
    temp = ".sentinel-tmp-" + secrets.token_hex(12)
    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                 0o600, dir_fd=directory)
    warnings = []
    durable = True
    try:
        try:
            os.fchmod(fd, 0o600)
            with os.fdopen(fd, "wb", closefd=False) as file:
                file.write(data)
                file.flush()
                os.fsync(fd)
            temporary = os.fstat(fd)
            if stat.S_IMODE(temporary.st_mode) != 0o600:
                raise _Error("Temporäre Datei hat nicht Modus 0600.")
            result.uncertain = True
            try:
                os.link(temp, name, src_dir_fd=directory, dst_dir_fd=directory, follow_symlinks=False)
                result.name = name
            except FileExistsError:
                result.uncertain = False
                raise _Error(f"{name} existiert bereits; nichts wurde ersetzt.") from None
            except BaseException:
                # link kann bereits wirksam sein, bevor Python die Zuweisung erreicht.
                try:
                    if _same_entry(directory, name, temporary):
                        result.name = name
                    result.uncertain = False
                except (OSError, KeyboardInterrupt):
                    raise _Error(f"Veröffentlichung von {name} nicht bestätigt; "
                                 "Ziel vor erneutem Versuch prüfen.") from None
                raise
            else:
                result.uncertain = False
        finally:
            try:
                os.close(fd)
            finally:
                try:
                    os.unlink(temp, dir_fd=directory)
                except (OSError, KeyboardInterrupt):
                    note = "Bereinigung der temporären Datei nicht bestätigt"
                    if result.name:
                        warnings.append(note)
                    else:
                        print(f"Warnung: {note}.", file=sys.stderr)
        # Das Elternverzeichnis ebenfalls synchronisieren: Der Archiveintrag kann neu sein.
        for sync_fd in (directory, parent):
            try:
                os.fsync(sync_fd)
            except (OSError, KeyboardInterrupt):
                durable = False
    except BaseException:
        if not result.name:
            raise
        durable = False
    if not durable:
        warnings.append("Dauerhaftigkeit nicht bestätigt")
    if warnings:
        raise _Published(f"{name} angelegt; {'; '.join(warnings)}. Ziel vor erneutem Versuch prüfen.")


def _revision_bytes(kind, number, label, source):
    record = dict(format=kind.format, version=1, number=number, label=label,
                  created_utc=datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
                  source=json.loads(source) if kind.files else source.decode("utf-8"), sha256=_sha(source))
    record["checksum"] = _sha(_canonical(record))
    data = _canonical(record)
    if len(data) > kind.limit:
        raise _Error(f"Container überschreitet {kind.limit // 1024} KiB.")
    return data


def graph_revision(language, project, channels, target):
    """Die drei geprüften Originaltexte als eigenständige Revision, ohne Archivzugriff."""
    kind = _graph_kind(language)
    originals = project, channels, target
    files = {name: raw.decode("utf-8") for name, raw in zip(kind.files, originals)}
    source = _bundle_bytes(files, kind)
    data = _revision_bytes(kind, 1, f"Engineering {language}", source)
    # Den echten Leser der STOP-Konsole einschließlich statischer Neuübersetzung
    # verwenden. Auch ein gültiger Container muss exakt diese Quellen enthalten.
    digest, restored = PackageRevision(1, data).unpack(language)
    if restored != originals:
        raise _Error("Grafikrevision weicht von den geprüften Dateien ab.")
    return _filename(1), data, digest


def _save(archive, source_path, label, result, kind):
    label = _label(label, trim=True)
    with _directory(archive.parent, parent=True) as parent, ExitStack() as opened:
        try:
            source_parent = opened.enter_context(_directory(source_path.parent, parent=True))
        except OSError as exc:
            raise _Error(f"Quelle: {_io_hint(exc)}") from None
        try:
            directory = opened.enter_context(_directory(archive.name, dir_fd=parent))
        except FileNotFoundError:
            directory = None
        if directory is not None:
            if (_within_directory(source_parent, directory)
                    or _same_entry(source_parent, source_path.name, os.fstat(directory))):
                raise _Error("Quelle muss außerhalb des Archivs liegen.")
            metadata = _archive_metadata(directory, kind)
        try:
            source = (_read_bundle(source_parent, source_path.name, kind) if kind.files
                      else read_regular_file(source_path.name, MAX_FILE_BYTES, directory=source_parent))
            version = kind.validate(source)
        except (OSError, _Error) as exc:
            detail = _io_hint(exc) if isinstance(exc, OSError) else str(exc)
            raise _Error(f"Quelle: {detail}") from None
        if directory is None:
            directory = opened.enter_context(_created_directory(parent, archive.name, result, archive=True))
            if _within_directory(source_parent, directory):
                raise _Error("Quelle muss außerhalb des Archivs liegen.")
            metadata = _archive_metadata(directory, kind)
        number = len(metadata) + 1
        if number > _MAX_REVISIONS:
            raise _Error("Archiv ist voll (256 Revisionen).")
        data = _revision_bytes(kind, number, label, source)
        _publish(directory, parent, _filename(number), data, result)
    return f"Revision {number:04d} gespeichert ({version})."


def _rename_new(parent, temporary, name):
    # os.rename dürfte ein vorhandenes leeres Zielverzeichnis ersetzen.
    # Keine Existenzprüfung mit anschließendem unbedingtem rename als Ersatz.
    try:
        import ctypes
        rename = ctypes.CDLL(None, use_errno=True).renameat2
    except (ImportError, AttributeError, OSError):
        raise _Error("Ordner-Restore benötigt Linux mit renameat2.") from None
    rename.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
    rename.restype = ctypes.c_int
    if rename(parent, os.fsencode(temporary), parent, os.fsencode(name), 1) != 0:  # RENAME_NOREPLACE
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code))


def _restore_bundle(parent, name, source, result, kind):
    files = json.loads(source)
    temporary = ".sentinel-tmp-" + secrets.token_hex(12)
    with _created_directory(parent, temporary, result) as directory:
        identity = os.fstat(directory)
        try:
            for filename in kind.files:
                try:
                    _publish(directory, parent, filename, files[filename].encode("utf-8"), _Publication())
                except _Published:
                    raise _Error(f"Vorbereitung des {kind.filename}s nicht bestätigt.") from None
            # Erst nach dem letzten Schreibvorgang alle Dateien gegen
            # die geprüften Originaltexte halten. Noch ist kein Ziel sichtbar.
            for filename, limit in kind.files.items():
                if read_regular_file(filename, limit, directory=directory) != files[filename].encode("utf-8"):
                    raise _Error(f"{filename}: Rücklesung weicht von der Revision ab.")
            with os.scandir(directory) as entries:
                pending = set(kind.files)
                for entry in entries:
                    if entry.name not in pending:
                        raise _Error("Unerwarteter Eintrag im vorbereiteten Restore-Ordner.")
                    pending.remove(entry.name)
            if pending or not _same_entry(parent, temporary, identity):
                raise _Error("Vorbereiteter Restore-Ordner nicht mehr vollständig oder ausgetauscht.")
            result.uncertain = True
            try:
                _rename_new(parent, temporary, name)
                result.name = kind.filename
            except BaseException:
                # Auch ein Abbruch direkt nach rename darf keine Aufräumaktion
                # im bereits veröffentlichten Ziel auslösen.
                try:
                    if _same_entry(parent, name, identity):
                        result.name = kind.filename
                    result.uncertain = False
                except (OSError, KeyboardInterrupt):
                    raise _Error(f"Veröffentlichung des {kind.filename}s nicht bestätigt; "
                                 "Ziel vor erneutem Versuch prüfen.") from None
                raise
            result.uncertain = False
            try:
                os.fsync(parent)
            except (OSError, KeyboardInterrupt):
                raise _Published(f"{kind.filename} angelegt; Dauerhaftigkeit nicht bestätigt. Ziel prüfen.") from None
        finally:
            if not result.name and not result.uncertain and _same_entry(parent, temporary, identity):
                for filename in kind.files:
                    try:
                        os.unlink(filename, dir_fd=directory)
                    except FileNotFoundError:
                        pass


def _restore(archive, number, new_dir, source, result, kind):
    with _directory(new_dir.parent, parent=True) as parent:
        if _within_directory(parent, archive) or _same_entry(parent, new_dir.name, os.fstat(archive)):
            raise _Error("Restore-Ziel muss außerhalb des Archivs liegen.")
        if kind.files:
            _restore_bundle(parent, new_dir.name, source, result, kind)
        else:
            with _created_directory(parent, new_dir.name, result) as directory:
                _publish(directory, parent, kind.filename, source, result)
    return f"Revision {number:04d} als {kind.filename} wiederhergestellt."


def _output_stream():
    stream = sys.stdout
    try:
        check_output(stream)
    except OSError as exc:
        raise _Error(str(exc)) from None
    return stream


def _print_success(message):
    stream = _output_stream()
    try:
        write_line(stream, message)
    except (OSError, ValueError):
        raise _Error("Erfolgsausgabe fehlgeschlagen.") from None


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--mischprofil", action="store_true",
                      help="Separates Archiv für ET-200L-Mischprofile statt Simulatorprojekte")
    mode.add_argument("--mischpaket", action="store_true",
                      help="Separates Archiv für V2-Projekt, Kanaldatei und bytegleiches Mischprofil im Quellordner")
    mode.add_argument("--kop-paket", action="store_true",
                      help="Separates Archiv für KOP V3, Kanaldatei und bytegleiches Mischprofil")
    mode.add_argument("--fup-paket", action="store_true",
                      help="Separates Archiv für FUP V4, Kanaldatei und bytegleiches Mischprofil")
    mode.add_argument("--sfc-paar", action="store_true",
                      help="Separates Archiv für schrittkette.json (V5) und schrittkette.kanaele.json ohne ST-Export")
    mode.add_argument("--bedienprojekt", action="store_true",
                      help="Separates Archiv für einen Ordner mit projekt.json, bild.hmi.json und werte.recipes.json")
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("save", "list", "check", "restore"):
        command = commands.add_parser(name)
        command.add_argument("archive", metavar="ARCHIV")
        if name == "save":
            command.add_argument("source", metavar="QUELLE")
            command.add_argument("--label", required=True)
        if name in ("check", "restore"):
            command.add_argument("number", metavar="NUMMER", type=int)
        if name == "restore":
            command.add_argument("new_dir", metavar="NEUER_ORDNER")
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        return exc.code

    kind = _SIMULATOR
    if args.bedienprojekt:
        kind = _BUNDLE
    elif args.mischprofil:
        kind = _MIXED
    elif args.mischpaket:
        kind = _PACKAGE
    elif args.kop_paket:
        kind = _KOP_PACKAGE
    elif args.fup_paket:
        kind = _FUP_PACKAGE
    elif args.sfc_paar:
        kind = _SFC_PAIR
    result = _Publication()
    try:
        _output_stream()
        archive = _endpoint(args.archive)
        if args.command == "save":
            message = _save(archive, _endpoint(args.source), args.label, result, kind)
        else:
            with _directory(archive.parent, parent=True) as parent:
                with _directory(archive.name, dir_fd=parent) as directory:
                    if args.command == "list":
                        rows = _archive_metadata(directory, kind)
                        message = "\n".join("\t".join(row) for row in rows) or "Archiv ist leer."
                    else:
                        if not 1 <= args.number <= _MAX_REVISIONS:
                            raise _Error("Revisionsnummer muss zwischen 1 und 256 liegen.")
                        record, source, version = _read_revision(directory, args.number, kind)
                        if args.command == "check":
                            label = "Simulatorprojekt " + version if kind is _SIMULATOR else version
                            message = f"Revision {args.number:04d}: Container, Prüfsummen und {label} gültig."
                            if kind.files:
                                message += f"\n{kind.filename} SHA-256: " + record["sha256"]
                                if kind in (_PACKAGE, _KOP_PACKAGE, _FUP_PACKAGE, _SFC_PAIR):
                                    for name in kind.files:
                                        message += f"\n{name} SHA-256: " + _sha(record["source"][name].encode())
                            elif kind is _MIXED:
                                message += "\nDatei SHA-256: " + record["sha256"]
                        else:
                            message = _restore(directory, args.number, _endpoint(args.new_dir), source, result, kind)
        _print_success(message)
        return 0
    except (OSError, _Error, KeyboardInterrupt) as exc:
        if isinstance(exc, KeyboardInterrupt):
            detail = "Abgebrochen."
            if not result.name:
                detail += " Ziel vor erneutem Versuch prüfen."
        else:
            detail = _io_hint(exc) if isinstance(exc, OSError) else str(exc)
        if result.name and not isinstance(exc, _Published):
            detail = f"{result.name} angelegt; {detail} Ziel vor erneutem Versuch prüfen."
        try:
            print(f"Fehler ({args.command}): {detail}", file=sys.stderr, flush=True)
        except (OSError, ValueError, KeyboardInterrupt):
            pass  # Ein defekter Ausgabekanal ändert das veröffentlichte Ergebnis nicht.
        return 1


if __name__ == "__main__":
    sys.exit(main())
