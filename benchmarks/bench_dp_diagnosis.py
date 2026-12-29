"""Standarddiagnose aus synthetischen FDL-Objekten. Kein Transport, kein Bus."""

from statistics import median
from time import perf_counter_ns
from types import SimpleNamespace

from sentinel.profibus.dp_diagnosis import MixedDiagnosticLink, RustDiagnosis
from sentinel.profibus.live_wire import _DiagnosticLink


def decode(frame):
    # Minimales DP-API-Double, keine pyprofibus-Laufzeitmessung.
    du = frame.du
    return SimpleNamespace(identNumber=int.from_bytes(du[4:6], "big"), masterAddr=du[3],
                           b0=du[0], b1=du[1], b2=du[2], masterLock=lambda: bool(du[0] & 128))


def compare(count, native):
    frames = [SimpleNamespace(fc=8, dae=[62], sae=[60],
                              du=bytes([0, 4, 0, 255, 0, 21 if i % 2 else 23])) for i in range(count)]
    codec = SimpleNamespace(DpTelegram_SlaveDiag_Req=lambda a, m: SimpleNamespace(da=a, fc=109),
                            DpTelegram_SlaveDiag_Con=SimpleNamespace(B1_ONE=4, fromFdlTelegram=decode))
    plan = SimpleNamespace(master=0, addresses=tuple(range(1, count + 1)))
    links = [_DiagnosticLink("synthetic"), MixedDiagnosticLink("synthetic", plan), MixedDiagnosticLink("synthetic", plan)]
    links[2].diagnosis_check = native
    for link in links:
        link._dp = codec
        link._exchange = lambda req, diagnostic, expected: frames[req.da - 1]

    def sample(index):
        values = []
        link = links[index]
        for _ in range(2):
            for address in range(1, count + 1):
                d = link._diag(address)
                values.append((d.identNumber, d.masterAddr, d.b0, d.b1, d.b2) if index == 0 else d)
        return values

    reference = sample(0)
    if sample(1) != reference or sample(2) != reference:
        raise ValueError("Abweichende Diagnosefelder.")
    rounds = 4096 // count
    times = [[], [], []]
    for block in range(6):
        order = [(block + i) % 3 for i in range(3)]
        if block >= 3:
            order.reverse()
        for index in order:
            start = perf_counter_ns()
            for _ in range(rounds):
                sample(index)
            times[index].append((perf_counter_ns() - start) / rounds / 1000)
    print(f"{count:2} Stationen | " + " | ".join(f"{median(t):7.2f}" for t in times))


if __name__ == "__main__":
    check = RustDiagnosis()
    print("Zwei Typfenster in µs: bisher | inkl. Rohabgleich | zusätzlich Rust")
    for n in (1, 3, 32):
        compare(n, check)
