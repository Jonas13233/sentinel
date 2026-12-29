"""V1-Runner: komplette Scans und getrennt ein simulierter Nullausgangslauf, kein Gerät."""

import json
from statistics import median
from time import perf_counter_ns

import dp_runner as dp
from sentinel.native.rust_scan import RustScan


def scenario(count, assignments):
    addresses = list(range(5, 5 + count))
    lines = []
    for i in range(assignments):
        a, b = addresses[i // 16], addresses[(i // 16 + 1) % count]
        lines.append(f"S{a}.Q{i % 16} := S{b}.I{i % 16} AND NOT S{a}.I{(i + 1) % 16};")
    raw = json.dumps(dict(version=1, addresses=addresses, program="\n".join(lines))).encode()
    images = [{a: (331 * i + a * 113) & 65535 for a in reversed(addresses)} for i in range(256)]
    return raw, images


class _MemoryBus:
    def __init__(self, images):
        self.replies = [(a, word.to_bytes(2, "little")) for image in images for a, word in image.items()]
        self.step = 0

    def poll(self, outputs, *, before_live_send=None):
        if any(outputs.values()):
            raise ValueError("Nichtnull-Anforderung.")
        return self.replies[self.step % len(self.replies)]

    def discard_pending(self):
        if self.step != len(self.replies):
            raise ValueError("Unvollständige Eingangsfolge.")

    def clock(self):
        return self.step / 256

    def pause(self, _):
        self.step += 1


def compare(count, assignments):
    raw, images = scenario(count, assignments)
    backend = RustScan(force=True)
    automatic = dp.decode_project(raw)[1].enable_rust_scan(RustScan(), verify_dp_words=True)

    def prepare(native):
        addresses, core = dp.decode_project(raw)
        if native and not core.enable_rust_scan(backend, verify_dp_words=True):
            raise ValueError("Kein Rust-Kern gebunden.")
        return addresses, core

    cores = [prepare(native)[1] for native in (False, True)]
    for core in cores:
        core.set_mode("RUN")
    for i, words in enumerate(images):
        if cores[0].scan(words, now_ns=i) != cores[1].scan(words, now_ns=i):
            raise ValueError("Abweichende Ausgangswörter.")

    def scan(native, block):
        core = cores[native]
        base = 256 + block * 2048
        start = perf_counter_ns()
        for i in range(base, base + 2048):
            core.scan(images[i & 255], now_ns=i * 1_000_000)
        return (perf_counter_ns() - start) / 2048 / 1000

    def runner(native):
        addresses, core = prepare(native)
        bus, trace = _MemoryBus(images), dp.ShadowTrace()
        start = perf_counter_ns()
        code, message = dp.run(bus, core, addresses, count, shadow=trace, clock=bus.clock, pause=bus.pause)
        elapsed = perf_counter_ns() - start
        if code or core.mode != "STOP" or trace.count != 256 or any(q for _, _, q in core.station_words()):
            raise ValueError(message)
        return elapsed / 256 / 1000, trace.samples

    scans, runs = [[], []], [[], []]
    for block in range(8):
        order = (False, True) if block % 2 == 0 else (True, False)
        for native in order:
            scans[native].append(scan(native, block))
        samples = []
        for native in order:
            elapsed, rows = runner(native)
            runs[native].append(elapsed)
            samples.append(rows)
        if samples[0] != samples[1] or cores[0].station_words() != cores[1].station_words():
            raise ValueError("Abweichende Scanrunde.")
    for core in cores:
        core.set_mode("STOP")
    times = " / ".join(f"{median(t):.2f}" for t in scans + runs)
    print(f"{count:2} Stationen | {assignments:3} Zuweisungen | Auto: {'Rust' if automatic else 'Python'} | {times}")


if __name__ == "__main__":
    print("µs je Runde: scan Python / Rust erzwungen / Speicherlauf Python / Rust erzwungen")
    for case in ((1, 1), (1, 6), (1, 7), (2, 16), (2, 32), (16, 256)):
        compare(*case)
