"""Modbus-ADU inklusive Simulatorabbild messen, ohne Listener oder Zyklusthread."""

from statistics import median
import struct
from threading import Event, Lock
from time import perf_counter_ns
from types import SimpleNamespace

from modbus_read import reply
from runtime import Runtime
from rust_modbus import RustModbus
from server import Simulator


def compare(native, stations, count, function=4):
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
    for frame in frames:
        reference = reply(frame, snapshot)
        if reference != native(frame, snapshot) or reference[7] != (4 if function == 4 else 0x86):
            raise ValueError("Abweichende Modbus-Antwort oder unerwarteter Funktionscode")

    def measure(codec):
        start = perf_counter_ns()
        for _ in range(8):
            for frame in frames:
                codec(frame, snapshot)
        return (perf_counter_ns() - start) / (8 * len(frames)) / 1000

    samples = [[], []]
    codecs = [reply, native]
    for block in range(6):
        for i in ((0, 1) if block % 2 == 0 else (1, 0)):
            samples[i].append(measure(codecs[i]))
    print(f"FC{function:02d} {stations:3d} Stationen, Feldwert {count:3d}: "
          f"Python {median(samples[0]):.2f} µs, Rust {median(samples[1]):.2f} µs")


if __name__ == "__main__":
    codec = RustModbus()
    for size, quantity in ((1, 2), (16, 2), (16, 32), (63, 125), (125, 2), (125, 125)):
        compare(codec, size, quantity)
    compare(codec, 1, 1, function=6)
