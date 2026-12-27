"""Bereits validierte reine BOOL-POUs beim Laden in lineare Anweisungen auflösen."""

from runtime import _BlockCall, _LocalRef
from st_pou import FrameRef, FunctionCall


MAX_WORKSPACE = 1024


class CapacityError(Exception):
    """Gültiges Programm, aber größer als das optimierte Profil."""


class BooleanFrames:
    """Private FB-Zellen bleiben erhalten; Funktionszellen sind nur temporär."""

    def __init__(self, initial, definitions):
        self._definitions = definitions
        self._offset = {}
        self._fields = []
        self._count = 0
        self.size = 0
        self.instructions = []
        for name, value in initial.items():
            start = self.size
            self._offset[name] = start
            if type(value) is bool:
                self._fields.append((name, start, None))
                self.size += 1
            else:
                self.size += len(value)
                self._fields.append((name, start, self.size))
        if self.size > MAX_WORKSPACE:
            raise CapacityError
        self._persistent = self.size

    def flatten(self, current):
        # Auch eine Runtime ohne Haupt-VAR besitzt für Funktionen ein leeres
        # lokales Abbild. Kein temporäres Ergebnis aus älteren Scans übernehmen.
        cells = [False] * self.size
        for name, start, end in self._fields:
            if end is None:
                cells[start] = current[name]
            else:
                cells[start:end] = current[name]
        return cells

    def restore(self, cells):
        return {name: cells[start] if end is None else cells[start:end]
                for name, start, end in self._fields}

    def _emit(self, target, mask, steps):
        self._count += 1 + len(steps)
        if self._count > 65536 or len(steps) > 256:
            raise CapacityError
        self.instructions.append((target, mask, steps))

    def _expression(self, steps, frame):
        # Nur Funktionen ohne Seiteneffekte: vor der umgebenden Zuweisung
        # berechnen. Geschwister behalten bis dahin getrennte Ergebniszellen.
        stack = []
        for step in steps:
            if isinstance(step, FunctionCall):
                definition = self._definitions[step.name]
                start = self._next
                self._next += len(definition.initial)
                if self._next > MAX_WORKSPACE:
                    raise CapacityError
                self.size = max(self.size, self._next)
                args = {pin: stack.pop() for pin in reversed(step.argument_slots)}
                for slot, value in enumerate(definition.initial):
                    self._emit(str(start + slot), None, args.get(slot, (value,)))
                for slot, body in definition.body:
                    self._emit(str(start + slot), None, self._expression(body, start))
                stack.append((_LocalRef(str(start)),))
            elif isinstance(step, FrameRef):
                stack.append((_LocalRef(str(frame + step.slot)),))
            elif isinstance(step, _LocalRef):
                slot = self._offset[step.name] + (step.block_slot or 0)
                stack.append((_LocalRef(str(slot)),))
            elif step == "NOT":
                stack[-1] += (step,)
            elif isinstance(step, str):
                right = stack.pop()
                stack[-1] += right + (step,)
            else:
                stack.append((step,))
        return stack[0]

    def _assignment(self, target, mask, steps, frame=None):
        self._next = self._persistent
        self._emit(target, mask, self._expression(steps, frame))

    def lower(self, instructions):
        for instruction in instructions:
            if isinstance(instruction, _BlockCall):
                start = self._offset[instruction.name]
                # FB-Pins sind nur im FB selbst lesbar, Ausgänge erst im
                # nachfolgenden Rumpf beschreiben. Alte Ausgänge bleiben sichtbar.
                for slot, pins in instruction.pins:
                    self._assignment(str(start + slot), None, pins)
                for slot, steps in self._definitions[instruction.kind].body:
                    self._assignment(str(start + slot), None, steps, start)
            else:
                target, mask, steps = instruction
                if mask is None:
                    target = str(self._offset[target])
                self._assignment(target, mask, steps)
        if not self.size:
            raise CapacityError
        # Nur die Speicheraufteilung wird während der Scans noch gebraucht.
        result, self.instructions = self.instructions, []
        return result
