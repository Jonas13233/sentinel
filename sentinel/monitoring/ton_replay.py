"""Direkte TON-, TOF- und TP-Strecken auf bestätigten historischen Eingängen prüfen."""

from typing import NamedTuple

from dp_profile import stop_private
from profile_map import _bound_mapping, _digest, _resolve, _same_words
from runner_preview import _bindings, _name
from runtime import ScanError
from sentinel.projects.project_store import decode_project, project_of


class _Circuit(NamedTuple):
    name: str
    source: tuple
    output: tuple
    pt: int
    contact: tuple
    lamp: tuple
    kind: str


def _load(source, kind="TON"):
    try:
        core = decode_project(source)
        core.program_text.encode("utf-8")
        return core
    except (UnicodeError, RecursionError, OverflowError) as exc:
        raise ValueError(f"Ungültiges UTF-8-{kind}-Projekt.") from exc


def _circuit(core, doc, plan, kind="TON"):
    name, source, output, pt = core.timer_plan(kind)
    symbols = project_of(core).get("symbols", [])
    mapped, aliases = _bindings(doc["links"], symbols, _resolve(plan))
    keys = ((source[0], "I", source[1]), (output[0], "Q", output[1]))
    if set(mapped) != set(keys):
        raise ValueError(f"Genau den {kind}-Eingang und seinen Ausgang symbolisch zuordnen.")
    # Nicht die aufgelöste Zuordnung als ihre eigene Referenz verwenden.
    for entry in doc["links"]:
        key = next(k for k in keys if k[1] == entry["port"])
        if (aliases[key] != entry["symbol"]
                or mapped[key] != (entry["address"], entry["port"], 1 << entry["bit"])):
            raise ValueError(f"{kind}-Zuordnung weicht von der Kanaldatei ab.")
    return _Circuit(name, source, output, pt, *(mapped[k] for k in keys), kind)


def _reset(core, name):
    return (core.mode == "STOP" and core.confirms_words() is True
            and core.confirms_timer(name, high=False, start_ns=None, et=0, q=False) is True)


def _stop(core, name, kind):
    try:
        stop_private(core.set_mode, "STOP")
    finally:
        if not _reset(core, name):
            # Nur die Rücksetzung nachholen. Auch bei erfolgreichem zweiten
            # STOP die Probe verwerfen, keinen Scan wiederholen.
            stop_private(core.set_mode, "STOP")
            if not _reset(core, name):
                raise ScanError(f"{kind}-STOP auch beim zweiten Versuch nicht bestätigt.")
            raise ScanError(f"{kind}-STOP erst beim zweiten Versuch bestätigt. Probe verworfen.")


def _reference(kind, pt, stamp, high, previous, start):
    """Referenz mit absoluter Frist in ns, ohne st_blocks.advance oder natives Abbild."""
    if kind == "TON":
        if not high:
            return None, 0, False
        if start is None:
            start = stamp
    elif kind == "TOF":
        if high:
            return None, 0, True
        if previous:
            start = stamp
    elif kind == "TP":
        # Nur ein schon vor diesem Scan freier Timer darf eine Flanke
        # annehmen. Im Ablaufscan selbst gibt es keinen neuen Impuls.
        if start is None and high and not previous and pt:
            start = stamp
    else:
        raise ValueError("Unbekanntes Zeitglied.")
    if start is None:
        return None, 0, False
    expired = stamp >= start + pt * 1_000_000
    if kind == "TP" and expired and not high:
        return None, 0, False
    et = pt if expired else (stamp - start) // 1_000_000
    return start, et, expired if kind == "TON" else not expired


