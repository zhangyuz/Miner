"""Loose exits for the Kell signals (docs/superpowers/specs/2026-12-06-kell-loose-exits-design.md).

A trade keeps production entry and initial stop. The stop is hit intraday (fills at min(stop, open));
a close below the trail line, or the close of the ``cap``-th session after the signal bar, sells at
the next open. Trail ``ema20`` is production's line; ``sma50`` is min(EMA20, SMA50), never tighter
than EMA20. ``cap=None`` lets the stop and the trail alone end the trade. ``ema20/30`` is E0.
"""
import json
import math
import os
from typing import Dict, Optional, Tuple

import numpy as np
import pandas as pd
from pandas import DataFrame
from scipy import stats

from dataminer.swing._kell import MIN_RISK_ATR, one_at_a_time
from ._kell_research import ExitResult, clustered_mean, holm

TRAILS = ('ema20', 'sma50')
CAPS = (30, 60, 120, None)
HORIZONS = {'A': 60, 'B': 120, 'C': None}
E0 = 'ema20/30'
STAGES = ('wedge_pop', 'ema_crossback')
FINISHED = ('stop', 'trail', 'time')
CONFIRM = ('mid', 'fresh')


def name(trail: str, cap: Optional[int]) -> str:
    return f'{trail}/{cap or "none"}'


GRID = tuple(name(t, c) for c in CAPS for t in TRAILS)


def parse(exit_name: str) -> Tuple[str, Optional[int]]:
    trail, cap = exit_name.split('/')
    return trail, None if cap == 'none' else int(cap)


def loose_exit(o, lo, c, ema20, sma50, atr, i: int, stop: float, trail: str, cap: Optional[int]) -> ExitResult:
    """Replay the trade signalled on bar ``i`` with initial ``stop`` under ``trail`` / ``cap``."""
    if trail not in TRAILS:
        raise ValueError(f'unknown trail {trail!r}')
    n = len(c)
    if i + 1 >= n:
        return ExitResult(np.nan, np.nan, -1, 'open')
    entry = o[i + 1]
    if not entry - stop >= MIN_RISK_ATR * atr[i]:
        return ExitResult(np.nan, np.nan, -1, 'skipped')
    risk = (entry - stop) / entry
    line = ema20 if trail == 'ema20' else np.fmin(ema20, sma50)
    last = n - 1 if cap is None else min(i + cap, n - 1)
    for j in range(i + 1, last + 1):
        if lo[j] <= stop:
            return ExitResult(min(stop, o[j]) / entry - 1, risk, j, 'stop')
        broke = c[j] < line[j]
        if broke or j == i + (cap or -1):
            if j + 1 >= n:
                return ExitResult(np.nan, np.nan, -1, 'open')
            return ExitResult(o[j + 1] / entry - 1, risk, j + 1, 'trail' if broke else 'time')
    return ExitResult(np.nan, np.nan, -1, 'open')


def _take(rows: DataFrame) -> DataFrame:
    """Rows taken under one trade per ticker at a time (rows: one exit per signal; exit_bar -1 if unfinished)."""
    kept = []
    for _, g in rows.groupby(['universe', 'ticker'], sort=False):
        g = g.sort_values('i')
        i = g['i'].to_numpy()
        signals, exits = np.zeros(i.max() + 1, bool), np.full(i.max() + 1, -1)
        signals[i], exits[i] = True, g['exit_bar'].to_numpy()
        kept.append(g[one_at_a_time(signals, exits)[i]])
    return pd.concat(kept) if kept else rows.iloc[:0]


def paired_set(s: DataFrame) -> DataFrame:
    """Every exit's rows for the trades E0 takes, minus trades unfinished under any exit; adds r0 and dr."""
    key = ['universe', 'ticker', 'i']
    taken = _take(s[s['exit'] == E0])[key]
    d = s.merge(taken, on=key)
    bad = d.loc[~d['reason'].isin(FINISHED), key].drop_duplicates()
    d = d.merge(bad, on=key, how='left', indicator=True)
    d = d[d.pop('_merge') == 'left_only']
    r0 = d.loc[d['exit'] == E0, key + ['net_r']].rename(columns={'net_r': 'r0'})
    d = d.merge(r0, on=key)
    d['dr'] = d['net_r'] - d['r0']
    return d.reset_index(drop=True)


def policy_trades(s: DataFrame, policy: Dict[str, str]) -> DataFrame:
    """Trades under one trade per ticker at a time when each stage exits under ``policy[stage]``."""
    rows = s[s['exit'] == s['stage'].map(policy)]
    return _take(rows).reset_index(drop=True)


