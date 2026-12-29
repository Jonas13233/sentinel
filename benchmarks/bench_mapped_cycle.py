"""V2-Original: direkter Takt und gleichwertige gemischte E/A in Python und Rust."""

import argparse
from hashlib import sha256
from io import StringIO
import json
from pathlib import Path
import re
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter_ns
from unittest.mock import patch

from benchmarks.bench_st_cycle import _ChannelReader, _Reader
import cycle_transfer
import mapped_cycle
from sentinel.monitoring.mapped_series import MappedCycle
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


def dense_project():
    """256 Zuordnungen, acht logische Stationen mit jeweils 16 Kopien."""
    symbols, links, lines = [], [], []
    addresses = list(range(3, 11))
    for a in addresses:
        for i in range(16):
            name = f"Signal{a}_{i}"
            for port, station, bit in (("I", a + 10, i + 16), ("Q", a + 20, 15 - i)):
                symbols.append(dict(name=name + port, address=a, port=port, bit=i))
                links.append(dict(symbol=name + port, address=station, port=port, bit=bit))
            lines.append(f"{name}Q := {name}I;")
    raw = json.dumps(dict(version=2, addresses=addresses, symbols=symbols, program="\n".join(lines))).encode()
    stations = [dict(address=a + offset, ident=ident) for a in addresses for offset, ident in ((10, 21), (20, 23))]
    mapping = dict(format="sentinel-profile-map", version=1, project_sha256=sha256(raw).hexdigest(),
                   master=0, stations=stations, links=links)
    return raw, json.dumps(mapping).encode()


