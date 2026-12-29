"""Gesamter Mischprofilaufruf inkl. Runtime.scan und Abbildübergabe, kein Bus."""

import json
from statistics import median
from time import perf_counter_ns
from types import SimpleNamespace

from dp_profile import ProfileScan
from sentinel.native.rust_scan import RustScan


def scenario(count, assignments):
    stations = [{"address": a, "ident": 21 if a == count else 23} for a in range(1, count + 1)]
    text = "\n".join(f"S{1 + i // 16}.Q{i % 16} := S{count}.I{i % 32};" for i in range(assignments))
    raw = json.dumps(dict(format="sentinel-dp-shadow", version=1, master=0,
                          stations=stations, program=text)).encode()
    frames = [{a: ((i * 331 + a * 113) & 65535).to_bytes(2, "little")
               for a in range(count - 1, 0, -1)} for i in range(256)]
    for i, replies in enumerate(frames):
        replies[count] = ((i * 0x10607AD) & 0xFFFFFFFF).to_bytes(4, "little")
    return raw, frames


def compare(count, assignments, backend):
    raw, frames = scenario(count, assignments)
    # Nur die bisherige Wort-Schnittstelle anbieten, gleiche Bibliothek und gleiche IR.
    words = SimpleNamespace(compile=backend.compile)
    scans = [ProfileScan(raw, rust_backend=b) for b in (None, words, words, backend)]
    if not scans[1].native or scans[1].native_inputs or not scans[3].native_inputs:
        raise ValueError("Für diesen Vergleich den Rust-Kern neu bauen.")

    def sample(index, replies, now):
        scan = scans[index]
        if index == 1:  # Früherer Ablauf: für den Verlauf nochmals dekodieren.
            result = scan.evaluate(replies, now_ns=now)
            return scan.plan.words(replies), result
        return scan.evaluate(replies, now_ns=now, with_inputs=True)

    for i, replies in enumerate(frames):
        samples = [sample(index, replies, i) for index in range(4)]
        if any(s != samples[0] for s in samples[1:]):
            raise ValueError("Abweichende Eingänge oder Rechenergebnisse.")

    def measure(index, base):
        start = perf_counter_ns()
        for i in range(base, base + 2048):
            sample(index, frames[i & 255], i)
        return (perf_counter_ns() - start) / 2048 / 1000

    times = [[], [], [], []]
    for block in range(8):
        order = [(block + i) % 4 for i in range(4)]
        if block >= 4:
            order.reverse()
        for index in order:
            times[index].append(measure(index, 256 + block * 2048))
    for scan in scans:
        scan.stop()
    print(f"{count:2d} Stationen, {assignments:3d} Zuweisungen: " +
          " / ".join(f"{median(t):.2f}" for t in times) + " µs")


if __name__ == "__main__":
    forced = RustScan(force=True)
    print("Python / Rust mit zweimaliger bzw. einmaliger Python-Dekodierung / Rust mit DP-Dekodierung")
    for n, size in ((3, 1), (3, 32), (16, 128), (32, 256)):
        compare(n, size, forced)
