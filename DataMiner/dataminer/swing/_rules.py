"""Uptrend RSI(2) pullback rules, shared by the daily scanner and the backtest.

Setup (on a completed daily bar ``i``):
  close > EMA200, RSI(2) < 10, and at least 200 bars of history.
Trade:
  buy at the open of session ``i + 1``; sell at the first close above EMA5 from the
  entry session on, or at the close ``MAX_HOLD`` sessions after the entry session.
Optional protective stop: ``STOP_ATR`` x ATR(14) of the signal bar below the entry.

The backtest on 498 current S&P 500 members and on ^SPX/^NDX/^RUT (2000-2026) is in
docs/plans/2026-12-01-swing-pullback.md.
"""
from dataclasses import dataclass

import numpy as np
import pandas as pd
from pandas import DataFrame

TREND_SPAN = 200
EXIT_SPAN = 5
RSI_PERIOD = 2
RSI_THRESHOLD = 10.0
ATR_PERIOD = 14
MAX_HOLD = 10
STOP_ATR = 3.0
RS_LOOKBACK = 63
# Relative-strength tiers (percentile of RS_LOOKBACK excess return): 2 = top 10%, 1 = top 20%.
# Backtest 2000-2026: all setups +0.39%/trade, tier 1+ +0.64%, tier 2 +0.83%.
TIER_RANKS = ((2, 0.9), (1, 0.8))
MIN_HISTORY = TREND_SPAN


def _wilder(series: pd.Series, period: int) -> pd.Series:
    return series.ewm(alpha=1 / period, adjust=False).mean()


def add_indicators(bars: DataFrame) -> DataFrame:
    """Add ``ema5``, ``ema200``, ``rsi2``, ``atr`` and ``setup`` to daily OHLC bars (sorted by date)."""
    out = bars.copy()
    close = out['close']
    out['ema5'] = close.ewm(span=EXIT_SPAN, adjust=False, min_periods=1).mean()
    out['ema200'] = close.ewm(span=TREND_SPAN, adjust=False, min_periods=1).mean()
    delta = close.diff()
    gain = _wilder(delta.clip(lower=0), RSI_PERIOD)
    loss = _wilder((-delta).clip(lower=0), RSI_PERIOD)
    with np.errstate(divide='ignore', invalid='ignore'):
        out['rsi2'] = 100 - 100 / (1 + gain / loss)
    out.loc[(loss == 0) & (gain > 0), 'rsi2'] = 100.0
    prev = close.shift()
    true_range = pd.concat([out['high'] - out['low'], (out['high'] - prev).abs(),
                            (out['low'] - prev).abs()], axis=1).max(axis=1)
    out['atr'] = _wilder(true_range, ATR_PERIOD)
    history = np.arange(len(out)) >= MIN_HISTORY
    out['setup'] = history & (close > out['ema200']).to_numpy() & (out['rsi2'] < RSI_THRESHOLD).to_numpy()
    return out


@dataclass(frozen=True)
class Trade:
    signal_index: int
    entry_index: int
    entry: float
    exit_index: int | None   # None while the trade is still open
    exit: float | None
    reason: str               # 'ema5', 'time', 'stop' or 'open'
    stop: float


def simulate_trade(bars: DataFrame, i: int, use_stop: bool = False) -> Trade | None:
    """Follow the trade from signal bar ``i`` (bars must come from ``add_indicators``)."""
    if i + 1 >= len(bars):
        return None
    o, c, lo, ema5 = (bars[k].to_numpy() for k in ('open', 'close', 'low', 'ema5'))
    entry = float(o[i + 1])
    stop = entry - STOP_ATR * float(bars['atr'].iat[i])
    last = min(i + 1 + MAX_HOLD, len(bars) - 1)
    for j in range(i + 1, last + 1):
        if use_stop and lo[j] <= stop:
            return Trade(i, i + 1, entry, j, float(min(stop, o[j])), 'stop', stop)
        if c[j] > ema5[j]:
            return Trade(i, i + 1, entry, j, float(c[j]), 'ema5', stop)
        if j == i + 1 + MAX_HOLD:
            return Trade(i, i + 1, entry, j, float(c[j]), 'time', stop)
    return Trade(i, i + 1, entry, None, None, 'open', stop)


def rs_tier(rank) -> int:
    """2 (top 10%), 1 (top 20%) or 0 for a relative-strength percentile (None/NaN -> 0)."""
    if rank is None or rank != rank:
        return 0
    return next((tier for tier, floor in TIER_RANKS if rank > floor), 0)


def relative_strength_rank(closes: DataFrame) -> DataFrame:
    """Percentile rank (0-1) of each ticker's ``RS_LOOKBACK``-session return minus the
    equal-weight universe return. ``closes``: one column per ticker, rows by date."""
    market = (1 + closes.pct_change(fill_method=None).mean(axis=1, skipna=True).fillna(0)).cumprod()
    excess = closes.pct_change(RS_LOOKBACK, fill_method=None).sub(market.pct_change(RS_LOOKBACK), axis=0)
    return excess.rank(axis=1, pct=True)
