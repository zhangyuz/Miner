"""Research-program runs: the development run (steps 2–4 on data to the last test window) and the one-shot
holdout. Pure orchestration over _program and _walkforward; the CLI (examples/momentum_validation/program.py)
only reads files, wires minute sources and writes results.
"""
from __future__ import annotations

from dataclasses import asdict, replace

import pandas as pd
from pandas import DataFrame

from ._gates import HEALTH_WINDOW
from ._program import GridPoint, Program, covered_setups, table_rows, trade_table
from ._research import (INDEX_TICKERS, MinuteLookup, Universe, _control_setups, build_universe, find_setups, regime_filter,
                        simulate_all, with_health)
from ._walkforward import (Fold, arm_month_r, concentration, environment_by_month, filter_increments, filter_table, fold_calendar,
                           holm, month_tier, plateau_pick, program_verdict, test_view, training_view)
from ._validate import block_bootstrap, paired_test

TIERS = ('development', 'confirmatory')
INTERPRETATIONS = [
    'leaders = top 2% on ANY of the 1/3/6-month returns (21/63/126 sessions)',
    'pullback ceiling of 25% and the pivot gates are Phase A rules, not quoted',
    'the scan keeps only closes above a rising SMA20 (Phase A gate)',
    'MA surfing = closes near max(SMA10, SMA20), not a check that the average rises',
    'partial sale: day-N close above entry → sell at the day-N+1 open',
]
SURVIVORSHIP = ('Results are conditional on the retained universe: today\'s index members, no point-in-time '
                'membership, delisted names absent (holdout included).')


def scan_config(program: Program):
    """The loosest scan any grid point needs; tighter points restrict it in find_setups."""
    return replace(program.base, rs_min=min(p.rs_min for p in program.grid))


def develop_frame(frame: DataFrame, program: Program) -> DataFrame:
    """The snapshot as the development run may see it: nothing after the last test window."""
    return frame[frame['date'] <= pd.Timestamp(program.folds.last_test_end)]


def tier_months(folds: list[Fold], program: Program, tier: str) -> list[pd.Period]:
    months = pd.period_range(folds[0].test_lo, folds[-1].test_hi, freq='M')
    return [m for m in months if month_tier(m, program.folds) == tier]


def oos_trades(table: DataFrame, folds: list[Fold], picks: dict[int, GridPoint], grid: list[GridPoint]) -> DataFrame:
    """Each fold's test-window trades of the point chosen on its training data, concatenated."""
    parts = [test_view(table[table['point_id'] == grid.index(picks[f.fold_id])], f).assign(fold_id=f.fold_id)
             for f in folds]
    return pd.concat(parts, ignore_index=True)


def proxy_count(table: DataFrame, folds: list[Fold], picks: dict[int, GridPoint], grid: list[GridPoint]) -> int:
    """Chosen-rule test-window trades without matching minute bars (excluded from every comparison)."""
    uncovered = table[~table['covered']].assign(covered=True)  # test_view keeps covered rows only
    return len(oos_trades(uncovered, folds, picks, grid))


def _holdout_cutoff(sessions: pd.DatetimeIndex, program: Program) -> pd.Timestamp:
    """The last development session the holdout rule may learn from: `embargo_sessions` before the data end."""
    return sessions[-(program.folds.embargo_sessions + 1)]


def holdout_cutoff(frame: DataFrame, program: Program) -> pd.Timestamp:
    """_holdout_cutoff over the development sessions of a snapshot (the holdout's RVOL profile ends here)."""
    dev = develop_frame(frame, program)
    return _holdout_cutoff(pd.DatetimeIndex(sorted(dev.loc[dev['ticker'].isin(INDEX_TICKERS), 'date'].unique())),
                           program)


def holdout_pick(table: DataFrame, sessions: pd.DatetimeIndex, program: Program) -> GridPoint:
    """Plateau choice on all development data, purged `embargo_sessions` before the holdout starts."""
    cutoff = _holdout_cutoff(sessions, program)
    last = Fold(-1, sessions[0], cutoff, sessions[-1], sessions[-1], 'holdout')
    return plateau_pick(training_view(table, last), program.grid, program.b0, program.thresholds.min_cell_trades)[0]


def grid_summary(table: DataFrame, folds: list[Fold], program: Program) -> list[dict]:
    """Every grid point's out-of-sample result (all test windows), by evidence tier."""
    oos = pd.concat([test_view(table, f) for f in folds], ignore_index=True)
    oos['tier'] = oos['month'].map(lambda m: month_tier(m, program.folds))
    rows = []
    for point_id, point in enumerate(program.grid):
        for tier in TIERS:
            r = oos.loc[(oos['point_id'] == point_id) & (oos['tier'] == tier), 'r_net']
            rows.append({'point_id': point_id, **asdict(point), 'tier': tier, 'trades': len(r),
                         'mean_r': float(r.mean()) if len(r) else float('nan')})
    return rows


