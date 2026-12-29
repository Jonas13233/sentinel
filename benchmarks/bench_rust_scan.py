"""Lokaler A/B-Vergleich des vollständigen Runtime.scan, ohne Dienste oder Geräte."""

from statistics import median
from time import perf_counter_ns

from runtime import Runtime
from sentinel.native.rust_scan import RustScan


def scenario(count, backend, *, stations=None):
    addresses = ([a for a in range(126) if a != 2][:stations] if stations is not None
                 else range(5, 5 + max(2, (count + 15) // 16)))
    lines = []
    for i in range(count):
        a = addresses[(i // 16) % len(addresses)]
        if stations is not None:
            lines.append(f"S{a}.Q{i % 16} := S{a}.I{i % 16};")
            continue
        b = addresses[(i // 16 + 1) % len(addresses)]
        lines.append(f"S{a}.Q{i % 16} := (S{a}.I{i % 16} AND NOT S{b}.I{(i + 1) % 16}) "
                     f"OR (S{b}.I{i % 16} XOR S{a}.I{(i + 2) % 16});")
    compare(addresses, "\n".join(lines), count, backend)


def memory_scenario(slots, backend):
    declarations = "".join(f"M{i}: BOOL;\n" for i in range(slots))
    lines = [f"M{i} := (M{i} XOR S5.I{i % 16}) OR M{(i - 1) % slots};" for i in range(slots)]
    program = f"VAR RETAIN\n{declarations}END_VAR\n" + "\n".join(lines) + "\nS5.Q0 := M0;"
    compare([5], program, slots + 1, backend)


def flow_graph(language, size):
    if language == "FUP":
        nodes = [{"id": i + 1, "type": "NOT", "x": i % 16, "y": i // 16} for i in range(size)]
        nodes[0].update(type="IN", operand="S5.I0")
        nodes[-1].update(type="OUT", operand="S5.Q0")
        graph = {"language": language, "nodes": nodes,
                 "wires": [{"from": i, "to": i + 1, "pin": 0} for i in range(1, size)]}
    else:
        branch = [{"operand": f"S5.I{i}", "negated": False} for i in range(8)]
        sections = [{"branches": [branch]} for _ in range(min(8, size // 8))]
        graph = {"language": language, "rungs": [
            {"coil": f"S5.Q{i}", "sections": sections} for i in range(max(1, size // 64))]}
    return graph


def flow_scenario(language, size, backend, *, display):
    compare([5], flow_graph(language, size), size, backend, display=display)


_POU = """FUNCTION Weiter : BOOL
VAR_INPUT Start : BOOL; Sperre : BOOL; END_VAR
Weiter := Start AND NOT Sperre;
END_FUNCTION
FUNCTION_BLOCK Speicher
VAR_INPUT Setzen : BOOL; Loeschen : BOOL; END_VAR
VAR_OUTPUT Aktiv : BOOL; END_VAR
VAR Gehalten : BOOL; END_VAR
Gehalten := Weiter(Start := Gehalten OR Setzen, Sperre := Loeschen);
Aktiv := Gehalten;
END_FUNCTION_BLOCK
VAR
"""


def pou_scenario(count, backend):
    source = _POU
    source += "".join(f"A{i}: Speicher;\n" for i in range(count)) + "END_VAR\n"
    addresses = range(5, 5 + (count + 15) // 16)
    for i in range(count):
        a = addresses[i // 16]
        source += (f"A{i}(Setzen := S{a}.I{i % 16}, Loeschen := S{a}.I{(i+1) % 16}); "
                   f"S{a}.Q{i % 16} := A{i}.Aktiv;\n")
    compare(addresses, source, count, backend, label="FB-Instanzen")


def pou_block_program(count, *, edge=False):
    declarations, calls = [], []
    for i in range(count):
        a = 5 + i // 16
        bit, reset = f"S{a}.I{i % 16}", f"S{a}.I{(i + 1) % 16}"
        if edge:
            declarations.append(f"B{i}: R_TRIG;")
            calls.append(f"B{i}(CLK := Weiter(Start := {bit}, Sperre := {reset}));")
        else:
            declarations.append(f"A{i}: Speicher; T{i}: TON; B{i}: R_TRIG;")
            calls.extend([f"A{i}(Setzen := {bit}, Loeschen := {reset});",
                          f"T{i}(IN := Weiter(Start := A{i}.Aktiv, Sperre := S{a}.I{(i+2)%16}), PT := T#2ms);",
                          f"B{i}(CLK := T{i}.Q);"])
        calls.append(f"S{a}.Q{i%16} := B{i}.Q;")
    return range(5, 5 + (count + 15) // 16), "\n".join([_POU, *declarations, "END_VAR", *calls])


def pou_block_scenario(count, backend, *, edge=False, display=False):
    addresses, source = pou_block_program(count, edge=edge)
    compare(addresses, source, count, backend, display=display,
            label="Funktion+Flanke" if edge else "FB+TON+Flanke", timed=True)


def block_scenario(count, backend, *, display=False):
    kinds = (("TON", "IN := {bit}, PT := T#4ms"), ("TOF", "IN := {bit}, PT := T#3ms"),
             ("TP", "IN := {bit}, PT := T#2ms"), ("CTU", "CU := {bit}, R := {reset}, PV := 3"),
             ("CTD", "CD := {bit}, LD := {reset}, PV := 4"),
             ("R_TRIG", "CLK := {bit}"), ("F_TRIG", "CLK := {bit}"))
    declarations, calls = [], []
    for i in range(count):
        kind, pattern = kinds[i % len(kinds)]
        a = 5 + i // 16
        pins = pattern.format(bit=f"S{a}.I{i % 16}", reset=f"S{a}.I{(i+1) % 16}")
        declarations.append(f"B{i} : {kind};")
        calls.append(f"B{i}({pins}); S{a}.Q{i % 16} := B{i}.Q;")
    source = "\n".join(["VAR", *declarations, "END_VAR", *calls])
    compare(range(5, 5 + (count + 15) // 16), source, count, backend, label="Standard-FBs",
            display=display, timed=True)


def pou_analog_program(count, *, pid):
    declarations, calls = [], []
    for i in range(count):
        declarations.append(f"M{i}: STD.SCALE_U16;")
        calls.append(f"M{i}(IN := S5.IW, RAW_MIN := 0, RAW_MAX := 65535, OUT_MIN := 0, OUT_MAX := 10000);")
        if pid:
            declarations.append(f"A{i}: Speicher; T{i}: TON; R{i}: STD.PID_U16;")
            calls.extend([f"A{i}(Setzen := S6.I0, Loeschen := NOT S6.I0);",
                          f"T{i}(IN := A{i}.Aktiv, PT := T#20ms);",
                          f"R{i}(EN := Weiter(Start := T{i}.Q, Sperre := NOT M{i}.VALID), PV := M{i}.VALUE, "
                          "SP := 5000, KP := 1000, KI := 500, KD := 10, TS := T#10ms, MAX := 10000);",
                          f"S{i+7}.QW := R{i}.OUT;"])
        else:
            calls.append(f"S{i+7}.QW := M{i}.VALUE; S{5+i//16}.Q{i%16} := "
                         f"Weiter(Start := M{i}.VALID, Sperre := S6.I0);")
    return range(5, 7 + count), "\n".join([_POU, *declarations, "END_VAR", *calls])


def pou_analog_scenario(count, backend, *, pid, display):
    addresses, source = pou_analog_program(count, pid=pid)
    compare(addresses, source, count, backend, display=display,
            label="FB+TON+SCALE+PID" if pid else "Funktion+SCALE", timed=True, controllers=True)


def analog_program(count, *, pid):
    declarations, calls = [], []
    for i in range(count):
        declarations.append(f"M{i}: STD.SCALE_U16;")
        calls.append(f"M{i}(IN := S5.IW, RAW_MIN := 0, RAW_MAX := 65535, OUT_MIN := 0, OUT_MAX := 10000);")
        if pid:
            declarations.append(f"R{i}: STD.PID_U16;")
            calls.append(f"R{i}(EN := S6.I0, PV := M{i}.VALUE, SP := 5000, KP := 1000, "
                         f"KI := 500, KD := 10, TS := T#10ms, MAX := 10000);")
            calls.append(f"S{i+7}.QW := R{i}.OUT;")
        else:
            calls.append(f"S{i+7}.QW := M{i}.VALUE;")
    return range(5, 7 + count), "\n".join(["VAR", *declarations, "END_VAR", *calls])


def analog_scenario(count, backend, *, pid, display):
    addresses, source = analog_program(count, pid=pid)
    compare(addresses, source, count, backend, display=display,
            label="Regelkreise" if pid else "Skalierer", timed=True, controllers=pid)


def mixed_program(count, *, pid):
    declarations, calls = [], []
    for i in range(count):
        declarations.extend((f"T{i}: TON;", f"M{i}: STD.SCALE_U16;"))
        calls.append(f"M{i}(IN := S5.IW, RAW_MIN := 0, RAW_MAX := 65535, OUT_MIN := 0, OUT_MAX := 10000);")
        calls.append(f"T{i}(IN := S6.I0 AND M{i}.VALID, PT := T#20ms);")
        if pid:
            declarations.append(f"R{i}: STD.PID_U16;")
            calls.append(f"R{i}(EN := T{i}.Q, PV := M{i}.VALUE, SP := 5000, KP := 1000, "
                         f"KI := 500, KD := 10, TS := T#10ms, MAX := 10000);")
            calls.append(f"S{i+7}.QW := R{i}.OUT;")
        else:
            calls.append(f"S{i+7}.QW := M{i}.VALUE; S{5+i//16}.Q{i%16} := T{i}.Q;")
    return range(5, 7 + count), "\n".join(["VAR", *declarations, "END_VAR", *calls])


def mixed_scenario(count, backend, *, pid, display):
    addresses, source = mixed_program(count, pid=pid)
    compare(addresses, source, count, backend, display=display,
            label="SCALE+TON+PID" if pid else "SCALE+TON", timed=True, controllers=True)


def compare(addresses, program, count, backend, *, display=False, label="Zuweisungen", timed=False,
            controllers=False):
    graph = isinstance(program, dict)
    options = {"clock_ns": lambda: 5} if graph else {}
    reference = Runtime(addresses, **options)
    accelerated = Runtime(addresses, **options)
    for core in (reference, accelerated):
        if graph:
            core.set_graph(program, symbols=[])
        else:
            core.set_program(program)
    native = accelerated.enable_rust_scan(backend)
    images = [{a: (i * (331 + a * 113) + 77 * a) & 65535 for a in addresses} for i in range(256)]
    step = 10_000_000 if controllers else 1_000_000
    if controllers:
        for i, image in enumerate(images):
            image[6] = int(i % 64 != 0)  # EN=false zum Scharfschalten, dann 63 aktive Schritte.
    for core in (reference, accelerated):
        core.set_mode("RUN")
    for i, image in enumerate(images):
        now = i * step if timed else None
        if reference.scan(image, now_ns=now) != accelerated.scan(image, now_ns=now):
            raise ValueError("Abweichende Ausgangsabbilder")
        if reference.retained_values() != accelerated.retained_values():
            raise ValueError("Abweichende Merkerabbilder")
        if reference._locals != accelerated._locals:
            raise ValueError("Abweichende interne Zustände")
        if graph and reference.state()["observation"] != accelerated.state()["observation"]:
            raise ValueError("Abweichender Stromfluss")
    rounds = max(512, 32768 // count)

    def measure(core, base):
        start = perf_counter_ns()
        for i in range(base, base + rounds):
            if timed:
                core.scan(images[i & 255], now_ns=i * step)
            else:
                core.scan(images[i & 255])
            if display:
                core.state()
        return (perf_counter_ns() - start) / rounds / 1000

    left, right = [], []
    for i in range(6):
        order = [(left, reference), (right, accelerated)]
        for times, core in order if i % 2 else reversed(order):
            times.append(measure(core, 256 + i * rounds))
        if timed and (reference._locals != accelerated._locals
                      or reference.station_words() != accelerated.station_words()):
            raise ValueError("Abweichende Bausteine nach dem Messblock")
    for core in (reference, accelerated):
        core.set_mode("STOP")
    a, b = median(left), median(right)
    label = program["language"] if graph else label
    print(f"{len(addresses):3} Stationen | {count:4} {label} | Python {a:8.2f} µs | "
          f"{'Rust' if native else 'Python':6} {b:8.2f} µs | {a/b:5.2f}×")


if __name__ == "__main__":
    print("Gemischte BOOL-Ausdrücke · Rust erzwungen")
    backend = RustScan(force=True)  # Auch den Grenzfall unterhalb der Einsatzschwelle messen.
    for count in (1, 2, 4, 8, 16, 64, 256, 1024):
        scenario(count, backend)
    print("Direkte Bitkopien · automatische Auswahl an der Schwelle")
    backend = RustScan()
    for n in (1, 2, 8, 32, 125):
        first = (32 + 3 * n + 1) // 2
        for count in (first - 1, first):
            scenario(count, backend, stations=n)
    print("BOOL-Merkerkette mit RETAIN und einer Ausgabe · automatische Auswahl")
    for slots in (1, 8, 16, 32, 128, 256):
        memory_scenario(slots, backend)
    for display in (False, True):
        print("KOP-Kontakte / FUP-Blöcke · automatische Auswahl ·", "Scan + state()" if display else "Scan")
        for language, sizes in (("KOP", (8, 32, 64, 256, 1024)), ("FUP", (8, 32, 56, 64))):
            for size in sizes:
                flow_scenario(language, size, backend, display=display)
    print("Eigene FBs mit Funktionsaufruf · automatische Auswahl")
    for count in (1, 4, 8, 16, 32, 63, 64):
        pou_scenario(count, backend)
    for display in (False, True):
        print("Eigene und Standard-FBs · 1 ms Prüfuhr · Rust erzwungen ·", "Scan + state()" if display else "Scan")
        for edge in (True, False):
            for count in (1, 2, 4, 8, 64 if edge else 21):
                pou_block_scenario(count, RustScan(force=True), edge=edge, display=display)
    for display in (False, True):
        print("Standard-FBs · 1 ms Prüfuhr ·", "Scan + state()" if display else "Scan")
        for count in (1, 4, 7, 16, 32, 64):
            block_scenario(count, backend, display=display)
    for display in (False, True):
        print("Skalierer / Skalierer mit PID (10 ms Prüfuhr) · Rust erzwungen ·",
              "Scan + state()" if display else "Scan")
        for pid in (False, True):
            for count in ((1, 3, 4, 8, 16, 32) if pid else (1, 4, 9, 10, 16, 32, 64)):
                analog_scenario(count, RustScan(force=True), pid=pid, display=display)
    for display in (False, True):
        print("Eigene und Analog-FBs · 10 ms Prüfuhr · Rust erzwungen ·", "Scan + state()" if display else "Scan")
        for pid in (False, True):
            for count in (1, 2, 4, 8, 16 if pid else 32):
                pou_analog_scenario(count, RustScan(force=True), pid=pid, display=display)
    for display in (False, True):
        print("Gemischte Standard-/Analog-FBs (10 ms Prüfuhr) · Rust erzwungen ·",
              "Scan + state()" if display else "Scan")
        for pid in (False, True):
            for count in (1, 2, 3, 4, 8, 21 if pid else 32):
                mixed_scenario(count, RustScan(force=True), pid=pid, display=display)
