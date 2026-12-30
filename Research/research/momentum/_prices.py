"""Tick rounding for every price the rules emit (US equities ≥ $1: tick = $0.01)."""

from __future__ import annotations

import math

from ._config import MomentumConfig

TICK = 0.01
_EPS = 1e-9  # absorbs binary float noise such as 0.1 + 0.2 = 0.30000000000000004


def round_up_tick(x: float, tick: float = TICK) -> float:
    """Smallest tick multiple ≥ x (entry-side prices)."""
    steps = math.ceil(x / tick - _EPS)
    return round(steps * tick, 10)


def round_down_tick(x: float, tick: float = TICK) -> float:
    """Largest tick multiple ≤ x (Emax and stops)."""
    steps = math.floor(x / tick + _EPS)
    return round(steps * tick, 10)


def trigger_price(pivot: float) -> float:
    """ENTRY-02 in phase A: T = pivot + 1 tick, rounded up."""
    return round_up_tick(pivot + TICK)


def emax_price(t: float, adr20: float, cfg: MomentumConfig) -> float:
    """ENTRY-03: Emax = round_down(min(T×1.005, T + 0.2×ADR20×T))."""
    return round_down_tick(min(t * (1 + cfg.emax_pct), t + cfg.emax_adr_frac * adr20 * t))
