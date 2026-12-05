"""Program-v2 entry gates (spec docs/superpowers/specs/2026-12-04-momentum-breakout-health-design.md).

Both read only closes up to the signal day. Constants are pre-registered, not tuned.
"""
from __future__ import annotations

import numpy as np
import pandas as pd
from pandas import DataFrame

from ._sim import mark_at

HEALTH_WINDOW = 20  # sessions of breakout entries averaged
FAST_SMA, SLOW_SMA, SLOPE = 10, 20, 5


def breakout_health(pairs, sessions: pd.DatetimeIndex, window: int = HEALTH_WINDOW) -> pd.Series:
    """Per session d: mean net R, marked at d's close, of the trades entered in the `window` sessions up to d
    (closed ones at their realised R). NaN where no trade entered in that window."""
    sums, counts = np.zeros(len(sessions)), np.zeros(len(sessions))
    for _, trade in pairs:
        start = sessions.searchsorted(trade.entry_date)
        for i in range(start, min(start + window, len(sessions))):
            sums[i] += mark_at(trade, sessions[i]).r_net
            counts[i] += 1
    with np.errstate(invalid='ignore', divide='ignore'):
        return pd.Series(sums / counts, index=sessions)


def qqq_fast_ok(qqq: DataFrame, day) -> bool:
    """QQQ SMA10 above SMA20 at the close of `day`, and both above their values SLOPE sessions earlier."""
    close = qqq['close'].loc[:day]
    fast, slow = close.rolling(FAST_SMA).mean(), close.rolling(SLOW_SMA).mean()
    now, before = (pd.DataFrame({'fast': fast, 'slow': slow}).shift(lag).iloc[-1] for lag in (0, SLOPE))
    return bool(now['fast'] > now['slow'] and now['fast'] > before['fast'] and now['slow'] > before['slow'])  # NaN → False
