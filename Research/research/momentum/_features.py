"""PRD §04 feature dictionary. Windows count sessions; any NaN in a window yields NaN (never zero)."""

from __future__ import annotations

import numpy as np
import pandas as pd
from pandas import DataFrame

from ._config import MomentumConfig

ATR_PERIOD = 14
RANGE_WINDOW = 20  # ADR20, ADDV20, ADV20
SMA_WINDOWS = (10, 20, 50, 200)
YEAR = 252  # sessions in the 52-week high/low


def _wilder(values: np.ndarray, period: int) -> np.ndarray:
    """Wilder smoothing seeded with the simple mean of the first `period` values; NaN restarts the seed."""
    out = np.full(len(values), np.nan)
    prev, run = np.nan, []
    for i, v in enumerate(values):
        if np.isnan(v):
            prev, run = np.nan, []
        elif np.isnan(prev):
            run.append(v)
            if len(run) == period:
                prev = out[i] = sum(run) / period
        else:
            prev = out[i] = (prev * (period - 1) + v) / period
    return out


def add_features(bars: DataFrame, cfg: MomentumConfig) -> DataFrame:
    """Return a copy of `bars` with r_n, adr20, tr, atr14, addv20, adv20 sma10/20/50/200 and hi252/lo252 added.

    `bars` holds split-adjusted open/high/low/close/volume plus raw_close/raw_volume (as traded that day).
    """
    out = bars.copy()
    close, high, low = out['close'], out['high'], out['low']
    for n in cfg.rs_windows:
        out[f'r{n}'] = close / close.shift(n) - 1
    out['adr20'] = (high / low - 1).rolling(RANGE_WINDOW).mean()
    prev_close = close.shift(1)
    ranges = pd.concat([high - low, (high - prev_close).abs(), (low - prev_close).abs()], axis=1)
    out['tr'] = ranges.max(axis=1, skipna=True).where(high.notna() & low.notna())
    out['atr14'] = _wilder(out['tr'].to_numpy(float), ATR_PERIOD)
    out['addv20'] = (out['raw_close'] * out['raw_volume']).rolling(RANGE_WINDOW).mean()
    out['adv20'] = out['raw_volume'].rolling(RANGE_WINDOW).mean()
    for n in SMA_WINDOWS:
        out[f'sma{n}'] = close.rolling(n).mean()
    out['hi252'], out['lo252'] = high.rolling(YEAR).max(), low.rolling(YEAR).min()
    return out


def rs_percentile(returns: DataFrame, min_n: int) -> DataFrame:
    """Per date (row): ascending average rank → (rank−1)/(N−1) over non-NaN names; NaN when N < min_n."""
    ranks = returns.rank(axis=1, method='average')
    n = returns.notna().sum(axis=1)
    pct = ranks.sub(1).div((n - 1).replace(0, np.nan), axis=0)
    return pct.where(n >= min_n, axis=0)
