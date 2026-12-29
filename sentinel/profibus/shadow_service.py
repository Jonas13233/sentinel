"""Lokale Bedienung eines einzigen, bereits bestätigten Mischprofil-Nullversuchs."""

import os
import select
import sys
import termios
from threading import Event, Thread
from time import monotonic_ns

from sentinel.profibus.live_wire import WireError, _Stop
from sentinel.profibus.shadow_events import reason


_FRESH_NS = 300_000_000
# Linux asm-generic/termbits.h (auch für Python ohne termios.EXTPROC).
_EXTPROC = getattr(termios, "EXTPROC", 0x10000)


class Progress:
    """Arbeiter: Stand und Zeitfenster. Aufsicht: Abbruch, keine Adapterzugriffe."""

    def __init__(self):
        self.current = ("Adaptervorbereitung", 0, None, None)
        self.window = None
        self.time_error = None
        self.expired = None
        self.stopping = False

    def phase(self, name):
        self.current = (name, self.current[1], None, None)

    def scan(self, number, stamp, intervals=None):
        self.current = ("Nullprüfbetrieb", number, stamp, intervals)

    def describe(self, identity, rounds, now=None):
        phase, count, stamp, intervals = self.current
        age = ""
        if stamp is not None:
            elapsed = (monotonic_ns() if now is None else now) - stamp
            if 0 <= elapsed < _FRESH_NS:
                age = f" · letzter Scanstart vor {elapsed / 1e6:.6f} ms"
                if intervals is None:
                    age += " · noch kein Startabstand"
                else:
                    values = " / ".join(f"{n / 1e6:.6f}" for n in intervals)
                    age += f" · Startabstände bisher Min/Mittel/Max [ms]: {values}"
            else:
                age = " · kein frischer Scan bestätigt"
        return (f"Momentaufnahme · {identity} · {phase} · {count}/{rounds} Scans{age}"
                " · keine AUS-Bestätigung")


class _WatchError(WireError):
    """Erkannter Fehler der Dienstaufsicht, bevor der Arbeiter zurückkehrt."""


