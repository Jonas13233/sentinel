"""Optionale native BOOL-Auswertung; nie aus dem Projekt oder per HTTP laden."""

import ctypes
from operator import itemgetter
from pathlib import Path
from struct import Struct

from runtime import _LocalRef


LIBRARY = Path(__file__).resolve().with_name("libsentinel_scan.so")
_OPS = {"NOT": 3, "AND": 4, "XOR": 5, "OR": 6}
_WORD = ctypes.c_uint32
_BUFFER = ctypes.POINTER(_WORD)


def _encode(instructions, addresses, names):
    indexes = {address: i for i, address in enumerate(addresses)}
    slots = {name: i for i, name in enumerate(names)}
    code = []
    for address, mask, steps in instructions:
        for step in steps:
            if isinstance(step, tuple):
                source, bit = step
                code.append((2 << 16) | (indexes[source] << 8) | (bit.bit_length() - 1))
            elif type(step) is bool:
                code.append(int(step) << 16)
            elif isinstance(step, _LocalRef) and step.block_attr is None and step.block_slot is None:
                code.append((8 << 16) | slots[step.name])
            else:
                code.append(_OPS[step] << 16)
        if mask is None:
            code.append((9 << 16) | slots[address])
        else:
            code.append((7 << 16) | (indexes[address] << 8) | (mask.bit_length() - 1))
    return code


class RustScan:
    """Einmal beim ausdrücklich gewählten Start aus dem geschützten Codeverzeichnis laden."""

    def __init__(self, *, force=False):
        self._force = force
        try:
            self._lib = ctypes.CDLL(str(LIBRARY))
            self._execute = self._lib.sentinel_bool_scan_v1
            self._execute_memory = self._lib.sentinel_bool_scan_v2
        except (OSError, AttributeError) as exc:
            raise ValueError("Rust-Scankern nicht verfügbar. libsentinel_scan.so mit ABI v1/v2 neu bauen.") from exc
        self._execute.argtypes = [_BUFFER, ctypes.c_size_t, _BUFFER, _BUFFER, ctypes.c_size_t]
        self._execute.restype = ctypes.c_int
        self._execute_memory.argtypes = [*self._execute.argtypes, ctypes.POINTER(ctypes.c_ubyte), ctypes.c_size_t]
        self._execute_memory.restype = ctypes.c_int

    def compile(self, instructions, addresses, names=()):
        count = len(addresses)
        slots = len(names)
        if slots > 256:
            raise ValueError("Höchstens 256 BOOL-Merker.")
        # Bei kurzen Programmen ist der Pufferwechsel teurer als die Python-Auswertung.
        threshold = 32 + 3 * count + (16 + slots if slots else 0)
        if not self._force and sum(1 + len(steps) for _, _, steps in instructions) < threshold:
            return None
        code = _encode(instructions, addresses, names)
        size = len(code)
        # Alle Puffer sind typisiert; keine Zeiger auf Python-Objekte oder globale Scanpuffer.
        program = (_WORD * size)(*code)
        image = _WORD * count
        layout = Struct(f"={count}I")
        words = itemgetter(*addresses)
        execute = self._execute

        if slots:
            memory = ctypes.c_ubyte * slots
            values = Struct(f"={slots}?")
            get = itemgetter(*names)
            execute_memory = self._execute_memory

            def evaluate_memory(inputs, current):
                before = (image.from_buffer_copy(layout.pack(*words(inputs))) if count > 1
                          else image(words(inputs)))
                after = image()
                pending = (memory.from_buffer_copy(values.pack(*get(current))) if slots > 1
                           else memory(get(current)))
                if execute_memory(program, size, before, after, count, pending, slots) != 0:
                    raise ValueError("Rust-Scankern hat das Programm oder Merkerabbild abgewiesen.")
                return dict(zip(addresses, layout.unpack(after))), dict(zip(names, values.unpack(pending)))

            return evaluate_memory

        def evaluate(inputs):
            before = (image.from_buffer_copy(layout.pack(*words(inputs))) if count > 1
                      else image(words(inputs)))
            after = image()
            if execute(program, size, before, after, count) != 0:
                raise ValueError("Rust-Scankern hat das Programm oder Abbild abgewiesen.")
            return dict(zip(addresses, layout.unpack(after)))

        return evaluate
