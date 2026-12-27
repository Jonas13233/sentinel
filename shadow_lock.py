"""Lokale Wiederanlaufsperre für alle aktiven Aufrufe derselben Mischprofil-Installation."""

from contextlib import contextmanager, ExitStack
import os
from pathlib import Path

from live_wire import WireError


_ROOT = Path("/var/lib/sentinel-mischlauf")
_NAME = ".sentinel-mischlauf.lockout"
_BLOCKED = "Mischprofil gesperrt: laufender oder ungeklärter Versuch. Vor Ort prüfen."


@contextmanager
def _directory():
    try:
        fd = os.open(_ROOT, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except OSError as exc:
        raise WireError("Geschützter Sperrordner /var/lib/sentinel-mischlauf fehlt oder ist nicht zugänglich.") from exc
    try:
        info = os.fstat(fd)
        if info.st_uid != os.geteuid() or info.st_mode & 0o7777 != 0o700:
            raise WireError("Sperrordner erfordert den ausführenden Eigentümer und Modus 0700.")
        yield fd
    finally:
        os.close(fd)


def check_available():
    """Früher Hinweis vor der Bestätigung. Entscheidend bleibt das exklusive Anlegen."""
    with _directory() as directory:
        try:
            os.stat(_NAME, dir_fd=directory, follow_symlinks=False)
        except FileNotFoundError:
            return
        except OSError as exc:
            raise WireError("Mischprofil-Sperre nicht prüfbar.") from exc
        raise WireError(_BLOCKED)


@contextmanager
def restart_lock():
    """Erst bei Startfreigabe anlegen. Nur nach fehlerfreier Rückkehr entfernen."""
    with ExitStack() as stack:
        directory = marker = None

        def arm():
            nonlocal directory, marker
            if directory is not None:
                raise WireError("Mischprofil-Sperre bereits angefordert.")
            try:
                directory = stack.enter_context(_directory())
                flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
                marker = os.open(_NAME, flags, 0o600, dir_fd=directory)
                stack.callback(os.close, marker)
                os.fsync(marker)
                os.fsync(directory)
            except FileExistsError as exc:
                raise WireError(_BLOCKED) from exc
            except OSError as exc:
                raise WireError("Mischprofil-Sperre nicht bestätigt. Kein Adapter geöffnet.") from exc

        yield arm
        if marker is None:
            raise WireError("Mischprofil-Sperre nicht angelegt.")
        # Ein fremder Eintrag darf auch nach einer erfolgreichen Prüfung
        # nicht absichtlich entfernt werden. Vertrauenswürdiger, unveränderter
        # Sperrordner bleibt Voraussetzung (kein atomarer Vergleich).
        try:
            current = os.stat(_NAME, dir_fd=directory, follow_symlinks=False)
            if (not os.path.samestat(current, os.fstat(marker))
                    or not os.path.samestat(os.stat(_ROOT, follow_symlinks=False), os.fstat(directory))):
                raise WireError("Mischprofil-Sperre ausgetauscht. Vor Ort prüfen.")
            os.unlink(_NAME, dir_fd=directory)
            os.fsync(directory)
        except OSError as exc:
            raise WireError("Aufhebung der Mischprofil-Sperre nicht bestätigt. Vor Ort prüfen.") from exc
