"""Prüft einen lokalen Kanalentwurf und übersetzt ihn in eine reine DP-Vorschau."""

import hashlib
import json
import sys

import dp_runner as dp
from sentinel.projects.bench_transfer import render_expression
from sentinel.projects.project_store import (
    MAX_FILE_BYTES, build_runtime, canonical_json, parse_project_json, validate_project,
)
from runtime import _evaluate


MAX_MAP_BYTES = 2 * 1024 * 1024
_MAP_NAME = "runner.map.json"


def _fields(value, names, label):
    if not isinstance(value, dict) or set(value) != set(names.split()):
        raise ValueError(f"{label}: genau diese Felder erforderlich: {names}.")


def _list(value, lo, hi, label):
    if not isinstance(value, list) or not lo <= len(value) <= hi:
        raise ValueError(f"{label}: Liste mit {lo} bis {hi} Einträgen erforderlich.")
    return value


def _check_types(value, depth=0):
    # In diesem Format gibt es weder boolesche Felder noch Fließkommazahlen.
    # Vor dem Profilvergleich prüfen: In Python wären False == 0 und 2.0 == 2.
    if depth > 7:
        raise ValueError("Zuordnungsdatei zu tief verschachtelt.")
    if isinstance(value, (dict, list)):
        for child in value.values() if isinstance(value, dict) else value:
            _check_types(child, depth + 1)
    elif type(value) not in (str, int):
        raise ValueError("Als Feldwerte sind nur Text und ganze Zahlen zulässig.")


def _stations(plan):
    _fields(plan, "format version master types stations", "Busplan")
    profile = dict(kind="dp-runner-et200l-v1", ident=dp.IDENT, baud=dp.BAUD,
                   config=list(dp.CONFIG_BYTES), userPrmData=list(dp.USER_PARAMS),
                   inputBytes=len(dp.ZERO), outputBytes=len(dp.ZERO), byteOrder="little",
                   watchdogMs=dp.WATCHDOG_MS, minTsdr=dp.MIN_TSDR)
    if (plan["format"] != "sentinel-dp-plan" or plan["version"] != 2
            or plan["master"] != dp.MASTER or plan["types"] != [profile]):
        raise ValueError("V2-Festplan mit dem exakten ET-200L-Profil des DP-Runners erforderlich.")
    stations = {}
    for station in _list(plan["stations"], 1, 32, "Stationen"):
        _fields(station, "id address ident slots parameters", "Station")
        sid, address = station["id"], station["address"]
        if type(sid) is not int or not 1 <= sid <= 2147483647 or sid in stations:
            raise ValueError("Stations-ID fehlt, ist doppelt oder außerhalb von 1 bis 2147483647.")
        if (type(address) is not int or not 0 <= address <= 125
                or address == dp.MASTER or address in stations.values()):
            raise ValueError("Stationsadresse ist ungültig, reserviert oder bereits vergeben.")
        if station["ident"] != dp.IDENT or station["slots"] != [] or station["parameters"] != []:
            raise ValueError(f"Station {sid} weicht vom festen Runner-Profil ab.")
        stations[sid] = address
    return stations


def _name(signal):
    address, port, mask = signal
    return f"S{address}.{port}{mask.bit_length() - 1}"


def _links(entries, symbols, stations):
    def resolve(entry):
        _fields(entry, "stationId port bit symbol", "Bindung")
        sid, port, bit, symbol = (entry[key] for key in ("stationId", "port", "bit", "symbol"))
        if type(sid) is not int or sid not in stations or type(bit) is not int or not 0 <= bit <= 15:
            raise ValueError("Bindung benötigt eine vorhandene Stations-ID und ein Bit von 0 bis 15.")
        return stations[sid], port, bit, symbol

    return _bindings(entries, symbols, resolve)


