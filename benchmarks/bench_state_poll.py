"""Lokaler Vergleich der Statusaufbereitung, ohne HTTP-Transport und ohne Scanzeit."""

from statistics import median
from threading import Event, Lock, Thread
from time import perf_counter_ns, sleep
from types import SimpleNamespace
from unittest.mock import patch

from benchmarks.bench_rust_scan import flow_graph, pou_analog_program
from benchmarks.bench_rust_sfc import ring
from sentinel.monitoring.event_store import EventStore
from runtime import Runtime, kop_observation
from sentinel.native.rust_scan import RustScan
from server import Handler


class TimedLock:
    """Summiert Aufnahme und Schlussprüfung; Wartezeit vor Eintritt zählt nicht."""

    def __init__(self):
        self.lock = Lock()
        self.total = 0

    def __enter__(self):
        self.lock.acquire()
        self.start = perf_counter_ns()

    def __exit__(self, *exc):
        self.total += perf_counter_ns() - self.start
        self.lock.release()


class Poll(Handler):
    def __init__(self, core):
        self.server = SimpleNamespace(runtime=core, lock=Lock(), events=EventStore(),
                                      done=Event(), server_address=("127.0.0.1", 8080))
        self.wfile = self

    def send_response(self, code):
        self.status = code

    def send_header(self, *args):
        pass

    def end_headers(self):
        pass

    def write(self, data):
        self.data = data

    def previous(self):
        """GET-Zweig aus 916b24c, ebenfalls ohne Alarm- und Rezeptoption."""
        with self.server.lock:
            stamp = self.server.runtime.scan_stamp()
            state, event_project = self._state_response_locked()
            if stamp is not None:
                state["sfc_scan" if "sfc" in state else "local_scan"] = stamp
            if self._alarms_allowed():
                state["alarm_status"] = self._alarm_snapshot_locked()
            token = self._recipe_token_locked(state["run_epoch"])
            if token is not None:
                state["recipe_token"] = token
        self._send_state(200, state, event_project)


def cases():
    full = tuple(a for a in range(126) if a != 2)
    declarations = "".join(f"M{i}:BOOL; " for i in range(256))
    yield "ST", [5], "S5.Q0 := S5.I0;"
    yield "BOOL256", full, f"VAR {declarations} END_VAR M0 := S5.I0; S5.Q0 := M0;"
    yield "PID16", full, pou_analog_program(16, pid=True)[1]
    yield "SFC32", *ring(32, 125)
    yield "FUP64", full, flow_graph("FUP", 64)
    yield "KOP1024", full, flow_graph("KOP", 1024)


def prepare(addresses, program, backend):
    core = Runtime(addresses, clock_ns=lambda: 10)
    if isinstance(program, dict):
        core.set_graph(program, symbols=[])
    else:
        core.set_program(program)
    if backend is not None:
        core.enable_rust_scan(backend)
        if core._native_scan is None:
            raise ValueError("Für diesen Vergleich den Rust-Kern neu bauen.")
    core.set_mode("RUN")
    core.scan(dict.fromkeys(addresses, 255), now_ns=9)
    return core


def compare(core):
    poll = Poll(core)
    poll.previous()
    expected = poll.data
    poll._get_state()
    assert poll.status == 200 and poll.data == expected
    count = 2048 if len(expected) < 1000 else 128
    results = []
    for measured in (True, False):
        lock = poll.server.lock = TimedLock() if measured else Lock()
        timings = [[], []]
        for block in range(8):
            for i in ((0, 1) if block % 2 == 0 else (1, 0)):
                run = (poll.previous, poll._get_state)[i]
                if measured:
                    lock.total = 0
                start = perf_counter_ns()
                for _ in range(count):
                    run()
                duration = perf_counter_ns() - start
                assert poll.status == 200 and poll.data == expected
                timings[i].append((lock.total if measured else duration) / count / 1000)
        results.extend(map(median, timings))
    return len(expected), results


def stop_delay(core, previous):
    poll = Poll(core)
    entered = Event()

    def pause(*args):
        entered.set()
        sleep(0.020)
        return kop_observation(*args)

    with patch("runtime.kop_observation", pause):
        reader = Thread(target=poll.previous if previous else poll._get_state, daemon=True)
        reader.start()
        if not entered.wait(3):
            raise RuntimeError("GET hat die Projektion nicht erreicht.")
        start = perf_counter_ns()
        with poll.server.lock:
            core.set_mode("STOP")
        delay = perf_counter_ns() - start
        reader.join(3)
    assert not reader.is_alive() and poll.status == (200 if previous else 409)
    assert core.mode == "STOP" and not any(q for _, _, q in core.station_words())
    return delay / 1000


def main():
    native = RustScan(force=True)
    print("Fall / Scanquelle / Bytes / Sperre alt-neu / gesamt alt-neu (µs)")
    for name, addresses, program in cases():
        for backend in (None, native):
            core = prepare(addresses, program, backend)
            size, times = compare(core)
            print(name, "Rust" if backend else "Python", size, *(f"{t:.2f}" for t in times))
    times = [[], []]
    for i in range(9):
        for old in ((True, False) if i % 2 == 0 else (False, True)):
            core = prepare(tuple(a for a in range(126) if a != 2), flow_graph("KOP", 1024), None)
            assert core.station_words()[4] == (5, 255, 65535)
            times[int(not old)].append(stop_delay(core, old))
    print("STOP bei 20 ms Projektionspause (µs):", *(f"{median(t):.2f}" for t in times))


if __name__ == "__main__":
    main()
