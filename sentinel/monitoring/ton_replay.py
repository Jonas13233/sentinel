"""Eine direkte Einschaltverzögerung auf bestätigten historischen Eingängen prüfen."""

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


def _load(source):
    try:
        core = decode_project(source)
        core.program_text.encode("utf-8")
        return core
    except (UnicodeError, RecursionError, OverflowError) as exc:
        raise ValueError("Ungültiges UTF-8-TON-Projekt.") from exc


def _circuit(core, doc, plan):
    name, source, output, pt = core.ton_plan()
    symbols = project_of(core).get("symbols", [])
    mapped, aliases = _bindings(doc["links"], symbols, _resolve(plan))
    keys = ((source[0], "I", source[1]), (output[0], "Q", output[1]))
    if set(mapped) != set(keys):
        raise ValueError("Genau den TON-Eingang und seinen Ausgang symbolisch zuordnen.")
    # Nicht die aufgelöste Zuordnung als ihre eigene Referenz verwenden.
    for entry in doc["links"]:
        key = next(k for k in keys if k[1] == entry["port"])
        if (aliases[key] != entry["symbol"]
                or mapped[key] != (entry["address"], entry["port"], 1 << entry["bit"])):
            raise ValueError("TON-Zuordnung weicht von der Kanaldatei ab.")
    return _Circuit(name, source, output, pt, *(mapped[k] for k in keys))


def _reset(core, name):
    return (core.mode == "STOP" and core.confirms_words() is True
            and core.confirms_ton(name, start_ns=None, et=0, q=False) is True)


def _stop(core, name):
    try:
        stop_private(core.set_mode, "STOP")
    finally:
        if not _reset(core, name):
            # Nur die Rücksetzung nachholen. Auch bei erfolgreichem zweiten
            # STOP die Probe verwerfen, keinen Scan wiederholen.
            stop_private(core.set_mode, "STOP")
            if not _reset(core, name):
                raise ScanError("TON-STOP auch beim zweiten Versuch nicht bestätigt.")
            raise ScanError("TON-STOP erst beim zweiten Versuch bestätigt. Probe verworfen.")


def _run(core, circuit, checked, backend):
    name, (src, bit), (out, mask), pt, (station, _, contact), (_, _, lamp) = circuit
    count = checked.summary.rounds
    if not 1 <= count <= 256 or len(checked.starts) != count or len(checked.images) != count:
        raise ValueError("Unvollständige TON-Eingangsfolge.")
    if backend is not None and core.enable_rust_scan(backend) is not True:
        raise ScanError("Rust-Timer nicht verfügbar. Kein Ersatzlauf.")
    if (not _reset(core, name) or type(core.stop_generation) is not int or core.stop_generation != 0
            or core.confirms_words(scans=0) is not True):
        raise ScanError("TON-Anfangszustand nicht bestätigt.")
    start = None
    samples = []
    try:
        core.set_mode("RUN", expected_stop_generation=0)
        for number, (stamp, image) in enumerate(zip(checked.starts, checked.images), 1):
            high = bool(int.from_bytes(dict(image)[station], "little") & contact)
            inputs = dict.fromkeys(core.addresses, 0)
            inputs[src] = bit if high else 0
            # Referenz in ns aus dem ersten hohen Abtastwert, unabhängig von
            # st_blocks.advance und vom nativen Timerabbild. Keine Interpolation.
            if not high:
                start = None
            elif start is None:
                start = stamp
            elapsed = stamp - start if high else 0
            et = min(pt, elapsed // 1_000_000)
            q = high and elapsed >= pt * 1_000_000
            expected = dict.fromkeys(core.addresses, 0)
            expected[out] = mask if q else 0
            native = backend is not None
            if core.native_scan_bound is not native:
                raise ScanError("TON-Kernwahl vor der Übernahme geändert.")
            actual = core.scan(inputs.copy(), now_ns=stamp)
            if (not _same_words(actual, expected) or core.native_scan_bound is not native
                    or core.confirms_run_at(stamp) is not True
                    or core.confirms_words(inputs=inputs, outputs=expected, scans=number) is not True
                    or core.confirms_ton(name, start_ns=start, et=et, q=q) is not True):
                raise ScanError(f"TON-Runde {number}: Zeit, Timerzustand oder Prozessabbild nicht bestätigt.")
            samples.append((stamp, int(high), et, int(q), lamp if q else 0))
    finally:
        _stop(core, name)
    if (type(core.stop_generation) is not int or core.stop_generation != 1
            or core.confirms_words(inputs=inputs, scans=count) is not True):
        raise ScanError("TON-STOP oder letztes Eingangsbild nicht bestätigt.")
    return tuple(samples)


def compare(source, mapping, checked, *, rust=False):
    """Erst nach ST-STOP aufrufen. Ausschließlich einen getrennten privaten Kern verwenden."""
    doc, plan = _bound_mapping(source, mapping, "TON")
    if plan != checked.plan:
        raise ValueError("Master, Stationen, Reihenfolge oder Typen weichen vom historischen Plan ab.")
    core = _load(source)
    circuit = _circuit(core, doc, plan)
    samples = _run(core, circuit, checked, None)
    if rust:
        from sentinel.native.rust_scan import RustScan

        # Nur dieser explizite Offline-Vergleich erzwingt auch den kleinen Plan.
        other = _load(source)
        if (_circuit(other, doc, plan) != circuit
                or _run(other, circuit, checked, RustScan(force=True)) != samples):
            raise ScanError("Rust- und Python-Probe stimmen nicht überein.")
    engine = "Python und Rust gleich" if rust else "Python"
    lines = [f"Getrennte TON-Probe · {engine} · keine Ausgabe an den Bus",
             f"TON-Projekt SHA-256: {_digest(source)}", f"Kanaldatei SHA-256: {_digest(mapping)}",
             f"{_name(circuit.contact)} → {circuit.name} (PT={circuit.pt} ms) → {_name(circuit.lamp)}",
             "Nur abgetastete Eingänge und Startzeiten · kein Nachweis einer damaligen TON-Ausführung."]
    for number, (stamp, high, et, q, word) in enumerate(samples, 1):
        ms, rest = divmod(stamp, 1_000_000)
        lines.append(f"TON #{number} +{ms}.{rest:06d} ms · IN={high} · ET={et} ms · Q={q} · "
                     f"S{circuit.lamp[0]} Soll-QW={word}")
    lines.append("STOP · TON zurückgesetzt · ET=0 ms · Q=0 · alle berechneten Ausgänge 0.")
    return "\n".join(lines)
