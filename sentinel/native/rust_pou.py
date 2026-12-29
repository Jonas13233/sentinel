"""Bereits validierte reine BOOL-POUs beim Laden in lineare Anweisungen auflösen."""

from struct import Struct

from runtime import _BlockCall, _LocalRef, _WordAssignment
from sentinel.native.rust_analog import compile_analog
from sentinel.native.rust_blocks import BlockImage, compile_blocks, unpack_block
from sentinel.languages.st_blocks import BlockState
from sentinel.languages.st_pou import FrameRef, FunctionCall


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
            if type(value) is bool or isinstance(value, BlockState):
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
            elif isinstance(step, _LocalRef) and step.block_attr and step.name not in self._offset:
                # Analogplan: Q, VALID, LIMIT und FAULT liegen hinter den BOOL-Frames.
                stack.append((step,))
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

    def lower(self, instructions, *, allow_empty=False):
        for instruction in instructions:
            if isinstance(instruction, _WordAssignment):
                self.instructions.append(instruction)
            elif isinstance(instruction, _BlockCall) and instruction.kind not in self._definitions:
                # Alle Funktionsresultate beider Pins bis zum gemeinsamen
                # Aufruf erhalten; ein Reset darf das Signal nicht überschreiben.
                self._next = self._persistent
                pins = tuple((pin, self._expression(value, None) if isinstance(value, tuple) else value)
                             for pin, value in instruction.pins)
                name = str(self._offset.get(instruction.name, instruction.name))
                self.instructions.append(_BlockCall(name, instruction.kind, pins))
            elif isinstance(instruction, _BlockCall):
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
        if not self.size and not allow_empty:
            raise CapacityError
        # Nur die Speicheraufteilung wird während der Scans noch gebraucht.
        result, self.instructions = self.instructions, []
        return result

    def compile_timed(self, instructions, addresses, encode):
        lowered = self.lower(instructions)
        slots = tuple(map(str, range(self.size)))
        code, records, size = compile_blocks(lowered, addresses, slots, encode)
        layout = {}
        for name, start, end in self._fields:
            if end is None:
                layout[name] = (*records[str(start)], None)
            else:
                # Auch ein leerer FB ist zulässig und belegt keinen Slot.
                layout[name] = (start, None, False, Struct(f"{end - start}?"))
        return [self._persistent, *code], layout, size


def compile_pou_analog(instructions, addresses, initial, definitions, encode):
    # Nur BOOL-Merker und eigene Instanzen flach ablegen. Alle übrigen
    # Bausteine behalten ihre Namen und das gemeinsame Analog-Zustandsformat.
    variables = {name: v for name, v in initial.items() if type(v) in (bool, tuple)}
    frames = BooleanFrames(variables, definitions)
    lowered = frames.lower(instructions, allow_empty=True)
    slots = [str(i) for i in range(frames.size)]
    slots.extend(name for name in initial if name not in variables)
    code, records, size, _ = compile_analog(lowered, addresses, slots, encode, framed=True)
    layout = {name: records.get(name) for name in initial}
    for name, start, end in frames._fields:
        layout[name] = (start, None, None if end is None else Struct(f"{end - start}?"))
    return [frames._persistent, *code], layout, size


class TimedFrames(BlockImage):
    """Ein gemeinsames Abbild; private Instanz-Tupel erst bei Bedarf auspacken."""

    __slots__ = ()

    def __getitem__(self, name):
        slot, offset, counter, frame = self.layout[name]
        if frame is not None:
            return frame.unpack_from(self.data, slot)
        value = bool(self.data[slot])
        return value if offset is None else unpack_block(self.data, offset, value, counter)

    @staticmethod
    def pack_stopped(current, layout, size):
        image = bytearray(size)
        for name, (slot, offset, _, frame) in layout.items():
            value = current[name]
            if frame is not None:
                frame.pack_into(image, slot, *value)
            else:
                image[slot] = value if offset is None else value.q
        return image
