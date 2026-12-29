"""Private TON-, TOF- und TP-Folgen vom geprüften Eingangsbild bis zum bestätigten STOP."""

import argparse
from statistics import median
from time import perf_counter_ns

from profile_replay import checked_inputs
from sentinel.monitoring.timer_cycle import TimerCycle
from sentinel.monitoring.ton_replay import _circuit, _load, _run
from sentinel.native.rust_scan import RustScan
from profile_map import _bound_mapping
from tests.monitoring.test_ton_replay import CHECKED, EXAMPLES, RAW, TIMER_FILES, history


def measure(data, repeat, kind="TON"):
    name = TIMER_FILES[kind]
    source = (EXAMPLES / f"{name}.json").read_bytes()
    mapping = (EXAMPLES / f"{name}.kanaele.json").read_bytes()
    checked = checked_inputs(RAW, data)
    doc, plan = _bound_mapping(source, mapping, kind)
    if plan != checked.plan:
        raise ValueError("Unterschiedliche Stationspläne.")
    circuit = _circuit(_load(source, kind), doc, plan, kind)
    backend = RustScan(force=True)
    reference = _run(_load(source, kind), circuit, checked, None)
    times = ([], [])
    for slot in (0, 1, 1, 0) * 2:
        binding = backend if slot else None
        elapsed = 0
        for _ in range(repeat):
            core = _load(source, kind)
            start = perf_counter_ns()
            samples = _run(core, circuit, checked, binding)
            elapsed += perf_counter_ns() - start
            if samples != reference:
                raise ValueError(f"Abweichende {kind}-Folge.")
        times[slot].append(elapsed / repeat / 1000)
    print(f"{len(reference)} Bilder · µs je Folge: Python {median(times[0]):.2f}, Rust {median(times[1]):.2f}")


def cyclic(data, repeat, kind):
    """Vergleich einschließlich Projektaufbau, Bindung und vollständiger Bildübergabe."""
    name = TIMER_FILES[kind]
    source = (EXAMPLES / f"{name}.json").read_bytes()
    mapping = (EXAMPLES / f"{name}.kanaele.json").read_bytes()
    checked = checked_inputs(RAW, data)
    stations = [{"address": a, "ident": layout.ident} for a, layout in checked.plan.stations]
    images = tuple(dict(image) for image in checked.images)
    backend = RustScan(force=True)

    def complete(binding):
        doc, plan = _bound_mapping(source, mapping, kind)
        if plan != checked.plan:
            raise ValueError("Unterschiedliche Stationspläne.")
        core = _load(source, kind)
        return _run(core, _circuit(core, doc, plan, kind), checked, binding)

    def individual(binding):
        with TimerCycle(source, mapping, kind=kind, master=checked.plan.master,
                        stations=stations, rounds=len(images), rust_backend=binding) as job:
            for n, (stamp, image) in enumerate(zip(checked.starts, images), 1):
                job.feed(image, number=n, now_ns=stamp)
        return job.result()

    reference = complete(None)
    cases = [(run, binding) for run in (complete, individual) for binding in (None, backend)]
    times = [[] for _ in cases]
    for slot in (0, 1, 2, 3, 3, 2, 1, 0) * 2:
        run, binding = cases[slot]
        elapsed = 0
        for _ in range(repeat):
            start = perf_counter_ns()
            samples = run(binding)
            elapsed += perf_counter_ns() - start
            if samples != reference:
                raise ValueError(f"Abweichende {kind}-Folge.")
        times[slot].append(elapsed / repeat / 1000)
    values = " / ".join(f"{median(t):.2f}" for t in times)
    print(f"{len(images)} Bilder · µs je Folge (gesamt Python/Rust, einzeln Python/Rust): {values}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--zyklisch", action="store_true", help="Einzelbilder und Gesamtfolge mit Projektaufbau")
    benchmark = cyclic if parser.parse_args().zyklisch else measure
    for timer in TIMER_FILES:
        print(timer)
        benchmark(CHECKED.read_bytes(), 200, timer)
        benchmark(history([i * 39_000_000 for i in range(256)], [0, 1, 1, 1] * 64), 20, timer)
