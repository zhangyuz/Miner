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

from dataminer.swing._rules import (MAX_HOLD, MIN_HISTORY, STOP_ATR, TIER_RANKS, add_indicators,
                                    relative_strength_rank)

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


def evaluate_kell(frames: Mapping[str, DataFrame], market_close: Optional[pd.Series],
                  periods: Sequence[Tuple[str, str, str]] = DEFAULT_PERIODS, cost: float = 0.0005,
                  start: Optional[str] = None, baseline_every: int = 5) -> DataFrame:
    """Per-trade statistics for the Kell stages and matched baselines.

    ``market_close``: ^SPX closes for the market filter (``None`` switches it off).
    Baselines: every ``baseline_every``-th uptrend bar (close > SMA200, SMA50 > SMA200), stop
    1.25 ATR below the close, same entry / trail / time exit; once on all such days and once
    only on days that pass the market filter. Like the daily tracking, each ticker holds one
    trade at a time (one per stage set, and one per baseline): signals while it is open are ignored.
    """
    from dataminer.swing._kell import (STAGES, kell_frame, kell_trade_exits, market_uptrend,  # pylint: disable=import-outside-toplevel
                        one_at_a_time)
    market_ok = None if market_close is None else market_uptrend(market_close.sort_index())
    ranks = relative_strength_rank(pd.DataFrame({t: f['close'] for t, f in frames.items()}).sort_index())
    buckets: Dict[str, list] = {}
    for ticker, raw in frames.items():
        if len(raw) < 260 or 'volume' not in raw:
            continue
        index_close = None if market_close is None else market_close.sort_index()
        frame = kell_frame(raw.sort_index(), market_ok=market_ok, rs_rank=ranks[ticker], market_close=index_close)
        dates = frame.index
        usable = np.ones(len(frame), bool) if not start else (dates >= pd.Timestamp(start))
        uptrend = ((frame['close'] > frame['sma200']) & (frame['sma50'] > frame['sma200'])).to_numpy()
        sample = (np.arange(len(frame)) % baseline_every == 0) & (np.arange(len(frame)) >= 250)
        base_ret, base_exit = kell_trade_exits(frame, stops=(frame['close'] - 1.25 * frame['atr']).to_numpy(),
                                               cost=cost)
        stage_ret, stage_exit = kell_trade_exits(frame, cost=cost)
        base_days = uptrend & sample
        market_days = base_days & frame['market_ok'].to_numpy(dtype=bool)
        taken = one_at_a_time(np.any([frame[s].to_numpy() for s in STAGES], axis=0), stage_exit)
        masks = {'baseline (uptrend day, 1.25 ATR stop)': (usable & one_at_a_time(base_days, base_exit), base_ret),
                 'baseline, market filter on': (usable & one_at_a_time(market_days, base_exit), base_ret)}
        for stage in STAGES:
            masks[stage] = (usable & taken & frame[stage].to_numpy(), stage_ret)
        if market_close is not None:
            # monitor the pops the RS-line filter drops (not emailed), traded the same way
            loose = kell_frame(raw.sort_index(), market_ok=market_ok, rs_rank=ranks[ticker], market_close=None)
            loose_ret, loose_exit = kell_trade_exits(loose, cost=cost)
            dropped = loose['wedge_pop'].to_numpy() & ~loose['rs_line_high'].to_numpy(dtype=bool)
            masks['wedge_pop without RS-line high (not emailed)'] = (usable & one_at_a_time(dropped, loose_exit),
                                                                    loose_ret)
        for name, (mask, ret) in masks.items():
            mask = mask & ~np.isnan(ret)
            buckets.setdefault(name, []).append((dates[mask], ret[mask]))
    rows = []
    for name, parts in buckets.items():
        dates = pd.DatetimeIndex(np.concatenate([p[0].to_numpy() for p in parts]))
        ret = np.concatenate([p[1] for p in parts])
        rows.append({'setup': name, 'period': 'all', **_stats(ret)})
        for label, lo, hi in periods:
            sel = (dates >= pd.Timestamp(lo)) & (dates <= pd.Timestamp(hi))
            rows.append({'setup': name, 'period': label, **_stats(ret[sel])})
    return pd.DataFrame(rows)
