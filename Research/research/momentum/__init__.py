"""Momentum breakout rules layer (pure functions; no nautilus_trader import).

Spec: docs/superpowers/specs/2026-12-02-momentum-breakout-design.md
"""

from ._audit import audit_frame, read_raw_docs, read_snapshot, restore_prices, valid_window, write_snapshot
from ._config import MomentumConfig, config_hash
from ._features import add_features, rs_percentile
from ._costs import cost_per_side
from ._validate import (assign_segment, block_bootstrap, control_setup, donchian_signals, matched_controls,
                        paired_diff, rs_trend_signals, segments, veto)
from ._portfolio import PortfolioLimits, PortfolioResult, regime_ok, run_portfolio
from ._sim import Trade, mark_at, simulate_from_entry, simulate_trade
from ._setup import Setup, build_watchlist, detect_setup, setup_id
from ._scan import eligible_mask, prepare_panel, scan_all, scan_day
from ._prices import TICK, emax_price, round_down_tick, round_up_tick, trigger_price

__all__ = ['assign_segment', 'block_bootstrap', 'control_setup', 'donchian_signals', 'matched_controls',
           'paired_diff', 'rs_trend_signals', 'segments', 'veto',
           'mark_at', 'simulate_from_entry',
           'PortfolioLimits', 'PortfolioResult', 'regime_ok', 'run_portfolio',
           'cost_per_side', 'Trade', 'simulate_trade',
           'Setup', 'build_watchlist', 'detect_setup', 'setup_id',
           'eligible_mask', 'prepare_panel', 'scan_all', 'scan_day',
           'audit_frame', 'read_raw_docs', 'read_snapshot', 'restore_prices', 'valid_window', 'write_snapshot',
           'MomentumConfig', 'config_hash', 'add_features', 'rs_percentile', 'TICK', 'emax_price', 'round_down_tick', 'round_up_tick',
           'trigger_price']
