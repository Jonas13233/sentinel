"""V2-Original mit denselben TON-Eingängen: direkter und gemischter Speichertakt."""

from hashlib import sha256
from io import StringIO
import json
from pathlib import Path
import re
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter_ns
from unittest.mock import patch

from benchmarks.bench_st_cycle import _Reader
import mapped_cycle
from sentinel.native.rust_scan import RustScan
from sentinel.projects import profile_memory
from sentinel.projects.project_store import decode_project
import st_cycle


def project(size):
    symbols, links = [], []
    program = "VAR\n" + "".join(f"T{i} : TON;\n" for i in range(size)) + "END_VAR\n"
    for i in range(size):
        for port, name, station, bit in (("I", f"Start{i}", 7, 16 + i), ("Q", f"Lampe{i}", 6, 15 - i)):
            symbols.append(dict(name=name, address=5, port=port, bit=i))
            links.append(dict(symbol=name, address=station, port=port, bit=bit))
        program += f"T{i}(IN := Start{i}, PT := T#40ms);\nLampe{i} := T{i}.Q;\n"
    raw = json.dumps(dict(version=2, addresses=[5], symbols=symbols, program=program)).encode()
    stations = [dict(address=a, ident=ident) for a, ident in ((5, 23), (6, 23), (7, 21))]
    mapping = dict(format="sentinel-profile-map", version=1, project_sha256=sha256(raw).hexdigest(),
                   master=0, stations=stations, links=links)
    return raw, json.dumps(mapping).encode()


def measure(directory, size, count, engines):
    source, channels = project(size)
    path, links = directory / "timer.json", directory / "timer.kanaele.json"
    path.write_bytes(source)
    links.write_bytes(channels)
    digest = sha256(source).hexdigest()
    commands = [[f"takt-start {digest} 20 {count}\n"],
                [f"ea-start {digest} {sha256(channels).hexdigest()} 20 {count}\n"]]
    inputs, expected, mixed = [], [], []
    mask = (1 << size) - 1
    for i in range(count):
        high = (0x5555 if (i // 4) % 2 == 0 else 0xAAAA) & mask
        word = high if i % 4 < 3 else 0
        q = high if i % 4 == 2 else 0
        inputs.append({5: word})
        expected.append(q)
        mixed.extend([0, int(f"{q:016b}"[::-1], 2)])
        data = word.to_bytes(2, "little").hex()
        commands[0].append(f"bild S5:{data}\n")
        commands[1].append(f"bild S5:0000 S6:0000 S7:0000{data}\n")

    def scans(backend):
        core = decode_project(source)
        if backend is not None:
            core.enable_rust_scan(backend)
        starts = range(0, count * 20_000_000, 20_000_000)
        core.set_mode("RUN")
        begin = perf_counter_ns()
        results = [core.scan(row, now_ns=t) for row, t in zip(inputs, starts)]
        elapsed = perf_counter_ns() - begin
        core.set_mode("STOP")
        if (results != [{5: v} for v in expected]
                or not core.confirms_stop((5,), 0, inputs=inputs[-1], scans=count)):
            raise ValueError("Scan oder STOP abweichend.")
        return elapsed / count

    def whole(backend, mapped):
        reader = _Reader(commands[mapped])
        out = StringIO()
        run = mapped_cycle.session if mapped else st_cycle.session
        files = (path, links) if mapped else (path,)
        with patch.object(profile_memory, "monotonic_ns", reader.now):
            begin = perf_counter_ns()
            run(*files, reader, out, backend)
            elapsed = perf_counter_ns() - begin
        return elapsed, out.getvalue()

    reports = [[whole(engine, m)[1] for engine in engines] for m in (False, True)]
    for group, values in zip(reports, (expected, mixed)):
        if (len({r.replace("Kern Rust", "Kern Python") for r in group}) != 1
                or "Kern Rust" not in group[2] or "Anzahl erreicht" not in group[0]
                or list(map(int, re.findall(r"berechnet=(\d+)", group[0]))) != values):
            raise ValueError("Speicherlauf abweichend.")
    auto = "Rust" if "Kern Rust" in reports[1][1] else "Python"
    repeats = 8 if count == 4 else 3
    series = [[[], [], []] for _ in range(3)]
    for order in ((0, 1, 2), (1, 2, 0), (2, 0, 1), (2, 1, 0), (0, 2, 1), (1, 0, 2)):
        for i in order:
            totals = [0, 0, 0]
            for turn in range(repeats):
                totals[0] += scans(engines[i])
                for mode in (turn % 2, 1 - turn % 2):
                    elapsed, report = whole(engines[i], mode)
                    if report != reports[mode][i]:
                        raise ValueError("Bericht nicht reproduzierbar.")
                    totals[mode + 1] += elapsed
            for values, total in zip(series, totals):
                values[i].append(total / repeats / 1000)
    print(size, "TON,", count, "Scans, Auto", auto, "· Python / Auto / Rust in µs")
    for title, values in zip(("Scan", "Direkt", "Gemischt"), series):
        print(title, " / ".join(f"{median(row):.2f}" for row in values))


if __name__ == "__main__":
    engines = (None, RustScan(), RustScan(force=True))
    with TemporaryDirectory() as folder:
        for size in (1, 16):
            for count in (4, 128):
                measure(Path(folder), size, count, engines)
