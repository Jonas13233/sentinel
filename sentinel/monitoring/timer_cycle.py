"""Einzelbilder für eine direkte Timerstrecke. Keine Zeitquelle und kein Buszugriff."""

from dp_profile import _plan
from profile_map import _bound_mapping
from runtime import ScanError
from sentinel.monitoring.ton_replay import _TimerRun, _circuit, _load, _reset


class TimerCycle:
    """Einmaliger synchroner Speicheradapter für genau einen Aufrufer.

    Erst nach dem letzten STOP und regulärem Kontextende ist result lesbar.
    Ein vorzeitiges stop verwirft alle Werte und verhindert einen Neustart.
    """

    def __init__(self, source, mapping, *, kind, master, stations, rounds, rust_backend=None):
        if type(rounds) is not int or not 1 <= rounds <= 256:
            raise ValueError("1 bis 256 Timerrunden erforderlich.")
        if type(kind) is not str or kind not in ("TON", "TOF", "TP"):
            raise ValueError("TON, TOF oder TP erforderlich.")
        doc, plan = _bound_mapping(source, mapping, kind)
        if _plan(master, stations) != plan:
            raise ValueError("Stationsplan stimmt nicht mit der Timer-Zuordnung überein.")
        core = _load(source, kind)
        self._run = _TimerRun(core, _circuit(core, doc, plan, kind), rust_backend)
        self._plan = plan
        self._rounds = rounds
        self._samples = []
        self._state = "ready"

    def __enter__(self):
        if self._state != "ready":
            self.stop()
            raise ValueError("Timeradapter nur einmal verwenden.")
        self._state = "open"
        return self

    def __exit__(self, exc_type, exc, tb):
        if exc_type is not None or self._state == "discarded":
            self.stop()
            return
        try:
            if self._state != "complete" or len(self._samples) != self._rounds:
                raise ScanError("Timerfolge nicht vollständig.")
            self._run.confirm_stop(self._rounds)
            if self._state != "complete":
                raise ScanError("Timerabschluss abgebrochen.")
            self._state = "finished"
        except BaseException:
            self.stop()
            raise

    def stop(self):
        """Abbrechen, auch nach dem letzten Bild vor Verlassen des Kontexts."""
        if self._state in ("discarded", "finished"):
            return
        self._discard()

    def _discard(self):
        run = self._run
        try:
            self._state = "discarded"
            self._samples.clear()
            # Auch unmittelbar vor RUN die STOP-Generation erhöhen: eine
            # bereits begonnene Freigabe mit Generation 0 wird damit ungültig.
            if not run.stop_attempts:
                run.stop()
        finally:
            # Auch bei Unterbrechung vor dem Rücksetzen bzw. beschädigtem
            # Abschlusszustand nur einen noch offenen Reset nachholen.
            self._state = "discarded"
            if run.stop_attempts < 2 and not _reset(run.core, run.circuit.name):
                run.reset_once()
                if not _reset(run.core, run.circuit.name):
                    raise ScanError("Timer-STOP nach Abbruch nicht bestätigt.")

    def _contact(self, image):
        # Auch die nicht zugeordneten Antworten müssen vollständig sein.
        if (type(image) is not dict or len(image) != len(self._plan.stations)
                or any(type(a) is not int for a in image)):
            raise ValueError("Eine eindeutige Eingangsantwort pro Station erforderlich.")
        for address, layout in self._plan.stations:
            data = image.get(address)
            if type(data) is not bytes or len(data) != layout.input_bytes:
                raise ValueError(f"S{address}: genau {layout.input_bytes} Eingangsbytes erwartet.")
        station, _, mask = self._run.circuit.contact
        bit = mask.bit_length() - 1
        return bool(image[station][bit // 8] & (1 << (bit % 8)))

    def feed(self, image, *, number, now_ns):
        """Ein Bild übernehmen, ohne Zwischenwerte zurückzugeben."""
        if self._state != "open":
            self.stop()
            raise ScanError("Keine offene Timerrunde.")
        try:
            self._state = "feeding"
            index = len(self._samples)
            if type(number) is not int or number != index + 1 or number > self._rounds:
                raise ValueError(f"Timerrunde {index + 1} erwartet.")
            if type(now_ns) is not int or not 0 <= now_ns < 1 << 64:
                raise ValueError("Ungültige Timer-Startzeit.")
            if index and (not 0 <= now_ns - self._samples[-1][0] < 300_000_000
                          or now_ns - self._samples[0][0] >= 10_000_000_000):
                raise ValueError("Timer-Startabstand oder Gesamtdauer unzulässig.")
            high = self._contact(image)
            run = self._run
            if not index:
                run.begin()
            elif not run.confirmed(index):
                raise ScanError("Vorherige Timerrunde nicht mehr bestätigt.")
            if self._state != "feeding":
                raise ScanError("Timerfolge abgebrochen.")
            sample = run.scan(number, now_ns, high)
            if self._state != "feeding":
                raise ScanError("STOP während der Timerrunde.")
            self._samples.append(sample)
            if number == self._rounds:
                run.stop()
                run.confirm_stop(number)
                if self._state != "feeding":
                    raise ScanError("Timerabschluss abgebrochen.")
                self._state = "complete"
            else:
                self._state = "open"
        except BaseException:
            self.stop()
            raise

    def result(self):
        """Unveränderliche Folge (Start ns, IN, ET ms, Q, Sollwort), keine Busbefehle."""
        if self._state != "finished":
            raise ValueError("Keine abgeschlossene Timerfolge.")
        return tuple(self._samples)
