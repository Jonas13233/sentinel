"""Historische Mischprofil-Rechenrunden lokal am Python-Kern nachrechnen."""

import argparse
from hashlib import sha256
import re
import sys
from typing import NamedTuple

from dp_profile import MAX_BYTES, ProfileScan
from project_store import parse_project_json
from project_versions import read_regular_file
from runner_service import canonical_json
from runtime import ScanError


_RECEIPT = re.compile(r"SENTINEL-MISCHLAUF 1 ([0-9a-f]{16}) (?:-|[0-9a-f]{32}) "
                      r"([1-9][0-9]{0,2}) ([0-9a-f]{64}) ([0-9a-f]{64})")
_HEAD = re.compile(r"#([1-9][0-9]{0,2}) \+(0|[1-9][0-9]{0,3})\.([0-9]{6}) ms")
_ROW = re.compile(r"S(0|[1-9][0-9]{0,2}) IW=(0|[1-9][0-9]{0,9}) "
                  r"(?:berechnet=(0|[1-9][0-9]{0,4})|keine Ausgänge)")


class Result(NamedTuple):
    run: str
    same_bytes: bool
    rounds: int
    words: int
    differences: int
    first: str

    def report(self):
        source = "gleich" if self.same_bytes else "abweichend"
        lines = [
            f"Offline-Nachrechnung · Lauf {self.run} · Plan und ST gleich · Datei-Hash {source}",
            f"{self.rounds} Rechenrunden · {self.words} Ausgangswörter · {self.differences} abweichend",
        ]
        if self.first:
            lines.append("Erste Abweichung: " + self.first)
        lines.append("Nur Rechenwerte · keine Echtheitsprüfung, keine physische Rückmeldung.")
        return "\n".join(lines)


def _sample(line, stations, number, previous):
    head, *rows = line.split(" · ")
    stamp = _HEAD.fullmatch(head)
    if not stamp or int(stamp[1]) != number or len(rows) != len(stations):
        raise ValueError(f"Runde {number}: Nummer, Zeitformat oder Stationszahl falsch.")
    ns = int(stamp[2]) * 1_000_000 + int(stamp[3])
    if (number == 1 and ns != 0) or not 0 <= ns - previous < 300_000_000:
        raise ValueError(f"Runde {number}: unzulässige Startzeit oder Abstand.")
    replies, recorded = {}, {}
    for (address, layout), row in zip(stations, rows):
        fields = _ROW.fullmatch(row)
        if not fields or int(fields[1]) != address:
            raise ValueError(f"Runde {number}: S{address} mit vollständigen Wörtern erwartet.")
        value = int(fields[2])
        if value >= 1 << (8 * layout.input_bytes):
            raise ValueError(f"Runde {number}: Eingangswort S{address} zu breit.")
        replies[address] = value.to_bytes(layout.input_bytes, "little")
        if layout.output_bytes:
            if fields[3] is None or int(fields[3]) > 65535:
                raise ValueError(f"Runde {number}: 16-Bit-Rechenwert für S{address} erforderlich.")
            recorded[address] = int(fields[3])
        elif fields[3] is not None:
            raise ValueError(f"Runde {number}: S{address} hat keine Ausgänge.")
    return ns, replies, recorded


def replay(raw, history):
    """Erst vollständig prüfen, danach immer alle Rechenwörter vergleichen."""
    if type(history) is not bytes or not 0 < len(history) <= MAX_BYTES:
        raise ValueError("Verlauf mit 1 Byte bis 64 KiB erforderlich.")
    lines = history.decode("utf-8").replace("\r\n", "\n").removesuffix("\n").split("\n")
    receipt = _RECEIPT.fullmatch(lines.pop())
    if not receipt or not 1 <= len(lines) <= 256 or len(lines) != int(receipt[2]):
        raise ValueError("1 bis 256 Runden und passende Vergleichszeile erforderlich.")

    scan = ProfileScan(raw)
    try:
        if len(scan.plan.stations) > 3:
            raise ValueError("Prüfläufe sind auf drei Stationen begrenzt.")
        target = canonical_json(parse_project_json(raw.decode("utf-8")))
        if sha256(target).hexdigest() != receipt[4]:
            raise ValueError("Plan oder ST passen nicht zur Vergleichszeile.")
        samples = []
        ns = 0
        for number, line in enumerate(lines, 1):
            ns, replies, recorded = _sample(line, scan.plan.stations, number, ns)
            samples.append((ns, replies, recorded))

        words = differences = 0
        first = ""
        for number, (ns, replies, recorded) in enumerate(samples, 1):
            computed = scan.evaluate(replies, now_ns=ns)
            if computed.keys() != recorded.keys():
                raise ScanError("Ausgangsbild passt nicht zum Plan.")
            for address, value in recorded.items():
                words += 1
                expected = computed[address]
                if value != expected:
                    differences += 1
                    if not first:
                        bits = ", ".join(f"Q{i}" for i in range(16) if (value ^ expected) & (1 << i))
                        first = (f"Runde {number} · S{address} · Bericht {value} · "
                                 f"nachgerechnet {expected} · {bits}")
        return Result(receipt[1], sha256(raw).hexdigest() == receipt[3], len(samples), words, differences, first)
    finally:
        scan.stop()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("profil", help="Mischprofil als JSON")
    parser.add_argument("verlauf", help="Text von #1 bis einschließlich SENTINEL-MISCHLAUF")
    args = parser.parse_args(argv)
    try:
        result = replay(read_regular_file(args.profil, MAX_BYTES), read_regular_file(args.verlauf, MAX_BYTES))
    except OSError:
        print("Nachrechnung abgelehnt: Datei nicht lesbar.", file=sys.stderr)
        return 1
    except (ValueError, ScanError) as exc:
        print(f"Nachrechnung abgelehnt: {exc}", file=sys.stderr)
        return 1
    print(result.report())
    return 3 if result.differences else 0


if __name__ == "__main__":
    sys.exit(main())
