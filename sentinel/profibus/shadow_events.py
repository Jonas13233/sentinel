"""Kurzes lokales Ereignisprotokoll eines bestätigten Mischprofil-Versuchs."""

from copy import copy
from datetime import datetime, timezone
from hashlib import sha256
from os import urandom
from time import time_ns

from sentinel.profibus.live_wire import WireError, _Stop
from runtime import ScanError


def _utc(stamp):
    try:
        seconds, nanos = divmod(stamp, 1_000_000_000)
        dt = datetime.fromtimestamp(seconds, timezone.utc)
        return f"{dt:%Y-%m-%dT%H:%M:%S}.{nanos // 1_000_000:03d}Z"
    except (ValueError, TypeError, OSError, OverflowError):
        return "UTC unbekannt"


def reason(error):
    if isinstance(error, SystemExit):
        return "Vorzeitiges Programmende"
    if isinstance(error, (_Stop, KeyboardInterrupt)):
        return "Abbruch angefordert"
    if isinstance(error, (WireError, ScanError)):
        return "".join(c if c.isprintable() else "?" for c in str(error)[:320])
    if isinstance(error, OSError):
        return "Lokaler E/A-Fehler"
    if isinstance(error, ImportError):
        return "Transportbibliothek fehlt"
    if isinstance(error, ValueError):
        return "Ungültige Parameter oder kein Zeichengerät"
    return "Prüfung nicht abgeschlossen"


class ShadowEvents:
    """Nur kurze Phasenwechsel im RAM; keine Ausgabe im Buskontext."""

    def __init__(self, digest, installation, *, target_digest=None):
        self._id = urandom(8).hex()
        self._digest = digest
        self._target_digest = target_digest
        self._installation = installation
        self._rows = []
        self._incomplete = False
        self.mark("Start bestätigt")

    @property
    def identity(self):
        stand = "RAM-Stand " + self._installation if self._installation else "Dateiaufruf"
        return f"Lauf {self._id} · {stand}"

    @property
    def service_binding(self):
        if not self._installation or not self._target_digest:
            raise ValueError("Für den Dienst sind RAM-Stand und Plan-Hash erforderlich.")
        return self._id, self._installation, self._digest, self._target_digest

    @property
    def service_identity(self):
        _, _, digest, target = self.service_binding
        return (f"{self.identity} · Datei SHA-256: {digest}"
                f" · Plan und ST SHA-256: {target}")

    def mark(self, phase, *, address=None, number=None, error=None, before_record=None):
        # Auch eine unbrauchbare Wanduhr darf die Abschaltung nicht verhindern.
        try:
            stamp = time_ns()
        except Exception:
            stamp = None
        # STOP und Fristfehler aus der Freigabeprüfung sind keine
        # Protokollfehler. Sie müssen bis zum Busarbeiter durchlaufen.
        if before_record is not None:
            before_record()
        try:
            if len(self._rows) >= 16:
                self._incomplete = True
                return
            self._rows.append((stamp, phase, address, number, error))
        except Exception:
            self._incomplete = True

    def failed(self, error):
        already_reported = any(row[-1] is error for row in self._rows)
        self.mark("Versuch fehlgeschlagen · Zustand vor Ort prüfen",
                  error=None if already_reported else error)

    def comparison_line(self, rounds, target_digest=None, *, report=None):
        if target_digest is None:
            target_digest = self._target_digest
        if not target_digest or (self._target_digest is not None and self._target_digest != target_digest):
            raise ValueError("Plan-Hash fehlt oder passt nicht zum Versuch.")
        version = 1 if report is None else 2
        prefix = (f"SENTINEL-MISCHLAUF {version} {self._id} {self._installation or '-'} "
                  f"{rounds} {self._digest} {target_digest}")
        if report is None:
            return prefix
        # Dieselben fertig formatierten Runden wie im Abschlussbericht.
        # Nicht nochmals aus Zeiten und Wörtern rekonstruieren.
        _, start, rest = report.partition("\n#")
        rows = ("#" + rest).split("\n")
        if (not start or not 1 <= rounds <= 256 or len(rows) != rounds
                or any(not row.startswith(f"#{n} ") for n, row in enumerate(rows, 1))):
            raise ValueError("Keine vollständige Rundenfolge für die Prüfsumme.")
        digest = sha256("\n".join([prefix, *rows]).encode("utf-8")).hexdigest()
        return f"{prefix} {digest}"

    def completion_report(self, rounds):
        # Eine erst vorbereitete Erfolgszeile gehört nicht ins Fehlerprotokoll.
        completed = copy(self)
        completed._rows = self._rows.copy()
        completed.mark("Versuch beendet · Rechenrunden:", number=rounds)
        return completed.report()

    def report(self):
        lines = [f"Prüfprotokoll · {self.identity} · Datei SHA-256: {self._digest}"]
        for seq, (stamp, phase, address, number, error) in enumerate(self._rows, 1):
            detail = f"{seq:02} · {_utc(stamp)} · {phase}"
            if number is not None:
                detail += f" {number}"
            if address is not None:
                detail += f" · S{address}"
            if error is not None:
                detail += " · " + reason(error)
            lines.append(detail)
        if self._incomplete:
            lines.append("Protokoll unvollständig.")
        return "\n".join(lines)
