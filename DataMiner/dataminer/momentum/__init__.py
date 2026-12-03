"""Momentum breakout rules layer (pure functions; no nautilus_trader import).

Spec: docs/superpowers/specs/2026-12-02-momentum-breakout-design.md
"""

from ._config import MomentumConfig, config_hash
from ._features import add_features, rs_percentile
from ._prices import TICK, emax_price, round_down_tick, round_up_tick, trigger_price

__all__ = ['MomentumConfig', 'config_hash', 'add_features', 'rs_percentile', 'TICK', 'emax_price', 'round_down_tick', 'round_up_tick',
           'trigger_price']
