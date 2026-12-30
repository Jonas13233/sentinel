"""Reine Auswertung einer abgeschlossenen Folge von 32-Bit-Eingangsbildern."""


def _ms(ns):
    return f"{ns / 1_000_000:.6f}".replace(".", ",")


def report(samples: tuple[tuple[int, int], ...]) -> tuple[str, ...]:
    """Berichtzeilen für (Zeitstempel in ns, Eingangswert mit I0 im LSB)."""
    if type(samples) is not tuple or not 2 <= len(samples) <= 256:
        raise ValueError("Ein Tupel mit 2 bis 256 Eingangsbildern ist erforderlich.")

    gaps = []
    changes = []
    change_count = 0
    for index, sample in enumerate(samples):
        if type(sample) is not tuple or len(sample) != 2:
            raise ValueError("Jedes Eingangsbild muss ein Zweiertupel sein.")
        time_ns, word = sample
        if type(time_ns) is not int or time_ns < 0:
            raise ValueError("Zeitstempel muss eine nichtnegative ganze Zahl sein.")
        if type(word) is not int or not 0 <= word <= 0xFFFFFFFF:
            raise ValueError("Eingangswert muss eine vorzeichenlose 32-Bit-Ganzzahl sein.")

        if index == 0:
            first_time_ns, first_word = time_ns, word
        else:
            gap = time_ns - previous_time_ns
            if not 0 < gap < 300_000_000:
                raise ValueError("Zeitstempel müssen mit Abständen unter 300 ms steigen.")
            elapsed = time_ns - first_time_ns
            if elapsed >= 10_000_000_000:
                raise ValueError("Die Gesamtspanne muss unter 10 s liegen.")
            gaps.append(gap)
            changed = previous_word ^ word
            if changed:
                bits = []
                for bit in range(32):
                    mask = 1 << bit
                    if changed & mask:
                        direction = "0→1" if word & mask else "1→0"
                        bits.append(f"S3.I{bit} {direction}")
                change_count += len(bits)
                changes.append(f"+{_ms(elapsed)} ms: " + ", ".join(bits))
        previous_time_ns, previous_word = time_ns, word

    return (
        f"Eingangsbilder: {len(samples)}; erstes: 0x{first_word:08X}; letztes: 0x{word:08X}",
        f"Bildabstände (Min/Mittel/Max): {_ms(min(gaps))} / "
        f"{_ms(sum(gaps) / len(gaps))} / {_ms(max(gaps))} ms",
        f"Beobachtete Bitwechsel: {change_count}",
        *changes,
        "Geänderte Bits sind nur Kandidaten; keine physische Zuordnung "
        "und kein Nachweis einer Schalterbetätigung.",
    )
