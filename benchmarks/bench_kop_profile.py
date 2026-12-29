"""Lokale KOP-/FUP- und Zielscans sowie vollständige Offline-Vorschauen ohne Geräte."""

import argparse

from statistics import median
from time import perf_counter_ns

import profile_map as pm
from sentinel.native.rust_scan import RustScan
from tests.projects.test_kop_profile import CHANNELS, PROJECT, boundary, wide


def images(job):
    signals = sorted(key for key in job.mapped if key[1] == "I")
    for number in range(1 << len(signals)):
        inputs = dict.fromkeys(job.runtime.addresses, 0)
        words = dict.fromkeys(job.scan.plan.addresses, 0)
        for i, (station, port, mask) in enumerate(signals):
            if number & (1 << i):
                inputs[station] |= mask
                address, _, dest = job.mapped[station, port, mask]
                words[address] |= dest
        yield inputs, {a: words[a].to_bytes(layout.input_bytes, "little")
                       for a, layout in job.scan.plan.stations}


def compare(label, data, *, fup=False):
    language = "FUP" if fup else "KOP"
    preview = pm.preview_fup if fup else pm.preview_kop
    # Laden der Bibliothek wie beim CLI-Aufruf außerhalb der eigentlichen Vorschau.
    backends = (None, RustScan(), RustScan(force=True))
    jobs = [pm._verified(*data, kop=not fup, fup=fup, rust_backend=b) for b in backends]
    samples = list(images(jobs[0]))
    source, target = zip(*samples)
    count = max(512, len(samples))
    times = [[[] for _ in jobs] for _ in range(3)]
    try:
        for job in jobs:
            job.runtime.set_mode("RUN")
        for i, (image, replies) in enumerate(samples):
            results = [(j.runtime.scan(image, now_ns=i), j.scan.evaluate(replies, now_ns=i, with_inputs=True))
                       for j in jobs]
            if any(row != results[0] for row in results[1:]):
                raise ValueError("Abweichende E/A-Abbilder.")
        for block in range(6):
            order = [(block + i) % 3 for i in range(3)]
            if block >= 3:
                order.reverse()
            base = (1 + block) * count
            for index in order:
                job = jobs[index]
                start = perf_counter_ns()
                for n in range(base, base + count):
                    job.runtime.scan(source[n % len(source)], now_ns=n)
                times[0][index].append((perf_counter_ns() - start) / count / 1000)
                start = perf_counter_ns()
                for n in range(base, base + count):
                    job.scan.evaluate(target[n % len(target)], now_ns=n, with_inputs=True)
                times[1][index].append((perf_counter_ns() - start) / count / 1000)
                repeats = max(1, 512 // len(samples))
                start = perf_counter_ns()
                for _ in range(repeats):
                    raw, report, review = preview(*data, rust_backend=backends[index])
                times[2][index].append((perf_counter_ns() - start) / repeats / 1e6)
                if (raw, review) != (jobs[0].raw, jobs[0].review) or f"{len(samples)} von {len(samples)}" not in report:
                    raise ValueError("Abweichende Vorschau.")
    finally:
        for job in jobs:
            job.runtime.set_mode("STOP")
            job.scan.stop()
    print(label, "Bilder:", len(samples), f"Rust-Automatik {language}/Ziel:",
          jobs[1].runtime.native_scan_bound, jobs[1].scan.native)
    for name, row in zip((language + " µs", "Ziel µs", "Vorschau ms"), times):
        print(name, " / ".join(f"{median(values):.3f}" for values in row))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--fup", action="store_true", help="FUP statt KOP vergleichen")
    args = parser.parse_args()
    print("Python / automatische Kernwahl / Rust erzwungen")
    if args.fup:
        from tests.projects import test_fup_profile as fp
        compare("Funktionsplan", (fp.PROJECT.read_bytes(), fp.CHANNELS.read_bytes()), fup=True)
        compare("12 Eingänge", fp.network(12), fup=True)
        compare("256 ST-Schritte", fp.network(1, repeat=7, invert=1), fup=True)
        compare("64 Blöcke, 15 OUT", fp.full(), fup=True)
    else:
        compare("Kontaktplan", (PROJECT.read_bytes(), CHANNELS.read_bytes()))
        compare("12 Eingänge", boundary(12))
        compare("64 Kontakte", wide(1))
        compare("1024 Kontakte", wide(16))
