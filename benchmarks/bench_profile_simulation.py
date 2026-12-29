"""Vollständiger simuliere-Befehl ohne Terminal-I/O: festes RAM-Ziel, kein Bus."""

from pathlib import Path
import re
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter_ns

from sentinel.native.rust_scan import RustScan
from sentinel.projects.profile_console import ProfileStation, _command
from tests.profibus.test_dp_profile import encode


def compare(path, count, rounds, *, gated=False):
    condition = " AND S1.I0 AND NOT S2.I0" if gated else ""
    program = "\n".join(f"S{1 + i // 16}.Q{i % 16} := S3.I{i}{condition};" for i in range(count))
    path.write_bytes(encode(program=program))
    station = ProfileStation()
    job = station.install(station.prepare(path)["confirmation"])
    path.unlink()
    frames, expected = [], []
    for i in range(rounds):
        enable, lock = (i & 1, (i >> 1) & 1) if gated else (0, 0)
        word = i * 33112349
        frames.append(f"S1:0{enable}00 S2:0{lock}00 S3:{word.to_bytes(4, 'little').hex()}")
        value = word & ((1 << count) - 1) if not gated or (enable and not lock) else 0
        expected.extend((value & 65535, value >> 16))
    line = f"simuliere {job.installation} 40 " + "|".join(frames)
    if len(line) >= 4096:
        raise ValueError("Keine zulässige Konsolenzeile.")
    backends = (None, RustScan(), RustScan(force=True))
    reports = [_command(station, line, backend) for backend in backends]
    if ([int(q) for q in re.findall(r"berechnet=(\d+)", reports[0])] != expected
            or "Kern Rust · Eingangsdekodierung Rust" not in reports[2]
            or len({report.replace("Rust", "Python") for report in reports}) != 1):
        raise ValueError("Abweichende Signalfolge oder Kernwahl.")

    times = [[], [], []]
    repeats = 32 if rounds == 3 else 8
    for order in ((0, 1, 2), (1, 2, 0), (2, 0, 1), (2, 1, 0), (0, 2, 1), (1, 0, 2)):
        for i in order:
            total = 0
            for _ in range(repeats):
                start = perf_counter_ns()
                report = _command(station, line, backends[i])
                total += perf_counter_ns() - start
                if report != reports[i]:
                    raise ValueError("Simulation nicht reproduzierbar.")
            times[i].append(total / repeats / 1000)
    auto = "Rust" if "Kern Rust" in reports[1] else "Python"
    kind = "verriegelt" if gated else "direkt"
    print(f"{count} {kind}, {rounds} Runden, Auto {auto} · Python / Auto / Rust in µs:",
          " / ".join(f"{median(t):.2f}" for t in times))


if __name__ == "__main__":
    with TemporaryDirectory() as folder:
        for size, gated in ((1, False), (32, False), (32, True)):
            for length in (3, 128):
                compare(Path(folder) / "profil.json", size, length, gated=gated)
