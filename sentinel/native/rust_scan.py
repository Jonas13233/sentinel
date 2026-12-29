"""Optionale native BOOL-Auswertung; nie aus dem Projekt oder per HTTP laden."""

import ctypes
from operator import gt, itemgetter
from pathlib import Path
from struct import Struct
import warnings

from runtime import _LocalRef, _WordScan
from sentinel.native.rust_analog import AnalogImage, compile_analog, pack_stopped as pack_analog
from sentinel.native.rust_blocks import BlockImage, compile_blocks, pack_stopped
from sentinel.native.rust_pou import BooleanFrames, CapacityError, TimedFrames, compile_pou_analog
from sentinel.native.rust_sfc import compile_sfc


LIBRARY = Path(__file__).resolve().parents[2] / "libsentinel_scan.so"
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


def _flow_code(language, plan, addresses):
    """Topologisch ausführen, Stromfluss in ursprünglicher Graphreihenfolge ablegen."""
    stations = {a: i for i, a in enumerate(addresses)}
    code = []

    def signal(op, address, mask):
        return (op << 16) | (stations[address] << 8) | (mask.bit_length() - 1)

    read, write = 8 << 16, 9 << 16
    if language == "FUP":
        for slot, kind, args in plan:
            if kind == "IN":
                code.append(signal(2, *args))
            elif kind == "OUT":
                address, mask, source = args
                code.extend((read | source, signal(7, address, mask), read | source))
            else:
                code.extend(read | arg for arg in args)
                code.append(_OPS[kind] << 16)
            code.append(write | slot)
        return code, len(plan)
    if language != "KOP":
        raise ValueError("Kein KOP- oder FUP-Plan.")

    # Pro Kontakt zwei Slots (Rohwert und Stromfluss), danach je Abschnitt
    # ein Slot für die Vereinigung aller Zweigenden. Letzter Abschnitt = Spule.
    slot = 0
    for target, mask, sections in plan:
        supply = 1 << 16  # TRUE
        for branches in sections:
            ends = []
            for contacts in branches:
                flow = supply
                for address, bit, negated in contacts:
                    code.extend((signal(2, address, bit), write | slot, flow, read | slot))
                    if negated:
                        code.append(_OPS["NOT"] << 16)
                    code.extend((_OPS["AND"] << 16, write | (slot + 1)))
                    flow = read | (slot + 1)
                    slot += 2
                ends.append(flow)
            code.extend(ends)
            code.extend([_OPS["OR"] << 16] * (len(ends) - 1))
            code.append(write | slot)
            supply = read | slot
            slot += 1
        code.extend((supply, signal(7, target, mask)))
    return code, slot


class _ProfileProgram:
    """Ein Plan, private Puffer pro Aufruf, Eingangs- und Sollwörter getrennt."""

    def __init__(self, execute, code, addresses, widths):
        self._execute = execute
        self._code = (_WORD * len(code))(*code)
        self._addresses = tuple(addresses)
        self._widths = bytes(widths)
        if len(self._addresses) != len(self._widths):
            raise ValueError("Unvollständiges DP-Prüfprofil.")
        self._limits = tuple(65535 if width == 2 else 0 for width in self._widths)
        self._image = _WORD * (2 * len(self._widths))
        self._unpack = Struct(f"={2 * len(self._widths)}I").unpack

    def decode_scan(self, data):
        if type(data) is not bytes:
            raise ValueError("DP-Eingangsbytes erwartet.")
        image = self._image()
        n = len(self._widths)
        if self._execute(self._code, len(self._code), self._widths, n,
                         data, len(data), image, len(image)) != 0:
            raise ValueError("Rust-Scankern hat das DP-Abbild oder Programm abgewiesen.")
        words = self._unpack(image)
        outputs = words[n:]
        if any(map(gt, outputs, self._limits)):
            raise ValueError("Rust-Sollabbild passt nicht zum DP-Prüfprofil.")
        return dict(zip(self._addresses, words)), dict(zip(self._addresses, outputs))

    def __call__(self, inputs):
        data = b"".join(inputs[a].to_bytes(size, "little")
                        for a, size in zip(self._addresses, self._widths))
        decoded, outputs = self.decode_scan(data)
        if decoded != inputs:
            raise ValueError("DP-Eingangsbild von Rust und Python weicht ab.")
        return outputs


