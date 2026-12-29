"""Reine Ganzzahlskalierung für das ST-Simulatorprofil."""

from dataclasses import dataclass


SCALE_U16 = "STD.SCALE_U16"
SCALE_PINS = {"IN": "IW", "RAW_MIN": "INT", "RAW_MAX": "INT",
              "OUT_MIN": "INT", "OUT_MAX": "INT"}


@dataclass(frozen=True)
class ScaleState:
    raw: int = 0
    value: int = 0
    valid: bool = False


def scale_u16(raw: int, raw_min: int, raw_max: int, out_min: int, out_max: int) -> ScaleState:
    """Wertet ein geprüftes Eingangsabbild und typgeprüfte Grenzen aus."""
    if not raw_min <= raw <= raw_max:
        return ScaleState(raw=raw)
    width = raw_max - raw_min
    numerator = (raw_max - raw) * out_min + (raw - raw_min) * out_max
    # Bei genau halbem Abstand gilt der höhere Zahlenwert, auch bei fallender Kennlinie.
    return ScaleState(raw, (2 * numerator + width) // (2 * width), True)
