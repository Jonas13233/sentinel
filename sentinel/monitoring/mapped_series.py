"""Original-V2-ST auf einzeln gelieferten Mischbildern. Kein Transport, keine eigene Uhr."""

from typing import NamedTuple

from dp_profile import _plan
from mapped_cycle import prepare_project
from runtime import ScanError


class MappedSample(NamedTuple):
    start_ns: int
    stations: tuple  # (Adresse, Eingangswort, berechnetes Sollwort oder None) in Planreihenfolge


class MappedCycle:
    """Einmaliger synchroner Aufrufkontext; keine Zwischenwerte oder Busbefehle."""

    def __init__(self, source, mapping, *, master, stations, rounds, rust_backend=None, rust_io=False):
        if type(rounds) is not int or not 1 <= rounds <= 256:
            raise ValueError("1 bis 256 E/A-Runden erforderlich.")
        if type(rust_io) is not bool:
            raise ValueError("Rust-E/A ausdrücklich ein- oder ausschalten.")
        plan = _plan(master, stations)
        project = prepare_project(source, mapping)
        if plan != project.plan:
            raise ValueError("Stationsplan stimmt nicht mit der E/A-Zuordnung überein.")
        self._project = project
        self._rounds = rounds
        self._samples = []
        self._last = None
        self._state = "ready"
        self._stop_attempted = False
        self._scan = project.bind(rust_backend)
        self._calculate = (self._scan.prepare_native if rust_io else self._scan.prepare)()[1]

    def __enter__(self):
        if self._state != "ready":
            self.stop()
            raise ValueError("E/A-Adapter nur einmal verwenden.")
        self._state = "open"
        return self

    def __exit__(self, exc_type, exc, tb):
        if exc_type is not None or self._state == "discarded":
            self.stop()
            return
        try:
            if self._state != "complete" or len(self._samples) != self._rounds:
                raise ScanError("E/A-Folge nicht vollständig.")
            self._confirm_stop()
            if self._state != "complete":
                raise ScanError("E/A-Abschluss abgebrochen.")
            self._state = "finished"
        except BaseException:
            self.stop()
            raise

    def _reset(self):
        project = self._project
        core = project.core
        generation = core.stop_generation
        return (type(generation) is int and generation > 0
                and core.confirms_stop(project.incoming.addresses, generation - 1) is True
                and project.guard(core, reset=True) is True)

    def stop(self):
        """Abbrechen. Auch das letzte Bild vor regulärem Kontextende ist vorläufig."""
        if self._state in ("discarded", "finished"):
            return
        self._discard()

    def _discard(self):
        self._state = "discarded"
        self._samples.clear()
        self._last = None
        try:
            if not self._stop_attempted and not self._reset():
                self._stop_attempted = True
                self._scan.stop()
        finally:
            # Nur der ursprünglich gebundene Kern darf zurückgesetzt werden.
            # Eine Wiederholung zur Bereinigung kann kein Ergebnis freigeben.
            if not self._reset():
                self._project.core.set_mode("STOP")
                if not self._reset():
                    raise ScanError("Kern-STOP nach E/A-Abbruch nicht bestätigt.")

    def _confirm(self):
        scan = self._scan
        scan.current()
        if self._last is None:
            if scan.ready_at_zero() is not True:
                raise ScanError("Kein frischer E/A-Kern.")
        else:
            inputs, outputs, _ = self._last
            if scan.confirms_round(inputs, outputs, scans=len(self._samples),
                                   now_ns=self._samples[-1].start_ns) is not True:
                raise ScanError("E/A-Runde nicht bestätigt.")
        if self._state != "feeding":
            raise ScanError("E/A-Folge abgebrochen.")

    def _confirm_stop(self):
        scan = self._scan
        scan.current()
        if self._last is None:
            raise ScanError("E/A-Abschluss abgebrochen.")
        inputs, _, logical = self._last
        if (scan.stopped_at_zero(0, inputs=inputs, scans=self._rounds) is not True
                or self._project.core.confirms_stop(self._project.incoming.addresses, 0,
                                                    inputs=logical, scans=self._rounds) is not True):
            raise ScanError("E/A-Abschlussbild oder Kern-STOP nicht bestätigt.")

    def feed(self, image, *, number, now_ns):
        """Vollständige Stationsbytes an genau einem vorgegebenen Startzeitpunkt."""
        if self._state != "open":
            self.stop()
            raise ScanError("Keine offene E/A-Runde.")
        try:
            self._state = "feeding"
            index = len(self._samples)
            if type(number) is not int or number != index + 1 or number > self._rounds:
                raise ValueError(f"E/A-Runde {index + 1} erwartet.")
            if type(now_ns) is not int or not 0 <= now_ns < 1 << 64:
                raise ValueError("Ungültige E/A-Startzeit.")
            if index and (not 0 <= now_ns - self._samples[-1].start_ns < 300_000_000
                          or now_ns - self._samples[0].start_ns >= 10_000_000_000):
                raise ValueError("E/A-Startabstand oder Gesamtdauer unzulässig.")
            if type(image) is not dict:
                raise ValueError("Vollständiges E/A-Bild erforderlich.")
            replies = image.copy()
            plan = self._project.plan
            inputs = plan.words(replies.copy())
            self._confirm()
            outputs = self._calculate(replies, now_ns=now_ns, check_projection=self._confirm)
            if self._state != "feeding":
                raise ScanError("STOP während der E/A-Runde.")
            self._last = inputs, outputs.copy(), self._scan.source_i.copy()
            rows = tuple((a, inputs[a], outputs.get(a)) for a in plan.addresses)
            self._samples.append(MappedSample(now_ns, rows))
            self._confirm()
            if number == self._rounds:
                self._stop_attempted = True
                self._scan.stop()
                self._confirm_stop()
                if self._state != "feeding":
                    raise ScanError("E/A-Abschluss abgebrochen.")
                self._state = "complete"
            else:
                self._state = "open"
        except BaseException:
            self.stop()
            raise

    def result(self):
        """Nur die vollständig bestätigte Folge nach regulärem Verlassen des Kontexts."""
        if self._state != "finished":
            raise ValueError("Keine abgeschlossene E/A-Folge.")
        return tuple(self._samples)
