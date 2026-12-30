"""Walk-forward folds over whole-sample trade tables: calendar, purged training views, plateau selection.

Spec: docs/superpowers/specs/2026-12-03-momentum-research-program-design.md (resolutions 1, 5, 6, 10).
A trade belongs to the window of its signal day; training uses only trades already closed at the cutoff.
"""
from __future__ import annotations

from dataclasses import dataclass
from statistics import median
from typing import Callable

import numpy as np
import pandas as pd
from pandas import DataFrame

from ._program import (AXES, TABLE_COLUMNS, FoldSpec, GridPoint, Program, Thresholds, covered_setups,
                       neighbours, table_rows)
from ._research import MinuteLookup, Universe, find_setups_many, regime_filter, simulate_all
from ._validate import block_bootstrap, paired_month_test, paired_test


@dataclass(frozen=True)
class Fold:
    fold_id: int
    train_lo: pd.Timestamp
    cutoff: pd.Timestamp  # last training session; `embargo_sessions` sessions lie between it and test_lo
    test_lo: pd.Timestamp
    test_hi: pd.Timestamp
    tier: str  # 'development' | 'confirmatory' | 'split' (straddles confirmatory_from; months decide)


def month_tier(month: pd.Period, spec: FoldSpec) -> str:
    return 'confirmatory' if month.start_time >= pd.Timestamp(spec.confirmatory_from) else 'development'


def _tier(lo: pd.Timestamp, hi: pd.Timestamp, spec: FoldSpec) -> str:
    start = pd.Timestamp(spec.confirmatory_from)
    return 'confirmatory' if lo >= start else 'development' if hi < start else 'split'


def fold_calendar(sessions: pd.DatetimeIndex, spec: FoldSpec) -> list[Fold]:
    """Anchored training from train_start; test windows of `months` calendar months from first_test to
    last_test_end, each trimmed to the sessions it contains."""
    end = pd.Timestamp(spec.last_test_end)
    folds, start = [], pd.Timestamp(spec.first_test)
    while start <= end:
        stop = min(start + pd.DateOffset(months=spec.months) - pd.Timedelta(days=1), end)
        inside = sessions[(sessions >= start) & (sessions <= stop)]
        i = sessions.get_loc(inside[0])
        if i - spec.embargo_sessions - 1 < 0:  # a negative index would wrap to the sample's end: training on the future
            raise ValueError(f'too little history before {inside[0].date()} for a {spec.embargo_sessions}-session embargo')
        folds.append(Fold(len(folds), sessions[sessions >= pd.Timestamp(spec.train_start)][0],
                          sessions[i - spec.embargo_sessions - 1], inside[0], inside[-1],
                          _tier(inside[0], inside[-1], spec)))
        start += pd.DateOffset(months=spec.months)
    return folds


def _covered_signals(table: DataFrame, lo: pd.Timestamp, hi: pd.Timestamp) -> pd.Series:
    return table['covered'] & table['signal_date'].between(lo, hi)


def training_view(table: DataFrame, fold: Fold) -> DataFrame:
    """Covered trades signalled in [train_lo, cutoff] and closed by the cutoff (purged)."""
    return table[_covered_signals(table, fold.train_lo, fold.cutoff) & (table['exit_date'] <= fold.cutoff)]


def test_view(table: DataFrame, fold: Fold) -> DataFrame:
    """Covered trades signalled inside the test window, held to their real exit."""
    return table[_covered_signals(table, fold.test_lo, fold.test_hi)]


test_view.__test__ = False  # not a unittest/pytest test despite the name


def _distance(point: GridPoint, b0: GridPoint) -> int:
    return sum(getattr(point, a) != getattr(b0, a) for a in AXES)


