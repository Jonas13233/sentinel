"""Gemeinsame lokale Startsperre; feste Pfade je DP-Anwendung."""

from contextlib import contextmanager, ExitStack
import os


@contextmanager
def directory(root, error):
    try:
        fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except OSError as exc:
        raise error(f"Geschützter Sperrordner {root} fehlt oder ist nicht zugänglich.") from exc
    try:
        info = os.fstat(fd)
        if info.st_uid != os.geteuid() or info.st_mode & 0o7777 != 0o700:
            raise error("Sperrordner erfordert den ausführenden Eigentümer und Modus 0700.")
        yield fd
    finally:
        os.close(fd)


@contextmanager
def restart_lock(root, name, label, error, *, release_if):
    """Erst bei Startfreigabe anlegen. release_if muss erneut prüfbar sein."""
    with ExitStack() as stack:
        folder = marker = marker_stack = None

        def arm():
            nonlocal folder, marker, marker_stack
            if folder is not None:
                raise error(f"{label}-Sperre bereits angefordert.")
            try:
                folder = stack.enter_context(directory(root, error))
                marker_stack = stack.enter_context(ExitStack())
                flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
                marker = os.open(name, flags, 0o600, dir_fd=folder)
                marker_stack.callback(os.close, marker)
                os.fsync(marker)
                os.fsync(folder)
            except FileExistsError as exc:
                raise error(f"{label} gesperrt: laufender oder ungeklärter Versuch. Vor Ort prüfen.") from exc
            except OSError as exc:
                raise error(f"{label}-Sperre nicht bestätigt. Kein Adapter geöffnet.") from exc

        yield arm
        if marker is None:
            raise error(f"{label}-Sperre nicht angelegt.")
        if not release_if():
            return
        # Ein fremder Eintrag darf auch nach einer erfolgreichen Prüfung
        # nicht absichtlich entfernt werden. Vertrauenswürdiger, unveränderter
        # Sperrordner bleibt Voraussetzung (kein atomarer Vergleich).
        try:
            # Auch ein Fehler beim Schließen der Datei soll den Eintrag
            # erhalten. Den Ordner brauchen wir noch bis nach dem unlink.
            owned = os.fstat(marker)
            marker_stack.close()
            if (not os.path.samestat(os.stat(root, follow_symlinks=False), os.fstat(folder))
                    or not os.path.samestat(os.stat(name, dir_fd=folder, follow_symlinks=False), owned)):
                raise error(f"{label}-Sperre ausgetauscht. Vor Ort prüfen.")
            # Auch Schließen und Identitätsprüfung können den Zustand überholen.
            if not release_if():
                return
            os.unlink(name, dir_fd=folder)
            os.fsync(folder)
        except OSError as exc:
            raise error(f"Aufhebung der {label}-Sperre nicht bestätigt. Vor Ort prüfen.") from exc
