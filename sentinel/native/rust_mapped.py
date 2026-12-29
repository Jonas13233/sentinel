"""Native Bitprojektion für den lokalen V2-Speicherlauf, ohne Gerätetreiber."""

import ctypes
from operator import itemgetter
from struct import Struct

from runtime import ScanError
from sentinel.native.rust_scan import LIBRARY


def _load():
    try:
        project = ctypes.CDLL(str(LIBRARY)).sentinel_mapped_io_v1
        project.argtypes = [ctypes.c_char_p, ctypes.c_size_t, ctypes.c_char_p, ctypes.c_size_t,
                            ctypes.POINTER(ctypes.c_uint32), ctypes.c_size_t]
        project.restype = ctypes.c_size_t
        return project
    except (OSError, AttributeError) as exc:
        raise ValueError("Rust-E/A nicht verfügbar. libsentinel_scan.so neu bauen.") from exc


def _bind(project, header, sources, targets, route):
    code = bytearray(header)
    for a, mask, target, bit in route.channels:
        code.extend((sources[a], mask.bit_length() - 1, targets[target], bit.bit_length() - 1))
    program = bytes(code)
    addresses = route.addresses
    count = len(addresses)
    buffer = (ctypes.c_uint32 * count).from_buffer_copy
    invalid = b"\xff" * (4 * count)
    unpack = Struct(f"={count}I").unpack

    def execute(data):
        # Auch eine fälschlich gemeldete Vollschreibung eines Nullbildes erkennen.
        result = buffer(invalid)
        try:
            written = project(program, len(program), data, len(data), result, count)
        except Exception as exc:
            raise ScanError("Rust-E/A-Aufruf fehlgeschlagen.") from exc
        values = unpack(result)
        if type(written) is not int or written != count or max(values) > 65535:
            raise ScanError("Rust-E/A-Abbild unvollständig oder ungültig.")
        return dict(zip(addresses, values))

    return execute


def bind_routes(plan, incoming, outgoing):
    """Nur für bereits vollständig geprüfte, unveränderliche Zuordnungen in STOP."""
    project = _load()
    logical, mixed = incoming.addresses, plan.addresses
    sizes = bytes(layout.input_bytes for _, layout in plan.stations)
    header = bytes((len(logical), len(mixed))) + sizes
    bus = {a: i for i, a in enumerate(mixed)}
    st = {a: i for i, a in enumerate(logical)}
    read = _bind(project, b"\x00" + header, bus, st, incoming)
    write = _bind(project, b"\x01" + header, st, bus, outgoing)
    pack = Struct(f"<{len(logical)}H").pack
    get_inputs = itemgetter(*mixed)
    get_outputs = itemgetter(*logical)

    def inputs(replies):
        # Der Aufrufer prüft jede einzelne Nutzdatenlänge mit Plan.words.
        data = get_inputs(replies)
        return read(data if len(mixed) == 1 else b"".join(data))

    def outputs(words):
        # Vollständige, typgeprüfte ST-Rückgabe in Stationsreihenfolge.
        data = get_outputs(words)
        return write(pack(data) if len(logical) == 1 else pack(*data))

    return inputs, outputs
