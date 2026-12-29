"""Lokale, einmalige VAR-RETAIN-Checkpoints des Simulators (Linux).

Nach erfolgreichem Bind, aber vor Takt und Requests wiederherstellen und
verbrauchen. Nur nach erfolgreichem Start und geordnetem Ende ohne parallele
Runtime-Zugriffe speichern; nie beim Aufräumen eines fehlgeschlagenen Starts.
Für einen gewollten Kaltstart die .retain.json-Datei bei gestopptem Simulator
manuell umbenennen. Eine gemeldete Recoverydatei kann bei gestopptem Simulator
unter den ursprünglichen Namen verschoben werden, wenn dieser frei ist. Das
Projektverzeichnis muss vor fremden Schreibzugriffen geschützt sein. Keine
Garantie bei Stromausfall oder hartem Abbruch.
"""

from __future__ import annotations

import errno
import fcntl
import json
import logging
import os
import stat
from contextlib import contextmanager
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

from sentinel.projects.project_store import project_of
from runtime import Runtime


MAX_FILE_BYTES = 64 * 1024
_VERSION = 1
_PAYLOAD_FIELDS = {"version", "project_sha256", "values"}
_FIELDS = _PAYLOAD_FIELDS | {"checksum"}
_LOG = logging.getLogger("retain_store")  # Bisheriger Loggername für bestehende Filter.


class RetainError(ValueError):
    """Checkpoint konnte nicht sicher gelesen, verbraucht oder gespeichert werden."""


class LockCreationDenied(RetainError):
    pass


def lease_project(path, *, parents=True):
    # Keep the directory entry across restarts: unlinking a locked inode lets
    # another process lock its replacement. Hold the descriptor until close.
    lock_path = path.with_name(path.name + ".retain.lock")
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = None
    try:
        try:
            fd = os.open(lock_path, flags)
        except FileNotFoundError:
            try:
                lock_path.mkdir(mode=0o700, parents=parents)
            except FileExistsError:
                pass  # Another start created the entry; it still has to be locked.
            except OSError as exc:
                if exc.errno in (errno.EROFS, errno.EACCES):
                    raise LockCreationDenied(f"Projektsperre konnte nicht angelegt werden: {exc}") from exc
                raise
            fd = os.open(lock_path, flags)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as exc:
        if fd is not None:
            os.close(fd)
        if isinstance(exc, BlockingIOError):
            raise RetainError("Für diese Projektdatei läuft bereits ein Simulator.") from exc
        raise RetainError(f"Projektsperre konnte nicht geöffnet werden: {exc}") from exc
    return fd


def checkpoint_path(project_path):
    return project_path.with_name(project_path.name + ".retain.json")


def _canonical(data):
    return json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                      allow_nan=False).encode("utf-8")


def _digest(data):
    return sha256(_canonical(data)).hexdigest()


def _project_identity(runtime):
    project = {"symbols": [], **project_of(runtime)}
    project["program"] = project["program"].replace("\r\n", "\n").replace("\r", "\n")
    return _digest(project)


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise RetainError("Doppelter JSON-Schlüssel.")
        result[key] = value
    return result


def checkpoint_values(raw, runtime):
    if len(raw) > MAX_FILE_BYTES:
        raise RetainError("Datei überschreitet 64 KiB.")
    try:
        data = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_object)
    except RetainError:
        raise
    except (ValueError, RecursionError) as exc:
        raise RetainError("Ungültiger UTF-8-JSON-Inhalt.") from exc
    if type(data) is not dict or data.keys() != _FIELDS:
        raise RetainError("Ungültiges Checkpoint-Schema.")
    if type(data["version"]) is not int or data["version"] != _VERSION:
        raise RetainError("Unbekannte Checkpoint-Version.")
    if data["project_sha256"] != _project_identity(runtime):
        raise RetainError("Checkpoint gehört nicht zum aktuellen Projektstand.")
    values = data["values"]
    if (type(values) is not dict or not values or values.keys() != runtime.retained_values().keys()
            or any(type(value) is not bool for value in values.values())):
        raise RetainError("Ungültige Namen oder BOOL-Werte im Checkpoint.")
    if data["checksum"] != _digest({key: data[key] for key in _PAYLOAD_FIELDS}):
        raise RetainError("Checkpoint-Prüfsumme stimmt nicht.")
    return values