def evaluate(trades: DataFrame, months: list, envs: dict, program: Program) -> dict:
    """Verdict, bootstrap, concentration and per-environment means for one set of out-of-sample trades."""
    trades = trades[trades['month'].isin(months)]
    outcome, codes = program_verdict(trades, months, envs, program.thresholds, program.n_boot, program.seed)
    env_of = trades['month'].map(envs)
    by_env = {env: {'months': sum(envs.get(m) == env for m in months), 'trades': int((env_of == env).sum()),
                    'mean_r': float(trades.loc[env_of == env, 'r_net'].mean()) if (env_of == env).any() else None}
              for env in ('bull', 'bear', 'range')}
    return {'outcome': outcome, 'codes': codes, 'boot': block_bootstrap(trades, program.n_boot, program.seed, months),
            'concentration': concentration(trades, months) if len(trades) else {}, 'environments': by_env}


def control_table(program: Program, u: Universe, folds: list[Fold], picks: dict[int, GridPoint]) -> DataFrame:
    """Walk-forward controls (donchian_20, rs_trend) and their baseline 'selected' (each fold's chosen rule),
    all entered from daily bars: the controls signal on most of the universe, and a non-gating benchmark is not
    worth buying minute bars for. Every arm is daily, so every trade is comparable (covered)."""
    rows = []
    regime = regime_filter(u, program.base_regime)
    for fold in folds:
        cfg = picks[fold.fold_id].config(program.base)
        arms = {'selected': find_setups(u, cfg, fold.test_lo, fold.test_hi)[0]}
        arms |= {name: _control_setups(name, u, cfg, fold.test_lo, fold.test_hi) or [] for name in program.controls}
        for name, setups in arms.items():
            pairs = simulate_all(setups, u.panel, cfg, stop_mode='open', regime=regime)
            rows += table_rows(pairs, {s.setup_id for s, _ in pairs}, fold_id=fold.fold_id, control=name, point_id=-1)
    return pd.DataFrame(rows)


def uses_health(program: Program) -> bool:
    """Whether any regime the program can trade under (base or a filter) is the breakout-health gate."""
    return 'health' in [program.base_regime, *(f.regime for f in program.filters.values())]


def health_start(sessions: pd.DatetimeIndex, lo) -> pd.Timestamp:
    """First signal day whose B0 entries count towards health at `lo` (two windows back, for slack)."""
    i = sessions.searchsorted(lo) - 2 * HEALTH_WINDOW
    if i < 0:  # a negative index would wrap to the sample's end
        raise ValueError(f'too little history before {pd.Timestamp(lo).date()} for breakout health')
    return sessions[i]


def ask_holdout_days(program: Program, u: Universe, minutes: MinuteLookup) -> set[str]:
    """Make every minute lookup a holdout run of any frozen rule can make (so fetch can plan those days): every
    grid point over the holdout window, plus B0's health entries before it when a gate uses health. Returns the
    tickers the grid traded (they need venue volume for RVOL)."""
    lo, hi = (pd.Timestamp(d) for d in program.holdout)
    traded = set(trade_table(program, u, minutes, lo, hi)['ticker'])
    if uses_health(program):
        health_universe(program, u, health_start(u.sessions, lo), minutes)
    return traded


def freeze_filters(program: Program, filters: dict, env: dict) -> list[str]:
    """Filters the holdout rule takes: Holm passes; on R per month also not below the rule alone in bear or range
    months (spec 2026-12-04 decision bar; an environment without months does not count against)."""
    def holds_up(name: str) -> bool:
        return all(not env[name][e] < env['none'][e] for e in ('bear', 'range'))
    return sorted(k for k, v in filters.items()
                  if v['holm_pass'] and (program.filter_test.metric == 'per_trade' or holds_up(k)))


def health_universe(program: Program, u: Universe, lo, minutes: MinuteLookup | None) -> Universe:
    """`u` with breakout health from B0's setups, signal days lo..the last session."""
    return with_health(u, program.b0.config(program.base), lo, u.sessions[-1], minutes)


def filter_months(program: Program, months: dict[str, list]) -> list:
    return months['confirmatory'] if program.filter_test.months == 'confirmatory' else \
        months['development'] + months['confirmatory']


