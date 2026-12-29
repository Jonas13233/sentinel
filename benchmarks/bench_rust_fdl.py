"""Komplette Mischläufe mit synthetischen Telegrammen und kontrollierter Buszeit."""

from contextlib import nullcontext
from statistics import median
from time import perf_counter_ns
from unittest.mock import patch

from dp_profile import ProfileScan
import dp_shadow
from sentinel.profibus import live_wire
from sentinel.native.rust_fdl import RustFDL
from sentinel.native.rust_scan import RustScan
from tests.profibus.test_dp_profile import encode
from tests.native.test_rust_fdl import FrameBus


class FragmentBus(FrameBus):
    """Jedes Empfangsbyte einzeln nach 1 ms, Leerlesungen wie im FrameBus."""

    def read(self, n):
        if not self.rx:
            return super().read(n)
        self.now += .001
        first, self.rx = self.rx[:1], self.rx[1:]
        return first


def sample(check, backend, zero=None, diag=None, setup=None, *, bus_type=FrameBus, rounds=2, prepare=None,
           sfc_paths=None, timer=None, mapped=None, prepare_setup=None, prepare_diag=None, dx_input=None):
    scan = ProfileScan(encode(), rust_backend=backend)
    if scan.native != (backend is not None):
        raise ValueError("Unerwartete Kernwahl im Vergleich.")
    companion = None
    if sum(option is not None for option in (sfc_paths, timer, mapped)) > 1:
        raise ValueError("Nur eine Nebenrechnung wählen.")
    if sfc_paths is not None:
        from sentinel.profibus.shadow_sfc import ShadowSfc
        companion = ShadowSfc(sfc_paths, scan, rounds, backend)
    if timer is not None:
        from sentinel.profibus.shadow_timer import ShadowTimer
        kind, paths = timer
        companion = ShadowTimer(kind, paths, scan, rounds, backend)
    if mapped is not None:
        from sentinel.profibus.shadow_mapped import ShadowMapped
        paths, rust_io = mapped
        companion = ShadowMapped(paths, scan, rounds, backend, rust_io=rust_io)
        if companion._project.core.native_scan_bound != (backend is not None):
            raise ValueError("Unerwarteter Kern der E/A-Probe.")
    bus = bus_type()
    link = bus.bind(dp_shadow._ShadowLink("synthetic", scan, dx_input=dx_input))
    link.fdl_check = check
    link.zero_check = zero
    link.diag_request_check = diag
    link.setup_check = setup
    link.companion = companion
    with (companion if companion is not None else nullcontext(), patch.object(live_wire, "monotonic", lambda: bus.now),
          patch.object(dp_shadow, "monotonic_ns", lambda: round(bus.now * 1e9))):
        try:
            start = perf_counter_ns()
            if prepare is not None:
                link.dx_plan = dp_shadow._prepare_dx(scan.plan, prepare, zero)
            setup_plan = None
            if prepare_setup is not None:
                setup_plan = dp_shadow._prepare_setup(scan.plan, prepare_setup, setup)
            diag_plan = None
            if prepare_diag is not None:
                diag_plan = dp_shadow._prepare_diag(scan.plan, prepare_diag, diag)
            trace = link.run(rounds, lambda: False, setup_plan=setup_plan, diag_plan=diag_plan)
            elapsed = perf_counter_ns() - start
        finally:
            link.__exit__(None, None, None)
    if companion is not None:
        companion.confirm(trace)
    if mapped is not None:
        rows = companion.result()
        for i, row in enumerate(rows):
            elapsed_ns = row.start_ns - rows[0].start_ns
            expected = ((1, 32768, 8), (2, 32768, 32768 if elapsed_ns >= 60_000_000 else 0),
                        (3, 0 if i else 2147483649, None))
            if row.stations != expected:
                raise ValueError("Zeit oder Zählfolge der E/A-Probe weicht ab.")
    exchanges = (rounds + 4) * 3
    if (not scan.stopped_at_zero(0) or trace.count != rounds or not bus.closed
            or len(bus.requests) != exchanges + 15 or bus.dx != exchanges
            or len(bus.dx_frames) != exchanges or len(bus.diag_frames) != 9
            or len(bus.setup_frames) != 6 or any(any(r.du) for r in bus.requests if r.kind == "dx")):
        raise ValueError("Unvollständiger Speicherlauf.")
    return elapsed, (trace.samples, trace.intervals(), [(r.kind, r.da, r.fc, r.du) for r in bus.requests],
                     tuple(bytes(frame) for frame in bus.dx_frames), tuple(bytes(frame) for frame in bus.diag_frames),
                     tuple(bytes(frame) for frame in bus.setup_frames))


def compare(bus_type=FrameBus):
    from sentinel.native.rust_fdl import RustDiagRequest, RustSetup, RustZeroDX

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


