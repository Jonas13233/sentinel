"""Einmalige Übersetzung von Skalierern und PID-Reglern für scan_analog.rs."""

from struct import Struct

from runtime import _BlockCall, _LocalRef, _WordAssignment
from rust_blocks import BlockImage
from st_analog import SCALE_U16, ScaleState
from st_pid import PIDState


# Pro Aufruf drei BOOL-Slots (VALID, LIMIT, FAULT) und ein 25-Byte-Datensatz.
_SCALE = Struct("<HH")  # VALUE, RAW
_PID = Struct("<Hi?QQH")  # OUT, ERROR, ARMED, INTEGRAL, letzte Zeit, vorheriger PV
_FLAGS = ("valid", "limit", "fault")


class AnalogImage(BlockImage):
    __slots__ = ()

    def __getitem__(self, name):
        slot, offset, pid = self.layout[name]
        valid = bool(self.data[slot])
        if offset is None:
            return valid
        if not pid:
            value, raw = _SCALE.unpack_from(self.data, offset)
            return ScaleState(raw, value, valid)
        out, error, armed, integral, last, previous = _PID.unpack_from(self.data, offset)
        return PIDState(out, error, valid, bool(self.data[slot + 1]), bool(self.data[slot + 2]),
                        armed, integral, last, previous)


def pack_stopped(current, layout, size):
    image = bytearray(size)
    for name, (slot, offset, _) in layout.items():
        if offset is None:
            image[slot] = current[name]
    return image


def compile_analog(instructions, addresses, initial, encode):
    calls = [op for op in instructions if isinstance(op, _BlockCall)]
    indexes = {op.name: i for i, op in enumerate(calls)}
    stations = {a: i for i, a in enumerate(addresses)}
    variables = [name for name in initial if name not in indexes]
    flags = [(op.name, attr) for op in calls for attr in _FLAGS]
    names = (*variables, *flags, "#EN")
    size = len(names) + len(calls) * _PID.size
    layout = {}
    for name in initial:  # Sichtbare Reihenfolge ist die Deklarationsfolge.
        if name in indexes:
            i = indexes[name]
            layout[name] = (len(variables) + i * 3, len(names) + i * _PID.size, calls[i].kind != SCALE_U16)
        else:
            layout[name] = (variables.index(name), None, False)

    # QW ist nicht lesbar und hat genau einen Schreiber. Die endgültige
    # Übernahme kann deshalb hinter allen BOOL-Segmenten erfolgen.
    words = [op for op in instructions if isinstance(op, _WordAssignment)]
    code = [len(calls), len(variables), len(words)]
    for op in words:
        code.extend((indexes[op.instance], stations[op.address]))
    segment = []

    def assign(target, mask, steps):
        segment.append((target, mask, tuple(
            _LocalRef((step.name, step.block_attr)) if isinstance(step, _LocalRef) and step.block_attr else step
            for step in steps)))

    for op in instructions:
        if isinstance(op, _WordAssignment):
            continue
        if not isinstance(op, _BlockCall):
            assign(*op)
            continue
        pins = dict(op.pins)
        if op.kind == SCALE_U16:
            header = (1, stations[pins["IN"]], pins["RAW_MIN"], pins["RAW_MAX"], pins["OUT_MIN"], pins["OUT_MAX"])
        else:
            assign("#EN", None, pins["EN"])
            header = (2, indexes[pins["PV"]], pins["SP"], pins["KP"], pins["KI"], pins["KD"], pins["TS"], pins["MAX"])
        body = encode(segment, addresses, names)
        code.extend((len(body), *header))
        code.extend(body)
        segment.clear()
    code.extend(encode(segment, addresses, names))
    return code, layout, size