def develop(program: Program, frame: DataFrame, minutes: MinuteLookup | None,
            minutes_for) -> tuple[dict, dict[str, DataFrame]]:
    """Steps 2–4 on data up to the last test window. Returns (JSON-able summary, tables to store)."""
    u = build_universe(develop_frame(frame, program), scan_config(program))
    if uses_health(program):
        u = health_universe(program, u, pd.Timestamp(program.folds.train_start), minutes)
    folds = fold_calendar(u.sessions, program.folds)
    table = trade_table(program, u, minutes, pd.Timestamp(program.folds.train_start), u.sessions[-1])
    min_trades = program.thresholds.min_cell_trades
    picks = {f.fold_id: plateau_pick(training_view(table, f), program.grid, program.b0, min_trades)[0] for f in folds}
    selected = oos_trades(table, folds, picks, program.grid)
    b0 = oos_trades(table, folds, {f.fold_id: program.b0 for f in folds}, program.grid)
    arms = filter_table(program, u, folds, picks, minutes_for)
    controls = control_table(program, u, folds, picks)
    months = {tier: tier_months(folds, program, tier) for tier in TIERS}
    envs = environment_by_month(u.spy, months['development'] + months['confirmatory'])
    tested = filter_months(program, months)
    increments = filter_increments(arms, program.filters, tested, program.n_boot, program.seed)
    p_key = 'p' if program.filter_test.metric == 'per_trade' else 'month_p'
    passed = holm({k: v[p_key] for k, v in increments.items()}, program.thresholds.holm_alpha)
    summary = {
        'folds': [{**{k: str(v) for k, v in asdict(f).items()}, 'pick': asdict(picks[f.fold_id])} for f in folds],
        'grid': grid_summary(table, folds, program),
        'tiers': {t: {'selected': evaluate(selected, months[t], envs, program),
                      'b0': evaluate(b0, months[t], envs, program)} for t in TIERS},
        'filter_test': asdict(program.filter_test),
        'filters': (tested_filters := {k: v | {'holm_pass': passed[k]} for k, v in increments.items()}),
        'filters_env': (env := arm_month_r(arms, program.filters, tested, envs)),
        'filters_development': filter_increments(arms, program.filters, months['development'], program.n_boot, program.seed),
        'controls': _control_diffs(controls, months['confirmatory'], program),
        'proxy_trades': proxy_count(table, folds, picks, program.grid),
        'holdout_point': asdict(holdout_pick(table, u.sessions, program)),
        'holdout_filters': freeze_filters(program, tested_filters, env),
        'interpretations': INTERPRETATIONS, 'survivorship': SURVIVORSHIP, 'data_end': str(u.sessions[-1].date()),
    }
    tables = {'grid_trades': table, 'filter_trades': arms, 'control_trades': controls}
    if u.health is not None:
        tables['breakout_health'] = u.health.rename_axis('date').rename('health').reset_index()
    return summary, tables


def _control_diffs(controls: DataFrame, months, program: Program) -> dict:
    """Chosen rule minus each control, both on daily-bar entries, over `months`."""
    if controls.empty:
        return {}
    arms = controls[controls['month'].isin(months)]
    selected = arms[arms['control'] == 'selected']
    return {name: paired_test(selected, g, months, program.n_boot, program.seed)
            for name, g in arms.groupby('control') if name != 'selected'}


def holdout_config(program: Program, point: GridPoint, filters: list[str]):
    """The frozen rule: the holdout point with every Holm-passing filter added."""
    cfg, regime = point.config(program.base), program.base_regime
    for name in filters:
        cfg, regime = program.filters[name].apply(cfg, regime)
    return cfg, regime


def holdout(program: Program, frame: DataFrame, point: GridPoint, filters: list[str],
            minutes: MinuteLookup | None) -> tuple[dict, DataFrame]:
    """The one-shot final test of the frozen rule over the holdout months."""
    u = build_universe(frame, scan_config(program))
    lo, hi = (pd.Timestamp(d) for d in program.holdout)
    cfg, regime = holdout_config(program, point, filters)
    if regime == 'health':  # entries of the sessions before lo count towards health at lo
        u = health_universe(program, u, health_start(u.sessions, lo), minutes)
    setups, _ = find_setups(u, cfg, lo, hi)
    pairs = simulate_all(setups, u.panel, cfg, stop_mode='minute', regime=regime_filter(u, regime), minutes=minutes)
    trades = pd.DataFrame(table_rows(pairs, covered_setups(setups, u.panel, minutes), point_id=-1))
    months = list(pd.period_range(lo, hi, freq='M'))
    envs = environment_by_month(u.spy, months)
    covered = trades[trades['covered']] if len(trades) else trades
    share = float(trades['covered'].mean()) if len(trades) else float('nan')
    return {'result': evaluate(covered, months, envs, program) if len(covered) else {'outcome': 'inconclusive',
                                                                                    'codes': ['no_trades']},
            'minute_share': share, 'trades': len(trades), 'point': asdict(point), 'filters': filters,
            'survivorship': SURVIVORSHIP}, trades
