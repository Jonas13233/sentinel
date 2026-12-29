"""Lokale Wiederanlaufsperre für alle aktiven Aufrufe derselben Mischprofil-Installation."""

import os
from pathlib import Path

from sentinel.profibus.live_wire import WireError
from sentinel.services import restart_lock as locks


_ROOT = Path("/var/lib/sentinel-mischlauf")
_NAME = ".sentinel-mischlauf.lockout"
_BLOCKED = "Mischprofil gesperrt: laufender oder ungeklärter Versuch. Vor Ort prüfen."


def _directory():
    return locks.directory(_ROOT, WireError)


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


def restart_lock():
    # dp_shadow verlässt den Kontext bei jedem Fehler per Ausnahme.
    return locks.restart_lock(_ROOT, _NAME, "Mischprofil", WireError, release_if=lambda: True)
