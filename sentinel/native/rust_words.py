"""Gemeinsames Übergabeformat für die lokalen Rust-Telemetriecodecs."""

from itertools import chain
import struct


def pack_words(words, *, allowed=None):
    """Native u16-Tripel. Die Rust-Seite prüft Adressbereich und Duplikate."""
    if type(words) is not tuple or len(words) > 125:
        raise ValueError
    for row in words:
        if type(row) is not tuple or len(row) != 3:
            raise ValueError
        address, inputs, outputs = row
        # Keine implizite Umwandlung von BOOL, __index__ oder fremden Zeilentypen.
        if type(address) is not int or type(inputs) is not int or type(outputs) is not int:
            raise ValueError
        if allowed is not None and address not in allowed:
            raise ValueError
    # Ohne Abschneiden: pack weist negative und zu große Werte zurück.
    return struct.pack(f"={3 * len(words)}H", *chain.from_iterable(words))
