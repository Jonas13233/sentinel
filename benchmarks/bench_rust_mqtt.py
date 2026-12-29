"""MQTT-PUBLISH mit Stationskopie und Nachprüfung, ohne Broker, Socket oder Worker."""

from statistics import median
from threading import Event, Lock
from time import perf_counter_ns
from types import SimpleNamespace

from sentinel.protocols.mqtt_publish import telemetry_packet
from runtime import Runtime
from sentinel.native.rust_mqtt import RustMqtt
from server import _CycleWatch, _word_callbacks


def compare(native, size):
    addresses = sorted((a for a in range(126) if a != 2), reverse=True)[:max(size, 1)]
    core = Runtime(addresses)
    core.set_program("S125.Q15 := S125.I0;")
    core.set_mode("RUN")
    watch = _CycleWatch()
    watch.clock = lambda: watch.last
    sim = SimpleNamespace(lock=Lock(), _ready=Event(), runtime=core, watch=watch)
    sim._ready.set()
    allowed = frozenset(addresses if size else [5])
    snapshot, current = _word_callbacks(sim, allowed, lambda: False, handoff=True)

    def packet(codec):
        rows = snapshot()
        if rows is None or len(rows) != size:
            raise ValueError("Fehlendes oder unvollständiges Simulatorabbild")
        result = codec(rows, allowed)
        guard = current()
        if not guard or not guard(slack_seconds=lambda: 0.001):
            raise ValueError("Unbestätigter Projektstand")
        return result

    # Vor dem Zeitvergleich beide Wege für 256 Bilder aus derselben Runtime prüfen.
    for i in range(256):
        core.scan({a: (i * 331 + a * 113) & 65535 for a in addresses}, now_ns=i * 1_000_000)
        wire = packet(telemetry_packet)
        if packet(native) != wire:
            raise ValueError("Abweichende MQTT-Pakete")

    def measure(codec):
        start = perf_counter_ns()
        for _ in range(2048):
            packet(codec)
        return (perf_counter_ns() - start) / 2048 / 1000

    samples = [[], []]
    codecs = [telemetry_packet, native]
    for block in range(6):
        for index in ((0, 1) if block % 2 == 0 else (1, 0)):
            samples[index].append(measure(codecs[index]))
    print(f"{size:3d} Stationen, {len(wire):4d} Byte: "
          f"Python {median(samples[0]):.2f} µs, Rust {median(samples[1]):.2f} µs")


if __name__ == "__main__":
    codec = RustMqtt()
    for count in (0, 1, 2, 16, 63, 125):
        compare(codec, count)
