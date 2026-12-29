"""Simulation oder Speicherlauf ohne Terminal-I/O: festes RAM-Ziel, kein Bus."""

import argparse
from io import StringIO
from pathlib import Path
import re
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter_ns
from unittest.mock import patch

from dp_profile import ProfileScan, _inputs
from sentinel.native.rust_scan import RustScan
from sentinel.projects import profile_memory
from sentinel.projects.profile_console import ProfileStation, _command
from tests.profibus.test_dp_profile import encode


class _Commands:
    def __init__(self, frames):
        self.lines = [f"bild {frame}\n" for frame in frames] + ["stop\n"]
        self.index = 0

    def readline(self, limit, *, deadline):
        self.index += 1
        return self.lines[self.index - 1]

    def now(self):
        return self.index * 40_000_000


class _CyclicCommands(_Commands):
    """Ein Wechsel jeweils in der Mitte des Intervalls, kein echtes Warten."""

    def readline(self, limit, *, deadline, until_ns=None):
        if until_ns is None:
            self.stamp = 0
        elif self.stamp == until_ns - 20_000_000:
            self.stamp = until_ns
            return None
        else:
            self.stamp = until_ns - 20_000_000
        return super().readline(limit, deadline=deadline)

    def now(self):
        return self.stamp


def compare(path, count, rounds, *, gated=False, memory=False, cyclic=False, clock=False):
    cyclic = cyclic or clock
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
    reader = _CyclicCommands(frames) if cyclic else _Commands(frames)
    cycle = f"40 {rounds}" if cyclic else None

    def invoke(backend, rust_clock=False):
        if not (memory or cyclic):
            return _command(station, line, backend)
        reader.index = 0
        reader.stamp = 0
        out = StringIO()
        profile_memory.run(station, job.installation, reader, out, backend, cycle=cycle,
                           rust_clock=rust_clock)
        return out.getvalue()

    with patch.object(profile_memory, "monotonic_ns", reader.now):
        if clock:
            measure_clock(invoke, job.source, frames, expected, count, gated, (backends[0], backends[2]))
        else:
            measure(invoke, backends, expected, count, rounds, gated)


def measure_clock(invoke, source, frames, expected, count, gated, kernels):
    """Je Kern gleiche Scans, vollständige Läufe ohne und mit Rust-Zeitprüfung."""
    rounds = len(frames)
    target = [{1: a, 2: b, 3: 0} for a, b in zip(expected[::2], expected[1::2])]
    plan = ProfileScan(source).plan
    inputs = [_inputs(frame.split(), plan) for frame in frames]
    reports = [invoke(backend) for backend in kernels]
    if ([int(q) for q in re.findall(r"berechnet=(\d+)", reports[0])] != expected
            or "Kern Rust · Eingangsdekodierung Rust" not in reports[1]
            or reports[1].replace("Rust", "Python") != reports[0]):
        raise ValueError("Referenzlauf abweichend.")

    def scans(i):
        scan = ProfileScan(source, rust_backend=kernels[i])
        if scan.native_inputs is not bool(i):
            raise ValueError("Falsche Dekodierung.")
        scan._core.set_mode("RUN")
        start = perf_counter_ns()
        results = [scan._core.scan(plan._image(frame, packed=scan.native_inputs), now_ns=n * 40_000_000)
                   for n, frame in enumerate(inputs)]
        elapsed = perf_counter_ns() - start
        scan.stop()
        if results != target or not scan.stopped_at_zero(0, inputs=plan.words(inputs[-1]), scans=rounds):
            raise ValueError("Scan oder STOP abweichend.")
        return elapsed / rounds

    def session(i, check):
        start = perf_counter_ns()
        report = invoke(kernels[i], check)
        elapsed = perf_counter_ns() - start
        marker = " · Taktprüfung Rust"
        if report.count(marker) != int(check) or report.replace(marker, "") != reports[i]:
            raise ValueError("Zeitprüfung oder Bericht abweichend.")
        return elapsed

    times = [[] for _ in range(6)]
    repeats = 32 if rounds == 3 else 8
    for order in (range(6), range(5, -1, -1)) * 2:
        for slot in order:
            run, args = (scans, (slot,)) if slot < 2 else (session, (slot % 2, slot >= 4))
            times[slot].append(sum(run(*args) for _ in range(repeats)) / repeats / 1000)
    kind = "verriegelt" if gated else "direkt"
    print(f"{count} {kind}, {rounds} Runden · je Python/Rust in µs: Scan, Lauf, Lauf mit Rust-Takt:",
          " / ".join(f"{median(t):.2f}" for t in times))


def measure(invoke, backends, expected, count, rounds, gated):
    reports = [invoke(backend) for backend in backends]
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
                report = invoke(backends[i])
                total += perf_counter_ns() - start
                if report != reports[i]:
                    raise ValueError("Simulation nicht reproduzierbar.")
            times[i].append(total / repeats / 1000)
    auto = "Rust" if "Kern Rust" in reports[1] else "Python"
    kind = "verriegelt" if gated else "direkt"
    print(f"{count} {kind}, {rounds} Runden, Auto {auto} · Python / Auto / Rust in µs:",
          " / ".join(f"{median(t):.2f}" for t in times))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--speicher", action="store_true", help="Getrennte Bilder und STOP statt simuliere")
    modes.add_argument("--takt", action="store_true", help="Zyklischer Speicherlauf mit absoluten Terminen")
    modes.add_argument("--taktvergleich", action="store_true", help="Absolute Termine ohne/mit Rust-Prüfung")
    args = parser.parse_args()
    with TemporaryDirectory() as folder:
        for size, gated in ((1, False), (32, False), (32, True)):
            for length in (3, 128):
                compare(Path(folder) / "profil.json", size, length, gated=gated,
                        memory=args.speicher, cyclic=args.takt, clock=args.taktvergleich)
