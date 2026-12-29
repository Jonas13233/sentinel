"""OPC-UA-Publikationsrunden am SDK-Doppel, ohne Listener oder Ereignisschleife."""

from statistics import median
from threading import Event, Lock
from time import perf_counter_ns
from types import SimpleNamespace
from unittest import TestCase

from sentinel.protocols.opcua_read import OpcUaReader
from runtime import Runtime
from server import _opcua_callbacks
from tests.protocols.test_opcua_read import PORT, UA, Scenario, good, run_immediately


def measure(size):
    addresses = tuple(a for a in range(126) if a != 2)[:size]
    core = Runtime(addresses)
    core.set_program("S0.Q15 := S0.I0;")
    core.set_mode("RUN")
    inputs = {a: 1 + a * 431 for a in addresses}
    core.scan(inputs, now_ns=0)
    sim = SimpleNamespace(runtime=core, lock=Lock(), _ready=Event(), done=Event())
    sim._ready.set()
    sample, current = _opcua_callbacks(sim, frozenset(addresses), sim.done.is_set)
    errors, timings = [], []
    scenario = Scenario(TestCase(), [], stations=addresses)
    expected = {f"S{a}.IW": good(value) for a, value in inputs.items()}
    expected.update({f"S{a}.QW": good(32768 if a == 0 else 0) for a in addresses})
    writes = rounds = start = 0

    def count(operation, *details):
        nonlocal writes
        if operation == "write" and scenario.server.started:
            writes += 1

    async def boundary(seconds):
        nonlocal rounds, start
        # The first complete round warms up the SDK double. Do not time
        # startup, validation of the last image in a block, or shutdown.
        if rounds % 128 == 0:
            end = perf_counter_ns()
            if rounds:
                timings.append((end - start) / 128_000)
            if scenario.server.values() != expected or writes != (rounds + 1) * len(expected):
                raise ValueError("Unvollständige oder abweichende OPC-UA-Ausgabe")
            if len(timings) == 8:
                sim.done.set()
            start = perf_counter_ns()
        rounds += 1

    scenario.record = count
    reader = OpcUaReader(PORT, addresses, sample, current=current, stopping=sim.done.is_set,
                         report=errors.append)
    run_immediately(reader._serve(scenario.make_server, UA, boundary))
    core.set_mode("STOP")
    if errors or len(timings) != 8 or scenario.server.resource_releases != 1:
        raise ValueError("Messung nicht bestätigt")
    print(f"{size:3d} Stationen · {median(timings):.2f} µs pro Runde")


if __name__ == "__main__":
    for stations in (1, 16, 125):
        measure(stations)
