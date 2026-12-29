"""Gesamte private TON-Folge vom geprüften Eingangsbild bis zum bestätigten STOP."""

from statistics import median
from time import perf_counter_ns

from profile_replay import checked_inputs
from sentinel.monitoring.ton_replay import _circuit, _load, _run
from sentinel.native.rust_scan import RustScan
from profile_map import _bound_mapping
from tests.monitoring.test_ton_replay import SOURCE, CHANNELS, CHECKED, RAW, history


def measure(data, repeat):
    checked = checked_inputs(RAW, data)
    doc, plan = _bound_mapping(SOURCE, CHANNELS, "TON")
    if plan != checked.plan:
        raise ValueError("Unterschiedliche Stationspläne.")
    circuit = _circuit(_load(SOURCE), doc, plan)
    backend = RustScan(force=True)
    reference = _run(_load(SOURCE), circuit, checked, None)
    times = ([], [])
    for slot in (0, 1, 1, 0) * 2:
        binding = backend if slot else None
        elapsed = 0
        for _ in range(repeat):
            core = _load(SOURCE)
            start = perf_counter_ns()
            samples = _run(core, circuit, checked, binding)
            elapsed += perf_counter_ns() - start
            if samples != reference:
                raise ValueError("Abweichende TON-Folge.")
        times[slot].append(elapsed / repeat / 1000)
    print(f"{len(reference)} Bilder · µs je Folge: Python {median(times[0]):.2f}, Rust {median(times[1]):.2f}")


if __name__ == "__main__":
    measure(CHECKED.read_bytes(), 200)
    measure(history([i * 39_000_000 for i in range(256)], [0, 1, 1, 1] * 64), 20)
