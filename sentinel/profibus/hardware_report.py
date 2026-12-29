"""Passive Sicht auf genau die lokale Statusdatei des DP-Runners."""

import math
import re
import time

from sentinel.projects.project_store import parse_project_json
from project_versions import read_regular_file

_MAX_BYTES = 65536
_MAX_AGE_MS = 3000


def _empty(message):
    # active=False ist bei fehlendem Zeitstempel keine Bestätigung eines STOP.
    return dict(active=False, stations=[], timestamp=None, age_ms=None, message=message)


def _stations(rows):
    if not isinstance(rows, list) or len(rows) > 125:
        raise ValueError()
    seen = set()
    result = []
    for row in rows:
        address = row["address"]
        if (type(address) is not int or not 0 <= address <= 125 or address == 2 or address in seen
                or type(row["online"]) is not bool
                or any(type(row[key]) is not int or not 0 <= row[key] <= 65535
                       for key in ("inputs", "outputs"))):
            raise ValueError()
        seen.add(address)
        result.append({key: row[key] for key in ("address", "inputs", "outputs", "online")})
    return result


def _scan_timing(row):
    if not isinstance(row, dict) or set(row) != {"scans", "min_ns", "max_ns", "span_ns"}:
        raise ValueError()
    scans, low, high, span = (row[k] for k in ("scans", "min_ns", "max_ns", "span_ns"))
    # Fester Runner: höchstens 60 s, nach jedem Poll mindestens 1 ms Pause.
    if (type(scans) is not int or not 0 <= scans <= 60_000
            or type(span) is not int or not 0 <= span <= 60_000_000_000):
        raise ValueError()
    if scans < 2:
        if low is not None or high is not None or span:
            raise ValueError()
    # 1 ms Pause (1 ns Rundungstoleranz). Vor und nach Übernahme der
    # letzten neuen Antwort gelten jeweils 300 ms Eingangsfrische.
    # Beide Extremwerte müssen im selben Fenster tatsächlich vorkommen.
    elif (type(low) is not int or type(high) is not int or not 999_999 <= low <= high <= 600_000_000
          or not (scans - 2) * low + high <= span <= (scans - 2) * high + low):
        raise ValueError()
    return row


def read_hardware_report(path):
    """Erst vollständig lesen und prüfen, dann das Alter der Meldung bestimmen."""
    try:
        if path is None:
            return _empty("Kein lokaler PROFIBUS-Lauf gemeldet.")
        raw = read_regular_file(path, _MAX_BYTES)
        data = parse_project_json(raw.decode("utf-8"))
        stamp, active, message = data["timestamp"], data["active"], data["message"]
        if type(stamp) not in (int, float) or type(active) is not bool or not isinstance(message, str):
            raise ValueError()
        message.encode("utf-8")  # Keine isolierten Surrogate aus JSON-Escapes.
        stations = _stations(data["stations"])
        extra = {}
        if "target_sha256" in data:
            digest = data["target_sha256"]
            if not stations or type(digest) is not str or not re.fullmatch("[0-9a-f]{64}", digest):
                raise ValueError()
            extra["target_sha256"] = digest
        if "scan_timing" in data:
            timing = _scan_timing(data["scan_timing"])
            if not stations or (active and not timing["scans"]):
                raise ValueError()
            extra["scan_timing"] = timing
        elapsed = time.time() - stamp
        if not 0 <= elapsed < _MAX_AGE_MS / 1000:
            return _empty("Keine aktuelle Busmeldung.")
        age_ms = math.ceil(elapsed * 1000)
        if age_ms >= _MAX_AGE_MS:
            return _empty("Keine aktuelle Busmeldung.")
        return dict(active=active, stations=stations, timestamp=stamp, age_ms=age_ms, message=message, **extra)
    except FileNotFoundError:
        return _empty("Kein lokaler PROFIBUS-Lauf gemeldet.")
    except (OSError, ValueError, TypeError, KeyError, OverflowError, RecursionError):
        return _empty("Busmeldung nicht lesbar.")
