"""Vollständige ST- oder Grafikscans und ganze Speicherläufe mit kontrollierter Uhr, kein Bus."""

import argparse
from hashlib import sha256
from io import StringIO
import json
from pathlib import Path
import re
import shlex
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter_ns
from unittest.mock import patch

from benchmarks.bench_rust_scan import flow_graph, pou_block_program
from sentinel.native.rust_scan import RustScan
from sentinel.projects import profile_memory
from sentinel.projects.project_store import decode_project
from sentinel.projects.retain_store import checkpoint_path, save_checkpoint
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


class _ChannelReader(_Reader):
    """Nur Bedienbefehle simulieren. Der Rust-Sender läuft als echter Prozess."""

    def __init__(self, path, commands, out, *, channels=None):
        super().__init__(commands[1:])
        self.path = path
        self.channels = channels
        self.out = out
        self.count = len(commands) - 1
        self.phase = 0

    def readline(self, limit, *, deadline=None, until_ns=None):
        if deadline is not None:
            return super().readline(limit, deadline=deadline, until_ns=until_ns)
        self.phase += 1
        report = self.out.getvalue()
        if self.phase == 1:
            offer = re.search(r"uebernehmen ([a-f0-9]{16}) oder stop", report)[1]
            return f"uebernehmen {offer}\n"
        if self.phase == 2:
            self.identity = re.search(r"RAM-Stand ([a-f0-9]{16})", report)[1]
            if self.channels is not None:
                paths = shlex.join([str(self.path), str(self.channels)])
                return f"ea-vergleichen {self.identity} {paths}\n"
            return f"vergleichen {self.identity} {self.path}\n"
        start = "ram-start" if self.channels is None else "ea-ram-start"
        code = re.search(rf"{start} {self.identity} ([a-f0-9]{{16}}) TAKT_MS", report)[1]
        return f"{start} {self.identity} {code} 20 {self.count}\n"


def measure(path, groups, count, backends, *, transfer=False, clock=False):
    addresses, program = pou_block_program(groups)
    raw = json.dumps(dict(version=1, addresses=list(addresses), program=program)).encode()
    # Nur FB0 pro Station setzen; alle löschen mit 0xffff (Reset hat Vorrang).
    # TON mit 2 ms bei 20 ms Abstand: Flanke ausschließlich im zweiten Scan.
    inputs = [dict.fromkeys(addresses, (1, 0, 0, 65535)[i % 4]) for i in range(count)]
    expected = [dict.fromkeys(addresses, int(i % 4 == 1)) for i in range(count)]
    _measure(path, raw, inputs, expected, backends, f"{groups} Gruppen", transfer=transfer, clock=clock)


def graph_measure(path, language, count, backends, *, transfer=False, clock=False):
    if language == "SFC":
        raw = (Path(__file__).resolve().parents[1] / "examples/schrittkette.json").read_bytes()
        iw, qw = (1, 2, 4, 0, 2, 4), (0, 1, 4, 0, 2, 4)
    else:
        version, size = (3, 256) if language == "KOP" else (4, 64)
        raw = json.dumps(dict(version=version, addresses=[5], symbols=[], program="",
                              graph=flow_graph(language, size))).encode()
        iw = (0, 1, 255, 65534)
        qw = (0, 0, 15, 0) if language == "KOP" else (0, 1, 1, 0)
    inputs = [{5: iw[i % len(iw)]} for i in range(count)]
    expected = [{5: qw[i % len(qw)]} for i in range(count)]
    _measure(path, raw, inputs, expected, backends, language, graph=language, transfer=transfer, clock=clock)


def retain_measure(path, size, count, backends, *, clock=False):
    names = [f"Merker{i}" for i in range(size)]
    source = "VAR RETAIN\n" + "".join(f"{n} : BOOL := TRUE;\n" for n in names) + "END_VAR\n"
    source += "".join(f"{n} := ({n} OR S5.I0) AND NOT S5.I1;\n" for n in names)
    source += f"S5.Q0 := {names[-1]};\n"
    raw = json.dumps(dict(version=1, addresses=[5], program=source)).encode()
    inputs = [{5: (0, 2, 0, 1)[i % 4]} for i in range(count)]
    expected = [{5: (1, 0, 0, 1)[i % 4]} for i in range(count)]
    _measure(path, raw, inputs, expected, backends, f"{size} RETAIN", retain=True, clock=clock)


