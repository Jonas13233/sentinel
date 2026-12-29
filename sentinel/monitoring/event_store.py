"""Flüchtige Ereignishistorie des Simulators; der Aufrufer hält den Server-Lock."""

from collections import deque
from dataclasses import dataclass
from itertools import count
from time import time_ns
from uuid import uuid4


CAPACITY = 128
_MAX_UTC_MS = 253402300799999
_MAX_SEQ = (1 << 53) - 1  # Exakt in Browser-JSON darstellbar.
_PROJECT_NAMESPACE = uuid4().int
_PROJECT_SERIAL = count()
_MODES = ("STOP", "RUN")

_RUN = "Simulator auf RUN geschaltet."
_STOP = "Simulator auf STOP geschaltet."
_FAULT_STOP = "Simulator durch Scanfehler auf STOP gewechselt."
_RECOVERED = "Erster erfolgreicher RUN-Zyklus nach einem Scanfehler."
_SCAN_UNKNOWN = "Simulatorzyklus fehlgeschlagen."
_SCAN_TIME = "Simulatorzyklus fehlgeschlagen: ungültige oder rückläufige Scanzeit."
_SCAN_INPUT = "Simulatorzyklus fehlgeschlagen: ungültiges Eingangsabbild."
_SCAN_MODE = "Simulatorzyklus fehlgeschlagen: Betriebszustand während des Zyklus geändert."

# Nur Runtime-Codes auswerten, niemals Diagnosetexte.
_SCAN_WATCHDOG = "Zyklusüberwachung: Simulatortakt ausgefallen."
_SCAN_CAUSES = {"TIME": _SCAN_TIME, "INPUT": _SCAN_INPUT, "MODE": _SCAN_MODE, "WATCHDOG": _SCAN_WATCHDOG}
_VALID_MESSAGES = {
    ("RUN", "RUN"): (_RUN,),
    ("STOP", "STOP"): (_STOP, _FAULT_STOP),
    ("SCAN_ERROR", "STOP"): (_SCAN_UNKNOWN, _SCAN_TIME, _SCAN_INPUT, _SCAN_MODE, _SCAN_WATCHDOG),
    ("RECOVERED", "RUN"): (_RECOVERED,),
}
_UNAVAILABLE = "Fehlerhistorie nicht verfügbar."


def _utc_ms():
    ns = time_ns()
    return ns // 1_000_000 if type(ns) is int else None


def _valid_utc_ms(value):
    return value is None or (type(value) is int and 0 <= value <= _MAX_UTC_MS)


@dataclass(frozen=True)
class EventWindow:
    """Festgehaltener Ausschnitt. Gebuchte Zeilen sind Tupel aus unveränderlichen Werten."""

    project_id: str
    discarded: int
    entries: tuple

    def snapshot(self):
        """Zeilen ohne Zugriff auf den laufenden Ring prüfen und aufbereiten."""
        discarded = self.discarded
        events = []
        previous_kind = None
        for expected, row in enumerate(self.entries, discarded + 1):
            if type(row) is not tuple or len(row) != 5:
                raise ValueError
            number, utc_ms, kind, mode, message = row
            if (type(number) is not int or number != expected or not _valid_utc_ms(utc_ms)
                    or type(kind) is not str or type(mode) is not str or type(message) is not str
                    or message not in _VALID_MESSAGES.get((kind, mode), ())):
                raise ValueError
            # Wiederholte Befehle buchen keinen zweiten Wechsel. Dagegen
            # können im STOP mehrere unterschiedliche Scanfehler folgen.
            if kind == previous_kind and kind != "SCAN_ERROR":
                raise ValueError
            if (message == _FAULT_STOP and previous_kind != "SCAN_ERROR"
                    and not (discarded > 0 and expected == discarded + 1)):
                raise ValueError
            previous_kind = kind
            events.append({"seq": number, "utc_ms": utc_ms, "kind": kind,
                           "mode": mode, "message": message})
        return {"version": 1, "project_id": self.project_id, "capacity": CAPACITY,
                "discarded": discarded, "events": events}


