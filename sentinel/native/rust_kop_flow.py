"""JSON nur für übernommene KOP-Stromflusswerte, nie für Eingänge oder Plandaten."""

import ctypes
import json

from sentinel.languages.kop import observation_state
from sentinel.native.rust_scan import LIBRARY


_CAPACITY = 64 * 1024


def _image(data, plan):
    # Gleiche Slotfolge wie rust_scan._flow_code: Rohwert, Durchgang,
    # nach allen Zweigen der Sammelpunkt. Keine erneute Operandenauswertung.
    if not data or not 1 <= len(plan) <= 16:
        raise ValueError("Leere KOP-Probe oder ungültiger Plan.")
    shape = bytearray([len(plan)])
    flat = type(data[0]) is bool
    if not flat and len(data) != len(plan):
        raise ValueError("Falsche Anzahl KOP-Netzwerke.")
    bits = bytearray()
    for i, (_, _, row) in enumerate(plan):
        shape.append(len(row))
        if not flat:
            samples, coil = data[i]
            if len(samples) != len(row) or samples[-1][1] is not coil:
                raise ValueError("KOP-Spule passt nicht zur Probe.")
        for j, branches in enumerate(row):
            lengths = tuple(map(len, branches))
            shape.append(len(branches))
            shape.extend(lengths)
            if not flat:
                paths, flow = samples[j]
                if tuple(map(len, paths)) != lengths:
                    raise ValueError("KOP-Zweige passen nicht zum Plan.")
                for branch in paths:
                    for value, passing in branch:
                        bits.append(value)
                        bits.append(passing)
                bits.append(flow)
    return bytes(shape), bytes(data if flat else bits)


class RustKopFlow:
    def __init__(self, *, force=False):
        self._force = force  # Nur Referenztests und Messung unterhalb der Schwelle.
        self._template = None
        try:
            self._lib = ctypes.CDLL(str(LIBRARY))
            self._encode = self._lib.sentinel_kop_json_v1
            self._encode.argtypes = [ctypes.c_char_p, ctypes.c_size_t, ctypes.c_char_p,
                                     ctypes.c_size_t, ctypes.POINTER(ctypes.c_char), ctypes.c_size_t]
            self._encode.restype = ctypes.c_int
        except (OSError, AttributeError) as exc:
            raise ValueError("Rust-KOP-Encoder nicht verfügbar. libsentinel_scan.so neu bauen.") from exc

    def accepts(self, plan):
        if self._force:
            return True
        contacts = 0
        for _, _, row in plan:
            for branches in row:
                contacts += sum(map(len, branches))
            if contacts >= 128:
                return True
        return False

    def __call__(self, data, plan):
        shape, bits = _image(data, plan)
        out = ctypes.create_string_buffer(_CAPACITY)
        size = self._encode(shape, len(shape), bits, len(bits), out, len(out))
        if not 0 < size <= _CAPACITY:
            raise ValueError("Rust-KOP-Encoder hat das Abbild abgewiesen.")
        body = out[:size]
        # Feste Schlüssel, nur BOOL-Werte, keine freien Zeichenketten.
        # Bei neuer Form einmal bytegenau mit der Referenz vergleichen.
        # Danach jede Klammer und jedes Feld gegen das Nullmuster prüfen.
        # Genau ein unveränderliches Paar, kein Projekt und keine Messwerte.
        template = self._template
        if template is None or template[0] != shape:
            expected = json.dumps(observation_state(data, plan), allow_nan=False).encode()
            if body != expected:
                raise ValueError("Rust-Antwort weicht von der KOP-Probe ab.")
            self._template = shape, body.replace(b"true", b"false")
        elif body.replace(b"true", b"false") != template[1]:
            raise ValueError("Rust-Antwort passt nicht zum KOP-Aufbau.")
        return body