def measure(directory, size, count, engines, *, transfer=False, incremental=False):
    dense = size == 128
    source, channels = dense_project() if dense else project(size)
    addresses = tuple(json.loads(source)["addresses"])
    path, links = directory / "timer.json", directory / "timer.kanaele.json"
    path.write_bytes(source)
    links.write_bytes(channels)
    digest = sha256(source).hexdigest()
    commands = [[f"takt-start {digest} 20 {count}\n"],
                [f"ea-start {digest} {sha256(channels).hexdigest()} 20 {count}\n"]]
    inputs, expected, mixed = [], [], []
    mask = (1 << size) - 1
    for i in range(count):
        if dense:
            row = {a: (i * 997 + a * 7939) & 65535 for a in addresses}
            inputs.append(row)
            expected.append(row)
            direct, bus = ["bild"], ["bild"]
            for a, v in row.items():
                data = v.to_bytes(2, "little").hex()
                direct.append(f"S{a}:{data}")
                bus.extend((f"S{a+10}:0000{data}", f"S{a+20}:0000"))
                mixed.append(int(f"{v:016b}"[::-1], 2))
            commands[0].append(" ".join(direct) + "\n")
            commands[1].append(" ".join(bus) + "\n")
            continue
        high = (0x5555 if (i // 4) % 2 == 0 else 0xAAAA) & mask
        word = high if i % 4 < 3 else 0
        q = high if i % 4 == 2 else 0
        inputs.append({5: word})
        expected.append({5: q})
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
        if results != expected or not core.confirms_stop(addresses, 0, inputs=inputs[-1], scans=count):
            raise ValueError("Scan oder STOP abweichend.")
        return elapsed / count

    if incremental:
        plan = json.loads(channels)
        frames = [{int(k[1:]): bytes.fromhex(v) for k, v in
                   (part.split(":") for part in line.split()[1:])} for line in commands[1][1:]]

    def whole(backend, mode):
        if incremental and mode:
            begin = perf_counter_ns()
            with MappedCycle(source, channels, master=plan["master"], stations=plan["stations"],
                             rounds=count, rust_backend=backend, rust_io=mode == 2) as cycle:
                for i, frame in enumerate(frames):
                    cycle.feed(frame, number=i+1, now_ns=i*20_000_000)
            samples = cycle.result()
            elapsed = perf_counter_ns() - begin
            return elapsed, (cycle._project.core.native_scan_bound, samples)
        out = StringIO()
        if transfer and mode:
            reader = _ChannelReader(path, commands[1], out, channels=links)
            run = cycle_transfer.session
            files = (path, "ST", digest)
            options = {"channels": (sha256(channels).hexdigest(), links), "rust_io": mode == 2}
        else:
            mapped = transfer or incremental or mode != 0
            reader = _Reader(commands[mapped])
            run = mapped_cycle.session if mapped else st_cycle.session
            files = (path, links) if mapped else (path,)
            options = {"rust_io": mode == 2} if mapped else {}
        with patch.object(profile_memory, "monotonic_ns", reader.now):
            begin = perf_counter_ns()
            run(*files, reader, out, backend, **options)
            elapsed = perf_counter_ns() - begin
        report = out.getvalue()
        if transfer:
            if mode and "Projekt und Kanaldatei bytegleich mit RAM" not in report:
                raise ValueError("RAM-Vergleich fehlt.")
            report = report[report.index("Speicher bereit"):]
        return elapsed, report

    reports = [[whole(engine, m)[1] for engine in engines] for m in range(3)]
    if incremental:
        if reports[1] != reports[2]:
            raise ValueError("Einzelbilder mit Rust-E/A abweichend.")
        expected_words = iter(mixed)
        samples = []
        for i, frame in enumerate(frames):
            rows = tuple((s["address"], int.from_bytes(frame[s["address"]], "little"),
                          next(expected_words) if s["ident"] == 23 else None) for s in plan["stations"])
            samples.append((i*20_000_000, rows))
        for report, (native, actual) in zip(reports[0], reports[1]):
            if actual != tuple(samples) or native != ("Kern Rust" in report):
                raise ValueError("Einzelbilder oder Kernwahl abweichend.")
        groups = (reports[0],)
        labels = ("Dateipaar", "Einzelbilder", "Einzelbilder Rust-E/A")
    else:
        if any(" · Zuordnung Rust" not in r or r.replace(" · Zuordnung Rust", "") != p
               for p, r in zip(reports[1], reports[2])):
            raise ValueError("Rust-E/A weicht von Python ab.")
        if transfer and reports[0] != reports[1]:
            raise ValueError("RAM-Lauf weicht vom Dateilauf ab.")
        groups = reports
        labels = ("Dateipaar", "Kanal", "Kanal Rust-E/A") if transfer else ("Direkt", "Gemischt", "Rust-E/A")
    direct_values = mixed if transfer or incremental else [v for row in expected for v in row.values()]
    for group, values in zip(groups, (direct_values, mixed, mixed)):
        if (len({r.replace("Kern Rust", "Kern Python") for r in group}) != 1
                or "Kern Rust" not in group[2] or "Anzahl erreicht" not in group[0]
                or list(map(int, re.findall(r"berechnet=(\d+)", group[0]))) != values):
            raise ValueError("Speicherlauf abweichend.")
    auto = "Rust" if "Kern Rust" in groups[-1][1] else "Python"
    repeats = 8 if count == 4 else 3
    series = [[[], [], []] for _ in range(4)]
    orders = ((0, 1, 2), (1, 2, 0), (2, 0, 1), (2, 1, 0), (0, 2, 1), (1, 0, 2))
    for block, order in enumerate(orders):
        for i in order:
            totals = [0, 0, 0, 0]
            for turn in range(repeats):
                totals[0] += scans(engines[i])
                for mode in orders[(block + turn) % len(orders)]:
                    elapsed, report = whole(engines[i], mode)
                    if report != reports[mode][i]:
                        raise ValueError("Bericht nicht reproduzierbar.")
                    totals[mode + 1] += elapsed
            for values, total in zip(series, totals):
                values[i].append(total / repeats / 1000)
    print(size, "BOOL," if dense else "TON,", count, "Scans, Auto", auto, "· Python / Auto / Rust in µs")
    for title, values in zip(("Scan", *labels), series):
        print(title, " / ".join(f"{median(row):.2f}" for row in values))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--kanal", action="store_true", help="Dateipaar gegen zwei lokale Rust-Sendungen")
    modes.add_argument("--einzelbilder", action="store_true", help="Dateipaar gegen zeitgestempelte Einzelbilder")
    args = parser.parse_args()
    engines = (None, RustScan(), RustScan(force=True))
    with TemporaryDirectory() as folder:
        for size in (1, 16, 128):
            for count in (4, 128):
                measure(Path(folder), size, count, engines, transfer=args.kanal, incremental=args.einzelbilder)
