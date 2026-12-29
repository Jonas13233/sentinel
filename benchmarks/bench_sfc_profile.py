"""V5-Kanalprobe lokal einschließlich Runtime.scan und Abbildvergleich. Kein Bus."""

from statistics import median
from time import perf_counter_ns

from sentinel.native.rust_scan import RustScan
from sfc_profile import _Probe, probe
from tests.projects.test_sfc_profile import CHANNELS, SOURCE, SEQUENCE, cycle, large


def measure(label, pair, images, repeat, backend):
    reference = probe(*pair, images)
    if reference != probe(*pair, images, rust_backend=backend):
        raise ValueError("Python und Rust liefern unterschiedliche Folgen.")
    totals = [[], []]
    scans = [[], []]
    for slot in (0, 1, 1, 0) * 2:
        binding = backend if slot else None
        total = elapsed = 0
        for _ in range(repeat):
            start = perf_counter_ns()
            job = _Probe(*pair, binding)
            ready = perf_counter_ns()
            result = job.run(images)
            end = perf_counter_ns()
            if result != reference:
                raise ValueError("Abweichende Probe.")
            total += end - start
            elapsed += end - ready
        totals[slot].append(total / repeat / 1000)
        scans[slot].append(elapsed / repeat / len(images) / 1000)
    print(f"{label} | " + " | ".join(f"{median(blocks):.2f}" for blocks in (*totals, *scans)))


def historical(backend):
    from sfc_profile import _historical
    from tests.projects.test_sfc_replay import EXAMPLE, RAW, seal, series

    print("ST + SFC bis Bericht im RAM | gesamt µs Python | Rust-Tabelle")
    for data, count, repeat in ((EXAMPLE.read_bytes(), 7, 100),
                                (seal(series([f"{i*39}.000000" for i in range(256)])), 256, 20)):
        reference = _historical(SOURCE, CHANNELS, RAW, data, None)
        totals = [[], []]
        for slot in (0, 1, 1, 0) * 2:
            binding = backend if slot else None
            elapsed = 0
            for _ in range(repeat):
                start = perf_counter_ns()
                result = _historical(SOURCE, CHANNELS, RAW, data, binding)
                elapsed += perf_counter_ns() - start
                if result.replace("in STOP geprüfte Rust-Tabelle", "Python") != reference:
                    raise ValueError("Abweichende Nachrechnung.")
            totals[slot].append(elapsed / repeat / 1000)
        print(f"{count} Bilder | " + " | ".join(f"{median(blocks):.2f}" for blocks in totals))


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--verlauf", action="store_true", help="Auch den vollständigen ST/SFC-Vergleich messen")
    args = parser.parse_args()
    native = RustScan()
    print("Probe | gesamt µs Python | Rust | je Bild ohne Bindung µs Python | Rust")
    measure("Beispiel, 7 Bilder", (SOURCE, CHANNELS), SEQUENCE, 100, native)
    measure("Beispiel, 256 Bilder", (SOURCE, CHANNELS), (SEQUENCE * 37)[:256], 20, native)
    measure("32 Schritte, 256 Bilder", large(), [cycle(True)] * 128 + [cycle(False)] * 128, 10, native)
    if args.verlauf:
        historical(native)
