"""Flüchtiger Alarmring; der Aufrufer hält den Simulator-Lock."""

from time import time_ns
from types import MappingProxyType
from uuid import uuid4


CAPACITY = 32
_MAX_UTC_MS = 253402300799999  # Wie bei der Ereignishistorie: bis Ende Jahr 9999.
_MAX_SAFE_INTEGER = (1 << 53) - 1


def _utc_ms():
    ns = time_ns()
    return ns // 1_000_000 if type(ns) is int else None


class AlarmStore:
    """Hält Scanfehler und deren Quittierung getrennt vom Runtime-Zustand."""

    def __init__(self, *, clock_ms=_utc_ms):
        self._clock_ms = clock_ms
        self._project_id = uuid4().hex
        self._alarms = ()
        self._seq = 0
        self._revision = 0

    @property
    def revision(self):
        return self._revision

    def binding(self):
        """Nur unter Simulator-Lock: jede Änderung ersetzt das unveränderliche Tupel."""
        return self._alarms

    def matches(self, binding, project_id, revision):
        return (self._alarms is binding and type(binding) is tuple
                and type(self._project_id) is str and self._project_id == project_id
                and type(self._revision) is int and self._revision == revision
                and type(self._seq) is int and self._seq == (binding[-1]["seq"] if binding else 0))

    def _next_revision(self):
        if self._revision == _MAX_SAFE_INTEGER:
            raise OverflowError("Alarmrevision ausgeschöpft.")
        return self._revision + 1

    def _timestamp(self):
        try:
            value = self._clock_ms()
        except Exception:
            return None
        return value if type(value) is int and 0 <= value <= _MAX_UTC_MS else None

    def tick(self, *, failed: bool, running: bool):
        """Öffnet bei Fehler und schließt erst bei erfolgreichem RUN-Tick."""
        latest = self._alarms[-1] if self._alarms else None
        if latest is not None and latest["active"]:
            if not failed and running:
                revision = self._next_revision()
                closed = MappingProxyType(dict(latest, active=False, cleared_ms=self._timestamp()))
                self._alarms = self._alarms[:-1] + (closed,)
                self._revision = revision
        elif failed:
            # Jede Sequenznummer verbraucht eine Revision; deren Grenze schützt beide.
            revision = self._next_revision()
            seq = self._seq + 1
            row = MappingProxyType({"seq": seq, "kind": "SCAN_ERROR", "active": True,
                                    "acknowledged": False, "raised_ms": self._timestamp(),
                                    "cleared_ms": None, "ack_ms": None})
            self._alarms = (self._alarms + (row,))[-CAPACITY:]
            self._seq = seq
            self._revision = revision

    def acknowledge(self, seq):
        if type(seq) is not int:
            return False
        for index, alarm in enumerate(self._alarms):
            if alarm["seq"] == seq:
                if not alarm["acknowledged"]:
                    revision = self._next_revision()
                    marked = MappingProxyType(dict(alarm, acknowledged=True, ack_ms=self._timestamp()))
                    self._alarms = self._alarms[:index] + (marked,) + self._alarms[index + 1:]
                    self._revision = revision
                return True
        return False

    def snapshot(self):
        """Kopiert den Ring; die Werte der einzelnen Einträge sind unveränderlich."""
        return {"version": 1, "project_id": self._project_id, "capacity": CAPACITY,
                "discarded": self._seq - len(self._alarms), "revision": self._revision,
                "alarms": [alarm.copy() for alarm in self._alarms]}
