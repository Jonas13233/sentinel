"""Lokaler Vergleich: 9e1f504, getrennte Python-Aufbereitung und Rust-JSON.

Kein Listener. Ein Durchlauf reicht vom Festhalten des Rings bis zu den
sendefertigen JSON-Bytes. Der separate STOP-Versuch verzögert absichtlich
die erste Stationsprojektion um 20 ms, nicht den Aufzeichnungstakt.
"""

import json
from statistics import median
from threading import Event, Lock, Thread
from time import perf_counter_ns, sleep

from runtime import Runtime
from sentinel.native.rust_trace import RustTrace
from sentinel.monitoring.trace_store import CAPACITY, TraceStore


def previous(store, address):
    """TraceStore.snapshot aus 9e1f504 mit den damaligen dict-Zuordnungen."""
    if store._broken:
        raise RuntimeError("Signalaufzeichnung nicht verfügbar.")
    if type(address) is not int or address not in store._addresses:
        raise ValueError("Stationsadresse ist nicht für die Signalaufzeichnung konfiguriert.")
    samples = []
    for seq, t_us, mode, generation, words in store._samples:
        _, inputs, outputs = words[address] if words is not None else (None, None, None)
        samples.append({"seq": seq, "t_us": t_us, "mode": mode, "stop_generation": generation,
                        "inputs": inputs, "outputs": outputs})
    return {"version": 1, "project_id": store._project_id, "address": address,
            "capacity": CAPACITY, "discarded": store._seq - len(samples), "samples": samples}


def cases(stations, ticks, native, started=None):
    addresses = [a for a in range(125, -1, -1) if a != 2][:stations]
    store = TraceStore(addresses)
    for i in range(ticks):
        words = tuple((a, (i*331+a) & 65535, (i ^ a) & 65535) for a in addresses)
        mode = "ERROR" if i % 47 == 46 else "STOP" if i % 31 == 30 else "RUN"
        store.record(mode, i // 31, (i * 50_000_000, words))
    old = TraceStore(addresses)
    old._project_id, old._seq = store._project_id, store.sequence
    for seq, t, mode, generation, words in store._samples:
        old._samples.append((seq, t, mode, generation, dict(words) if words is not None else None))

    if started is not None:
        class Delay(dict):
            def __getitem__(self, address):
                started.set()
                sleep(.020)
                return super().__getitem__(address)

        for source in (old, store):
            first = source._samples[0]
            source._samples[0] = (*first[:-1], Delay(first[-1]))

    lock = Lock()

    def before():
        with lock:
            return previous(old, 125)

    def capture():
        with lock:
            return store.capture(125)

    def dump(snapshot):
        return json.dumps(snapshot, allow_nan=False).encode()

    def original():
        return dump(before())

    def python():
        return dump(capture().snapshot())

    def rust():
        return native(capture())

    return lock, (before, capture, original, python, rust)


def compare(stations, ticks, native):
    _, functions = cases(stations, ticks, native)
    before, capture, original, python, rust = functions
    if before() != capture().snapshot() or not original() == python() == rust():
        raise ValueError("Abweichende Zeitreihe.")
    results = [[] for _ in functions]
    for block in range(10):
        order = [(block + i) % len(functions) for i in range(len(functions))]
        for index in order if block < 5 else reversed(order):
            call = functions[index]
            reps = 2048 if index < 2 or ticks <= 16 else 256
            if index < 2:
                # Lock-Pfad bis zur Rückkehr; den alten 512-Zeilen-Baum
                # erst nach der Messung freigeben, wie beim echten GET.
                elapsed = 0
                for _ in range(reps):
                    start = perf_counter_ns()
                    snapshot = call()
                    elapsed += perf_counter_ns() - start
                    del snapshot
            else:
                start = perf_counter_ns()
                for _ in range(reps):
                    call()
                elapsed = perf_counter_ns() - start
            results[index].append(elapsed / (1000 * reps))
    print(stations, ticks, len(original()), *(f"{median(times):.2f}" for times in results))


def stop_delay(native):
    started = Event()
    lock, functions = cases(125, 520, native, started)
    addresses = [a for a in range(125, -1, -1) if a != 2]
    rt = Runtime(addresses)
    rt.set_program("S5.Q0 := TRUE;")
    values = [[], [], []]
    for i in range(9):
        for k in range(3):
            index = (i+k) % 3
            started.clear()
            rt.set_mode("RUN")
            if rt.scan(dict.fromkeys(addresses, 0), now_ns=i*3+k)[5] != 1:
                raise RuntimeError("RUN ohne Sollwert.")
            result = []
            reader = Thread(target=lambda: result.append(functions[index+2]()), daemon=True)
            reader.start()
            if not started.wait(2):
                raise RuntimeError("Leser nicht bereit.")
            start = perf_counter_ns()
            with lock:
                rt.set_mode("STOP")
            elapsed = perf_counter_ns() - start
            reader.join(2)
            if (not result or reader.is_alive() or rt.mode != "STOP"
                    or any(row["outputs"] for row in rt.state()["stations"])):
                raise RuntimeError("STOP oder Aufbereitung fehlgeschlagen.")
            values[index].append(elapsed/1000)
    print("STOP bei 20 ms künstlicher Pause (µs)", *(f"{median(v):.2f}" for v in values))


if __name__ == "__main__":
    codec = RustTrace()
    print("Stationen Ticks Bytes | Lock alt/neu | Gesamt alt/Python/Rust (µs)")
    for count, size in ((1, 0), (1, 1), (1, 16), (1, 520), (16, 520), (125, 520)):
        compare(count, size, codec)
    stop_delay(codec)
