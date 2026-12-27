"""Optionale native BOOL-Auswertung; nie aus dem Projekt oder per HTTP laden."""

import ctypes
from operator import itemgetter
from pathlib import Path
from struct import Struct


LIBRARY = Path(__file__).resolve().with_name("libsentinel_scan.so")
_OPS = {"NOT": 3, "AND": 4, "XOR": 5, "OR": 6}
_WORD = ctypes.c_uint32
_BUFFER = ctypes.POINTER(_WORD)


def _encode(instructions, addresses):
    indexes = {address: i for i, address in enumerate(addresses)}
    code = []
    for address, mask, steps in instructions:
        for step in steps:
            if isinstance(step, tuple):
                source, bit = step
                code.append((2 << 16) | (indexes[source] << 8) | (bit.bit_length() - 1))
            elif type(step) is bool:
                code.append(int(step) << 16)
            else:
                code.append(_OPS[step] << 16)
        code.append((7 << 16) | (indexes[address] << 8) | (mask.bit_length() - 1))
    return code


class RustScan:
    """Einmal beim ausdrücklich gewählten Start aus dem geschützten Codeverzeichnis laden."""

    def __init__(self, *, force=False):
        self._force = force
        try:
            self._lib = ctypes.CDLL(str(LIBRARY))
            self._execute = self._lib.sentinel_bool_scan_v1
        except (OSError, AttributeError) as exc:
            raise ValueError("Rust-Scankern nicht verfügbar. libsentinel_scan.so und ABI v1 prüfen.") from exc
        self._execute.argtypes = [_BUFFER, ctypes.c_size_t, _BUFFER, _BUFFER, ctypes.c_size_t]
        self._execute.restype = ctypes.c_int

    def compile(self, instructions, addresses):
        count = len(addresses)
        # Bei kurzen Programmen ist der Pufferwechsel teurer als die Python-Auswertung.
        if not self._force and sum(1 + len(steps) for _, _, steps in instructions) < 32 + 3 * count:
            return None
        code = _encode(instructions, addresses)
        size = len(code)
        # Alle Puffer sind typisiert; keine Zeiger auf Python-Objekte oder globale Scanpuffer.
        program = (_WORD * size)(*code)
        image = _WORD * count
        layout = Struct(f"={count}I")
        words = itemgetter(*addresses)
        execute = self._execute

        def evaluate(inputs):
            before = (image.from_buffer_copy(layout.pack(*words(inputs))) if count > 1
                      else image(words(inputs)))
            after = image()
            if execute(program, size, before, after, count) != 0:
                raise ValueError("Rust-Scankern hat das Programm oder Abbild abgewiesen.")
            return dict(zip(addresses, layout.unpack(after)))

        return evaluate