def _bindings(entries, symbols, resolve):
    """Profilbezogene Kanalgrenzen vor dem gemeinsamen Eindeutigkeitsabgleich prüfen."""
    by_name = {s["name"]: (s["address"], s["port"], 1 << s["bit"]) for s in symbols}
    mapped, occupied = {}, set()
    for entry in _list(entries, 0, 256, "Bindungen"):
        address, port, bit, symbol = resolve(entry)
        if not isinstance(symbol, str) or symbol not in by_name:
            raise ValueError("Symbol fehlt im Projekt oder ist anders geschrieben.")
        source = by_name[symbol]
        if port != source[1]:
            raise ValueError(f"Falsche Richtung für {symbol}.")
        target = address, port, 1 << bit
        if source in mapped or target in occupied:
            raise ValueError(f"Symbol {symbol} oder Ziel {_name(target)} ist mehrfach zugeordnet.")
        mapped[source] = target
        occupied.add(target)
    return mapped, {value: key for key, value in by_name.items()}


def _translate(instructions, mapped, names):
    if not instructions:
        raise ValueError("Mindestens eine Ausgangszuweisung ist erforderlich.")
    used, writers = set(), set()
    for address, mask, steps in instructions:
        output = address, "Q", mask
        if output in writers:
            raise ValueError(f"Ausgang {_name(output)} wird mehrfach beschrieben.")
        writers.add(output)
        used.add(output)
        used.update((item[0], "I", item[1]) for item in steps if isinstance(item, tuple))
    _check_usage(used, mapped, names)
    return _render(instructions, mapped)


def _check_usage(used, mapped, names):
    missing = used - mapped.keys()
    if missing:
        source = min(missing)
        if source not in names:
            raise ValueError(f"Für {_name(source)} fehlen Symbol und explizite Zuordnung.")
        raise ValueError(f"Zuordnung für {names[source]} ({_name(source)}) fehlt.")
    unused = mapped.keys() - used
    if unused:
        raise ValueError(f"Bindung für {names[min(unused)]} wird im Programm nicht verwendet.")


def _render(instructions, mapped):
    inputs = {(a, m): target for (a, port, m), target in mapped.items() if port == "I"}
    operands = {key: _name(target) for key, target in inputs.items()}
    substitutions = {key: (a, mask) for key, (a, _, mask) in inputs.items()}
    lines, expected = [], []
    for address, mask, steps in instructions:
        target = mapped[address, "Q", mask]
        lines.append(f"{_name(target)} := {render_expression(steps, operands)};\n")
        # Unabhängig vom Renderer: nur Eingangsreferenzen im Postfix ersetzen.
        translated = tuple(substitutions[s] if isinstance(s, tuple) else s for s in steps)
        expected.append((target[0], target[2], translated))
    return "".join(lines), tuple(expected)


def _read_json(raw):
    try:
        doc = parse_project_json(raw.decode("utf-8"))
    except (UnicodeError, json.JSONDecodeError, RecursionError) as exc:
        raise ValueError("Ungültige oder zu tief verschachtelte UTF-8-JSON-Datei.") from exc
    _check_types(doc)
    return doc


def preview(raw: bytes) -> dict:
    """Keine Installation oder Freigabe. Prüft nur die beiden eingebetteten Stände."""
    if not isinstance(raw, bytes) or not 0 < len(raw) <= MAX_MAP_BYTES:
        raise ValueError("Zuordnungsdatei muss 1 Byte bis 2 MiB groß sein.")
    doc = _read_json(raw)
    _fields(doc, "format version plan project links", "Kanalzuordnung")
    if doc["format"] != "sentinel-runner-map" or doc["version"] != 1:
        raise ValueError("Kanalzuordnung sentinel-runner-map Version 1 erforderlich.")
    stations = _stations(doc["plan"])
    project = doc["project"]
    _fields(project, "addresses program symbols", "ST-Entwurf")
    symbols = _list(project["symbols"], 1, 256, "ST-Symbole")
    validate_project(project)
    instructions = build_runtime(project).stateless_assignments()
    mapped, names = _links(doc["links"], symbols, stations)
    program, expected = _translate(instructions, mapped, names)

    target = dict(version=1, addresses=list(stations.values()), program=program)
    addresses, runtime = dp.decode_project(json.dumps(target, separators=(",", ":")).encode("utf-8"))
    actual = runtime.stateless_assignments()
    if addresses != tuple(stations.values()) or actual != expected:
        raise ValueError("Das kompilierte Runner-Ziel weicht von der zugeordneten Quelllogik ab.")
    zeros = dict.fromkeys(addresses, 0)
    starts_on = [_name((a, "Q", mask)) for a, mask, steps in actual if _evaluate(steps, zeros)]
    channels = [dict(symbol=names[s], source=_name(s), target=_name(mapped[s])) for s in sorted(mapped)]
    return dict(target=target, channels=channels, starts_on=starts_on, multi_station=len(addresses) > 1)


