"""The Kell stages as *Victory in Stock Trading* defines them, as research tags.

Production rules stay in ``_kell.py``; this module adds columns for the test pre-registered in
docs/superpowers/specs/2026-12-05-kell-book-rules-design.md. Nothing here is used by the scan.

Wedge Pop, book context: the first reclaim of the 10/20 EMA (none in the previous 10 sessions)
after a wedge drift, on volume, with the RS line at a 50-session high, and with no uptrend
requirement (the book's pop starts a trend; production needs SMA50 > SMA200).
EMA convergence (rule J): on the bar before the pop, |EMA10 - EMA20| / ATR is in the bottom 20%
of the stock's previous 250 sessions and smaller than 10 sessions earlier.
Median pop volume: volume >= 2x the median of the previous 50 sessions.

EMA Crossback, book (rule M): a reclaim (close in the upper half) within the previous 15
sessions, every low after it through yesterday above EMA10, and today the first touch: low <=
EMA10 with the close above EMA20. ``ema_pullback`` is production's crossback without its RS filter.
Trend stage: extension episodes (close >= EMA10 + 2 ATR, ended by a low touching EMA10) since the
last close below SMA50.
Filters: ``liquid_book`` close >= $10 and 50-day mean share volume >= 1M; ``spx_ok`` ^SPX above
its 200-day SMA; ``qqq_ok`` QQQ above its EMA20. A missing index date fails its filter.
"""
from typing import Optional

import numpy as np
import pandas as pd
from numpy.lib.stride_tricks import sliding_window_view
from pandas import DataFrame

from dataminer.swing._kell import MIN_HISTORY, POP_RVOL, kell_frame, market_uptrend, reclaim, rs_line_high, wedge_drift

FIRST_RECLAIM = 10
GAP_HISTORY = 250
GAP_PCT = 0.20
GAP_FALLING = 10
MEDIAN_WINDOW = 50
CROSSBACK_WINDOW = 15
EXTENSION_ATR = 2.0
MIN_PRICE = 10.0
MIN_SHARES = 1_000_000
SHARES_WINDOW = 50
QQQ_EMA = 20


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


def extension_count(close, low, ema10, atr, sma50) -> np.ndarray:
    """Extension episodes started before each bar, counted since the last close below SMA50."""
    n = len(close)
    out = np.zeros(n, dtype=int)
    count, in_episode = 0, False
    for i in range(n):
        out[i] = count
        if close[i] < sma50[i]:
            count, in_episode = 0, False
            continue
        if in_episode and low[i] <= ema10[i]:
            in_episode = False
        if not in_episode and close[i] >= ema10[i] + EXTENSION_ATR * atr[i]:
            count, in_episode = count + 1, True
    return out


def _index_ok(ok: Optional[pd.Series], index: pd.Index) -> pd.Series:
    return (pd.Series(True, index=index) if ok is None
            else ok.reindex(index).fillna(False).astype(bool))


def book_frame(bars: DataFrame, *, rs_rank: Optional[pd.Series], market_close: Optional[pd.Series],
               spx_close: Optional[pd.Series] = None, qqq_close: Optional[pd.Series] = None) -> DataFrame:
    """``kell_frame`` output (market and RS filters off) plus the book's tags.

    ``rs_rank`` is only carried in the ``rs`` column; research applies the RS filter itself.
    ``spx_close`` / ``qqq_close`` set ``spx_ok`` / ``qqq_ok``; None leaves them True (tests only).
    """
    out = kell_frame(bars, market_ok=None, rs_rank=None, market_close=market_close)
    out['rs'] = np.nan if rs_rank is None else rs_rank.reindex(out.index)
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

    e10, e20 = out['ema10'], out['ema20']
    bar = pd.Series(np.arange(len(out)), index=out.index, dtype=float)
    last_reclaim = bar.where(out['reclaim'] & (out['clv'] >= 0.5)).ffill().shift()   # before today
    last_touch = bar.where(lo <= e10).ffill().shift().fillna(-1)                       # before today
    since = bar - last_reclaim
    out['crossback_book'] = ((since >= 1) & (since <= CROSSBACK_WINDOW) & (last_touch <= last_reclaim)
                             & (lo <= e10) & (c > e20) & history)
    out['ema_pullback'] = out['ema_crossback']
    out['extensions'] = extension_count(c.to_numpy(), lo.to_numpy(), e10.to_numpy(), out['atr'].to_numpy(),
                                        out['sma50'].to_numpy())
    out['liquid_book'] = (c >= MIN_PRICE) & (v.rolling(SHARES_WINDOW).mean() >= MIN_SHARES)
    out['spx_ok'] = _index_ok(None if spx_close is None else market_uptrend(spx_close.sort_index()), out.index)
    qqq = None if qqq_close is None else qqq_close.sort_index()
    out['qqq_ok'] = _index_ok(None if qqq is None else qqq > qqq.ewm(span=QQQ_EMA, adjust=False).mean(), out.index)
    return out
