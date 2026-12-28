"""Komplette Mischläufe mit synthetischen Telegrammen und kontrollierter Buszeit."""

from statistics import median
from time import perf_counter_ns
from unittest.mock import patch

from dp_profile import ProfileScan
import dp_shadow
import live_wire
from rust_fdl import RustFDL
from rust_scan import RustScan
from test_dp_profile import encode
from test_rust_fdl import FrameBus


def sample(check, backend, zero=None, diag=None):
    scan = ProfileScan(encode(), rust_backend=backend)
    if scan.native != (backend is not None):
        raise ValueError("Unerwartete Kernwahl im Vergleich.")
    bus = FrameBus()
    link = bus.bind(dp_shadow._ShadowLink("synthetic", scan))
    link.fdl_check = check
    link.zero_check = zero
    link.diag_request_check = diag
    with (patch.object(live_wire, "monotonic", lambda: bus.now),
          patch.object(dp_shadow, "monotonic_ns", lambda: round(bus.now * 1e9))):
        try:
            start = perf_counter_ns()
            trace = link.run(2, lambda: False)
            elapsed = perf_counter_ns() - start
        finally:
            link.__exit__(None, None, None)
    if (scan.mode != "STOP" or trace.count != 2 or not bus.closed
            or len(bus.requests) != 33 or bus.dx != 18 or len(bus.dx_frames) != 18 or len(bus.diag_frames) != 9
            or any(any(r.du) for r in bus.requests if r.kind == "dx")):
        raise ValueError("Unvollständiger Speicherlauf.")
    return elapsed, (trace.samples, trace.intervals(), [(r.kind, r.da, r.fc, r.du) for r in bus.requests],
                     tuple(bytes(frame) for frame in bus.dx_frames), tuple(bytes(frame) for frame in bus.diag_frames))


def compare():
    from rust_fdl import RustDiagRequest, RustZeroDX

    check = RustFDL()
    zero = RustZeroDX()
    backend = RustScan(force=True)
    diag = RustDiagRequest()
    cases = [(rx, scan, tx, request) for scan in (None, backend)
             for rx, tx, request in ((None, None, None), (None, zero, None), (check, None, None),
                                     (check, zero, None), (None, None, diag), (check, zero, diag))]
    reference = sample(None, None)[1]
    times = [[] for _ in cases]
    for block in range(8):
        order = [(block + i) % len(cases) for i in range(len(cases))]
        if block >= 4:
            order.reverse()
        for index in order:
            total = 0
            for _ in range(128):
                elapsed, result = sample(*cases[index])
                if result != reference:
                    raise ValueError("Abweichende Rundendaten oder Anfragen.")
                total += elapsed
            times[index].append(total / 128 / 1000)
    print("µs je Speicherlauf, Rust: keine / Null-DX / Empfang / beide / Diagnoseanfrage / alle drei")
    for start, label in ((0, "Python-Scan"), (6, "Rust-Scan (erzwungen)")):
        print(label + ": " + " / ".join(f"{median(row):.2f}" for row in times[start:start + 6]))


if __name__ == "__main__":
    compare()