def pick_trails(d: DataFrame) -> Dict[str, Dict[str, str]]:
    """Per horizon and stage, the trail with the larger mean dr (ties to ema20, picked even if <= 0)."""
    picks = {}
    for h, cap in HORIZONS.items():
        picks[h] = {}
        for stage in STAGES:
            m = {t: d.loc[(d['exit'] == name(t, cap)) & (d['stage'] == stage), 'dr'].mean() for t in TRAILS}
            picks[h][stage] = name('sma50' if m['sma50'] > m['ema20'] else 'ema20', cap)
    return picks


def write_picks(picks, path: str) -> None:
    if os.path.exists(path):
        raise FileExistsError(f'{path} exists; picks are written once')
    with open(path, 'w') as f:
        json.dump(picks, f, indent=1)


def read_picks(path: str):
    if not os.path.exists(path):
        raise FileNotFoundError(f'{path} missing: run loose_analyze.py explore first')
    with open(path) as f:
        return json.load(f)


def _months(d: DataFrame) -> np.ndarray:
    return d['date'].dt.to_period('M').astype(str).to_numpy()


def confirm_verdicts(d: DataFrame, picks, alpha: float = 0.10, min_changed: int = 30) -> DataFrame:
    """One row per (horizon, stage): the pick's dr on mid and fresh, pooled one-sided p, Holm, verdict."""
    rows = []
    for h in picks:
        for stage, e in picks[h].items():
            g = d[(d['exit'] == e) & (d['stage'] == stage)]
            row = {'horizon': h, 'stage': stage, 'exit': e}
            for u in CONFIRM:
                cell = g[g['universe'] == u]
                row[f'dr_{u}'], row[f't_{u}'] = (clustered_mean(cell['dr'].to_numpy(), _months(cell))
                                                 if len(cell) > 1 else (np.nan, np.nan))
            row['changed_mid'] = int((g.loc[g['universe'] == 'mid', 'dr'] != 0).sum())
            pool = g[g['universe'].isin(CONFIRM)]
            row['dr_pool'], row['t_pool'] = (clustered_mean(pool['dr'].to_numpy(), _months(pool))
                                             if len(pool) > 1 else (np.nan, np.nan))
            row['p'] = float(stats.norm.sf(row['t_pool'])) if np.isfinite(row['t_pool']) else 1.0
            rows.append(row)
    out = pd.DataFrame(rows)
    ok = holm(dict(enumerate(out['p'])), alpha)
    out['holm'] = [ok[k] for k in range(len(out))]
    verdicts, failed = [], []
    for r in out.itertuples():
        checks = {'mid>0': r.dr_mid > 0, 'fresh>0': r.dr_fresh > 0, f'Holm@{alpha:.0%}': r.holm}
        failed.append([k for k, v in checks.items() if not v])
        verdicts.append('too few to judge' if r.changed_mid < min_changed
                        else 'ADOPT' if all(checks.values()) else 'reject')
    out['verdict'], out['failed'] = verdicts, failed
    return out


def concurrency(trades: DataFrame, days: pd.DatetimeIndex) -> Tuple[float, float]:
    """Mean and 95th percentile over ``days`` of trades open that day (entry_date <= day <= exit_date)."""
    start = np.searchsorted(days, trades['entry_date'].to_numpy(), side='left')
    end = np.searchsorted(days, trades['exit_date'].to_numpy(), side='right')
    delta = np.zeros(len(days) + 1)
    np.add.at(delta, start, 1)
    np.add.at(delta, end, -1)
    open_ = np.cumsum(delta)[:-1]
    return float(open_.mean()), float(np.percentile(open_, 95))


def top_share(r, q: float = 0.05) -> float:
    """Share of the total of ``r`` carried by its top ceil(q * n) values."""
    r = np.sort(np.asarray(r, float))[::-1]
    return float(r[:math.ceil(q * len(r))].sum() / r.sum())


def dropped_unfinished(s: DataFrame) -> Dict[str, int]:
    """Per universe: trades E0 takes that ``paired_set`` drops because some exit leaves them unfinished."""
    taken = _take(s[s['exit'] == E0]).groupby('universe').size()
    d = paired_set(s)
    kept = d[d['exit'] == E0].groupby('universe').size()
    return {u: int(n - kept.get(u, 0)) for u, n in taken.items()}


def open_signals(s: DataFrame, policy: Dict[str, str]) -> int:
    """Signals still open at the end of the data under ``policy`` (counted before one-at-a-time)."""
    rows = s[s['exit'] == s['stage'].map(policy)]
    return int((rows['reason'] == 'open').sum())