def _run(core, circuit, checked, backend):
    name, (src, bit), (out, mask), pt, (station, _, contact), (_, _, lamp), kind = circuit
    count = checked.summary.rounds
    if not 1 <= count <= 256 or len(checked.starts) != count or len(checked.images) != count:
        raise ValueError(f"Unvollständige {kind}-Eingangsfolge.")
    if backend is not None and core.enable_rust_scan(backend) is not True:
        raise ScanError("Rust-Timer nicht verfügbar. Kein Ersatzlauf.")
    if (not _reset(core, name) or type(core.stop_generation) is not int or core.stop_generation != 0
            or core.confirms_words(scans=0) is not True):
        raise ScanError(f"{kind}-Anfangszustand nicht bestätigt.")
    start = None
    previous = False
    samples = []
    try:
        core.set_mode("RUN", expected_stop_generation=0)
        for number, (stamp, image) in enumerate(zip(checked.starts, checked.images), 1):
            high = bool(int.from_bytes(dict(image)[station], "little") & contact)
            inputs = dict.fromkeys(core.addresses, 0)
            inputs[src] = bit if high else 0
            start, et, q = _reference(kind, pt, stamp, high, previous, start)
            previous = high
            expected = dict.fromkeys(core.addresses, 0)
            expected[out] = mask if q else 0
            native = backend is not None
            if core.native_scan_bound is not native:
                raise ScanError(f"{kind}-Kernwahl vor der Übernahme geändert.")
            actual = core.scan(inputs.copy(), now_ns=stamp)
            if (not _same_words(actual, expected) or core.native_scan_bound is not native
                    or core.confirms_run_at(stamp) is not True
                    or core.confirms_words(inputs=inputs, outputs=expected, scans=number) is not True
                    or core.confirms_timer(name, high=high, start_ns=start, et=et, q=q) is not True):
                raise ScanError(f"{kind}-Runde {number}: Zeit, Timerzustand oder Prozessabbild nicht bestätigt.")
            samples.append((stamp, int(high), et, int(q), lamp if q else 0))
    finally:
        _stop(core, name, kind)
    if (type(core.stop_generation) is not int or core.stop_generation != 1
            or core.confirms_words(inputs=inputs, scans=count) is not True):
        raise ScanError(f"{kind}-STOP oder letztes Eingangsbild nicht bestätigt.")
    return tuple(samples)


def compare(source, mapping, checked, *, kind="TON", rust=False):
    """Erst nach ST-STOP aufrufen. Ausschließlich einen getrennten privaten Kern verwenden."""
    doc, plan = _bound_mapping(source, mapping, kind)
    if plan != checked.plan:
        raise ValueError("Master, Stationen, Reihenfolge oder Typen weichen vom historischen Plan ab.")
    core = _load(source, kind)
    circuit = _circuit(core, doc, plan, kind)
    samples = _run(core, circuit, checked, None)
    if rust:
        from sentinel.native.rust_scan import RustScan

        # Nur dieser explizite Offline-Vergleich erzwingt auch den kleinen Plan.
        other = _load(source, kind)
        if (_circuit(other, doc, plan, kind) != circuit
                or _run(other, circuit, checked, RustScan(force=True)) != samples):
            raise ScanError("Rust- und Python-Probe stimmen nicht überein.")
    engine = "Python und Rust gleich" if rust else "Python"
    lines = [f"Getrennte {kind}-Probe · {engine} · keine Ausgabe an den Bus",
             f"{kind}-Projekt SHA-256: {_digest(source)}", f"Kanaldatei SHA-256: {_digest(mapping)}",
             f"{_name(circuit.contact)} → {circuit.name} (PT={circuit.pt} ms) → {_name(circuit.lamp)}",
             f"Nur abgetastete Eingänge und Startzeiten · kein Nachweis einer damaligen {kind}-Ausführung."]
    for number, (stamp, high, et, q, word) in enumerate(samples, 1):
        ms, rest = divmod(stamp, 1_000_000)
        lines.append(f"{kind} #{number} +{ms}.{rest:06d} ms · IN={high} · ET={et} ms · Q={q} · "
                     f"S{circuit.lamp[0]} Soll-QW={word}")
    lines.append(f"STOP · {kind} zurückgesetzt · ET=0 ms · Q=0 · alle berechneten Ausgänge 0.")
    return "\n".join(lines)