class _Watch:
    """Die Bedienung prüft die veröffentlichten Fristen, ohne sie zu verlängern."""

    def __init__(self, progress):
        self.progress = progress
        self.last = 0
        self.warned = False

    def wait_ms(self):
        if self.progress.time_error and not self.warned:
            # Ein vom Arbeiter gemeldeter Fehler sperrt nicht das neue
            # Fenster für die erlaubten Abschluss-Nullversuche.
            self._abort(None, self.progress.time_error.rstrip("."))
        window = self.progress.window
        if window is None or window is self.progress.expired:
            return 50
        start, deadline = window
        try:
            now = monotonic_ns()
        except Exception as exc:
            self._abort(window, "Prüfuhr nicht lesbar", exc)
        if type(now) is not int or now < self.last or now < start:
            self._abort(window, "Ungültige oder rückläufige Prüfuhr")
        self.last = now
        if self.progress.window is not window:
            # Nicht die alte Grenze auf einen neuen Abschnitt anwenden.
            return 1
        if now >= deadline:
            self._abort(window, "Zeitgrenze des Prüflaufs erreicht")
        return min(50, (deadline - now + 999_999) // 1_000_000)

    def _abort(self, window, message, cause=None):
        self.progress.stopping = True
        self.progress.expired = window
        raise _WatchError(f"Dienstaufsicht: {message}. STOP angefordert. "
                          "Abschluss ausstehend · keine AUS-Bestätigung.") from cause

    def _warn(self, terminal, alarm):
        self.warned = True
        try:
            terminal.show(str(alarm))
        except (Exception, KeyboardInterrupt, SystemExit) as exc:
            return WireError(f"{alarm} Warnung nicht bestätigt: {reason(exc)}")
        return alarm

    def finish(self, thread, terminal, error):
        # Nach STOP nicht mehr lesen, aber die Abschlussfrist weiter beobachten.
        # Eine Warnung reicht; auch danach noch abgelaufene Fenster sperren.
        if isinstance(error, _WatchError):
            error = self._warn(terminal, error)
        while thread.is_alive():
            try:
                timeout = self.wait_ms()
            except _WatchError as alarm:
                if not self.warned:
                    notice = self._warn(terminal, alarm)
                    error = WireError(f"{reason(error)} · {notice}") if error else notice
            else:
                thread.join(timeout / 1000)
        return error


class Terminal:
    """Nur für das lokale Linux-Terminal im Zeilenmodus, kein weiterer Befehlsweg."""

    def __init__(self):
        self.fd = sys.stdin.fileno()
        self.output = sys.stdout.fileno()
        self._check_terminal()
        self._poll = select.poll()
        self._poll.register(self.fd, select.POLLIN)

    def _check_terminal(self):
        try:
            flags = termios.tcgetattr(self.fd)[3]
            canonical = flags & termios.ICANON and not flags & _EXTPROC
        except (termios.error, OSError):
            raise WireError("Terminalmodus nicht lesbar.") from None
        if (not canonical or sys.stdin.fileno() != self.fd or sys.stdout.fileno() != self.output
                or not sys.stdin.isatty() or not sys.stdout.isatty()):
            raise WireError("Für den Dienst ist ein unverändertes Terminal im Zeilenmodus erforderlich.")

    def _read_line(self, limit):
        # Linux ICANON liefert je read höchstens eine Zeile. Kein Textpuffer:
        # Folgeeingaben müssen für poll vor der Arbeiterfreigabe sichtbar bleiben.
        self._check_terminal()
        data = os.read(self.fd, min(limit, 4096))
        self._check_terminal()
        if not data:
            return b""
        # Bei 4096 Bytes kann die Zeilendisziplin schon Zeichen verworfen haben.
        if len(data) >= 4096 or not data.endswith(b"\n") or data.count(b"\n") != 1:
            raise WireError("Dienstbefehl zu lang, unvollständig oder mehrdeutig.")
        return data

    def readline(self, limit):
        data = self._read_line(limit)
        try:
            return data.decode(sys.stdin.encoding or "utf-8")
        except (UnicodeError, LookupError):
            raise WireError("Dienstbefehl passt nicht zur Terminalkodierung.") from None

    def confirm(self, key):
        from runner_service import _write
        self._check_terminal()
        _write(sys.stdout, f"Zum einmaligen Start exakt eingeben: {key}")
        return self._read_line(256) == key.encode("ascii") + b"\n"

    @staticmethod
    def _once(fd, operation, data):
        # Nur ein Systemaufruf. Auch bei voller Ausgabe oder nach dem
        # poll verschwundener Eingabe nicht auf das Terminal warten.
        blocking = os.get_blocking(fd)
        if blocking:
            os.set_blocking(fd, False)
        try:
            return operation(fd, data)
        finally:
            if blocking:
                os.set_blocking(fd, True)

    def read(self, timeout_ms):
        self._check_terminal()
        ready = self._poll.poll(timeout_ms)
        self._check_terminal()
        if not ready:
            return None
        if ready != [(self.fd, select.POLLIN)]:
            raise WireError("Bedienterminal nicht mehr verfügbar.")
        # Einzige erlaubte Lesequelle nach dem Startdialog. Auch ein leerer,
        # abgebrochener oder zu langer Befehl bedeutet Abbruch.
        return self._once(self.fd, os.read, 32)

    def show(self, text):
        line = (text + "\n").encode("utf-8")
        if self._once(self.output, os.write, line) != len(line):
            raise WireError("Statusausgabe unvollständig. STOP angefordert.")


def supervise(exchange, cancelled, terminal, identity, rounds, *, publisher=None, before_release=None):
    """Der Arbeiter besitzt den Adapter bis nach Abschluss und Schließen."""
    progress = Progress()
    release = Event()
    watch = _Watch(progress)
    result = failure = control_error = None

    def stop_requested():
        return progress.stopping or cancelled()

    def publishable():
        watch.wait_ms()
        return thread.is_alive() and not stop_requested()

    def worker():
        nonlocal result, failure
        try:
            release.wait()
            if stop_requested():
                raise _Stop()
            result = exchange(stop_requested, progress)
        except BaseException as exc:
            failure = exc

    def check_start():
        if cancelled() or terminal.read(0) is not None:
            raise WireError("Abbruch oder ausstehende Terminaleingabe vor dem Start.")

    check_start()
    thread = Thread(target=worker, name="sentinel-dp-shadow", daemon=False)
    try:
        # Erst nach erfolgreichem Threadstart und erneuter Terminalprüfung
        # darf der Arbeiter den Adapterpfad auflösen.
        thread.start()
        if before_release is not None:
            before_release()
        check_start()
        release.set()
        while thread.is_alive() and not cancelled():
            command = terminal.read(watch.wait_ms())
            if command is None or command == b"stand\n":
                watch.wait_ms()
            if command is None:
                # Terminalbefehle haben Vorrang. Keine Pipe im Busarbeiter,
                # keine zusätzliche Wartezeit und kein Rückkanal.
                if publisher is not None:
                    publisher.publish(progress, publishable)
                continue
            if command != b"stand\n":
                progress.stopping = True
                if command not in (b"stop\n", b"ende\n"):
                    raise WireError("Eingabe fehlt oder ist ungültig. STOP angefordert.")
                break
            if thread.is_alive() and not cancelled():
                snapshot = progress.current
                stamp = snapshot[2]
                checked = monotonic_ns()
                message = progress.describe(identity, rounds, checked)
                # Auch ohne eine neuere Veröffentlichung kann der Status beim
                # Formatieren überaltern, etwa wenn der Busarbeiter gerade wartet.
                expired = (stamp is not None and 0 <= checked - stamp < _FRESH_NS
                           and not checked <= monotonic_ns() < stamp + _FRESH_NS)
                watch.wait_ms()
                if thread.is_alive() and not cancelled():
                    if expired or progress.current is not snapshot:
                        message = "Momentaufnahme überholt · stand erneut anfordern."
                    terminal.show(message)
    except (Exception, KeyboardInterrupt, SystemExit) as exc:
        progress.stopping = True
        control_error = exc
    finally:
        if not release.is_set() or thread.is_alive():
            progress.stopping = True
        release.set()
        try:
            if publisher is not None:
                publisher.close()
            control_error = watch.finish(thread, terminal, control_error)
        finally:
            if thread.ident is not None:
                thread.join()
    if control_error is not None:
        if failure is not None and not isinstance(failure, _Stop):
            raise WireError(f"Bedienung: {reason(control_error)} · Busarbeiter: {reason(failure)}") from failure
        if isinstance(control_error, SystemExit):
            raise WireError("Bedienung vorzeitig beendet.") from control_error
        raise control_error
    if failure is not None:
        if isinstance(failure, SystemExit):
            raise WireError("Busarbeiter vorzeitig beendet.") from failure
        raise failure
    if stop_requested():
        raise _Stop()
    # Der Arbeiter kann während eines stand-Befehls fertig werden.
    # Bei ungelesener Eingabe den Lauf nicht als Erfolg bescheinigen.
    if terminal.read(0) is not None:
        raise WireError("Ausstehende Terminaleingabe beim Abschluss. Versuch abgebrochen.")
    return result
