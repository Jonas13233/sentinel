"""Gesamtkosten einer lokalen STOP-Übernahme, nicht der SPS-Zyklus."""

import argparse
import json
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter_ns

from sentinel.projects import profile_console as console
from profile_transfer import receive
from tests.projects.test_package_versions import PackageVersions, encode, seal, sha


def example():
    fixture = PackageVersions()
    fixture.setUp()
    try:
        fixture.save()
        # Identische Eingabebytes auch in getrennten Vergleichsläufen.
        record = json.loads(fixture.first.read_bytes())
        return encode(seal(dict(record, created_utc="2025-01-01T00:00:00Z")))
    finally:
        fixture.doCleanups()


def sample(path, digest, channel, lang="v2", backend=None, *, verify=False):
    station = console.ProfileStation()
    start = perf_counter_ns()
    if channel:
        report = console._command(station, f"{lang}-empfangen {digest} {path}", backend, receive=receive)
    elif verify:
        report = console._command(station, f"revision-pruefen {lang.upper()} {digest} {path}", backend)
    else:
        report = console._command(station, f"{lang}-revision-pruefen {path}", backend)
    if station.installed is not None:
        raise ValueError("Übernahme vor Bestätigung.")
    result = console._command(station, report.split("Nach Abgleich: ")[1])
    elapsed = perf_counter_ns() - start
    job = station.installed
    if job is None or not result.startswith("STOP · RAM-Stand " + job.installation):
        raise ValueError("Übernahme nicht bestätigt.")
    return elapsed, job.package


def measure(path, raw, lang="v2", backend=None, repeats=16, *, verify=False):
    path.write_bytes(raw)
    digest = sha(raw)

    def run(alternative):
        return sample(path, digest, alternative and not verify, lang, backend, verify=alternative and verify)

    _, reference = run(False)
    if reference.revision.raw != raw or run(True)[1] != reference:
        raise ValueError("Abweichende Übernahme.")
    times = ([], [])
    for alternative in (False, True, True, False)*3:
        total = 0
        for _ in range(repeats):
            elapsed, package = run(alternative)
            if package != reference:
                raise ValueError("Abweichende Übernahme.")
            total += elapsed
        times[alternative].append(total / repeats / 1e6)
    label = "Datei mit Sollwert" if verify else "Rust-Kanal"
    print(len(raw), f"Bytes · Datei / {label} (ms):", *(f"{median(t):.3f}" for t in times))


def graphics():
    from project_versions import graph_revision
    from tests.projects.test_graph_package import CASES

    for lang, graph, preview, _ in CASES:
        for large in (False, True):
            if large:
                project, channels = graph.wide(16) if lang == "kop" else graph.full()
            else:
                project, channels = graph.PROJECT.read_bytes(), graph.CHANNELS.read_bytes()
            target = preview(project, channels)[0]
            _, raw, _ = graph_revision(lang.upper(), project, channels, target)
            record = json.loads(raw)
            raw = encode(seal(dict(record, created_utc="2025-01-01T00:00:00Z")))
            yield lang, large, raw


def measure_graph_probe(path, raw, lang, large):
    """Gleiche Revision und Signale, je ein kompletter Befehl pro Messung."""
    from sentinel.native.rust_scan import RustScan

    path.write_bytes(raw)
    stations, lines, times = [], [], [[], [], []]
    for backend in (None, RustScan(), RustScan(force=True)):
        station = console.ProfileStation()
        offer = station.prepare_revision(path, lang.upper(), backend, expected=sha(raw))
        job = station.install(offer.confirmation)
        stations.append(station)
        lines.append(f"{lang}-probe {job.installation} @S5.I0 @S5.I1")
    path.unlink()

    def run(index):
        start = perf_counter_ns()
        report = console._command(stations[index], lines[index])
        elapsed = perf_counter_ns() - start
        return elapsed, report

    reports = [run(i)[1] for i in range(3)]
    results = [r.split("Signalprobe SHA-256: ")[1] for r in reports]
    if len(set(results)) != 1 or "Quelle Rust · RAM-Ziel Rust" not in reports[2]:
        raise ValueError("Signalprobe oder Kernwahl weicht ab.")
    repeats = 4 if large else 32
    for order in ((0, 1, 2), (1, 2, 0), (2, 0, 1), (2, 1, 0), (0, 2, 1), (1, 0, 2)):
        for i in order:
            total = 0
            for _ in range(repeats):
                elapsed, report = run(i)
                if report != reports[i]:
                    raise ValueError("Signalprobe nicht wiederholbar.")
                total += elapsed
            times[i].append(total / repeats / 1000)
    auto = next(line for line in reports[1].splitlines() if line.startswith("Quelle ") and "RAM-Ziel" in line)
    print(lang, "groß" if large else "Beispiel", auto)
    print("Python / Auto / Rust in µs:", " / ".join(f"{median(t):.2f}" for t in times))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--grafik", action="store_true", help="KOP und FUP mit und ohne Rust-Kernwahl")
    parser.add_argument("--sollwert", action="store_true", help="Direkten Sollabgleich statt Sender messen")
    parser.add_argument("--signalprobe", action="store_true", help="Einzelprobe nach Grafikübernahme messen")
    args = parser.parse_args()
    if args.signalprobe and (args.grafik or args.sollwert):
        parser.error("--signalprobe allein verwenden")
    with TemporaryDirectory() as folder:
        source = Path(folder) / "0001.sentinel-rev"
        if args.signalprobe:
            for lang, large, data in graphics():
                measure_graph_probe(source, data, lang, large)
        elif args.grafik:
            from sentinel.native.rust_scan import RustScan
            native = RustScan()
            for lang, large, data in graphics():
                for backend in (None, native):
                    print(lang, "groß" if large else "Beispiel", "automatisch" if backend else "Python")
                    measure(source, data, lang, backend, 1 if large else 8, verify=args.sollwert)
        else:
            data = example()
            measure(source, data, verify=args.sollwert)
            measure(source, data.ljust(512*1024), verify=args.sollwert)
