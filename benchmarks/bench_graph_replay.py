"""Historische Grafik-Nachrechnung inkl. beider privater Scans, ohne Datei- oder Gerätezugriff."""

import argparse
from hashlib import sha256
from statistics import median
from time import perf_counter_ns

from profile_map import graph_export_bytes
from profile_replay import replay_graph, replay_graph_revision
from sentinel.native.rust_scan import RustScan
from tests.projects.test_graph_replay import fup, kop, series


def compare(language, source, channels, history, *, revision=False):
    files = (source, channels, graph_export_bytes(source, channels, language))
    if revision:
        from tests.projects.test_graph_revision_replay import bound
        original, history = bound(language, files, history)
        expected = sha256(original.raw).hexdigest()

    def run(backend):
        if revision:
            return replay_graph_revision(original, language, expected, history, rust_backend=backend)[1:]
        return replay_graph(language, files, history, rust_backend=backend)

    backends = (None, RustScan(), RustScan(force=True))
    results = [run(b) for b in backends]
    reference, lines = results[0]
    for result, text in results:
        if result != reference or result.differences or text.replace("Rust", "Python") != lines:
            raise ValueError("Keine übereinstimmende Nachrechnung.")
    repeats = max(2, 512 // reference.rounds)
    times = [[], [], []]
    for block in range(6):
        order = [(block + i) % 3 for i in range(3)]
        if block >= 3:
            order.reverse()
        for i in order:
            start = perf_counter_ns()
            for _ in range(repeats):
                checked = run(backends[i])
            times[i].append((perf_counter_ns() - start) / repeats / 1e6)
            if checked != results[i]:
                raise ValueError("Ergebnis während der Messung geändert.")
    print(reference.rounds, "Runden · Automatik ·", results[1][1].splitlines()[1])
    print("ms", " / ".join(f"{median(values):.3f}" for values in times))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--revision", action="store_true", help="Mit Revisionsprüfung ab Originalbytes")
    args = parser.parse_args()
    print("Python / automatische Kernwahl / Rust erzwungen")
    for lang, graph in (("KOP", kop), ("FUP", fup)):
        compare(lang, graph.PROJECT.read_bytes(), graph.CHANNELS.read_bytes(),
                graph.PROJECT.with_suffix(".verlauf.txt").read_bytes(), revision=args.revision)
        pair = kop.wide(16) if lang == "KOP" else fup.full()
        data = (*pair, graph_export_bytes(*pair, lang))
        cases = [(n << 24, (65535 if bin(n).count("1") == 7 else 0) if lang == "KOP"
                  else (65534 if n else 0)) for n in range(256)]
        compare(lang, *pair, series(lang, data, cases), revision=args.revision)