def compare_input():
    """Gleicher Empfang mit und ohne zusätzliche DX-Dekodierung."""
    from sentinel.native.rust_fdl import RustDXInput

    decode, check, native = RustDXInput(), RustFDL(), RustScan(force=True)
    print("µs je Speicherlauf · ohne / mit Rust-DX-Empfang")
    for rounds, repeats in ((2, 32), (64, 6)):
        for transport, fdl in ((FrameBus, None), (FragmentBus, check)):
            reference = sample(None, None, rounds=rounds, bus_type=transport)[1]
            for backend in (None, native):
                times = [[], []]
                for i in (0, 1, 1, 0) * 4:
                    total = 0
                    for _ in range(repeats):
                        elapsed, result = sample(fdl, backend, rounds=rounds, bus_type=transport,
                                                 dx_input=decode if i else None)
                        if result != reference:
                            raise ValueError("Abweichende Scans oder Telegramme beim DX-Empfang.")
                        total += elapsed
                    times[i].append(total / repeats / 1000)
                label = "Python" if backend is None else "Rust erzwungen"
                print(rounds, transport.__name__, label, " / ".join(f"{median(t):.2f}" for t in times))


def compare_setup():
    """Vergleich am selben Speicherbus, jeweils einschließlich der Vorbereitung."""
    from sentinel.native.rust_fdl import RustSetup, RustSetupPlan
    from tests.profibus.test_setup_plan import SetupBus, reference

    codec = SetupBus()
    _compare_services(SetupBus, dp_shadow._prepare_setup, lambda m, a, ident: reference(codec, m, a, ident),
                      RustSetupPlan(), RustSetup(), "setup")


def compare_diag():
    from sentinel.native.rust_fdl import RustDiagPlan, RustDiagRequest, RustDXPlan, RustSetupPlan
    from tests.profibus.test_diag_plan import PlanBus, reference

    codec = PlanBus()
    _compare_services(PlanBus, dp_shadow._prepare_diag, lambda m, a: reference(codec, m, a),
                      RustDiagPlan(), RustDiagRequest(), "diag",
                      combined=dict(prepare=RustDXPlan(), prepare_setup=RustSetupPlan()))


def _compare_services(bus_type, prepare, codec, native, verifier, service, *, combined=None):
    variants = (None, codec, native)
    backend = RustScan(force=True)
    plan = ProfileScan(encode()).plan
    frames = prepare(plan, codec)
    print("µs nur Vorbereitung für drei Stationen · Speicher-Codec / Rust")
    for check in (None, verifier):
        times = [[], []]
        for i in (0, 1, 1, 0) * 3:
            encoder = variants[i + 1]
            start = perf_counter_ns()
            for _ in range(256):
                if prepare(plan, encoder, check) != frames:
                    raise ValueError("Vorbereitete Anfragen weichen voneinander ab.")
            times[i].append((perf_counter_ns() - start) / 256_000)
        validation = "Python + Rust" if check else "Python"
        print(f"Prüfung {validation}: " + " / ".join(f"{median(t):.2f}" for t in times))
    cases = [{"prepare_" + service: encoder} for encoder in variants]
    orders = ("012", "120", "201", "210", "021", "102")
    title = "µs je Speicherlauf · je Anfrage / Speicher-Codec in STOP / Rust in STOP"
    if combined is not None:
        cases.append({**cases[2], **combined})
        orders = ("0123", "1230", "2301", "3012", "3210", "0321", "1032", "2103")
        title += " / alle drei Rust-Pläne"
    print(title)
    for rounds, repeats in ((2, 32), (64, 8)):
        expected = sample(None, None, bus_type=bus_type, rounds=rounds)[1]
        for scan in (None, backend):
            for check in (None, verifier):
                totals = [[] for _ in cases]
                for order in orders:
                    for i in map(int, order):
                        total = 0
                        for _ in range(repeats):
                            elapsed, result = sample(None, scan, bus_type=bus_type, rounds=rounds,
                                                     **{service: check}, **cases[i])
                            if result != expected:
                                raise ValueError("Vorbereitung verändert Anfragen oder Rechenrunden.")
                            total += elapsed
                        totals[i].append(total / repeats / 1000)
                label = "Rust erzwungen" if scan else "Python"
                validation = "Python + Rust" if check else "Python"
                print(f"{rounds} Runden · Scan {label} · Prüfung {validation}: "
                      + " / ".join(f"{median(t):.2f}" for t in totals))


