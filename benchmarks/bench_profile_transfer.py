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


def sample(path, digest, channel, lang="v2", backend=None):
    station = console.ProfileStation()
    start = perf_counter_ns()
    if channel:
        report = console._command(station, f"{lang}-empfangen {digest} {path}", backend, receive=receive)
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


def measure(path, raw, lang="v2", backend=None, repeats=16):
    path.write_bytes(raw)
    digest = sha(raw)
    _, reference = sample(path, digest, False, lang, backend)
    if reference.revision.raw != raw or sample(path, digest, True, lang, backend)[1] != reference:
        raise ValueError("Abweichende Übernahme.")
    times = ([], [])
    for channel in (False, True, True, False)*3:
        total = 0
        for _ in range(repeats):
            elapsed, package = sample(path, digest, channel, lang, backend)
            if package != reference:
                raise ValueError("Abweichende Übernahme.")
            total += elapsed
        times[channel].append(total / repeats / 1e6)
    print(len(raw), "Bytes · Datei / Rust-Kanal (ms):", *(f"{median(t):.3f}" for t in times))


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


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--grafik", action="store_true", help="KOP und FUP mit und ohne Rust-Kernwahl")
    args = parser.parse_args()
    with TemporaryDirectory() as folder:
        source = Path(folder) / "0001.sentinel-rev"
        if args.grafik:
            from sentinel.native.rust_scan import RustScan
            native = RustScan()
            for lang, large, data in graphics():
                for backend in (None, native):
                    print(lang, "groß" if large else "Beispiel", "automatisch" if backend else "Python")
                    measure(source, data, lang, backend, 1 if large else 8)
        else:
            data = example()
            measure(source, data)
            measure(source, data.ljust(512*1024))
