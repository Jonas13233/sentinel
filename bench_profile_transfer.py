"""Gesamtkosten einer lokalen STOP-Übernahme, nicht der SPS-Zyklus."""

import json
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter_ns

import profile_console as console
from profile_transfer import receive
from test_package_versions import PackageVersions, encode, seal, sha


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


def sample(path, digest, channel):
    station = console.ProfileStation()
    start = perf_counter_ns()
    if channel:
        report = console._command(station, f"v2-empfangen {digest} {path}", receive=receive)
    else:
        report = console._command(station, f"v2-revision-pruefen {path}")
    if station.installed is not None:
        raise ValueError("Übernahme vor Bestätigung.")
    result = console._command(station, report.split("Nach Abgleich: ")[1])
    elapsed = perf_counter_ns() - start
    job = station.installed
    if job is None or not result.startswith("STOP · RAM-Stand " + job.installation):
        raise ValueError("Übernahme nicht bestätigt.")
    return elapsed, job.package


def measure(path, raw):
    path.write_bytes(raw)
    digest = sha(raw)
    _, reference = sample(path, digest, False)
    if reference.revision.raw != raw or sample(path, digest, True)[1] != reference:
        raise ValueError("Abweichende Übernahme.")
    times = ([], [])
    for channel in (False, True, True, False)*3:
        total = 0
        for _ in range(16):
            elapsed, package = sample(path, digest, channel)
            if package != reference:
                raise ValueError("Abweichende Übernahme.")
            total += elapsed
        times[channel].append(total / 16e6)
    print(len(raw), "Bytes · Datei / Rust-Kanal (ms):", *(f"{median(t):.3f}" for t in times))


if __name__ == "__main__":
    data = example()
    with TemporaryDirectory() as folder:
        source = Path(folder) / "0001.sentinel-rev"
        measure(source, data)
        measure(source, data.ljust(512*1024))
