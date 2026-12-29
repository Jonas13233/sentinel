"""Modbus-ADU inklusive Simulatorabbild messen, ohne Listener oder Zyklusthread."""

import argparse
from statistics import median
import struct
from threading import Event, Lock
from time import perf_counter_ns
from types import SimpleNamespace

from sentinel.protocols.modbus_read import reply
from runtime import Runtime
from sentinel.native.rust_modbus import RustModbus
from server import Simulator


class _Stream:
    """Ein MBAP-Header und ein Rumpf pro Anfrage; keinerlei Socketzugriff."""

    def __init__(self, data):
        self.data = data
        self.position = 0
        self.sent = []

    def recv(self, size):
        start = self.position
        self.position += size
        return self.data[start:self.position]

    def settimeout(self, seconds):
        if not 0 < seconds <= 2:
            raise ValueError("Zeitbudget fehlt")

    def sendall(self, data):
        self.sent.append(data)


def _exchange(sim, allowed, frames, expected):
    from sentinel.protocols.modbus_read import serve_client
    from server import _CycleWatch, _word_callbacks

    stop = Event()
    stopping = sim.done.is_set
    sim.watch = _CycleWatch()
    sim.watch.clock = lambda: sim.watch.last
    snapshot, current = _word_callbacks(sim, allowed, stopping, handoff=True)
    batches = [b"".join(frames[:128]), b"".join(frames[128:])]

    def run(codec):
        answers = []
        for batch in batches:
            stream = _Stream(batch)
            serve_client(stream, snapshot, stop, codec=codec, stopping=stopping,
                         current=current, clock=lambda: 0.0)
            if stream.position != len(batch):
                raise ValueError("Anfragen nicht vollständig gelesen")
            answers.extend(stream.sent)
        if answers != expected:
            raise ValueError("Abweichende Antworten im Speichertransport")

    return run


def compare(native, stations, count, function=4, *, stream=False):
    addresses = ([*range(3, 126), 0, 1])[:stations]
    core = Runtime(addresses)
    core.set_program("S3.Q15 := S3.I0;")
    core.set_mode("RUN")
    core.scan({s: s * 431 for s in addresses}, now_ns=0)
    sim = SimpleNamespace(lock=Lock(), _ready=Event(), done=Event(), runtime=core)
    sim._ready.set()
    allowed = frozenset(addresses)

    def snapshot():
        return Simulator.modbus_snapshot(sim, allowed)

    frames = [struct.pack("!HHHBBHH", i * 257, 0, 6, i, function, 6, count) for i in range(256)]
    expected = []
    for frame in frames:
        reference = reply(frame, snapshot)
        expected.append(reference)
        if reference != native(frame, snapshot) or reference[7] != (4 if function == 4 else 0x86):
            raise ValueError("Abweichende Modbus-Antwort oder unerwarteter Funktionscode")

    def batch(codec):
        for frame in frames:
            codec(frame, snapshot)

    if stream:
        batch = _exchange(sim, allowed, frames, expected)
        batch(reply)
        batch(native)

    def measure(codec):
        start = perf_counter_ns()
        for _ in range(8):
            batch(codec)
        return (perf_counter_ns() - start) / (8 * len(frames)) / 1000

    samples = [[], []]
    codecs = [reply, native]
    for block in range(6):
        for i in ((0, 1) if block % 2 == 0 else (1, 0)):
            samples[i].append(measure(codecs[i]))
    print(f"FC{function:02d} {stations:3d} Stationen, Feldwert {count:3d}: "
          f"Python {median(samples[0]):.2f} µs, Rust {median(samples[1]):.2f} µs")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stream", action="store_true", help="Mit Speichertransport und letzter Abbildprüfung")
    options = parser.parse_args()
    codec = RustModbus()
    for size, quantity in ((1, 2), (16, 2), (16, 32), (63, 125), (125, 2), (125, 125)):
        compare(codec, size, quantity, stream=options.stream)
    compare(codec, 1, 1, function=6, stream=options.stream)