def plateau_pick(train: DataFrame, grid: list[GridPoint], b0: GridPoint,
                 min_trades: int) -> tuple[GridPoint, dict[int, float]]:
    """The eligible cell (≥ min_trades trades) with the highest median mean-R over itself and its eligible
    neighbours; ties → fewest axes different from B0 → lowest grid index. No eligible cell → B0.
    Returns the choice and every eligible cell's score by grid index."""
    stats = train.groupby('point_id')['r_net'].agg(['mean', 'count'])
    mean = {int(i): float(row['mean']) for i, row in stats.iterrows() if row['count'] >= min_trades}
    index = {p: i for i, p in enumerate(grid)}
    scores = {}
    for i in mean:
        around = [index[n] for n in neighbours(grid[i], grid) if index[n] in mean]
        scores[i] = median([mean[i], *(mean[j] for j in around)])
    if not scores:
        return b0, {}
    best = min(scores, key=lambda i: (-scores[i], _distance(grid[i], b0), i))
    return grid[best], scores


FILTER_COLUMNS = ['fold_id', 'filter', *TABLE_COLUMNS]


def _arms(program: Program, point: GridPoint) -> dict[str, tuple]:
    """The chosen point alone ('none') and with each filter added alone: name → (config, regime)."""
    cfg = point.config(program.base)
    return {'none': (cfg, program.base_regime)} | {name: spec.apply(cfg, program.base_regime)
                                                   for name, spec in program.filters.items()}


def _setup_key(fold_id: int, cfg) -> tuple:
    """Setups depend only on these among the settings the grid and the filters vary."""
    return fold_id, cfg.rs_min, cfg.impulse_min, cfg.adr_min


def filter_table(program: Program, u: Universe, folds: list[Fold], picks: dict[int, GridPoint],
                 minutes_for: Callable[[Fold], MinuteLookup | None]) -> DataFrame:
    """Each fold's test window traded by its chosen point alone ('none') and with each filter added alone.
    Every arm is simulated afresh over the same window, so arms differ only by the filter. `minutes_for(fold)`
    supplies bars whose RVOL profile is fitted on data up to the fold's cutoff."""
    arms = {fold.fold_id: _arms(program, picks[fold.fold_id]) for fold in folds}
    keys = list(dict.fromkeys(_setup_key(fold.fold_id, cfg) for fold in folds for cfg, _ in arms[fold.fold_id].values()))
    window = {fold.fold_id: (fold.test_lo, fold.test_hi) for fold in folds}
    requests = [(next(cfg for cfg, _ in arms[k[0]].values() if _setup_key(k[0], cfg) == k), *window[k[0]])
                for k in keys]
    found = dict(zip(keys, find_setups_many(u, requests)))
    rows = []
    for fold in folds:
        minutes, point_id = minutes_for(fold), program.grid.index(picks[fold.fold_id])
        for name, (arm_cfg, regime) in arms[fold.fold_id].items():
            setups = found[_setup_key(fold.fold_id, arm_cfg)]
            pairs = simulate_all(setups, u.panel, arm_cfg, stop_mode='minute', regime=regime_filter(u, regime),
                                 minutes=minutes)
            rows += table_rows(pairs, covered_setups(setups, u.panel, minutes), fold_id=fold.fold_id, filter=name,
                               point_id=point_id)
    return pd.DataFrame(rows, columns=FILTER_COLUMNS)


def filter_increments(arms: DataFrame, names, months, n_boot: int, seed: int) -> dict[str, dict]:
    """Per filter in `names`: paired tests of (rule + filter) − rule over `months`, covered trades only — R per
    trade (NaN statistics when an arm has no covered trades) and R per month (`month_*`)."""
    covered = arms[arms['covered'] & arms['month'].isin(months)]
    base = covered[covered['filter'] == 'none']
    return {name: paired_test(arm := covered[covered['filter'] == name], base, months, n_boot, seed)
            | paired_month_test(arm, base, months, n_boot, seed) for name in names}


