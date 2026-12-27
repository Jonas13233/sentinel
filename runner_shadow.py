"""Begrenzte Nachschau vollständiger Scanrunden, ohne E/A- oder Dateizugriff."""

from collections import deque


class ShadowTrace:
    """Ein privater Puffer pro Prüflauf. Im Scan weder formatieren noch ausgeben."""

    def __init__(self):
        self.samples = deque(maxlen=256)
        self.count = 0
        self._claimed = False
        self._first = self._minimum = self._maximum = None

    def claim(self):
        if self._claimed or self.count:
            raise ValueError("Für jeden Prüfbetrieb einen neuen Aufzeichnungspuffer verwenden.")
        self._claimed = True

    def record(self, now_ns, inputs, calculated):
        rows = tuple((address, word, calculated[address]) for address, word in inputs.items())
        if self.count:
            delta = now_ns - self.samples[-1][0]
            if delta < 0:
                raise ValueError("Rückläufige Prüfuhr.")
            self._minimum = delta if self._minimum is None else min(delta, self._minimum)
            self._maximum = delta if self._maximum is None else max(delta, self._maximum)
        else:
            self._first = now_ns
        self.samples.append((now_ns, rows))
        self.count += 1

    def intervals(self):
        if self.count < 2:
            return None
        return self._minimum, (self.samples[-1][0] - self._first) / (self.count - 1), self._maximum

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
            lines.append(f"#{n} +{(stamp - self._first) / 1e6:.6f} ms · {values}")
        return "\n".join(lines)
