"""KOP: gleiche übernommene Probe, kompletter GET-Statuszweig ohne Transport."""

from statistics import median
from time import perf_counter_ns

from benchmarks.bench_rust_scan import flow_graph
from benchmarks.bench_state_poll import Poll, prepare
from sentinel.projects.project_store import _encode_project
from sentinel.native.rust_kop_flow import RustKopFlow
from sentinel.native.rust_scan import RustScan


def parallel():
    # 16 Netzwerke mit je 16 Abschnitten zu vier parallelen Einzelkontakten.
    sections = [{"branches": [[{"operand": f"S5.I{i}", "negated": bool((i + j) % 2)}]
                              for j in range(4)]} for i in range(16)]
    return {"language": "KOP", "rungs": [
        {"coil": f"S5.Q{i}", "sections": sections} for i in range(16)]}


def cases():
    small = flow_graph("KOP", 8)
    del small["rungs"][0]["sections"][0]["branches"][0][1:]
    yield "1", [5], small
    for n in (8, 64, 128, 256, 1024):
        yield str(n), [5], flow_graph("KOP", n)
    full = tuple(a for a in range(126) if a != 2)
    yield "1024/125", full, flow_graph("KOP", 1024)
    yield "1024/125 parallel", full, parallel()


def compare(core, encoder):
    poll = Poll(core)
    poll._get_state()
    expected = poll.data
    assert poll.status == 200 and b'"observation":' in expected
    count = 1024 if len(expected) < 4000 else 128
    timings = [[], [], []]
    for order in ((0, 1, 2), (1, 2, 0), (2, 0, 1), (2, 1, 0), (0, 2, 1), (1, 0, 2)):
        for i in order:
            poll.server.kop_encoder = None if not i else encoder
            poll._get_state()
            assert poll.status == 200 and poll.data == expected
            if i:
                assert encoder._template is not None
            start = perf_counter_ns()
            for _ in range(count):
                if i == 1:  # Jeweils neue Struktur, einschließlich Referenzvergleich.
                    encoder._template = None
                poll._get_state()
            timings[i].append((perf_counter_ns() - start) / count / 1000)
            assert poll.status == 200 and poll.data == expected
    return len(expected), tuple(map(median, timings))


def main():
    native = RustScan(force=True)
    print("Kontakte / Scanquelle / Antwortbytes / Python / Rust neue Form / Rust gleiche Form (µs)")
    for name, addresses, graph in cases():
        encoder = RustKopFlow(force=name in ("1", "8", "64"))
        for backend in (None, native):
            core = prepare(addresses, graph, backend)
            _encode_project(core)  # Nur auch speicherbare Pläne vergleichen.
            size, times = compare(core, encoder)
            print(name, "Rust" if backend else "Python", size, *(f"{t:.2f}" for t in times))


if __name__ == "__main__":
    main()
