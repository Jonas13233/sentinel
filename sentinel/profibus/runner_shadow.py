"""Begrenzte Nachschau vollständiger Scanrunden, ohne E/A- oder Dateizugriff."""

from collections import deque


class ScanTiming:
    """Startabstände des gesamten Laufs, ohne Speicherung von Prozesswerten."""

    def __init__(self):
        self.count = 0
        self.first = self._last = self._minimum = self._maximum = None

    def add(self, now_ns):
        if self.count:
            delta = now_ns - self._last
            if delta < 0:
                raise ValueError("Rückläufige Prüfuhr.")
            self._minimum = delta if self._minimum is None else min(delta, self._minimum)
            self._maximum = delta if self._maximum is None else max(delta, self._maximum)
        else:
            self.first = now_ns
        self._last = now_ns
        self.count += 1

    def snapshot(self):
        return dict(scans=self.count, min_ns=self._minimum, max_ns=self._maximum,
                    span_ns=self._last - self.first if self.count else 0)

    def intervals(self):
        if self.count < 2:
            return None
        return self._minimum, (self._last - self.first) / (self.count - 1), self._maximum


class ShadowTrace:
    """Ein privater Puffer pro Prüflauf. Im Scan weder formatieren noch ausgeben."""

    def __init__(self):
        self.samples = deque(maxlen=256)
        self.timing = ScanTiming()
        self._claimed = False

    @property
    def count(self):
        return self.timing.count

    def claim(self):
        if self._claimed or self.count:
            raise ValueError("Für jeden Prüfbetrieb einen neuen Aufzeichnungspuffer verwenden.")
        self._claimed = True

    def record(self, now_ns, inputs, calculated):
        rows = tuple((address, word, calculated[address]) for address, word in inputs.items())
        self.timing.add(now_ns)
        self.samples.append((now_ns, rows))

    def intervals(self):
        return self.timing.intervals()

    def report(self):
        lines = ["Prüfbetrieb · Bus-Sollwort immer 0 · keine elektrische Rückmeldung",
                 f"{self.count} vollständige Scans · {self.count - len(self.samples)} verworfen"]
        intervals = self.intervals()
        if intervals:
            values = " / ".join(f"{n / 1e6:.6f}" for n in intervals)
            lines.append(f"Scan-Startabstände gesamt · Min/Mittel/Max [ms]: {values}")
        else:
            lines.append("Kein auswertbarer Scan-Startabstand.")
        for n, (stamp, rows) in enumerate(self.samples, self.count - len(self.samples) + 1):
            values = " · ".join(f"S{a} IW={iw} " + ("keine Ausgänge" if qw is None else f"berechnet={qw}")
                                for a, iw, qw in rows)
            lines.append(f"#{n} +{(stamp - self.timing.first) / 1e6:.6f} ms · {values}")
        return "\n".join(lines)
