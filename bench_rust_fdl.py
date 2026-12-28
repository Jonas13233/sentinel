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


class FragmentBus(FrameBus):
    """Jedes Empfangsbyte einzeln nach 1 ms, Leerlesungen wie im FrameBus."""

    def read(self, n):
        if not self.rx:
            return super().read(n)
        self.now += .001
        first, self.rx = self.rx[:1], self.rx[1:]
        return first


def sample(check, backend, zero=None, diag=None, setup=None, *, bus_type=FrameBus):
    scan = ProfileScan(encode(), rust_backend=backend)
    if scan.native != (backend is not None):
        raise ValueError("Unerwartete Kernwahl im Vergleich.")
    bus = bus_type()
    link = bus.bind(dp_shadow._ShadowLink("synthetic", scan))
    link.fdl_check = check
    link.zero_check = zero
    link.diag_request_check = diag
    link.setup_check = setup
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
            or len(bus.setup_frames) != 6 or any(any(r.du) for r in bus.requests if r.kind == "dx")):
        raise ValueError("Unvollständiger Speicherlauf.")
    return elapsed, (trace.samples, trace.intervals(), [(r.kind, r.da, r.fc, r.du) for r in bus.requests],
                     tuple(bytes(frame) for frame in bus.dx_frames), tuple(bytes(frame) for frame in bus.diag_frames),
                     tuple(bytes(frame) for frame in bus.setup_frames))


def compare(bus_type=FrameBus):
    from rust_fdl import RustDiagRequest, RustSetup, RustZeroDX

    check = RustFDL()
    zero = RustZeroDX()
    backend = RustScan(force=True)
    diag = RustDiagRequest()
    setup = RustSetup()
    variants = [(None, None, None, None), (None, zero, None, None), (check, None, None, None),
                (check, zero, None, None), (None, None, diag, None), (check, zero, diag, None),
                (None, None, None, setup), (check, zero, diag, setup)]
    cases = [(rx, scan, tx, request, config) for scan in (None, backend)
             for rx, tx, request, config in variants]
    reference = sample(None, None, bus_type=bus_type)[1]
    times = [[] for _ in cases]
    for block in range(8):
        order = [(block + i) % len(cases) for i in range(len(cases))]
        if block >= 4:
            order.reverse()
        for index in order:
            total = 0
            for _ in range(128):
                elapsed, result = sample(*cases[index], bus_type=bus_type)
                if result != reference:
                    raise ValueError("Abweichende Rundendaten oder Anfragen.")
                total += elapsed
            times[index].append(total / 128 / 1000)
    print("µs je Speicherlauf, Rust: keine / Null-DX / Empfang / beide / Diagnoseanfrage / "
          "alle drei / Einrichtung / alle vier")
    for start, label in ((0, "Python-Scan"), (len(variants), "Rust-Scan (erzwungen)")):
        print(label + ": " + " / ".join(f"{median(row):.2f}" for row in times[start:start + len(variants)]))


if __name__ == "__main__":
    from argparse import ArgumentParser

    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--fragments", action="store_true", help="Antworten byteweise liefern")
    compare(FragmentBus if parser.parse_args().fragments else FrameBus)
