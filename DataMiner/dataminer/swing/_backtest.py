"""Backtest of the pullback rules against a matched baseline.

Every trade enters at the next session's open and exits by the same rules (first close
above EMA5, time cap, optional stop). The baseline takes that trade on every bar in an
uptrend; the pullback takes it only on setup bars. Comparing the two removes most of the
survivorship lift that any long trade on today's index members has.
"""
from typing import Dict, Mapping, Optional, Sequence, Tuple

import numpy as np
import pandas as pd
from pandas import DataFrame

from ._rules import (MAX_HOLD, MIN_HISTORY, STOP_ATR, TIER_RANKS,
                     add_indicators, relative_strength_rank)

DEFAULT_PERIODS: Tuple[Tuple[str, str, str], ...] = (
    ('2000-2012', '2000-01-01', '2012-12-31'),
    ('2013-2019', '2013-01-01', '2019-12-31'),
    ('2020-now', '2020-01-01', '2100-01-01'),
)


def trade_returns(bars: DataFrame, use_stop: bool = False, cost: float = 0.0005) -> np.ndarray:
    """Net return of the trade signalled on every bar (NaN when it cannot complete)."""
    o, c, lo, ema5, atr = (bars[k].to_numpy() for k in ('open', 'close', 'low', 'ema5', 'atr'))
    n = len(c)
    out = np.full(n, np.nan)
    for i in range(n - MAX_HOLD - 2):
        entry = o[i + 1]
        stop = entry - STOP_ATR * atr[i] if use_stop else -np.inf
        for j in range(i + 1, i + MAX_HOLD + 2):
            if lo[j] <= stop:
                out[i] = min(stop, o[j]) / entry - 1
                break
            if c[j] > ema5[j] or j == i + 1 + MAX_HOLD:
                out[i] = c[j] / entry - 1
                break
    return out - 2 * cost


def _stats(x: np.ndarray) -> Dict[str, float]:
    if len(x) == 0:
        return {'n': 0, 'win%': np.nan, 'avg%': np.nan, 'profit_factor': np.nan, 'p5%': np.nan}
    wins, losses = x[x > 0].sum(), -x[x <= 0].sum()
    return {'n': int(len(x)), 'win%': 100 * float((x > 0).mean()), 'avg%': 100 * float(x.mean()),
            'profit_factor': float(wins / losses) if losses > 0 else np.inf,
            'p5%': 100 * float(np.percentile(x, 5))}


def evaluate(frames: Mapping[str, DataFrame], periods: Sequence[Tuple[str, str, str]] = DEFAULT_PERIODS,
             use_stop: bool = False, cost: float = 0.0005, with_rank: bool = True,
             start: Optional[str] = None) -> DataFrame:
    """Per-trade statistics for baseline, pullback and (optionally) pullback by RS tier."""
    ranks = None
    if with_rank and len(frames) > 1:
        ranks = relative_strength_rank(pd.DataFrame({t: f['close'] for t, f in frames.items()}).sort_index())
    buckets: Dict[str, list] = {}
    for ticker, raw in frames.items():
        if len(raw) < MIN_HISTORY + MAX_HOLD + 2:
            continue
        bars = add_indicators(raw.sort_index())
        ret = trade_returns(bars, use_stop, cost)
        dates = bars.index
        usable = ~np.isnan(ret) & (np.arange(len(bars)) >= MIN_HISTORY)
        if start:
            usable &= dates >= pd.Timestamp(start)
        uptrend = usable & (bars['close'] > bars['ema200']).to_numpy()
        setups = {'baseline (close > EMA200)': uptrend, 'pullback (RSI2 < 10)': usable & bars['setup'].to_numpy()}
        if ranks is not None:
            # rank known at the signal close
            rank = ranks[ticker].reindex(dates).to_numpy()
            for tier, floor in sorted(TIER_RANKS):
                stars = '★' * tier
                setups[f'pullback {stars} (RS top {100 - round(100 * floor)}%)'] = \
                    setups['pullback (RSI2 < 10)'] & (rank > floor)
        for name, mask in setups.items():
            buckets.setdefault(name, []).append((dates[mask], ret[mask]))
    rows = []
    for name, parts in buckets.items():
        dates = pd.DatetimeIndex(np.concatenate([p[0].to_numpy() for p in parts])) if parts else pd.DatetimeIndex([])
        ret = np.concatenate([p[1] for p in parts]) if parts else np.array([])
        rows.append({'setup': name, 'period': 'all', **_stats(ret)})
        for label, lo, hi in periods:
            sel = (dates >= pd.Timestamp(lo)) & (dates <= pd.Timestamp(hi))
            rows.append({'setup': name, 'period': label, **_stats(ret[sel])})
    return pd.DataFrame(rows)