@contextmanager
def _directory(path, *, missing_ok=False):
    try:
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    except FileNotFoundError:
        if not missing_ok:
            raise
        fd = None
    try:
        yield fd
    finally:
        if fd is not None:
            os.close(fd)


def _entry(directory, name):
    try:
        return os.stat(name, dir_fd=directory, follow_symlinks=False)
    except FileNotFoundError:
        return None


def _file_stamp(entry):
    return entry.st_dev, entry.st_ino, entry.st_size, entry.st_mtime_ns, entry.st_ctime_ns


def _check_unchanged(directory, name, mark):
    entry = _entry(directory, name)
    if entry is None or _file_stamp(entry) != _file_stamp(mark):
        raise RetainError("Datei wurde während des Ladens ausgetauscht oder verändert.")


def _restore(directory, path, entry, runtime, expected):
    name = path.name
    if not stat.S_ISREG(entry.st_mode):
        raise RetainError("Nur reguläre Dateien ohne Symlink sind erlaubt.")
    try:
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise RetainError("Symlinks sind nicht erlaubt.") from exc
        raise
    with os.fdopen(fd, "rb") as file:
        # Zwei gleichzeitig startende Simulatoren dürfen nicht denselben Stand verbrauchen.
        fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        mark = os.fstat(file.fileno())
        if not stat.S_ISREG(mark.st_mode) or _file_stamp(mark) != _file_stamp(entry):
            raise RetainError("Datei wurde während des Öffnens ausgetauscht oder verändert.")
        if mark.st_size > MAX_FILE_BYTES:
            raise RetainError("Datei überschreitet 64 KiB.")
        raw = file.read(MAX_FILE_BYTES + 1)
        if expected is not _ANY and raw != expected:
            raise RetainError("Checkpoint seit der Freigabe geändert.")
        values = checkpoint_values(raw, runtime)
        _check_unchanged(directory, name, mark)
        runtime.restore_retained(values.copy())
        _check_unchanged(directory, name, mark)
        actual = runtime.retained_values()
        if actual.keys() != values.keys() or any(actual[k] is not v for k, v in values.items()):
            raise RetainError("RETAIN-Übernahme nicht bestätigt.")
        _consume(directory, path, mark, raw)


_ANY = object()


def restore_checkpoint(project_path: Path | None, runtime: Runtime, *, expected=_ANY) -> None:
    """In STOP laden. Optional exakte Bytes oder mit None einen Kaltstart verlangen."""
    if project_path is None:
        return
    path = checkpoint_path(project_path)
    context = hint = ""
    try:
        with _directory(path.parent, missing_ok=expected is _ANY) as directory:
            if directory is None:
                return
            entry = _entry(directory, path.name)
            if entry is not None:
                if expected is None:
                    raise RetainError("Kaltstart bei vorhandenem Checkpoint gesperrt.")
                hint = " Für einen gewollten Kaltstart vorhandene Datei manuell umbenennen."
                _restore(directory, path, entry, runtime, expected)
            elif expected is not _ANY and expected is not None:
                raise RetainError("Checkpoint für Warmstart fehlt.")
            elif runtime.retained_values():
                context = "Speicherprobe fehlgeschlagen: "
                _probe_save(directory)
    except (OSError, ValueError) as exc:
        raise RetainError(f"Retain-Checkpoint {path}: {context}{exc}{hint}") from exc


@contextmanager
def _staged_bytes(directory, encoded, suffix):
    """Exklusiv anlegen und synchronisieren; ab yield entscheidet der Aufrufer über die Löschung."""
    # Ein kurzer Name lässt auch lange Projektdateinamen zu. O_EXCL trennt
    # eigene temporäre Dateien von Resten früherer Starts oder fremden Dateien.
    tmp = f".{uuid4().hex}.retain.json.{suffix}"
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=directory)
    except FileExistsError as exc:
        raise RetainError("Temporäre Datei existiert bereits und wird nicht überschrieben.") from exc
    with os.fdopen(fd, "wb") as file:
        try:
            file.write(encoded)
            file.flush()
            os.fsync(fd)
        except BaseException:
            os.unlink(tmp, dir_fd=directory)
            raise
        yield tmp, fd


