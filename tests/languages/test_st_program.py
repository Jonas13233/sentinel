"""Offline-End-to-End-Vertrag für deklaratives ST im Simulator.

Alle Programme werden über öffentliche APIs übersetzt und ausgeführt; die
Zeit kommt aus expliziten Scanzeitpunkten oder einer deterministischen Uhr.
"""

import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from sentinel.projects.bench_transfer import prepare_transfer
from dp_runner import load_project as load_cli_project
from sentinel.projects.project_store import build_runtime, load_project, project_of, save_project, validate_project
from runtime import Runtime, ScanError, ValidationError, compile_bench_program


MS = 1_000_000
START = dict(name="Start", address=5, port="I", bit=0)
LAMP = dict(name="Lamp", address=5, port="Q", bit=0)


def st(declarations, body, *, retain=False):
    return f"VAR{' RETAIN' if retain else ''}\n{declarations}\nEND_VAR\n{body}"


class STProgramTest(unittest.TestCase):
    def assert_display(self, runtime, expected, *, exact=True):
        actual = runtime.state()["locals"]
        if exact:
            self.assertEqual(actual, expected)
        for name, value in expected.items():
            self.assertEqual(actual[name], value, name)
            self.assertIs(type(actual[name]), type(value), name)

    def test_mixed_program_observes_source_order_and_keeps_bool_values_in_run(self):
        source = "(* Programm mit Symbolen und lokalen Daten *)\n" + st(
            """  m : BOOL;
  Gate : BOOL := tRuE;
  Db1 : STRUCT Lampe : BOOL; Frei : BOOL := TRUE; END_STRUCT;
  Rise : R_TRIG;
  Fall : F_TRIG;
  IdleFall : F_TRIG;""",
            """S6.Q15 := db1.lampe;
Lamp := Gate AND Db1.Frei;
rise(CLK := Start AND S6.I15);
m := m XOR rise.Q;
S5.Q1 := Rise.q AND NOT (NOT Rise.Q);
S5.Q3 := fall.Q;
fall(CLK := Start);
IdleFall(CLK := S5.I1);
S5.Q2 := Fall.Q;
S5.Q4 := IdleFall.Q;
DB1.Lampe := M;
DB1.Frei := DB1.Frei AND NOT Fall.Q;
S6.Q14 := DB1.Lampe;""",
        ).replace("VAR", "vAr")
        runtime = build_runtime(dict(addresses=[5, 6], program=source, symbols=[START, LAMP]))
        initial = {"M": False, "GATE": True, "DB1.LAMPE": False, "DB1.FREI": True,
                   "RISE.Q": False, "FALL.Q": False, "IDLEFALL.Q": False}
        self.assert_display(runtime, initial)
        runtime.state()["locals"]["DB1.FREI"] = False
        self.assert_display(runtime, initial)
        runtime.set_mode("RUN")
        rows = (
            # Start, Ausgänge S5/S6, M, DB1.FREI, Rise.Q, Fall.Q
            (1, 0x03, 0x4000, True, True, True, False),
            (1, 0x01, 0xc000, True, True, False, False),
            (0, 0x05, 0xc000, True, False, False, True),
            (0, 0x08, 0xc000, True, False, False, False),
            (1, 0x02, 0x8000, False, False, True, False),
        )
        for now, (start, q5, q6, m, frei, rise, fall) in enumerate(rows):
            with self.subTest(scan=now):
                self.assertEqual(runtime.scan({5: start, 6: 0x8000}, now_ns=now), {5: q5, 6: q6})
                self.assert_display(runtime, {**initial, "M": m, "DB1.LAMPE": m, "DB1.FREI": frei,
                                              "RISE.Q": rise, "FALL.Q": fall})

    def test_simulator_tick_samples_one_clock_for_independent_ton_instances(self):
        readings = [0, 50 * MS, 100 * MS - 1, 100 * MS, 150 * MS, 151 * MS]
        clock = Mock(side_effect=readings)
        runtime = Runtime((5,), clock_ns=clock)
        runtime.set_program(st("DelayA : TON; DelayB : TON;", """
DelayA(PT := T#100ms, IN := S5.I0);
DelayB(IN := S5.I1, PT := t#100MS);
S5.Q0 := DelayA.Q;
S5.Q1 := DelayB.Q;"""))
        runtime.set_mode("RUN")
        rows = ((1, 0, 0, 0), (3, 0, 50, 0), (3, 0, 99, 49),
                (3, 1, 100, 50), (3, 3, 100, 100), (2, 2, 0, 100))
        for scan, (inputs, outputs, eta, etb) in enumerate(rows, 1):
            with self.subTest(scan=scan):
                for bit in (0, 1):
                    runtime.set_input(5, bit, bool(inputs & (1 << bit)))
                runtime.tick()
                self.assertEqual(clock.call_count, scan)
                state = runtime.state()
                self.assertEqual(state["mode"], "RUN")
                self.assertEqual(state["stations"], [dict(address=5, inputs=inputs, outputs=outputs)])
                self.assert_display(runtime, {"DELAYA.Q": bool(outputs & 1), "DELAYA.ET": eta,
                                              "DELAYB.Q": bool(outputs & 2), "DELAYB.ET": etb})

    def test_off_delay_and_non_retriggerable_pulse_at_exact_boundaries(self):
        runtime = Runtime((5,))
        runtime.set_program(st("OffDelay : TOF; Pulse : TP; ZeroPulse : TP;", """
OffDelay(IN := S5.I0, PT := T#100ms);
Pulse(PT := T#100ms, IN := S5.I1);
ZeroPulse(IN := S5.I1, PT := T#0ms);
S5.Q0 := OffDelay.Q;
S5.Q1 := Pulse.Q;
S5.Q2 := ZeroPulse.Q;"""))
        runtime.set_mode("RUN")
        rows = (
            (0, 0, 0), (10 * MS, 3, 3), (20 * MS, 0, 3),
            (50 * MS, 2, 3),  # Erneute steigende Flanke während des Pulses.
            (110 * MS - 1, 2, 3), (110 * MS, 2, 1),
            (120 * MS - 1, 2, 1), (120 * MS, 2, 0),
            (121 * MS, 0, 0), (122 * MS, 0, 0), (123 * MS, 2, 2),
        )
        elapsed = {50 * MS: {"OFFDELAY.ET": 30, "PULSE.ET": 40},
                   110 * MS: {"OFFDELAY.ET": 90, "PULSE.ET": 100},
                   122 * MS: {"PULSE.ET": 0}, 123 * MS: {"PULSE.ET": 0}}
        for now, inputs, outputs in rows:
            with self.subTest(now_ns=now):
                self.assertEqual(runtime.scan({5: inputs}, now_ns=now), {5: outputs})
                self.assert_display(runtime, {"OFFDELAY.Q": bool(outputs & 1),
                                              "PULSE.Q": bool(outputs & 2), "ZEROPULSE.Q": False,
                                              **elapsed.get(now, {})}, exact=False)

    def test_counters_publish_q_and_cv_with_priority_and_edge_memory(self):
        runtime = Runtime((5,))
        runtime.set_program(st("Up : CTU; Down : CTD;", """
Up(PV := 2, R := S5.I1, CU := S5.I0);
Down(LD := S5.I3, CD := S5.I2, PV := 2);
S5.Q0 := Up.Q;
S5.Q1 := Down.Q;"""))
        self.assert_display(runtime, {"UP.CV": 0, "DOWN.CV": 0}, exact=False)
        runtime.set_mode("RUN")
        rows = (
            # Eingänge, Ausgangswort, UP.CV, DOWN.CV
            (0, 2, 0, 0), (15, 0, 0, 2), (5, 0, 0, 2),  # R/LD mit Flanke, dann gehalten.
            (0, 0, 0, 2), (5, 0, 1, 1), (5, 0, 1, 1),
            (0, 0, 1, 1), (5, 3, 2, 0), (0, 3, 2, 0), (5, 3, 2, 0),
            (10, 0, 0, 2), (5, 0, 1, 1),  # R/LD bei niedrigem Zähleingang.
        )
        for now, (inputs, outputs, up, down) in enumerate(rows):
            with self.subTest(scan=now):
                self.assertEqual(runtime.scan({5: inputs}, now_ns=now), {5: outputs})
                self.assert_display(runtime, {"UP.Q": bool(outputs & 1), "UP.CV": up,
                                              "DOWN.Q": bool(outputs & 2), "DOWN.CV": down})

    def test_maximum_timer_literals_and_counter_presets_run(self):
        runtime = Runtime((5,))
        runtime.set_program(st("A : TON; B : TON; Low : CTU; High : CTD;", """
A(IN := TRUE, PT := T#86400s);
B(IN := TRUE, PT := T#86400000ms);
Low(CU := TRUE, R := FALSE, PV := 0);
High(PV := 65535, LD := S5.I0, CD := S5.I1);
S5.Q0 := A.Q AND B.Q;
S5.Q1 := Low.Q AND NOT High.Q;"""))
        runtime.set_mode("RUN")
        limit = 86_400_000 * MS
        for now, inputs, outputs, et, cv in (
            (0, 1, 2, 0, 65535), (limit - 1, 0, 2, 86_399_999, 65535),
            (limit, 2, 3, 86_400_000, 65534),
        ):
            with self.subTest(now_ns=now):
                self.assertEqual(runtime.scan({5: inputs}, now_ns=now), {5: outputs})
                self.assert_display(runtime, {"A.Q": now == limit, "A.ET": et,
                                              "B.Q": now == limit, "B.ET": et,
                                              "LOW.Q": True, "LOW.CV": 0,
                                              "HIGH.Q": False, "HIGH.CV": cv})

    def test_stop_scan_error_and_program_replacement_reset_locals(self):
        source = st("M : BOOL; Data : STRUCT Ready : BOOL := TRUE; END_STRUCT;\n"
                    "Edge : R_TRIG; Delay : TON; Count : CTU;", """
Edge(CLK := S5.I0);
M := M XOR Edge.Q;
Data.Ready := NOT M;
Delay(IN := M, PT := T#1ms);
Count(CU := Edge.Q, R := FALSE, PV := 2);
S5.Q0 := M;
S5.Q1 := Delay.Q;""")
        runtime = Runtime((5,))
        runtime.set_program(source)
        initial = {"M": False, "DATA.READY": True, "EDGE.Q": False,
                   "DELAY.Q": False, "DELAY.ET": 0, "COUNT.Q": False, "COUNT.CV": 0}
        changed = {**initial, "M": True, "DATA.READY": False, "EDGE.Q": True, "COUNT.CV": 1}
        settled = {**changed, "EDGE.Q": False, "DELAY.Q": True, "DELAY.ET": 1}
        self.assert_display(runtime, initial)
        runtime.set_mode("RUN")
        self.assertEqual(runtime.scan({5: 1}, now_ns=100 * MS), {5: 1})
        self.assert_display(runtime, changed)
        runtime.set_mode("RUN")  # RUN ohne STOP beginnt keinen neuen Lauf.
        self.assertEqual(runtime.scan({5: 1}, now_ns=101 * MS), {5: 3})
        self.assert_display(runtime, settled)
        runtime.set_mode("STOP")
        self.assert_display(runtime, initial)
        self.assertEqual(runtime.scan({5: 1}, now_ns=102 * MS), {5: 0})
        self.assert_display(runtime, initial)
        runtime.set_mode("RUN")
        self.assertEqual(runtime.scan({5: 1}, now_ns=0), {5: 1})
        self.assert_display(runtime, changed)
        self.assertEqual(runtime.scan({5: 1}, now_ns=MS), {5: 3})
        self.assert_display(runtime, settled)
        with self.assertRaises(ScanError):
            runtime.scan({5: 65536}, now_ns=2 * MS)
        state = runtime.state()
        self.assertEqual(state["mode"], "STOP")
        self.assertTrue(state["scan_error"])
        self.assertEqual(state["stations"], [dict(address=5, inputs=1, outputs=0)])
        self.assert_display(runtime, initial)
        runtime.set_mode("RUN")
        self.assertEqual(runtime.scan({5: 1}, now_ns=0), {5: 1})
        self.assert_display(runtime, changed)
        runtime.set_mode("STOP")
        replacement = st("M : BOOL := TRUE;", "S5.Q0 := M;")
        runtime.set_program(replacement)
        self.assertEqual(project_of(runtime), dict(addresses=[5], program=replacement))
        self.assert_display(runtime, {"M": True})
        runtime.set_program("S5.Q0 := S5.I0;")
        self.assertNotIn("locals", runtime.state())

    def test_retain_alone_and_with_either_order_of_var_sections(self):
        retained = ("vAr (* Remanenz *) rEtAiN\nMarker : BOOL := TRUE;\n"
                    "Db : STRUCT OnFlag : BOOL := TRUE; OffFlag : BOOL; END_STRUCT;\neNd_Var\n")
        volatile = st("Temp : BOOL := TRUE;", "")
        for prefix, both in ((retained, False), (retained + volatile, True), (volatile + retained, True)):
            with self.subTest(prefix=prefix):
                body = "marker := NOT marker; Db.OnFlag := marker; Db.OffFlag := NOT marker;\n"
                if both:
                    body += "Temp := marker;\n"
                runtime = Runtime((5,))
                runtime.set_program(prefix + body + "S5.Q0 := Db.OffFlag;")
                self.assertTrue(runtime.uses_locals)
                self.assertEqual(runtime.retained_values(), {"MARKER": True, "DB.ONFLAG": True,
                                                             "DB.OFFFLAG": False})
                runtime.set_mode("RUN")
                self.assertEqual(runtime.scan({5: 1}, now_ns=0), {5: 1})
                current = {"MARKER": False, "DB.ONFLAG": False, "DB.OFFFLAG": True}
                snapshot = runtime.retained_values()
                self.assertEqual(snapshot, current)
                snapshot["MARKER"] = True
                if both:
                    self.assert_display(runtime, {**current, "TEMP": False})
                runtime.set_mode("STOP")
                self.assertEqual(runtime.retained_values(), current)
                self.assert_display(runtime, {**current, **({"TEMP": True} if both else {})})
                self.assertEqual(runtime.state()["stations"], [dict(address=5, inputs=1, outputs=0)])
                runtime.set_mode("STOP")
                self.assertEqual(runtime.retained_values(), current)
                runtime.set_mode("RUN")
                self.assertEqual(runtime.scan({5: 0}, now_ns=0), {5: 0})
                self.assertEqual(runtime.retained_values(), {"MARKER": True, "DB.ONFLAG": True,
                                                             "DB.OFFFLAG": False})

    def test_failed_or_reentrantly_stopped_scan_discards_pending_retain_writes(self):
        source = st("Saved : BOOL := TRUE;", "", retain=True) + st(
            "Temp : BOOL; Edge : R_TRIG;", "Saved := NOT Saved; Temp := TRUE;\n"
            "S5.Q0 := TRUE; Edge(CLK := TRUE);")
        for reentrant in (False, True):
            with self.subTest(reentrant=reentrant):
                runtime = Runtime((5,))
                runtime.set_program(source)
                runtime.set_mode("RUN")
                self.assertEqual(runtime.scan({5: 1}, now_ns=10), {5: 1})
                self.assert_display(runtime, {"SAVED": False, "TEMP": True, "EDGE.Q": True})

                def interrupt(_kind, block_state, _pins, _now_ns):
                    if not reentrant:
                        raise ValueError("Bausteinfehler")
                    runtime.set_mode("STOP")
                    self.assertEqual(runtime.retained_values(), {"SAVED": False})
                    runtime.set_mode("RUN")
                    return block_state

                with patch("runtime.advance", side_effect=interrupt) as advance:
                    with self.assertRaisesRegex(ScanError, "STOP-Generation" if reentrant else "Bausteinfehler"):
                        runtime.scan({5: 0}, now_ns=11)
                    advance.assert_called_once()
                self.assertEqual(runtime.mode, "STOP")
                self.assertEqual(runtime.state()["stations"], [dict(address=5, inputs=1, outputs=0)])
                self.assertEqual(runtime.retained_values(), {"SAVED": False})
                self.assert_display(runtime, {"SAVED": False, "TEMP": False, "EDGE.Q": False})
                runtime.set_mode("RUN")
                self.assertEqual(runtime.scan({5: 0}, now_ns=0), {5: 1})
                self.assert_display(runtime, {"SAVED": True, "TEMP": True, "EDGE.Q": True})

    def test_restore_retained_requires_stop_and_exact_bool_image(self):
        runtime = Runtime((5,))
        self.assertEqual(runtime.retained_values(), {})
        runtime.restore_retained({})
        with self.assertRaises(ValueError):
            runtime.restore_retained({"MARKER": True})

        runtime.set_program(st("Marker : BOOL; Db : STRUCT Flag : BOOL := TRUE; END_STRUCT;", "", retain=True)
                            + st("Volatile : BOOL := TRUE;", "S5.Q0 := Marker AND NOT Db.Flag;"))
        initial = {"MARKER": False, "DB.FLAG": True}
        replacement = {"MARKER": True, "DB.FLAG": False}
        before = runtime.state()
        for invalid in (None, {}, {"MARKER": True}, {"MARKER": True, "DB.FLAG": False, "EXTRA": True},
                        {"marker": True, "DB.FLAG": False}, {"MARKER": True, "VOLATILE": False},
                        {"MARKER": True, "DB.FLAG": 0}, {"MARKER": True, "DB.FLAG": "False"}):
            with self.subTest(invalid=invalid):
                with self.assertRaises(ValueError):
                    runtime.restore_retained(invalid)
                self.assertEqual(runtime.retained_values(), initial)
                self.assertEqual(runtime.state(), before)
        supplied = replacement.copy()
        runtime.restore_retained(supplied)
        supplied["MARKER"] = False
        self.assertEqual(runtime.retained_values(), replacement)
        self.assert_display(runtime, {**replacement, "VOLATILE": True})
        self.assertEqual(runtime.state()["stations"], [dict(address=5, inputs=0, outputs=0)])
        class StopDuringRestore(dict):
            def __getitem__(self, key):
                runtime.set_mode("STOP")
                return super().__getitem__(key)

        with self.assertRaisesRegex(ValueError, "Laufzeitzustand hat sich"):
            runtime.restore_retained(StopDuringRestore(initial))
        self.assertEqual(runtime.retained_values(), replacement)
        runtime.set_mode("RUN")
        with self.assertRaises(ValueError):
            runtime.restore_retained(initial)
        self.assertEqual(runtime.retained_values(), replacement)
        self.assertEqual(runtime.scan({5: 0}, now_ns=0), {5: 1})

    def test_retain_preserved_only_when_reinstalling_the_identical_project(self):
        runtime = Runtime((5,))
        source = st("M : BOOL := TRUE;", "S5.Q0 := M AND Start;", retain=True)
        runtime.set_program(source, symbols=[START])
        runtime.restore_retained({"M": False})
        runtime.set_program(source)
        self.assertEqual(runtime.retained_values(), {"M": False})
        runtime.set_program(source, symbols=[dict(START)])
        self.assertEqual(runtime.retained_values(), {"M": False})
        before = runtime.state()
        with self.assertRaises(ValidationError):
            runtime.set_program(source, symbols=[])
        self.assertEqual(runtime.state(), before)
        self.assertEqual(runtime.retained_values(), {"M": False})
        runtime.set_program(source, symbols=[dict(START, bit=1)])
        self.assertEqual(runtime.retained_values(), {"M": True})
        runtime.restore_retained({"M": False})
        runtime.set_program(source + "\n(* Geänderter Projekttext *)")
        self.assertEqual(runtime.retained_values(), {"M": True})
        runtime.set_program("S5.Q0 := Start;")
        self.assertEqual(runtime.retained_values(), {})
        self.assertFalse(runtime.uses_locals)
        self.assertNotIn("locals", runtime.state())

    def test_retain_preserved_across_direct_line_ending_changes(self):
        runtime = Runtime((5,))
        lf = st("M : BOOL := TRUE;", "S5.Q0 := M;", retain=True)
        crlf = lf.replace("\n", "\r\n")
        cr = lf.replace("\n", "\r")
        runtime.set_program(lf)
        runtime.restore_retained({"M": False})

        for previous, source in ((lf, crlf), (crlf, lf), (lf, cr), (cr, lf)):
            with self.subTest(previous=previous, source=source):
                with self.assertRaises(ScanError):
                    runtime.scan({5: 0}, now_ns=-1)
                before = runtime.state()
                self.assertEqual(before.pop("program"), previous)
                self.assertIn("scan_error", before)
                del before["scan_error"]
                runtime.set_program(source)
                self.assertEqual(runtime.state(), {**before, "program": source})
                self.assertEqual(runtime.retained_values(), {"M": False})

        changed = crlf.replace("S5.Q0 := M;", "S5.Q0 := NOT M;")
        runtime.set_program(changed)
        self.assertEqual(runtime.state()["program"], changed)
        self.assertEqual(runtime.retained_values(), {"M": True})
        runtime.set_mode("RUN")
        self.assertEqual(runtime.scan({5: 0}, now_ns=0), {5: 0})

    def test_line_ending_equivalence_does_not_bypass_raw_program_length_limit(self):
        runtime = Runtime((5,))
        lf = st("M : BOOL := TRUE;", "S5.Q0 := M;", retain=True).ljust(65536)
        runtime.set_program(lf)
        runtime.restore_retained({"M": False})
        before = runtime.state()
        with self.assertRaisesRegex(ValidationError, "Programm zu lang") as error:
            runtime.set_program(lf.replace("\n", "\r\n"))
        self.assertEqual(error.exception.diagnostic["field"], "program")
        self.assertEqual(runtime.state(), before)
        self.assertEqual(runtime.retained_values(), {"M": False})

    def test_roundtrip_persists_program_and_symbols_but_not_runtime_state(self):
        source = st("M : BOOL;", "", retain=True) + st(
            "Delay : TON;", "M := M OR Start;\nDelay(IN := M, PT := T#10ms); Lamp := Delay.Q;")
        project = dict(addresses=[5], program=source, symbols=[START, LAMP])
        validate_project(project)
        runtime = build_runtime(project)
        runtime.set_mode("RUN")
        runtime.scan({5: 1}, now_ns=0)
        self.assertEqual(runtime.scan({5: 0}, now_ns=10 * MS), {5: 1})
        self.assert_display(runtime, {"M": True, "DELAY.Q": True, "DELAY.ET": 10})
        self.assertEqual(runtime.retained_values(), {"M": True})
        self.assertEqual(project_of(runtime), project)
        with tempfile.TemporaryDirectory() as dirname:
            path = Path(dirname) / "project.json"
            save_project(path, runtime)
            self.assertEqual(json.loads(path.read_text(encoding="utf-8")), {"version": 2, **project})
            loaded = load_project(path)
        self.assertEqual(project_of(loaded), project)
        self.assertEqual(loaded.retained_values(), {"M": False})
        state = loaded.state()
        self.assertEqual(state["mode"], "STOP")
        self.assertEqual(state["stations"], [dict(address=5, inputs=0, outputs=0)])
        self.assert_display(loaded, {"M": False, "DELAY.Q": False, "DELAY.ET": 0})
        loaded.set_mode("RUN")
        self.assertEqual(loaded.scan({5: 0}, now_ns=10 * MS), {5: 0})
        self.assert_display(loaded, {"M": False, "DELAY.Q": False, "DELAY.ET": 0})

    def test_invalid_declarations_calls_and_references_are_atomic(self):
        runtime = Runtime((5,))
        runtime.set_program(st("Keep : BOOL := TRUE;", "S5.Q0 := Keep;"), symbols=[START])
        before = runtime.state()
        cases = {
            "keine impliziten Deklarationen": "(* VAR M : BOOL; END_VAR *) M := TRUE;",
            "kein impliziter FB": "TON(IN := TRUE, PT := T#1s);",
            "kein VAR nach Anweisung": "S5.Q0 := FALSE;\n" + st("M : BOOL;", "M := TRUE;"),
            "kein END_VAR": "VAR M : BOOL;\nS5.Q0 := M;",
            "keine Namensliste": st("M, N : BOOL;", "S5.Q0 := M;"),
            "Initialwert ist BOOL-Literal": st("M : BOOL := S5.I0;", "S5.Q0 := M;"),
            "kein RETAIN innerhalb einer Deklaration": st("M : RETAIN BOOL;", "S5.Q0 := M;"),
            "flacher STRUCT": st("D : STRUCT X : STRUCT Y : BOOL; END_STRUCT; END_STRUCT;", ""),
            "ASCII-Name": st("Übung : BOOL;", ""),
            "reserviertes Wort": st("eNd_If : BOOL;", ""),
            "reservierter Stationsname": st("s0005 : BOOL;", ""),
            "Symbolkollision": st("sTaRt : BOOL;", ""),
            "doppelte Deklaration": st("M : BOOL; m : TON;", "m(IN := TRUE, PT := T#1s);"),
            "doppeltes Feld": st("D : STRUCT X : BOOL; x : BOOL; END_STRUCT;", ""),
            "unbekanntes Feld": st("D : STRUCT X : BOOL; END_STRUCT;", "S5.Q0 := D.Y;"),
            "Q nicht schreibbar": st("F : R_TRIG;", "F(CLK := TRUE); F.Q := FALSE;"),
            "ET nicht als BOOL lesbar": st("T1 : TON;", "T1(IN := TRUE, PT := T#1s); S5.Q0 := T1.ET;"),
            "CV nicht als BOOL lesbar": st("C1 : CTU;", "C1(CU := TRUE, R := FALSE, PV := 1); S5.Q0 := C1.CV;"),
            "kein positionsbasierter Pin": st("F : F_TRIG;", "F(TRUE);"),
            "unbekannter Pin": st("F : F_TRIG;", "F(CLK := TRUE, D := TRUE);"),
            "doppelter Pin": st("F : R_TRIG;", "F(CLK := TRUE, clk := FALSE);"),
            "fehlender PT-Pin": st("T1 : TON;", "T1(IN := TRUE);"),
            "fehlender R-Pin": st("C1 : CTU;", "C1(CU := TRUE, PV := 1);"),
            "fehlender CLK-Pin": st("F : R_TRIG;", "F();"),
            "zweiter Aufruf": st("F : F_TRIG;", "F(CLK := TRUE); f(CLK := FALSE);"),
            "Eingang bleibt nur lesbar": st("M : BOOL;", "S5.I0 := M;"),
            "Ausgang bleibt nur schreibbar": st("M : BOOL;", "M := S5.Q0;"),
        }
        for duration in ("T#86400001ms", "T#86401s", "T#-1ms", "T#0.5s", "T#1m", "100"):
            cases[f"PT={duration}"] = st("T1 : TON;", f"T1(IN := TRUE, PT := {duration});")
        for preset in ("-1", "65536", "TRUE", "S5.I0"):
            cases[f"PV={preset}"] = st("C1 : CTD;", f"C1(CD := FALSE, PV := {preset}, LD := TRUE);")
        for case, source in cases.items():
            with self.subTest(case=case):
                with self.assertRaises(ValidationError) as error:
                    runtime.set_program(source)
                self.assertEqual(error.exception.diagnostic["field"], "program")
                self.assertEqual(runtime.state(), before)

    def test_diagnostics_point_into_original_source_including_pins_and_io(self):
        cases = (
            ("VAR\n  M, N : BOOL;\nEND_VAR\nS5.Q0 := TRUE;", 2, 4),
            ("(* Kopf *)\r\nVAR\r  M : BOOL;\rEND_VAR\r\n  (*🚦*) S6.Q16 := M;", 5, 12),
            ("VAR\n  T1 : TON;\nEND_VAR\n  T1(IN := NOT ;, PT := T#1s);", 4, 16),
            ("VAR\n  M : BOOL;\nEND_VAR\n  S6.Q0 := M AND ;", 4, 18),
        )
        for source, line, column in cases:
            with self.subTest(source=source):
                with self.assertRaises(ValidationError) as error:
                    build_runtime(dict(addresses=[5, 6], program=source))
                diagnostic = error.exception.diagnostic
                self.assertEqual((diagnostic["field"], diagnostic["line"], diagnostic["column"]),
                                 ("program", line, column))

    def test_empty_var_section_is_rejected_at_end_var(self):
        cases = (
            ("VAR END_VAR", 1, 5),
            ("VAR\n  (* Keine Deklaration *)\n  eNd_Var\nS5.Q0 := TRUE;", 3, 3),
        )
        for source, line, column in cases:
            with self.subTest(source=source):
                with self.assertRaises(ValidationError) as error:
                    Runtime((5,)).set_program(source)
                diagnostic = error.exception.diagnostic
                self.assertEqual((diagnostic["field"], diagnostic["line"], diagnostic["column"]),
                                 ("program", line, column))
                self.assertIn("mindestens eine Deklaration", diagnostic["message"])

    def test_local_identifier_length_limit_applies_to_each_name_part(self):
        flag, data, edge = "m" * 64, "d" * 64, "e" * 64
        fields = [f"f{i:063d}" for i in range(255)]
        last_field = f"{data}.{fields[-1]}"
        declarations = "\n".join([
            f"{flag} : BOOL;", f"{data} : STRUCT", *(f"{field} : BOOL;" for field in fields),
            "END_STRUCT;", f"{edge} : R_TRIG;",
        ])
        runtime = Runtime((5,))
        runtime.set_program(st(declarations, f"{edge}(CLK := TRUE); {flag} := {edge}.Q;"
                                              f"{last_field} := {flag}; S5.Q0 := {last_field};"))
        runtime.set_mode("RUN")
        self.assertEqual(runtime.scan({5: 0}, now_ns=0), {5: 1})
        self.assertEqual(len(runtime.state()["locals"]), 257)
        self.assert_display(runtime, {flag.upper(): True, last_field.upper(): True,
                                      f"{edge.upper()}.Q": True}, exact=False)

        cases = (
            (f"  {flag}x : BOOL;", 2),
            (f"  {data}x : STRUCT F0 : BOOL; END_STRUCT;", 2),
            (f"{data} : STRUCT\n  {fields[-1]}x : BOOL;\nEND_STRUCT;", 3),
            (f"  {edge}x : R_TRIG;", 2),
        )
        runtime.set_mode("STOP")
        for declarations, line in cases:
            with self.subTest(declarations=declarations):
                with self.assertRaises(ValidationError) as error:
                    runtime.set_program(st(declarations, ""))
                diagnostic = error.exception.diagnostic
                self.assertEqual((diagnostic["field"], diagnostic["line"], diagnostic["column"]),
                                 ("program", line, 3))
                self.assertIn("höchstens 64 ASCII-Zeichen", diagnostic["message"])

    def test_bool_slot_and_instance_limits_are_independent(self):
        def program(fields, instances):
            declarations = [f"M{i} : BOOL;" for i in range(128)]
            declarations.extend(("Data : STRUCT", *(f"F{i} : BOOL;" for i in range(fields)), "END_STRUCT;"))
            declarations.extend(f"Edge{i} : R_TRIG;" for i in range(instances))
            calls = [f"Edge{i}(CLK := {'TRUE' if i == 63 else 'FALSE'});" for i in range(instances)]
            return st("\n".join(declarations), "\n".join([
                *calls, "M127 := Edge63.Q; Data.F127 := M127; S5.Q0 := Data.F127;",
            ]))

        runtime = Runtime((5,))
        runtime.set_program(program(128, 64))
        before = runtime.state()
        for fields, instances in ((129, 64), (128, 65)):
            with self.subTest(bool_slots=128 + fields, instances=instances):
                with self.assertRaises(ValidationError):
                    runtime.set_program(program(fields, instances))
                self.assertEqual(runtime.state(), before)
        runtime.set_mode("RUN")
        self.assertEqual(runtime.scan({5: 0}, now_ns=0), {5: 1})
        self.assertEqual(len(runtime.state()["locals"]), 256 + 64)
        self.assert_display(runtime, {"M127": True, "DATA.F127": True, "EDGE63.Q": True,
                                      "EDGE0.Q": False}, exact=False)

    def test_retain_sections_share_names_and_slot_budget_and_fail_atomically(self):
        runtime = Runtime((5,))
        regular = st("\n".join(f"M{i} : BOOL;" for i in range(255)), "")
        kept = st("Data : STRUCT Flag : BOOL; END_STRUCT;", "", retain=True)
        runtime.set_program(regular + kept, symbols=[START])
        runtime.restore_retained({"DATA.FLAG": True})
        before = runtime.state()
        self.assertEqual(len(before["locals"]), 256)
        cases = {
            "gemeinsames BOOL-Budget": (regular + st("Data : STRUCT Flag : BOOL; Other : BOOL; END_STRUCT;",
                                                    "", retain=True), "256 BOOL-Speicherplätze"),
            "doppelter Name": (kept + st("dAtA : BOOL;", ""), "bereits deklariert"),
            "doppeltes VAR": (regular + kept + st("Temp : BOOL;", ""), "Abschnitt VAR ist bereits"),
            "doppeltes VAR RETAIN": (kept + regular + st("Other : BOOL;", "", retain=True),
                                     "Abschnitt VAR RETAIN ist bereits"),
            "leeres VAR RETAIN": (regular + st("", "", retain=True), "mindestens eine Deklaration"),
            "Symbolkollision": (regular + st("start : BOOL;", "", retain=True), "E/A-Symbol"),
            "reservierter RETAIN-Name": (st("s0005 : BOOL;", "", retain=True), "reserviert"),
            "zu langer RETAIN-Name": (st("M" * 65 + " : BOOL;", "", retain=True), "64 ASCII-Zeichen"),
            "RETAIN nur für ganze Struktur": (st("D : STRUCT RETAIN Flag : BOOL; END_STRUCT;", "", retain=True),
                                              "reserviert"),
            "kein VAR RETAIN nach Anweisung": ("S5.Q0 := TRUE;\n" + kept, "Station im Format"),
        }
        for kind in ("TON", "TOF", "TP", "CTU", "CTD", "R_TRIG", "F_TRIG"):
            cases[kind] = (st(f"Fb : {kind};", "", retain=True), "Nur BOOL und flache BOOL-STRUCTs")
        for case, (source, message) in cases.items():
            with self.subTest(case=case):
                with self.assertRaisesRegex(ValidationError, message) as error:
                    runtime.set_program(source)
                self.assertEqual(error.exception.diagnostic["field"], "program")
                self.assertEqual(runtime.state(), before)
                self.assertEqual(runtime.retained_values(), {"DATA.FLAG": True})

    def test_existing_source_and_expression_limits_also_apply_in_var_mode(self):
        def source(expression):
            return st("M : BOOL;", "", retain=True) + st("E : R_TRIG;", f"E(CLK := {expression}); S5.Q0 := E.Q;")

        flat = "NOT " + " XOR ".join(["FALSE"] * 128)
        nested = "(" * 32 + "TRUE" + ")" * 32
        for valid, invalid in ((source(flat), source("NOT " + flat)),
                               (source(nested), source(f"({nested})")),
                               (source("TRUE").ljust(65536), source("TRUE").ljust(65537))):
            with self.subTest(lengths=(len(valid), len(invalid))):
                runtime = Runtime((5,))
                runtime.set_program(valid)
                with self.assertRaises(ValidationError):
                    runtime.set_program(invalid)
                runtime.set_mode("RUN")
                self.assertEqual(runtime.scan({5: 0}, now_ns=0), {5: 1})

    def test_old_v2_aliases_can_still_use_all_standard_fb_names(self):
        names = ("TON", "TOF", "TP", "CTU", "CTD", "F_TRIG", "R_TRIG")
        source = "(* VAR ist nur ein Kommentar *)\n" + "\n".join(
            f"{name.lower()} := S5.I{bit};" if bit % 2 else f"S5.Q{bit} := {name.lower()};"
            for bit, name in enumerate(names))
        project = dict(addresses=[5], program=source, symbols=[
            dict(name=name, address=5, port="Q" if bit % 2 else "I", bit=bit)
            for bit, name in enumerate(names)
        ])
        runtime = build_runtime(project)
        runtime.set_mode("RUN")
        for now, inputs in enumerate((0, 0x55, 0x2a, 0x7f)):
            with self.subTest(inputs=inputs):
                self.assertEqual(runtime.scan({5: inputs}, now_ns=now), {5: inputs})
                self.assertNotIn("locals", runtime.state())

    def test_old_v2_aliases_are_not_subject_to_local_name_length_limit(self):
        input_name, output_name = "Input" * 13, "Output" * 20
        assignment = f"{output_name.lower()} := {input_name.lower()};"
        symbols = [dict(START, name=input_name), dict(LAMP, name=output_name)]
        for source in (assignment, st("M : BOOL;", assignment)):
            with self.subTest(source=source):
                runtime = build_runtime(dict(addresses=[5], program=source, symbols=symbols))
                runtime.set_mode("RUN")
                self.assertEqual(runtime.scan({5: 1}, now_ns=0), {5: 1})

    def test_bench_cli_and_transfer_do_not_inherit_the_simulator_var_profile(self):
        bench_source = "S2.Q0 := S3.I0;"
        wired = compile_bench_program(bench_source)
        self.assertIs(wired(0), False)
        self.assertIs(wired(1), True)
        with self.assertRaises(ValueError):
            compile_bench_program(st("M : BOOL;", bench_source))
        with self.assertRaises(ValueError):
            compile_bench_program("(* Kopf *)\n" + st("E : R_TRIG;", "E(CLK := S3.I0); S2.Q0 := E.Q;"))
        with self.assertRaises(ValueError):
            compile_bench_program(st("M : BOOL;", bench_source, retain=True))

        plain = dict(addresses=[5], program="S5.Q0 := S5.I0;")
        mapping = {"S5.I0": "S3.I0", "S5.Q0": "S2.Q0"}
        self.assertEqual(prepare_transfer(plain, mapping)["program"], bench_source)
        with tempfile.TemporaryDirectory() as dirname:
            path = Path(dirname) / "project.json"
            path.write_text(json.dumps({"version": 1, **plain}), encoding="utf-8")
            self.assertEqual(load_cli_project(path)[0], (5,))
            for source in (st("M : BOOL;", plain["program"]),
                           "(* Kopf *)\n" + st("E : R_TRIG;", "E(CLK := S5.I0); S5.Q0 := E.Q;"),
                           st("M : BOOL;", plain["program"], retain=True)):
                with self.subTest(source=source):
                    extended = {**plain, "program": source}
                    validate_project(extended)  # Das Simulatorprojekt bleibt gültig.
                    path.write_text(json.dumps({"version": 1, **extended}), encoding="utf-8")
                    with self.assertRaises(ValueError):
                        load_cli_project(path)
                    with self.assertRaisesRegex(ValidationError, "bei der Übertragung nicht erlaubt"):
                        prepare_transfer(extended, mapping)


if __name__ == "__main__":
    unittest.main()
