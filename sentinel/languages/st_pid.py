"""Pure integer scan transition for the simulator's STD.PID_U16."""

from dataclasses import dataclass


_SCALE = 1_000_000  # Millionths of an output unit.
_NS_PER_MS = 1_000_000


@dataclass(frozen=True)
class PIDState:
    out: int = 0
    error: int = 0
    valid: bool = False
    limit: bool = False
    fault: bool = False
    armed: bool = False
    integral: int = 0
    last_ns: int = 0
    prev_pv: int = 0


def _trunc_div(numerator: int, denominator: int) -> int:
    magnitude = abs(numerator) // denominator
    return -magnitude if numerator < 0 else magnitude


def advance(
    state: PIDState,
    *,
    en: bool,
    pv: int,
    pv_valid: bool,
    sp: int,
    kp: int,
    ki: int,
    kd: int,
    ts_ms: int,
    maximum: int,
    now_ns: int,
) -> PIDState:
    """Advance one scan with validated inputs and a monotonic runtime clock.

    A late but admissible scan takes one fixed TS step and starts the next
    interval at its actual scan time. There is no catch-up or elapsed-time gain.
    """
    if not en:
        return PIDState(armed=True)
    if not state.armed:
        return state  # Waiting for EN=false after reset or a latched fault.
    if not pv_valid:
        return PIDState(fault=True)

    if state.valid:
        elapsed_ns = now_ns - state.last_ns
        period_ns = ts_ms * _NS_PER_MS
        if elapsed_ns > 3 * period_ns:
            return PIDState(fault=True)
        if elapsed_ns < period_ns:
            return state

    ceiling = maximum * _SCALE
    error = sp - pv
    proportional = kp * error * 1000
    derivative = integral = 0  # First calculation is P only.
    if state.valid:
        derivative = _trunc_div(-kd * (pv - state.prev_pv) * _SCALE, ts_ms)
        candidate = min(ceiling, max(0, state.integral + ki * error * ts_ms))
        candidate_sum = proportional + derivative + candidate
        if (candidate_sum > ceiling and error > 0) or (candidate_sum < 0 and error < 0):
            integral = state.integral
        else:
            integral = candidate

    raw = proportional + derivative + integral
    bounded = min(ceiling, max(0, raw))
    return PIDState(
        out=(bounded + _SCALE // 2) // _SCALE,
        error=error,
        valid=True,
        limit=raw != bounded,
        armed=True,
        integral=integral,
        last_ns=now_ns,
        prev_pv=pv,
    )
