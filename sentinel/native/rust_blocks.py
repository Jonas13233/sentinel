"""Abbild und einmalige Übersetzung für die sieben Standard-FBs in scan_blocks.rs."""

from collections.abc import Mapping
from struct import Struct

from runtime import _BlockCall, _LocalRef
from sentinel.languages.st_blocks import BlockState


_RECORD = Struct("<BIQ")  # Flags, ET bzw. CV, Startzeit in ns
_PINS = {
    "R_TRIG": (1, "CLK", None, None),
    "F_TRIG": (2, "CLK", None, None),
    "CTU": (3, "CU", "R", "PV"),
    "CTD": (4, "CD", "LD", "PV"),
    "TON": (5, "IN", None, "PT"),
    "TOF": (6, "IN", None, "PT"),
    "TP": (7, "IN", None, "PT"),
}


class BlockImage(Mapping):
    """Unveränderliche Scanbytes. Python-Objekte erst beim Beobachten aufbauen."""

    __slots__ = ("layout", "data")

    def __init__(self, layout, data):
        self.layout = layout
        self.data = data

    def __len__(self):
        return len(self.layout)

    def __iter__(self):
        return iter(self.layout)

    def __getitem__(self, name):
        slot, offset, counter = self.layout[name]
        q = bool(self.data[slot])
        if offset is None:
            return q
        return unpack_block(self.data, offset, q, counter)

    def copy(self):
        return dict(self)

    def confirms_timer(self, name, *, high, start_ns, et, q):
        """Exakte Einzelstrecke: Q, IN, ungenutzter Reset und ein Timerdatensatz."""
        flags = int(high) | (2 if start_ns is not None else 0)
        expected = bytes((q, high, 0)) + _RECORD.pack(flags, et, start_ns or 0)
        return (self.layout == {name: (0, 3, False)}
                and type(self.data) is bytes and self.data == expected)


def unpack_block(data, offset, q, counter):
    flags, value, start = _RECORD.unpack_from(data, offset)
    return BlockState(q, 0 if counter else value, value if counter else 0,
                      bool(flags & 1), start if flags & 2 else None)


def compile_blocks(instructions, addresses, initial, encode):
    """Je FB ein Abschnitt mit vorgelagerten Zuweisungen und BOOL-Pins, dann Rest."""
    cells = len(initial)
    names = (*initial, "#IN", "#RESET")
    layout = {name: (idx, None, False) for idx, name in enumerate(initial)}
    code = [0, cells]
    segment = []

    def assign(target, mask, steps):
        # Q erscheint im BOOL-Teil genau wie ein Merker. Die Parserprüfung
        # lässt bei diesen Bausteinen keine anderen lesbaren Pins zu.
        segment.append((target, mask, tuple(
            _LocalRef(step.name) if isinstance(step, _LocalRef) and step.block_attr == "q" else step
            for step in steps)))

    for op in instructions:
        if not isinstance(op, _BlockCall):
            assign(*op)
            continue
        kind, signal, reset, literal = _PINS[op.kind]
        pins = dict(op.pins)
        assign("#IN", None, pins[signal])
        if reset:
            assign("#RESET", None, pins[reset])
        body = encode(segment, addresses, names)
        slot = layout[op.name][0]
        layout[op.name] = (slot, cells + 2 + code[0] * _RECORD.size, literal == "PV")
        code.extend((len(body), slot, kind, pins[literal] if literal else 0))
        code.extend(body)
        segment.clear()
        code[0] += 1
    code.extend(encode(segment, addresses, names))
    return code, layout, cells + 2 + code[0] * _RECORD.size


def pack_stopped(current, layout, size):
    # Nach STOP sind alle Standard-FBs initialisiert (CTD.Q ist TRUE).
    # RETAIN wird dagegen aus dem zuletzt übernommenen Zustand gelesen.
    image = bytearray(size)
    for name, (slot, offset, _) in layout.items():
        value = current[name]
        image[slot] = value if offset is None else value.q
    return image
