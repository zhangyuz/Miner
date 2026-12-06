"""Loose exits for the Kell signals (docs/superpowers/specs/2026-12-06-kell-loose-exits-design.md).

A trade keeps production entry and initial stop. The stop is hit intraday (fills at min(stop, open));
a close below the trail line, or the close of the ``cap``-th session after the signal bar, sells at
the next open. Trail ``ema20`` is production's line; ``sma50`` is min(EMA20, SMA50), never tighter
than EMA20. ``cap=None`` lets the stop and the trail alone end the trade. ``ema20/30`` is E0.
"""
from typing import Optional, Tuple

import numpy as np

from ._kell import MIN_RISK_ATR
from ._kell_research import ExitResult

TRAILS = ('ema20', 'sma50')
CAPS = (30, 60, 120, None)
HORIZONS = {'A': 60, 'B': 120, 'C': None}
E0 = 'ema20/30'


def name(trail: str, cap: Optional[int]) -> str:
    return f'{trail}/{cap or "none"}'


GRID = tuple(name(t, c) for c in CAPS for t in TRAILS)


def parse(exit_name: str) -> Tuple[str, Optional[int]]:
    trail, cap = exit_name.split('/')
    return trail, None if cap == 'none' else int(cap)


def loose_exit(o, lo, c, ema20, sma50, atr, i: int, stop: float, trail: str, cap: Optional[int]) -> ExitResult:
    """Replay the trade signalled on bar ``i`` with initial ``stop`` under ``trail`` / ``cap``."""
    if trail not in TRAILS:
        raise ValueError(f'unknown trail {trail!r}')
    n = len(c)
    if i + 1 >= n:
        return ExitResult(np.nan, np.nan, -1, 'open')
    entry = o[i + 1]
    if not entry - stop >= MIN_RISK_ATR * atr[i]:
        return ExitResult(np.nan, np.nan, -1, 'skipped')
    risk = (entry - stop) / entry
    line = ema20 if trail == 'ema20' else np.fmin(ema20, sma50)
    last = n - 1 if cap is None else min(i + cap, n - 1)
    for j in range(i + 1, last + 1):
        if lo[j] <= stop:
            return ExitResult(min(stop, o[j]) / entry - 1, risk, j, 'stop')
        broke = c[j] < line[j]
        if broke or j == i + (cap or -1):
            if j + 1 >= n:
                return ExitResult(np.nan, np.nan, -1, 'open')
            return ExitResult(o[j + 1] / entry - 1, risk, j + 1, 'trail' if broke else 'time')
    return ExitResult(np.nan, np.nan, -1, 'open')
