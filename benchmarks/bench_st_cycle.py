"""Vollständige ST-Scans und ganze Speicherläufe mit kontrollierter Uhr, kein Bus."""

from hashlib import sha256
from io import StringIO
import json
from pathlib import Path
import re
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter_ns
from unittest.mock import patch

from benchmarks.bench_rust_scan import pou_block_program
from sentinel.native.rust_scan import RustScan
from sentinel.projects import profile_memory
from sentinel.projects.project_store import decode_project
from st_cycle import session


class _Reader:
    def __init__(self, commands):
        self.commands = iter(commands)
        self.stamp = 0

    def readline(self, limit, *, deadline=None, until_ns=None):
        if until_ns is not None:
            if self.stamp == until_ns - 10_000_000:
                self.stamp = until_ns
                return None
            self.stamp = until_ns - 10_000_000
        return next(self.commands)

    def now(self):
        return self.stamp


def measure(path, groups, count, backends):
    addresses, program = pou_block_program(groups)
    raw = json.dumps(dict(version=1, addresses=list(addresses), program=program)).encode()
    path.write_bytes(raw)
    # Nur FB0 pro Station setzen; alle löschen mit 0xffff (Reset hat Vorrang).
    # TON mit 2 ms bei 20 ms Abstand: Flanke ausschließlich im zweiten Scan.
    inputs = [dict.fromkeys(addresses, (1, 0, 0, 65535)[i % 4]) for i in range(count)]
    expected = [dict.fromkeys(addresses, int(i % 4 == 1)) for i in range(count)]
    commands = [f"takt-start {sha256(raw).hexdigest()} 20 {count}\n"]
    for row in inputs:
        commands.append("bild " + " ".join(f"S{a}:{v.to_bytes(2, 'little').hex()}" for a, v in row.items()) + "\n")
    starts = list(range(0, count * 20_000_000, 20_000_000))

    def scans(backend):
        core = decode_project(raw)
        if backend is not None:
            core.enable_rust_scan(backend)
        core.set_mode("RUN")
        begin = perf_counter_ns()
        results = [core.scan(row, now_ns=stamp) for row, stamp in zip(inputs, starts)]
        elapsed = perf_counter_ns() - begin
        core.set_mode("STOP")
        if results != expected or not core.confirms_stop(addresses, 0, inputs=inputs[-1], scans=count):
            raise ValueError("Unerwartete Scanfolge oder STOP.")
        return elapsed / count

    def whole(backend):
        reader = _Reader(commands)
        out = StringIO()
        with patch.object(profile_memory, "monotonic_ns", reader.now):
            begin = perf_counter_ns()
            session(path, reader, out, backend)
            elapsed = perf_counter_ns() - begin
        return elapsed, out.getvalue()

    reports = [whole(backend)[1] for backend in backends]
    if (len({r.replace("Kern Rust", "Kern Python") for r in reports}) != 1
            or "Kern Rust" not in reports[2] or "Anzahl erreicht" not in reports[0]
            or list(map(int, re.findall(r"berechnet=(\d+)", reports[0]))) != [v for row in expected for v in row.values()]):
        raise ValueError("ST-Läufe stimmen nicht überein.")
    auto = "Rust" if "Kern Rust" in reports[1] else "Python"
    repeats = 8 if count == 4 else 3
    single, total = ([[], [], []] for _ in range(2))
    for order in ((0, 1, 2), (1, 2, 0), (2, 0, 1), (2, 1, 0), (0, 2, 1), (1, 0, 2)):
        for i in order:
            scan_ns = run_ns = 0
            for _ in range(repeats):
                scan_ns += scans(backends[i])
                elapsed, report = whole(backends[i])
                if report != reports[i]:
                    raise ValueError("Nicht reproduzierbarer Speicherlauf.")
                run_ns += elapsed
            single[i].append(scan_ns / repeats / 1000)
            total[i].append(run_ns / repeats / 1000)
    print(groups, "Gruppen,", count, "Scans, Auto", auto, "· Python / Auto / Rust in µs")
    for title, series in (("Scan", single), ("Lauf", total)):
        print(title, " / ".join(f"{median(row):.2f}" for row in series))


if __name__ == "__main__":
    engines = (None, RustScan(), RustScan(force=True))
    with TemporaryDirectory() as folder:
        for size in (1, 21):
            for rounds in (4, 128):
                measure(Path(folder) / "st.json", size, rounds, engines)
