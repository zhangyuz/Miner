"""Stage-1 entry features (spec docs/superpowers/specs/2026-12-06-kell-entry-research-design.md, Candidate features).

Every value on bar i uses information up to bar i's close. Windows that are not full give NaN, never 0.
"""

from __future__ import annotations

import numpy as np
import pandas as pd
from pandas import DataFrame

FEATURES = ('F1', 'F2', 'F3', 'F4', 'F5', 'F6', 'F7', 'F8')
DIRECTION = {'F1': +1, 'F2': -1, 'F3': +1, 'F4': -1, 'F5': +1, 'F6': +1, 'F7': -1, 'F8': +1}
HIGH_WINDOW, TREND_WINDOW, VOL_WINDOW, QUIET_WINDOW = 252, 126, 50, 5


def entry_features(bars: DataFrame) -> DataFrame:
    """F1-F7 per bar from daily OHLCV (F8 comes from sector_breadth)."""
    o, h, lo, c, v = (bars[k].astype(float) for k in ('open', 'high', 'low', 'close', 'volume'))
    top = h.rolling(HIGH_WINDOW).max()
    prior_v = v.shift(1)
    base_v = prior_v.rolling(VOL_WINDOW).mean()
    rng = h - lo
    out = DataFrame(index=bars.index)
    out['F1'] = c / top
    out['F2'] = prior_v.rolling(QUIET_WINDOW).mean() / base_v
    out['F3'] = v / base_v
    out['F4'] = (o / c.shift(1) - 1).abs()
    out['F5'] = ((c - lo) / rng.where(rng > 0)).fillna(0.5).where(rng.notna())
    out['F6'] = c / c.shift(TREND_WINDOW) - 1
    out['F7'] = pd.Series(_sessions_since_max(h.to_numpy(), HIGH_WINDOW), index=bars.index).where(top.notna())
    return out


def _sessions_since_max(x: np.ndarray, window: int) -> np.ndarray:
    """Sessions since the most recent bar holding the max of the trailing `window` values (NaN before a full
    window)."""
    out = np.full(len(x), np.nan)
    if len(x) < window:
        return out
    w = np.lib.stride_tricks.sliding_window_view(x, window)[:, ::-1]  # newest first
    out[window - 1:] = np.argmax(np.where(np.isnan(w), -np.inf, w), axis=1)
    return out


def sector_breadth(closes: DataFrame, sectors: dict) -> DataFrame:
    """dates x sector: share of the sector's names with close > SMA50; names without 50 bars are not counted."""
    sma = closes.rolling(VOL_WINDOW).mean()
    above = (closes > sma).astype(float).where(sma.notna())
    by = pd.Series({t: sectors.get(t) for t in closes.columns}).dropna()
    return DataFrame({s: above[list(g.index)].mean(axis=1) for s, g in by.groupby(by)})