def _measure(path, raw, inputs, expected, backends, label, *, graph=None, retain=False, transfer=False,
             clock=False):
    if transfer:
        from cycle_transfer import session as receive
        digest = sha256(raw).hexdigest()
        label += " mit Projektkanal"
    path.write_bytes(raw)
    addresses = tuple(inputs[0])
    count = len(inputs)
    command = f"grafik-start {graph}" if graph else "takt-start"
    approval = f"{command} {sha256(raw).hexdigest()}"
    if retain:
        save_checkpoint(path, decode_project(raw))
        checkpoint = checkpoint_path(path).read_bytes()
        approval = f"retain-start warm {sha256(raw).hexdigest()} {sha256(checkpoint).hexdigest()}"
    commands = [f"{approval} 20 {count}\n"]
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

    def whole(backend, check=False):
        out = StringIO()
        reader = _ChannelReader(path, commands, out) if transfer else _Reader(commands)
        with patch.object(profile_memory, "monotonic_ns", reader.now):
            begin = perf_counter_ns()
            if transfer:
                receive(path, graph or "ST", digest, reader, out, backend, rust_clock=check)
            else:
                session(path, reader, out, backend, graph=graph, retain="warm" if retain else None,
                        rust_clock=check)
            elapsed = perf_counter_ns() - begin
        if retain and checkpoint_path(path).read_bytes() != checkpoint:
            raise ValueError("RETAIN-Endbild abweichend.")
        report = out.getvalue()
        if transfer:
            report = report[report.index("Speicher bereit"):]  # Keine zufälligen Dialogkennungen vergleichen.
        marker = " · Taktprüfung Rust"
        if report.count(marker) != int(check):
            raise ValueError("Taktprüfung nicht wie gewählt.")
        return elapsed, report.replace(marker, "")

    reports = [whole(backend)[1] for backend in backends]
    native = "Kern Python · Rust-SFC-Tabelle in STOP geprüft" if graph == "SFC" else "Kern Rust"
    if (len({r.replace(native, "Kern Python") for r in reports}) != 1
            or native not in reports[2] or "Anzahl erreicht" not in reports[0]
            or list(map(int, re.findall(r"berechnet=(\d+)", reports[0]))) != [v for row in expected for v in row.values()]):
        raise ValueError("Speicherläufe stimmen nicht überein.")
    auto = "Rust" if native in reports[1] else "Python"
    if graph == "SFC" and auto == "Rust":
        auto = "Rust-Tabelle"
    repeats = 8 if count == 4 else 3
    single, total, checked = ([[], [], []] for _ in range(3))
    orders = ((0, 1, 2), (1, 2, 0), (2, 0, 1), (2, 1, 0), (0, 2, 1), (1, 0, 2))
    for block, order in enumerate(orders):
        for i in order:
            scan_ns = 0
            run_ns = [0, 0]
            for turn in range(repeats):
                scan_ns += scans(backends[i])
                modes = (True, False) if (block + turn) % 2 else (False, True)
                for check in modes if clock else (False,):
                    elapsed, report = whole(backends[i], check)
                    if report != reports[i]:
                        raise ValueError("Nicht reproduzierbarer Speicherlauf.")
                    run_ns[check] += elapsed
            single[i].append(scan_ns / repeats / 1000)
            total[i].append(run_ns[0] / repeats / 1000)
            if clock:
                checked[i].append(run_ns[1] / repeats / 1000)
    print(label, count, "Scans, Auto", auto, "· Python / Auto / Rust in µs")
    for title, series in (("Scan", single), ("Lauf", total)):
        print(title, " / ".join(f"{median(row):.2f}" for row in series))
    if clock:
        print("Lauf mit Rust-Takt", " / ".join(f"{median(row):.2f}" for row in checked))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--grafik", action="store_true", help="KOP, FUP und SFC statt ST")
    group.add_argument("--retain", action="store_true", help="ST mit Warmstart und Checkpoint")
    parser.add_argument("--kanal", action="store_true", help="Projektkanal und STOP-Vergleich einbeziehen")
    parser.add_argument("--taktvergleich", action="store_true", help="Jeden Lauf ohne und mit Rust-Taktprüfung")
    args = parser.parse_args()
    if args.retain and args.kanal:
        parser.error("Kein RETAIN über den Projektkanal.")
    engines = (None, RustScan(), RustScan(force=True))
    run, sizes = measure, (1, 21)
    if args.grafik:
        run, sizes = graph_measure, ("KOP", "FUP", "SFC")
    elif args.retain:
        run, sizes = retain_measure, (1, 64)
    for size in sizes:
        for rounds in (4, 128):
            with TemporaryDirectory() as folder:
                options = {"transfer": True} if args.kanal else {}
                run(Path(folder) / "projekt.json", size, rounds, engines, clock=args.taktvergleich, **options)
