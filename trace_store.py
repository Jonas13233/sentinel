"""Flüchtige Simulatoraufzeichnung; der Aufrufer synchronisiert die Zugriffe."""

from collections import deque
from dataclasses import dataclass
from itertools import count
from types import MappingProxyType
from uuid import uuid4

from runtime import _validate_addresses


CAPACITY = 512
_MAX_SAFE_INTEGER = (1 << 53) - 1
# Nur einmal beim Import Entropie lesen; jede Ringanlage danach arbeitet im RAM.
_PROJECT_NAMESPACE = uuid4().int
_PROJECT_SERIAL = count()


@dataclass(frozen=True)
class TraceWindow:
    """Festgehaltener Ringstand. Auch nach Überlauf oder Projektwechsel lesbar."""

    project_id: str
    address: int
    discarded: int
    entries: tuple

    def snapshot(self, recorder_error=False) -> dict:
        samples = []
        for seq, t_us, mode, generation, words in self.entries:
            _, inputs, outputs = words[self.address] if words is not None else (None, None, None)
            samples.append({"seq": seq, "t_us": t_us, "mode": mode, "stop_generation": generation,
                            "inputs": inputs, "outputs": outputs})
        result = {"version": 1, "project_id": self.project_id, "address": self.address,
                  "capacity": CAPACITY, "discarded": self.discarded, "samples": samples}
        if recorder_error:
            result["recorder_error"] = True
        return result


class TraceStore:
    """Ein gemeinsamer Zeit- und Sequenzring für alle Stationen einer Runtime."""

    def __init__(self, addresses):
        self._addresses = frozenset(_validate_addresses(addresses))
        self._project_id = f"{_PROJECT_NAMESPACE ^ next(_PROJECT_SERIAL):032x}"
        self._samples = deque(maxlen=CAPACITY)
        self._seq = 0
        self._origin_ns = self._last_ns = self._before_sample_ns = None
        self._broken = False

    @property
    def broken(self):
        return self._broken

    def mark_broken(self):
        self._broken = True

    @property
    def sequence(self):
        """Prüft auch auf einen teilweise verbuchten Tick."""
        seq = self._seq
        size = len(self._samples)
        if (self._broken or type(seq) is not int or not 0 <= seq <= _MAX_SAFE_INTEGER
                or size != min(seq, CAPACITY)
                or (size and (self._samples[-1][0] != seq or self._samples[0][0] != seq - size + 1))):
            raise RuntimeError("Buchungsstand der Signalaufzeichnung unklar.")
        return seq

    def _checked_sample(self, sample):
        if type(sample) is not tuple or len(sample) != 2:
            return None
        now_ns, rows = sample
        if (type(now_ns) is not int or now_ns < 0
                or (self._last_ns is not None and now_ns < self._last_ns)
                or type(rows) is not tuple or len(rows) != len(self._addresses)):
            return None
        t_us = 0 if self._origin_ns is None else (now_ns - self._origin_ns) // 1_000
        if t_us > _MAX_SAFE_INTEGER:
            return None
        words = {}
        for row in rows:
            if type(row) is not tuple or len(row) != 3:
                return None
            address, inputs, outputs = row
            if (type(address) is not int or address not in self._addresses or address in words
                    or type(inputs) is not int or not 0 <= inputs <= 0xFFFF
                    or type(outputs) is not int or not 0 <= outputs <= 0xFFFF):
                return None
            words[address] = row
        return now_ns, t_us, words

    def _next_sequence(self, stop_generation):
        if self._broken:
            raise RuntimeError("Signalaufzeichnung nicht verfügbar.")
        previous_generation = self._samples[-1][3] if self._samples else 0
        if (type(stop_generation) is not int
                or not previous_generation <= stop_generation <= _MAX_SAFE_INTEGER):
            raise ValueError("Ungültige STOP-Generation für die Signalaufzeichnung.")
        seq = self._seq + 1
        if seq > _MAX_SAFE_INTEGER:
            raise OverflowError("Sequenz der Signalaufzeichnung ist nicht mehr sicher darstellbar.")
        return seq

    def _append_gap(self, seq, stop_generation):
        self._samples.append((seq, None, "ERROR", stop_generation, None))
        self._seq = seq

    def record_gap(self, stop_generation):
        """Bucht eine Lücke, ohne record oder den Messpfad aufzurufen."""
        self._append_gap(self._next_sequence(stop_generation), stop_generation)

    def reject_last(self, seq, stop_generation):
        """Noch unter dem Takt-Lock: überlange letzte Probe als Lücke freigeben."""
        if (type(seq) is not int or self.sequence != seq or not self._samples
                or type(stop_generation) is not int or not self._samples[-1][3] <= stop_generation <= _MAX_SAFE_INTEGER):
            raise RuntimeError("Letzte Probe nicht eindeutig.")
        if self._samples[-1][2] != "ERROR":
            self._last_ns = self._before_sample_ns
            if self._last_ns is None:
                # Die erste gültige Probe nach führenden Lücken beginnt bei 0.
                self._origin_ns = None
        self._samples[-1] = (seq, None, "ERROR", stop_generation, None)

    def record(self, mode, stop_generation, sample):
        """Bucht einen Tick; eine unbrauchbare Probe wird vollständig zur Fehlerlücke."""
        if type(mode) is not str or mode not in ("RUN", "STOP", "ERROR"):
            raise ValueError("Ungültiger Aufzeichnungsmodus.")
        seq = self._next_sequence(stop_generation)
        checked = None if mode == "ERROR" else self._checked_sample(sample)
        if checked is None:
            self._append_gap(seq, stop_generation)
            return
        now_ns, t_us, words = checked
        # Nur hier entsteht die Zuordnung; alle Zeilen sind geprüfte Tupel.
        self._samples.append((seq, t_us, mode, stop_generation, MappingProxyType(words)))
        if self._origin_ns is None:
            self._origin_ns = now_ns
        self._before_sample_ns, self._last_ns = self._last_ns, now_ns
        self._seq = seq

    def capture(self, address) -> TraceWindow:
        """Unter dem Simulator-Lock nur unveränderliche Einträge festhalten."""
        if self._broken:
            raise RuntimeError("Signalaufzeichnung nicht verfügbar.")
        if type(address) is not int or address not in self._addresses:
            raise ValueError("Stationsadresse ist nicht für die Signalaufzeichnung konfiguriert.")
        discarded = self.sequence - len(self._samples)
        return TraceWindow(self._project_id, address, discarded, tuple(self._samples))

    def snapshot(self, address) -> dict:
        """Liefert eine unabhängige API-Momentaufnahme für genau eine Station."""
        return self.capture(address).snapshot()