def compare_plan():
    """Mediane kompletter Läufe, einschließlich der einmaligen Vorbereitung."""
    from sentinel.native.rust_fdl import RustDXPlan, RustZeroDX
    from tests.profibus.test_fdl_plan import ByteBus

    encoder = RustDXPlan()
    verifier = RustZeroDX()
    backend = RustScan(force=True)

    def reference_block(master, station, width):
        # Nur ein Vergleich der Vorberechnung mit demselben Speicher-Codec.
        request = reference_bus.request("dx", station, master, bytes(width))
        block = bytearray()
        for request.fc in (109, 93, 125):
            block.extend(request.toFdlTelegram().getRawData())
        return bytes(block)

    reference_bus = ByteBus()
    print("µs je Speicherlauf · DX je Anfrage / vorbereitet mit Speicher-Codec / vorbereitet mit Rust")
    for rounds, repeats in ((2, 64), (64, 16)):
        reference = sample(None, None, bus_type=ByteBus, rounds=rounds)[1]
        for scan in (None, backend):
            for check in (None, verifier):
                variants = (None, reference_block, encoder)
                totals = [[], [], []]
                for order in ("012", "120", "201", "210", "021", "102"):
                    for i in map(int, order):
                        total = 0
                        for _ in range(repeats):
                            elapsed, result = sample(None, scan, check, bus_type=ByteBus,
                                                     rounds=rounds, prepare=variants[i])
                            if result != reference:
                                raise ValueError("Abweichende Scans, Zeitfolge oder Anfragen.")
                            total += elapsed
                        totals[i].append(total / repeats / 1000)
                label = "Rust erzwungen" if scan else "Python"
                validation = "Python + Rust" if check else "Python"
                print(f"{rounds} Runden · Scan {label} · Prüfung {validation}: "
                      + " / ".join(f"{median(t):.2f}" for t in totals))


def compare_companion(kind):
    """Gleicher ST-Kern und Bus, mit und ohne privaten Zusatzkern."""
    from pathlib import Path
    from tempfile import TemporaryDirectory

    native = RustScan(force=True)
    print("µs je Speicherlauf · nur ST / mit Python-E/A / mit Rust-E/A" if kind == "EA"
          else f"µs je Speicherlauf · nur ST / ST und {kind}")
    with TemporaryDirectory() as folder:
        if kind == "SFC":
            from tests.profibus.test_shadow_sfc import files, mapping
            options = {"sfc_paths": files(Path(folder), mapping())[1:]}
        elif kind == "EA":
            from tests.monitoring.test_mapped_series import bus_pair
            paths = Path(folder) / "original.json", Path(folder) / "kanäle.json"
            for path, data in zip(paths, bus_pair()):
                path.write_bytes(data)
            options = {"mapped": (paths, False)}
        else:
            from tests.profibus.test_shadow_timer import pair
            paths = Path(folder) / "timer.json", Path(folder) / "timer.kanäle.json"
            for path, data in zip(paths, pair(kind)):
                path.write_bytes(data)
            options = {"timer": (kind, paths)}
        variants = [{}, options]
        if kind == "EA":
            variants.append({"mapped": (paths, True)})
        order = (0, 1, 2, 2, 1, 0) if kind == "EA" else (0, 1, 1, 0)
        for rounds, repeats in ((2, 32), (64, 8)):
            ref = sample(None, None, rounds=rounds)[1]
            for backend in (None, native):
                totals = [[] for _ in variants]
                for i in order * 2:
                    total = 0
                    for _ in range(repeats):
                        elapsed, result = sample(None, backend, rounds=rounds, **variants[i])
                        if result != ref:
                            raise ValueError(f"{kind} verändert den ST-Verlauf oder die Busanfragen.")
                        total += elapsed
                    totals[i].append(total / repeats / 1000)
                label = "Python" if backend is None else "Rust erzwungen"
                print(f"{rounds} Runden · {label}: " + " / ".join(f"{median(t):.2f}" for t in totals))


if __name__ == "__main__":
    from argparse import ArgumentParser

    parser = ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--fragments", action="store_true", help="Antworten byteweise liefern")
    mode.add_argument("--dx-plan", action="store_true", help="Null-DX mit und ohne Vorberechnung vergleichen")
    mode.add_argument("--dx-input", action="store_true", help="DX-Antworten mit und ohne Rust-Dekodierung")
    mode.add_argument("--setup-plan", action="store_true", help="Vorbereitung von Set_Prm und Chk_Cfg vergleichen")
    mode.add_argument("--diag-plan", action="store_true", help="Slave_Diag und alle drei Pläne vergleichen")
    mode.add_argument("--sfc", action="store_true", help="Nullversuch mit und ohne SFC-Nebenrechnung vergleichen")
    mode.add_argument("--timer", choices=("TON", "TOF", "TP"), help="Nullversuch mit und ohne Timer vergleichen")
    mode.add_argument("--ea", action="store_true", help="Nullversuch mit und ohne V2-Originalpaar vergleichen")
    args = parser.parse_args()
    if args.ea:
        compare_companion("EA")
    elif args.sfc or args.timer:
        compare_companion(args.timer or "SFC")
    elif args.dx_input:
        compare_input()
    elif args.dx_plan:
        compare_plan()
    elif args.setup_plan:
        compare_setup()
    elif args.diag_plan:
        compare_diag()
    else:
        compare(FragmentBus if args.fragments else FrameBus)
