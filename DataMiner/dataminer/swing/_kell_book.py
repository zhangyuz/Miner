"""The Kell stages as *Victory in Stock Trading* defines them, as research tags.

Production rules stay in ``_kell.py``; this module adds columns for the test pre-registered in
docs/superpowers/specs/2026-12-05-kell-book-rules-design.md. Nothing here is used by the scan.

Wedge Pop, book context: the first reclaim of the 10/20 EMA (none in the previous 10 sessions)
after a wedge drift, on volume, with the RS line at a 50-session high, and with no uptrend
requirement (the book's pop starts a trend; production needs SMA50 > SMA200).
EMA convergence (rule J): on the bar before the pop, |EMA10 - EMA20| / ATR is in the bottom 20%
of the stock's previous 250 sessions and smaller than 10 sessions earlier.
Median pop volume: volume >= 2x the median of the previous 50 sessions.
"""
from typing import Optional

import numpy as np
import pandas as pd
from numpy.lib.stride_tricks import sliding_window_view
from pandas import DataFrame

from ._kell import MIN_HISTORY, POP_RVOL, kell_frame, reclaim, rs_line_high, wedge_drift

FIRST_RECLAIM = 10
GAP_HISTORY = 250
GAP_PCT = 0.20
GAP_FALLING = 10
MEDIAN_WINDOW = 50


def _own_percentile(x: pd.Series, window: int) -> pd.Series:
    """Fraction of the previous ``window`` values that are <= the current one (NaN before)."""
    v = x.to_numpy(dtype=float)
    out = np.full(len(v), np.nan)
    if len(v) > window:
        past = sliding_window_view(v[:-1], window)          # past[k] = v[k : k + window], before v[k + window]
        cur = v[window:]
        valid = ~np.isnan(past).any(axis=1) & ~np.isnan(cur)
        out[window:] = np.where(valid, (past <= cur[:, None]).mean(axis=1), np.nan)
    return pd.Series(out, index=x.index)


def book_frame(bars: DataFrame, *, rs_rank: Optional[pd.Series],
               market_close: Optional[pd.Series]) -> DataFrame:
    """``kell_frame`` output (market filter off) plus the book's Wedge Pop tags."""
    out = kell_frame(bars, market_ok=None, rs_rank=rs_rank, market_close=market_close)
    c, lo, v = out['close'], out['low'], out['volume']
    history = pd.Series(np.arange(len(out)) >= MIN_HISTORY, index=out.index)
    line_high = (pd.Series(True, index=out.index) if market_close is None
                 else rs_line_high(c, market_close.sort_index()))
    out['reclaim'] = reclaim(out)
    first = out['reclaim'].shift().rolling(FIRST_RECLAIM, min_periods=1).sum().fillna(0) == 0
    base = wedge_drift(out) & out['reclaim'] & (out['clv'] >= 0.5) & first & line_high & history
    out['wedge_pop_book'] = base & (out['rvol'] >= POP_RVOL)
    out['pop_uptrend'] = (c > out['sma200']) & (out['sma50'] > out['sma200'])

    gap = out['ema_gap'] = (out['ema10'] - out['ema20']).abs() / out['atr']
    pct = out['ema_gap_pct'] = _own_percentile(gap, GAP_HISTORY)
    out['ema_tight'] = ((pct <= GAP_PCT) & (gap < gap.shift(GAP_FALLING))).shift(fill_value=False).astype(bool)

    median = v.shift().rolling(MEDIAN_WINDOW).median()
    out['rvol_median'] = v / median.where(median > 0)
    out['wedge_pop_median'] = base & (out['rvol_median'] >= POP_RVOL)
    return out
