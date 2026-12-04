"""Frozen parameters for the momentum breakout rules (PRD §15 parameter registry)."""

from __future__ import annotations

import dataclasses
import hashlib
import json
from dataclasses import dataclass


FILLS = ('emax', 'trigger', 'stop_market')


@dataclass(frozen=True)
class MomentumConfig:
    """Every rule threshold in one place. Defaults are PRD values; changing one changes config_hash."""
    # SCAN-01 universe
    min_price: float = 5.0
    min_addv: float = 5_000_000.0
    min_history: int = 127
    min_universe: int = 100
    # SCAN-02 strength
    rs_windows: tuple[int, ...] = (21, 63, 126)
    rs_min: float = 0.98
    adr_min: float = 0.04
    # SETUP-01 consolidation
    base_min: int = 10
    base_max: int = 42
    impulse_min: float = 0.30
    impulse_min_days: int = 3
    max_pullback: float = 0.25
    max_contraction: float = 0.75
    ma_touch: float = 1.03
    ma_hold: float = 0.97
    pivot_min_of_high: float = 0.95
    max_early_break: float = 1.02
    # ENTRY-03 worst acceptable fill
    emax_pct: float = 0.005
    emax_adr_frac: float = 0.2
    # EXIT-02/03
    reduce_day: int = 4
    reduce_frac: float = 0.4
    trend_sma: int = 10
    gap_rule: bool = True  # ENTRY-05 gap > 1×ADR20 rejects; False only for the no_gap_rule ablation
    fill: str = 'emax'  # minute entries: 'emax' (worst fill), 'trigger' (max(T, trigger-minute open), ≤ Emax) or
    # 'stop_market' (max(T, trigger-minute open), no limit; risk measured from the fill)
    emax_cap: bool = False  # 'stop_market' only: skip a fill above Emax (research program filter)
    trend_filter: bool = False  # trade only trend leaders (_trend.is_trend_leader on the signal day)
    orh_minutes: int = 0  # minute entries: also require a break of the first N-minute opening range high (0 = off)
    entry_cutoff_min: int = 0  # minute entries: no entry N or more minutes after 09:30 (0 = off)
    rvol_min: float = 0.0  # minute entries: cumulative venue volume ≥ rvol_min × expected by then (0 = off)

    def __post_init__(self) -> None:
        if self.fill not in FILLS:
            raise ValueError(f'fill must be one of {FILLS}')
    # SCAN-03 / SETUP-03
    watchlist_max: int = 50
    price_basis_version: int = 1


def config_hash(cfg: MomentumConfig) -> str:
    """First 16 hex chars of sha256 over the sorted-key JSON of the config."""
    payload = json.dumps(dataclasses.asdict(cfg), sort_keys=True)
    return hashlib.sha256(payload.encode()).hexdigest()[:16]
