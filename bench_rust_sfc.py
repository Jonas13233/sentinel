"""V5-Vollscans: Referenz, Rust je Scan und Schritttabellen. Keine Geräte."""

from statistics import median
from time import perf_counter_ns
from types import SimpleNamespace

from runtime import Runtime
from rust_scan import RustScan
from rust_sfc import descriptor
from sfc import scan_plan


def ring(count, stations):
    addresses = tuple(a for a in range(126) if a != 2)[:stations]
    steps, edges = [], []
    for i in range(count):
        step = i + 1
        steps.append(dict(id=step, name=f"P{step}", initial=not i, x=i % 16, y=i // 16,
                          action=f"S{addresses[i % stations]}.Q{i % 16}"))
        if count > 1:
            for delta in ((1, -1) if count > 2 else (1,)):
                edges.append({"from": step, "to": (i + delta) % count + 1,
                              "operand": f"S{addresses[-1 - i % stations]}.I{i % 16}", "negated": delta < 0})
    return addresses, dict(language="SFC", steps=steps, transitions=edges)


def direct(plan, addresses, execute):
    """Messpfad: denselben Rust-Schritt erst im Scan aufrufen."""
    zeros = dict.fromkeys(addresses, 0)
    rows = {}
    for active, (action, transitions) in plan.steps.items():
        source = transitions[0][1][0] if transitions else addresses[0]
        rows[active] = source, descriptor(active, action, transitions)

    def scan(active, inputs):
        address, args = rows[active]
        result = execute(*args, inputs[address])
        if not result:
            raise ValueError("Rust-Schritt abgelehnt.")
        image = zeros.copy()
        if result >> 16:
            image[result >> 32] = result >> 16 & 65535
        return image, result & 65535

    return scan


def python_table(plan, addresses):
    """Kontrolle: gleiche Tabellenform ausschließlich aus dem Referenzpfad."""
    rows = {}
    for active, (_, transitions) in plan.steps.items():
        source, mask = transitions[0][1] if transitions else (addresses[0], 0)
        image = dict.fromkeys(addresses, 0)
        low = scan_plan(plan, active, {source: 0}, image)
        high = scan_plan(plan, active, {source: mask}, image)
        rows[active] = source, mask, low, high, image

    def scan(active, inputs):
        address, bit, low, high, outputs = rows[active]
        return outputs.copy(), high if inputs[address] & bit else low

    return scan


def compare(count, stations, backend, *, display=False):
    if backend._execute_sfc is None:
        raise ValueError("Für den SFC-Vergleich den Rust-Kern neu bauen.")
    addresses, graph = ring(count, stations)
    ffi = SimpleNamespace(compile_sfc=lambda p, a: direct(p, a, backend._execute_sfc))
    cores = []
    for selector in (None, ffi, SimpleNamespace(compile_sfc=python_table), backend):
        core = Runtime(addresses)
        core.set_graph(graph, symbols=[])
        if selector and not core.enable_rust_scan(selector):
            raise ValueError("Für den SFC-Vergleich den Rust-Kern neu bauen.")
        core.set_mode("RUN")
        cores.append(core)
    # Erst alle Schritte in beide Richtungen besuchen, dann wechselnde Pegel.
    frames = [dict.fromkeys(addresses, v) for v in (65535, 0) for _ in range(32)]
    frames += [{a: (i * 331 + a * 113) & 65535 for a in addresses} for i in range(192)]
    for i, frame in enumerate(frames):
        samples = [(c.scan(frame, now_ns=i), c.state()["sfc"]) for c in cores]
        if any(s != samples[0] for s in samples[1:]):
            raise ValueError("Abweichende Schritte oder Ausgänge.")

    def measure(core, base):
        start = perf_counter_ns()
        for i in range(base, base + 4096):
            core.scan(frames[i & 255], now_ns=i)
            if display:
                core.state()
        return (perf_counter_ns() - start) / 4096 / 1000

    times = [[], [], [], []]
    for block in range(8):
        order = [(block + i) % 4 for i in range(4)]
        if block >= 4:
            order.reverse()
        for index in order:
            times[index].append(measure(cores[index], 256 + block * 4096))
        if any(c.station_words() != cores[0].station_words() or c._sfc_cursor != cores[0]._sfc_cursor
               for c in cores[1:]):
            raise ValueError("Abweichender Endstand.")
    for core in cores:
        core.set_mode("STOP")
        if core._sfc_cursor != (1, None) or any(q for _, _, q in core.station_words()):
            raise ValueError("Kein bestätigter STOP.")
    print(f"{count:2} Schritte | {stations:3} Stationen | " + " | ".join(f"{median(t):6.2f}" for t in times))


def binding(count, stations, backend):
    """Einmaliger Tabellenaufbau samt Referenzabgleich, ohne Dateiladen oder Parser."""
    addresses, graph = ring(count, stations)
    core = Runtime(addresses)
    core.set_graph(graph, symbols=[])
    samples = []
    for _ in range(101):
        start = perf_counter_ns()
        if not core.enable_rust_scan(backend):
            raise ValueError("Für den SFC-Vergleich den Rust-Kern neu bauen.")
        samples.append(perf_counter_ns() - start)
    print(f"{count:2} Schritte | {stations:3} Stationen | {median(samples)/1000:6.2f} µs")


if __name__ == "__main__":
    rust = RustScan(force=True)
    sizes = ((1, 1), (2, 1), (4, 1), (32, 1), (32, 16), (32, 125))
    print("Rust-Tabelle in STOP aufbauen und abgleichen")
    for size, n in sizes:
        binding(size, n, rust)
    for show in (False, True):
        print("Scan + state()" if show else "Scan", "in µs: Python | Rust je Scan | Python-Tabelle | Rust-Tabelle")
        for size, n in sizes:
            compare(size, n, rust, display=show)