def _link_no_clobber(directory, source, name):
    # Anders als replace() überschreibt link() auch bei einem Rennen keinen Eintrag.
    os.link(source, name, src_dir_fd=directory, dst_dir_fd=directory, follow_symlinks=False)


def _probe_save(directory):
    # Dieselben Dateioperationen wie beim Speichern, aber nur mit Testbytes
    # und eigenen Namen; ein vorhandenes Linkziel wird nicht entfernt.
    with _staged_bytes(directory, b"\n", "probe") as (tmp, _):
        target = f"{tmp}.link"
        try:
            _link_no_clobber(directory, tmp, target)
            os.unlink(target, dir_fd=directory)
        finally:
            os.unlink(tmp, dir_fd=directory)
    os.fsync(directory)


def _recover_consumption(directory, name, recovery, fd, sync_error):
    failure = f"Verzeichnis-fsync nach dem Entfernen fehlgeschlagen: {sync_error}."
    try:
        _link_no_clobber(directory, recovery, name)
        mark = os.fstat(fd)
        os.fsync(directory)
        _check_unchanged(directory, name, mark)
    except (OSError, RetainError) as exc:
        raise RetainError(f"{failure} Wiederherstellung am ursprünglichen Pfad nicht bestätigt: {exc}. "
                          f"Gültige Bytes bleiben in Recoverydatei {recovery} erhalten.") from exc
    try:
        os.unlink(recovery, dir_fd=directory)
    except OSError as exc:
        raise RetainError(f"{failure} Checkpoint wiederhergestellt; Recoverydatei {recovery} "
                          f"konnte nicht entfernt werden: {exc}.") from exc
    raise RetainError(f"{failure} Checkpoint wiederhergestellt.") from sync_error


def _consume(directory, path, mark, raw):
    name = path.name
    with _staged_bytes(directory, raw, "recovery") as (recovery, fd):
        try:
            # Auch ein erneut publizierter Checkpoint bleibt bis zum Ende gesperrt.
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            # Die Recoverydatei muss schon vor dem destruktiven Schritt gesichert sein.
            os.fsync(directory)
            # Zwischen Prüfung und unlink muss das Verzeichnis vor fremden Schreibern geschützt sein.
            _check_unchanged(directory, name, mark)
            os.unlink(name, dir_fd=directory)
        except (OSError, RetainError):
            os.unlink(recovery, dir_fd=directory)
            raise
        try:
            os.fsync(directory)
        except OSError as exc:
            _recover_consumption(directory, name, recovery, fd, exc)
        # Das Entfernen des Checkpoints ist bereits synchronisiert. Die Kopie
        # räumt nur auf; nach hartem Abbruch kann eine Recoverydatei übrig bleiben.
        try:
            os.unlink(recovery, dir_fd=directory)
        except OSError as exc:
            _LOG.warning("RETAIN-Werte übernommen; Recoverydatei %s konnte nicht entfernt werden: %s",
                         path.with_name(recovery), exc)


def _publish(directory, name, encoded):
    with _staged_bytes(directory, encoded, "tmp") as (tmp, _):
        try:
            _link_no_clobber(directory, tmp, name)
        finally:
            os.unlink(tmp, dir_fd=directory)
    os.fsync(directory)


def save_checkpoint(project_path: Path | None, runtime: Runtime) -> None:
    """Speichert ausschließlich markierte Werte, ohne vorhandene Dateien zu ersetzen."""
    if project_path is None:
        return
    path = checkpoint_path(project_path)
    try:
        values = runtime.retained_values()
        with _directory(path.parent, missing_ok=not values) as directory:
            if directory is None:
                return
            if _entry(directory, path.name) is not None:
                raise FileExistsError
            if not values:
                return
            data = {"version": _VERSION, "project_sha256": _project_identity(runtime), "values": values}
            encoded = _canonical({**data, "checksum": _digest(data)}) + b"\n"
            if len(encoded) > MAX_FILE_BYTES:
                raise RetainError("Datei würde 64 KiB überschreiten.")
            _publish(directory, path.name, encoded)
    except FileExistsError as exc:
        raise RetainError(f"Retain-Checkpoint {path} nicht gespeichert: Datei existiert bereits; "
                          "vorhandene Datei wird nicht überschrieben.") from exc
    except (OSError, ValueError) as exc:
        raise RetainError(f"Retain-Checkpoint {path} nicht gespeichert: {exc}") from exc
