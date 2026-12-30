"""Grafik und handgeschriebenes ST beim Wiederanlauf desselben Speicherkerns."""

from contextlib import ExitStack
from pathlib import Path
import unittest
from unittest.mock import patch

from runtime import Runtime
from sentinel.native.rust_scan import LIBRARY, RustScan
from sentinel.projects.project_store import decode_project


EXAMPLES = Path(__file__).resolve().parents[2] / "examples"
REFERENCES = {
    "KOP": (
        "kontaktplan.json",
        "S5.Q0 := S5.I0 AND (S5.I1 OR S5.I2) AND NOT S5.I3;",
    ),
    "FUP": (
        "funktionsplan.json",
        "S5.Q0 := (S5.I0 AND S5.I1) OR (NOT S5.I0 AND S5.I2);",
    ),
    "SFC": (
        "schrittkette.json",
        """
        VAR
            STEP_START : BOOL := TRUE;
            STEP_LEFT : BOOL := FALSE;
            STEP_RIGHT : BOOL := FALSE;
            STEP_END : BOOL := FALSE;
            OLD_START : BOOL := FALSE;
            OLD_LEFT : BOOL := FALSE;
            OLD_RIGHT : BOOL := FALSE;
            OLD_END : BOOL := FALSE;
        END_VAR
        OLD_START := STEP_START;
        OLD_LEFT := STEP_LEFT;
        OLD_RIGHT := STEP_RIGHT;
        OLD_END := STEP_END;

        (* Aktionen und alle Transitionen beziehen sich auf das alte Schrittbild. *)
        S5.Q0 := OLD_LEFT;
        S5.Q1 := OLD_RIGHT;
        S5.Q2 := OLD_END;

        STEP_START := OLD_END AND S5.I2;
        STEP_LEFT := (OLD_START AND S5.I0) OR (OLD_LEFT AND NOT S5.I1);
        STEP_RIGHT := (OLD_START AND NOT S5.I0) OR (OLD_RIGHT AND NOT S5.I1);
        STEP_END := ((OLD_LEFT OR OLD_RIGHT) AND S5.I1) OR (OLD_END AND NOT S5.I2);
        """,
    ),
}

# Handabgelesene Sollbilder, weder aus den Grafikplänen noch aus ST berechnet.
# Ereignis, Modus danach, gehaltenes IW, QW je Sprache, SFC (nächster, ausgeführter).
ROWS = (
    ("geladen", "STOP", 0, (0, 0, 0), (1, None)),
    ("RUN",     "RUN",  0, (0, 0, 0), (1, None)),
    ("scan",    "RUN",  3, (1, 1, 0), (2, 1)),
    ("scan",    "RUN",  3, (1, 1, 1), (4, 2)),
    ("scan",    "RUN",  3, (1, 1, 4), (4, 4)),
    ("RUN",     "RUN",  3, (1, 1, 4), (4, 4)),
    ("scan",    "RUN",  3, (1, 1, 4), (4, 4)),
    ("STOP",    "STOP", 3, (0, 0, 0), (1, None)),
    ("scan",    "STOP", 6, (0, 0, 0), (1, None)),
    ("RUN",     "RUN",  6, (0, 0, 0), (1, None)),
    ("scan",    "RUN",  6, (0, 1, 0), (3, 1)),
    ("scan",    "RUN",  6, (0, 1, 2), (4, 3)),
    ("scan",    "RUN",  6, (0, 1, 4), (1, 4)),
    ("scan",    "RUN",  5, (1, 0, 0), (2, 1)),
    ("scan",    "RUN",  4, (0, 1, 1), (2, 2)),
)


class GraphRestart(unittest.TestCase):
    def drive(self, column, language, *, native):
        filename, program = REFERENCES[language]
        graph = decode_project((EXAMPLES / filename).read_bytes())
        reference = Runtime(addresses=(5,))
        reference.set_program(program)
        cores = (("Grafik", graph), ("ST", reference))

        if native:
            backend = RustScan(force=True)
            for kind, core in cores:
                self.assertIs(core.enable_rust_scan(backend), True, kind)
        self.assertIs(graph.sfc_table_bound, native and language == "SFC")
        for kind, core in cores:
            self.assertIs(core.native_scan_bound, native, kind)
        guards = (graph.volatile_project_guard(language), reference.volatile_st_guard())

        with ExitStack() as stack:
            if native:
                # Erst nach der Bindung: SFC validiert seine Rust-Tabelle in STOP
                # mit Python, darf die Scans danach aber nicht an Python delegieren.
                graph_scan = f"scan_{language.lower()}"
                st_scan = "_scan_locals" if language == "SFC" else "_scan_stateless"
                for fallback in (graph_scan, st_scan):
                    stack.enter_context(patch(f"runtime.{fallback}", side_effect=AssertionError(fallback)))

            for row, (event, mode, iw, outputs, position) in enumerate(ROWS):
                qw = outputs[column]
                for (kind, core), guard in zip(cores, guards):
                    with self.subTest(row=row, event=event, iw=iw, implementation=kind):
                        if event in ("RUN", "STOP"):
                            core.set_mode(event)
                        elif event == "scan":
                            self.assertEqual(core.scan({5: iw}, now_ns=row * 20_000_000), {5: qw})
                        self.assertEqual(core.mode, mode)
                        self.assertEqual(core.station_words(), ((5, iw, qw),))
                        self.assertTrue(guard(core))
                        if language == "SFC":
                            if kind == "Grafik":
                                self.assertEqual(core.sfc_position(), position)
                            else:
                                self.assert_st_position(core, *position)

    def assert_st_position(self, core, next_step, executed):
        markers = core.state()["locals"]
        for step, name in enumerate(("START", "LEFT", "RIGHT", "END"), 1):
            self.assertIs(markers[f"STEP_{name}"], step == next_step)
            self.assertIs(markers[f"OLD_{name}"], step == executed)

    def test_python_restart(self):
        for column, language in enumerate(("KOP", "FUP", "SFC")):
            with self.subTest(language=language):
                self.drive(column, language, native=False)

    @unittest.skipUnless(LIBRARY.is_file(), "Rust-Bibliothek fehlt")
    def test_rust_restart(self):
        for column, language in enumerate(("KOP", "FUP", "SFC")):
            with self.subTest(language=language):
                self.drive(column, language, native=True)
