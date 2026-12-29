"""Vollständige BOOL-Scans mit identischen Eingaben, ohne Dienste und Geräte."""

from statistics import median
from time import perf_counter_ns

from runtime import Runtime
from sentinel.native.rust_scan import RustScan


def scenario(count, assignments):
    addresses = tuple(a for a in range(125, -1, -1) if a != 2)[:count]
    lines = []
    for pos in range(assignments):
        station = pos % count
        bit = (pos // count) % 16
        lines.append(f"S{addresses[station]}.Q{bit} := S{addresses[station-1]}.I{bit};")
    program = "\n".join(lines)
    images = [{a: ((a + 11) * (n * 257 + 19)) & 65535 for a in reversed(addresses)} for n in range(256)]
    return addresses, program, images


def measure(count, assignments, backend):
    addresses, program, images = scenario(count, assignments)
    reference, native = Runtime(addresses), Runtime(addresses)
    for core in (reference, native):
        core.set_program(program)
    if not native.enable_rust_scan(backend):
        raise ValueError("Keine native Auswahl")
    rounds = max(512, 65536 // assignments)
    try:
        for core in (reference, native):
            core.set_mode("RUN")
        for n, image in enumerate(images):
            if reference.scan(image, now_ns=n) != native.scan(image, now_ns=n):
                raise ValueError("Abweichende Ausgangswörter")
        times = {reference: [], native: []}
        for block in range(10):
            start = 256 + block * rounds
            for core in (native, reference) if block % 2 else (reference, native):
                before = perf_counter_ns()
                for n in range(start, start + rounds):
                    core.scan(images[n & 255], now_ns=n)
                times[core].append((perf_counter_ns() - before) / rounds / 1000)
            if reference.station_words() != native.station_words():
                raise ValueError("Abweichendes Stationsbild")
    finally:
        reference.set_mode("STOP")
        native.set_mode("STOP")
    print(f"{count:3} Stationen | {assignments:4} Zuweisungen | "
          f"Python {median(times[reference]):8.3f} µs | Rust {median(times[native]):8.3f} µs")


if __name__ == "__main__":
    backend = RustScan()
    for stations in (1, 2, 4, 8, 12, 16, 32, 64, 125):
        measure(stations, (32 + 3 * stations + 1) // 2, backend)
    measure(125, 2000, backend)