def arm_month_r(arms: DataFrame, names, months, envs: dict) -> dict[str, dict]:
    """R per month of the rule alone ('none') and of each filter arm: over `months` ('all') and within the
    months of each environment (NaN for an environment without months). Covered trades only."""
    covered = arms[arms['covered'] & arms['month'].isin(months)]
    out = {}
    for name in ['none', *names]:
        arm = covered[covered['filter'] == name]
        out[name] = {'all': float(arm['r_net'].sum() / len(months))}
        for env in ('bull', 'bear', 'range'):
            env_months = [m for m in months if envs.get(m) == env]
            total = arm.loc[arm['month'].isin(env_months), 'r_net'].sum()
            out[name][env] = float(total / len(env_months)) if env_months else float('nan')
    return out


def holm(pvalues: dict[str, float], alpha: float) -> dict[str, bool]:
    """Holm step-down at family-wise level alpha; a NaN p-value never passes."""
    ordered = sorted(pvalues, key=lambda k: (np.isnan(pvalues[k]), pvalues[k]))
    out, m = {k: False for k in pvalues}, len(pvalues)
    for rank, name in enumerate(ordered):
        if not pvalues[name] <= alpha / (m - rank):
            break
        out[name] = True
    return out


ENV_SMA, ENV_SLOPE = 200, 21  # SPY vs its SMA200, slope over 21 sessions


def environment_by_month(spy: DataFrame, months) -> dict[pd.Period, str]:
    """Market environment of each month from SPY at the prior month end: 'bull' (above a rising SMA200), 'bear'
    (below a falling one), 'range' otherwise, 'unknown' before SMA200 exists."""
    close = spy['close'].dropna()
    sma = close.rolling(ENV_SMA).mean()
    out = {}
    for month in months:
        i = close.index.searchsorted(month.start_time) - 1  # last session before the month
        if i < ENV_SLOPE or np.isnan(sma.iloc[i - ENV_SLOPE]):
            out[month] = 'unknown'
            continue
        c, s, rising = close.iloc[i], sma.iloc[i], sma.iloc[i] > sma.iloc[i - ENV_SLOPE]
        out[month] = 'bull' if c > s and rising else 'bear' if c < s and not rising else 'range'
    return out


def program_verdict(trades: DataFrame, months, envs: dict[pd.Period, str], th: Thresholds, n_boot: int,
                    seed: int) -> tuple[str, list[str]]:
    """Step-4 bar over every calendar month of the tier (spec resolution 8): lo95 > 0, mean at 2x cost > 0 and
    the mean positive in every counted environment (>= env_min_months months and >= env_min_trades trades), with
    at least two counted. Evidence against (any failure) outranks too little evidence ('inconclusive')."""
    codes = []
    if not block_bootstrap(trades, n_boot, seed, months=months)['lo95'] > 0:
        codes.append('negative_lo95')
    if not trades['r_net_2x'].mean() > 0:
        codes.append('cost_2x')
    counted, env_codes = _environment_codes(trades, months, envs, th)
    codes += env_codes
    if codes:
        return 'fail', codes
    return ('inconclusive', ['too_few_environments']) if counted < 2 else ('pass', [])


def _environment_codes(trades: DataFrame, months, envs: dict[pd.Period, str], th: Thresholds) -> tuple[int, list[str]]:
    """How many environments have enough months and trades to count, and which of those lose money."""
    env_of = trades['month'].map(envs)
    counted, codes = 0, []
    for env in ('bull', 'bear', 'range'):
        rows = trades[env_of == env]
        if sum(envs.get(m) == env for m in months) < th.env_min_months or len(rows) < th.env_min_trades:
            continue
        counted += 1
        if not rows['r_net'].mean() > 0:
            codes.append(f'negative_in_{env}')
    return counted, codes


def concentration(trades: DataFrame, months) -> dict:
    """Reported, not gating: mean R, mean without the two best trades, and R per calendar month."""
    r = trades['r_net'].sort_values(ascending=False)
    return {'mean': float(r.mean()), 'mean_without_top2': float(r.iloc[2:].mean()),
            'r_per_month': float(r.sum() / len(months)), 'trades': len(r)}
