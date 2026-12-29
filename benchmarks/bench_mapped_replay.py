"""Zeitgestempelte V2-Nachrechnung ab geprüftem ST-Verlauf; keine Hardware, kein Warten."""

from statistics import median
from time import perf_counter_ns

from benchmarks.bench_mapped_cycle import project
from profile_replay import checked_inputs
from sentinel.monitoring.mapped_probe import _replay
from sentinel.native.rust_scan import RustScan
from sentinel.projects.project_store import decode_project
from tests.monitoring.test_round_checksum import RAW, seal, series


def measure(size, count, repeats):
    source, mapping = project(size)
    mask = (1 << size) - 1
    words = [((0x5555 if i % 8 < 4 else 0xAAAA) & mask) if i % 4 < 3 else 0 for i in range(count)]
    lines = series([f"{20*i}.000000" for i in range(count)]).splitlines()
    for i, word in enumerate(words):
        lines[i] = lines[i].replace(b"S7 IW=0", f"S7 IW={word << 16}".encode())
    checked = checked_inputs(RAW, seal(b"\n".join(lines)))
    inputs = [{5: word} for word in words]
    expected = [{5: word if i % 4 == 2 else 0} for i, word in enumerate(words)]
    desired = [int(f"{row[5]:016b}"[::-1], 2) for row in expected]

    def scans(backend):
        core = decode_project(source)
        if backend is not None and not core.enable_rust_scan(backend):
            raise ValueError("Scankern nicht gebunden.")
        core.set_mode("RUN")
        begin = perf_counter_ns()
        results = [core.scan(image, now_ns=ns) for image, ns in zip(inputs, checked.starts)]
        elapsed = perf_counter_ns() - begin
        core.set_mode("STOP")
        if results != expected or not core.confirms_stop((5,), 0, inputs=inputs[-1], scans=count):
            raise ValueError("Scan oder STOP abweichend.")
        return elapsed / count

    def sequence(backend):
        begin = perf_counter_ns()
        _, rows = _replay(source, mapping, checked, backend)
        elapsed = perf_counter_ns() - begin
        if [row.stations for row in rows] != [
                ((5, 0, 0), (6, 0, q), (7, word << 16, None)) for q, word in zip(desired, words)]:
            raise ValueError("Nachrechnung abweichend.")
        return elapsed

    native = RustScan(force=True)
    cases = [(run, backend) for run in (scans, sequence) for backend in (None, native)]
    times = [[] for _ in cases]
    for slot in (0, 1, 2, 3, 3, 2, 1, 0) * 2:
        run, backend = cases[slot]
        times[slot].append(sum(run(backend) for _ in range(repeats)) / repeats / 1000)
    print(f"{size} TON, {count} Bilder: " + " / ".join(f"{median(t):.2f}" for t in times))


if __name__ == "__main__":
    print("µs je Scan Python / Rust · je Folge Python / Rust inkl. E/A")
    for size in (1, 16):
        for count, repeats in ((4, 32), (128, 8)):
            measure(size, count, repeats)