class RustScan:
    """Einmal beim ausdrücklich gewählten Start aus dem geschützten Codeverzeichnis laden."""

    def __init__(self, *, force=False):
        self._force = force
        try:
            self._lib = ctypes.CDLL(str(LIBRARY))
            self._execute = self._lib.sentinel_bool_scan_v1
            self._execute_memory = self._lib.sentinel_bool_scan_v2
            self._execute_flow = self._lib.sentinel_flow_scan_v1
            self._execute_pou = self._lib.sentinel_pou_scan_v1
            self._execute_blocks = self._lib.sentinel_blocks_scan_v1
            self._execute_pou_blocks = getattr(self._lib, "sentinel_pou_blocks_scan_v1", None)
            self._execute_analog = self._lib.sentinel_analog_scan_v1
            self._execute_pou_analog = getattr(self._lib, "sentinel_pou_analog_scan_v1", None)
            self._execute_mixed = getattr(self._lib, "sentinel_mixed_scan_v1", None)
            self._execute_dp = getattr(self._lib, "sentinel_dp_scan_v1", None)
            self._execute_sfc = getattr(self._lib, "sentinel_sfc_step_v1", None)
        except (OSError, AttributeError) as exc:
            raise ValueError("Rust-Scankern nicht verfügbar. libsentinel_scan.so neu bauen.") from exc
        self._execute.argtypes = [_BUFFER, ctypes.c_size_t, _BUFFER, _BUFFER, ctypes.c_size_t]
        self._execute.restype = ctypes.c_int
        self._execute_memory.argtypes = [*self._execute.argtypes, ctypes.POINTER(ctypes.c_ubyte), ctypes.c_size_t]
        self._execute_memory.restype = ctypes.c_int
        self._execute_flow.argtypes = self._execute_memory.argtypes
        self._execute_flow.restype = ctypes.c_int
        self._execute_pou.argtypes = self._execute_memory.argtypes
        self._execute_pou.restype = ctypes.c_int
        self._execute_blocks.argtypes = [*self._execute_memory.argtypes, ctypes.c_uint64]
        self._execute_blocks.restype = ctypes.c_int
        if self._execute_pou_blocks is not None:
            self._execute_pou_blocks.argtypes = self._execute_blocks.argtypes
            self._execute_pou_blocks.restype = ctypes.c_int
        self._execute_analog.argtypes = self._execute_blocks.argtypes
        self._execute_analog.restype = ctypes.c_int
        if self._execute_pou_analog is not None:
            self._execute_pou_analog.argtypes = self._execute_blocks.argtypes
            self._execute_pou_analog.restype = ctypes.c_int
        if self._execute_mixed is None:
            warnings.warn("Älterer Rust-Kern: Standard-/Analog-Mischprogramme bleiben in Python.",
                          RuntimeWarning, stacklevel=2)
        else:
            self._execute_mixed.argtypes = self._execute_blocks.argtypes
            self._execute_mixed.restype = ctypes.c_int
        if self._execute_dp is not None:
            self._execute_dp.argtypes = [_BUFFER, ctypes.c_size_t, ctypes.c_char_p, ctypes.c_size_t,
                                         ctypes.c_char_p, ctypes.c_size_t, _BUFFER, ctypes.c_size_t]
            self._execute_dp.restype = ctypes.c_int

        if self._execute_sfc is not None:
            self._execute_sfc.argtypes = [_WORD] * 5
            self._execute_sfc.restype = ctypes.c_uint64

    def compile_sfc(self, plan, addresses):
        if self._execute_sfc is None:
            return None
        return compile_sfc(plan, addresses, self._execute_sfc)

    def compile_graph(self, language, plan, addresses):
        if language not in ("KOP", "FUP"):
            return None
        code, slots = _flow_code(language, plan, addresses)
        threshold = (52 if language == "FUP" else 112) + 2 * len(addresses)
        if not self._force and slots < threshold:
            return None
        return self._bind(code, addresses, flow_slots=slots)

    def compile(self, instructions, addresses, names=(), *, profile_widths=None):
        count = len(addresses)
        slots = len(names)
        if slots > 256:
            raise ValueError("Höchstens 256 BOOL-Merker.")
        # Bei kurzen Programmen ist der Pufferwechsel teurer als die Python-Auswertung.
        threshold = 32 + 3 * count + (16 + slots if slots else 0)
        if not self._force and sum(1 + len(steps) for _, _, steps in instructions) < threshold:
            return None
        code = _encode(instructions, addresses, names)
        if profile_widths is not None and self._execute_dp is not None:
            if (slots or not 1 <= count <= 32 or len(profile_widths) != count
                    or any(type(w) is not int or w not in (2, 4) for w in profile_widths)):
                raise ValueError("Ungültige Eingangsbreiten im DP-Prüfprofil.")
            return _ProfileProgram(self._execute_dp, code, addresses, profile_widths)
        # Kleine Bilder kosten als zusätzlicher Byte-Schnappschuss mehr als
        # die Prüfung des Dictionarys. Keine Änderung der nativen Kernwahl.
        word_plan = instructions if _WordScan.supports(count) and not slots and profile_widths is None else None
        return self._bind(code, addresses, names=names, word_plan=word_plan)

    def compile_profile(self, instructions, addresses, widths):
        return self.compile(instructions, addresses, profile_widths=widths)

    def compile_pous(self, instructions, addresses, initial, definitions):
        try:
            frames = BooleanFrames(initial, definitions)
            assignments = frames.lower(instructions)
        except CapacityError:
            return None
        if not self._force and frames.size + 48 + 3 * len(addresses) > sum(
                1 + len(steps) for _, _, steps in assignments):
            return None
        names = tuple(map(str, range(frames.size)))
        code = _encode(assignments, addresses, names)
        return self._bind(code, addresses, names=names, frames=frames)

    def compile_pou_blocks(self, instructions, addresses, initial, definitions):
        if self._execute_pou_blocks is None:
            return None
        try:
            frames = BooleanFrames(initial, definitions)
            code, fields, size = frames.compile_timed(instructions, addresses, _encode)
        except CapacityError:
            return None
        if len(code) > 65536 or (not self._force and len(code) < 38 + 2 * len(addresses)):
            return None
        blocks = (fields, size, TimedFrames, TimedFrames.pack_stopped, self._execute_pou_blocks)
        return self._bind(code, addresses, blocks=blocks)

    def compile_blocks(self, instructions, addresses, initial):
        code, fields, size = compile_blocks(instructions, addresses, initial, _encode)
        if len(code) > 65536 or (not self._force and len(code) < 56 + 2 * len(addresses)):
            return None
        return self._bind(code, addresses, blocks=(fields, size, BlockImage, pack_stopped, self._execute_blocks))

    def compile_pou_analog(self, instructions, addresses, initial, definitions):
        if self._execute_pou_analog is None:
            return None
        try:
            code, fields, size = compile_pou_analog(instructions, addresses, initial, definitions, _encode)
        except CapacityError:
            return None
        if len(code) > 65536 or (not self._force and len(code) < 42 + 2 * len(addresses)):
            return None
        blocks = (fields, size, AnalogImage, pack_analog, self._execute_pou_analog)
        return self._bind(code, addresses, blocks=blocks)

    def compile_analog(self, instructions, addresses, initial):
        code, fields, size, mixed = compile_analog(instructions, addresses, initial, _encode)
        if len(code) > 65536 or (not self._force and len(code) < 64 + 2 * len(addresses)):
            return None
        execute = self._execute_mixed if mixed else self._execute_analog
        if execute is None:
            return None
        return self._bind(code, addresses, blocks=(fields, size, AnalogImage, pack_analog, execute))

    def _bind(self, code, addresses, *, names=(), flow_slots=0, frames=None, blocks=None, word_plan=None):
        count = len(addresses)
        slots = len(names)
        size = len(code)
        # Alle Puffer sind typisiert; keine Zeiger auf Python-Objekte oder globale Scanpuffer.
        program = (_WORD * size)(*code)
        image = _WORD * count
        layout = Struct(f"={count}I")
        words = itemgetter(*addresses)
        execute = self._execute

        if count == 1:
            def input_image(inputs):
                return image(words(inputs))
        else:
            def input_image(inputs):
                return image.from_buffer_copy(layout.pack(*words(inputs)))

        if blocks is not None:
            fields, length, image_type, pack, execute_blocks = blocks
            buffer = ctypes.c_ubyte * length

            def evaluate_blocks(inputs, current, now):
                before = input_image(inputs)
                after = image()
                if isinstance(current, BlockImage):
                    if type(current) is not image_type or current.layout is not fields:
                        raise ValueError("Fremdes Bausteinabbild.")
                    raw = current.data
                else:
                    raw = pack(current, fields, length)
                pending = buffer.from_buffer_copy(raw)
                if execute_blocks(program, size, before, after, count, pending, length, now) != 0:
                    raise ValueError("Rust-Scankern hat den Standardbausteinplan oder Zustand abgewiesen.")
                return dict(zip(addresses, layout.unpack(after))), image_type(fields, bytes(pending))

            return evaluate_blocks

        if flow_slots:
            sample = ctypes.c_ubyte * flow_slots
            unpack = Struct(f"={flow_slots}?").unpack
            execute_flow = self._execute_flow

            def evaluate_flow(inputs):
                before = input_image(inputs)
                after = image()
                flow = sample()
                if execute_flow(program, size, before, after, count, flow, flow_slots) != 0:
                    raise ValueError("Rust-Scankern hat den Stromflussplan abgewiesen.")
                return dict(zip(addresses, layout.unpack(after))), unpack(flow)

            return evaluate_flow

        if slots:
            memory = ctypes.c_ubyte * slots
            values = Struct(f"={slots}?")
            get = itemgetter(*names) if frames is None else None
            execute_memory = self._execute_memory if frames is None else self._execute_pou

            def evaluate_memory(inputs, current, now):
                before = input_image(inputs)
                after = image()
                if frames is not None:
                    pending = memory.from_buffer_copy(values.pack(*frames.flatten(current)))
                else:
                    pending = (memory.from_buffer_copy(values.pack(*get(current))) if slots > 1
                               else memory(get(current)))
                if execute_memory(program, size, before, after, count, pending, slots) != 0:
                    raise ValueError("Rust-Scankern hat das Programm oder Merkerabbild abgewiesen.")
                cells = values.unpack(pending)
                state = frames.restore(cells) if frames is not None else dict(zip(names, cells))
                return dict(zip(addresses, layout.unpack(after))), state

            return evaluate_memory

        def evaluate(inputs):
            before = input_image(inputs)
            after = image()
            if execute(program, size, before, after, count) != 0:
                raise ValueError("Rust-Scankern hat das Programm oder Abbild abgewiesen.")
            if word_plan is not None:
                return bytes(after)
            return dict(zip(addresses, layout.unpack(after)))

        if word_plan is not None:
            return _WordScan(word_plan, tuple(addresses), evaluate)
        return evaluate
