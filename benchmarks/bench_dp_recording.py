"""Synthetische Doppelrunde ohne Adapter. Nur der Blockprüfer wechselt."""

from statistics import median
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter_ns

from sentinel.profibus.dp_diagnosis import standard
from dp_identify import Observation
from dp_profile import ProfileScan
from sentinel.profibus.dp_recording import Recording, RustBlocks
from tests.profibus.test_dp_profile import encode


def reference(du):
    """Dateiprofil V1 in Python, nur für Vergleich und Tests."""
    if type(du) is not bytes or not 6 <= len(du) <= 244:
        raise ValueError
    i, count = 6, 0
    while i < len(du):
        head = du[i]
        kind, length = divmod(head, 64)
        if kind == 2:
            length = 3
            count += 1
        elif kind == 3 or length <= kind:
            raise ValueError
        if i + length > len(du):
            raise ValueError
        if kind == 1:
            count += sum(bin(byte).count("1") for byte in du[i+1:i+length])
        i += length
    return count


def measure(directory, extra):
    plan = ProfileScan(encode()).plan
    rows = []
    rec = Recording(directory)
    for ms in (0, 100):
        # Feste synthetische Runden statt einer realen Wartezeit.
        rec._rounds.append((ms * 1_000_000, ms, []))
        for address, layout in plan.stations:
            du = bytes((8 if extra else 0, 4, 0, 255, 0, layout.ident)) + extra
            rec.observe(address, du)
            if ms == 0:
                rows.append(Observation(address, layout.ident, (standard(du[:6], 0),) * 2))

    native = RustBlocks()
    rec._blocks = reference
    expected = rec.encode(plan, rows)
    times = {reference: [], native: []}
    repeat = 2000
    for checker in (reference, native, native, reference) * 2:
        rec._blocks = checker
        assert checker(du) == reference(du) and rec.encode(plan, rows) == expected
        start = perf_counter_ns()
        for _ in range(repeat):
            rec.encode(plan, rows)
        times[checker].append((perf_counter_ns() - start) / repeat / 1000)
    print(f"{len(du):3} Bytes DU | {median(times[reference]):.2f} | {median(times[native]):.2f}")


if __name__ == "__main__":
    print("Zwei Runden mit drei Stationen, encode in µs | Python | Rust inkl. FFI")
    with TemporaryDirectory() as folder:
        for addition in (b"", bytes.fromhex("42 02 81 5f 21"), bytes([1]) * 238,
                         (b"\x7f" + bytes([255]) * 62) * 3 + b"\x71" + bytes([255]) * 48):
            measure(Path(folder), addition)
