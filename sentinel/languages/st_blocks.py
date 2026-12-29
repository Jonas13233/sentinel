"""Reine Zustandsübergänge für Standard-FBs im ST-Simulator."""

from __future__ import annotations

from dataclasses import dataclass


PINS: dict[str, dict[str, str]] = {
    "R_TRIG": {"CLK": "BOOL"},
    "F_TRIG": {"CLK": "BOOL"},
    "TON": {"IN": "BOOL", "PT": "TIME"},
    "TOF": {"IN": "BOOL", "PT": "TIME"},
    "TP": {"IN": "BOOL", "PT": "TIME"},
    "CTU": {"CU": "BOOL", "R": "BOOL", "PV": "INT"},
    "CTD": {"CD": "BOOL", "LD": "BOOL", "PV": "INT"},
}

_NS_PER_MS = 1_000_000


@dataclass(frozen=True)
class BlockState:
    q: bool = False
    et: int = 0
    cv: int = 0
    _input_high: bool = False
    _start_ns: int | None = None


def _elapsed_ms(start_ns: int, now_ns: int, pt: int) -> int:
    return min((now_ns - start_ns) // _NS_PER_MS, pt)


def advance(kind: str, previous: BlockState, pins: dict[str, bool | int],
            now_ns: int) -> BlockState:
    """Wertet typgeprüfte Pins mit einer monotonen Scanzeit aus; PT und ET in ms."""
    was_high = previous._input_high
    if kind in ("R_TRIG", "F_TRIG"):
        high = bool(pins["CLK"])
        q = high and not was_high if kind == "R_TRIG" else was_high and not high
        return BlockState(q=q, _input_high=high)

    if kind == "CTU":
        high = bool(pins["CU"])
        pv = int(pins["PV"])
        cv = previous.cv
        if pins["R"]:
            cv = 0
        elif high and not was_high and cv < pv:
            cv += 1
        return BlockState(q=cv >= pv, cv=cv, _input_high=high)

    if kind == "CTD":
        high = bool(pins["CD"])
        cv = previous.cv
        if pins["LD"]:
            cv = int(pins["PV"])
        elif high and not was_high and cv > 0:
            cv -= 1
        return BlockState(q=cv == 0, cv=cv, _input_high=high)

    if kind not in ("TON", "TOF", "TP"):
        raise ValueError(f"Unbekannter Standard-FB: {kind}")

    high = bool(pins["IN"])
    pt = int(pins["PT"])
    start = previous._start_ns

    if kind == "TON":
        if not high:
            return BlockState()
        if start is None:
            start = now_ns
        et = _elapsed_ms(start, now_ns, pt)
        return BlockState(q=et == pt, et=et, _input_high=True, _start_ns=start)

    if kind == "TOF":
        if high:
            return BlockState(q=True, _input_high=True)
        if was_high:
            start = now_ns
        if start is None:
            return BlockState()
        et = _elapsed_ms(start, now_ns, pt)
        return BlockState(q=et < pt, et=et, _start_ns=start)

    # TP: Bis einschließlich des Scans, der den Ablauf feststellt, kein Neustart.
    if start is None:
        if not high or was_high or pt == 0:
            return BlockState(_input_high=high)
        start = now_ns
    et = _elapsed_ms(start, now_ns, pt)
    if et == pt and not high:
        return BlockState()
    return BlockState(q=et < pt, et=et, _input_high=high, _start_ns=start)