def from_original(project_path, expected_sha256, plan_path, links_path, directory):
    """Nur die vorab geprüften Map-Bytes veröffentlichen, kein Runner-Import."""
    from project_versions import _directory, _export_new, read_regular_file

    with _directory(directory) as dest:
        source = read_regular_file(project_path, MAX_FILE_BYTES)
        if hashlib.sha256(source).hexdigest() != expected_sha256:
            raise ValueError("SHA-256 des ST-Originals stimmt nicht mit dem Sollwert überein.")
        project = _read_json(source)
        _fields(project, "version addresses program symbols", "ST-Original")
        if project.pop("version") != 2:
            raise ValueError("ST-Original in Version 2 erforderlich.")
        plan = _read_json(read_regular_file(plan_path, MAX_MAP_BYTES))
        links = _read_json(read_regular_file(links_path, MAX_MAP_BYTES))
        raw = canonical_json(dict(format="sentinel-runner-map", version=1,
                                  project=project, plan=plan, links=links))
        report = preview(raw)
        _export_new(directory, _MAP_NAME, raw, expected_dir=dest)
        return report, hashlib.sha256(raw).hexdigest()


def format_report(report):
    lines = ["Offline-Vorschau · keine Übertragung, kein Start, keine Gerätefreigabe",
             "DP-Stationen in Planreihenfolge: " + ", ".join(map(str, report["target"]["addresses"]))]
    for channel in report["channels"]:
        lines.append(f'{channel["symbol"]}: {channel["source"]} → {channel["target"]}')
    if report["multi_station"]:
        lines.append("Mehrstationsplan: Reale Nichtnull-Ausgaben bleiben gesperrt.")
    if report["starts_on"]:
        lines.append("WARNUNG – bei Eingangswörtern 0 bereits EIN: " + ", ".join(report["starts_on"]))
    else:
        lines.append("Bei Eingangswörtern 0 sind alle Sollausgänge AUS.")
    lines.extend(["Geprüfter Zieltext (V1):", report["target"]["program"]])
    return "\n".join(lines)


def main():
    exporting = sys.argv[1:2] == ["--aus-original"]
    try:
        if len(sys.argv) == 1:
            report = preview(sys.stdin.buffer.read(MAX_MAP_BYTES + 1))
            receipt = ""
        elif exporting and len(sys.argv) == 7:
            report, digest = from_original(*sys.argv[2:])
            receipt = f"Neu angelegt: {_MAP_NAME} · SHA-256: {digest}\n"
        else:
            raise ValueError("Aufruf: python3 -B runner_preview.py < Zuordnungsdatei oder "
                             "python3 -B runner_preview.py --aus-original "
                             "PROJEKT SOLL_SHA256 FESTPLAN LINKS ZIELORDNER")
        sys.stdout.buffer.write((receipt + format_report(report)).encode("utf-8"))
        sys.stdout.buffer.flush()
    except (ValueError, OSError, KeyboardInterrupt) as exc:
        prefix = "Export nicht bestätigt, Ziel prüfen" if exporting else "Vorschau abgelehnt"
        reason = "".join(c if c.isprintable() else "?" for c in str(exc)[:400])
        sys.stderr.buffer.write(f"{prefix}: {reason}\n".encode("utf-8", errors="backslashreplace"))
        return 130 if isinstance(exc, KeyboardInterrupt) else 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