class EventStore:
    """Ein Ereignisring pro installierter Runtime, ohne Zugriff auf deren Zustand."""

    def __init__(self, *, clock_ms=_utc_ms):
        self._clock_ms = clock_ms
        self._project_id = f"{_PROJECT_NAMESPACE ^ next(_PROJECT_SERIAL):032x}"
        self._events = deque(maxlen=CAPACITY)
        self._seq = 0
        self._broken = False
        self._awaiting_recovery = False
        self._stop_fault = None

    @property
    def project_id(self):
        """Liefert die ID ohne Zugriff auf den Ereignisring."""
        return self._project_id

    def _append(self, kind, mode, message):
        seq = self._seq + 1
        if seq > _MAX_SEQ:
            raise OverflowError(_UNAVAILABLE)
        try:
            utc_ms = self._clock_ms()
        except Exception:
            utc_ms = None
        if not _valid_utc_ms(utc_ms):
            utc_ms = None
        self._events.append((seq, utc_ms, kind, mode, message))
        self._seq = seq

    def mode_change(self, before, after):
        """Bucht ausschließlich tatsächliche Wechsel nach erfolgreichen Befehlen."""
        if self._broken:
            return
        try:
            if before not in _MODES or after not in _MODES:
                raise ValueError(_UNAVAILABLE)
            if before != after:
                self._append(after, after, _RUN if after == "RUN" else _STOP)
                self._stop_fault = None
        except Exception:
            # Nicht bei einer späteren Buchung Kontinuität vortäuschen.
            self._broken = True

    def tick(self, before, after, failed, detail=None):
        """Bucht Scanfehler und Erholung; detail ist ein optionaler Runtime-Code."""
        if self._broken:
            return
        try:
            if (before not in _MODES or after not in _MODES or type(failed) is not bool
                    or (after != "STOP" if failed else before != after)):
                raise ValueError(_UNAVAILABLE)
            if failed:
                cause = detail if type(detail) is str and detail in _SCAN_CAUSES else None
                message = _SCAN_CAUSES.get(cause, _SCAN_UNKNOWN)
                # Nur bekannte identische Ursachen in unmittelbar folgenden STOP-Fehlern
                # zusammenfassen. Unbekannte Ursachen können unterschiedliche Fehler sein.
                if before == "RUN" or cause is None or cause != self._stop_fault:
                    self._append("SCAN_ERROR", "STOP", message)
                if before == "RUN":
                    self._append("STOP", "STOP", _FAULT_STOP)
                self._awaiting_recovery = True
                self._stop_fault = cause
            else:
                self._stop_fault = None
                if after == "RUN" and self._awaiting_recovery:
                    self._append("RECOVERED", "RUN", _RECOVERED)
                    self._awaiting_recovery = False
        except Exception:
            self._broken = True

    def capture(self):
        """Unter der Sperre: Kopf prüfen und Ring festhalten, noch keine Zeilen auswerten."""
        try:
            seq = self._seq
            project_id = self._project_id
            ring = self._events
            if (self._broken or type(seq) is not int or not 0 <= seq <= _MAX_SEQ
                    or type(project_id) is not str or len(project_id) != 32
                    or any(char not in "0123456789abcdef" for char in project_id)
                    or type(ring) is not deque or ring.maxlen != CAPACITY
                    or len(ring) != min(seq, CAPACITY)):
                raise ValueError
            return EventWindow(project_id, seq - len(ring), tuple(ring))
        except Exception:
            self.mark_broken()
            raise RuntimeError(_UNAVAILABLE) from None

    def mark_broken(self):
        self._broken = True

    def snapshot(self):
        """Synchroner Zugriff unter externer Sperre."""
        try:
            return self.capture().snapshot()
        except Exception:
            self.mark_broken()
            raise RuntimeError(_UNAVAILABLE) from None
