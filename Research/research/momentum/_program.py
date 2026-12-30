"""Research-program registry: the pre-registered grid, baseline B0, filters, fold calendar and thresholds.

Spec: docs/superpowers/specs/2026-12-03-momentum-research-program-design.md. The registry file is parsed once here;
everything downstream trusts the parsed `Program`.
"""
from __future__ import annotations

import itertools
from dataclasses import asdict, dataclass, fields, replace
from datetime import date
from pathlib import Path

import pandas as pd
import yaml
from pandas import DataFrame

from ._config import MomentumConfig
from ._research import MinuteLookup, Pairs, Universe, find_setups, find_setups_many, regime_filter, simulate_all
from ._setup import Setup
from ._sim import minute_matches, r_net_at

REGIMES = ('off', 'spy', 'qqq', 'both', 'health', 'qqq_fast')


@dataclass(frozen=True)
class GridPoint:
    """One setting of the method's flexible rules (step 2)."""
    orh_minutes: int
    reduce_day: int
    reduce_frac: float
    trend_sma: int
    rs_min: float
    impulse_min: float

    def config(self, base: MomentumConfig) -> MomentumConfig:
        return replace(base, **asdict(self))

    @property
    def setup_key(self) -> tuple[float, float]:
        """The axes that change which setups exist; the others only change how a setup is traded."""
        return self.rs_min, self.impulse_min


AXES = tuple(f.name for f in fields(GridPoint))


@dataclass(frozen=True)
class FilterSpec:
    """A step-3 filter: config changes and/or an index regime, added alone to a fold's chosen rule."""
    name: str
    config: dict
    regime: str | None = None

    def apply(self, cfg: MomentumConfig, regime: str) -> tuple[MomentumConfig, str]:
        return replace(cfg, **self.config), self.regime or regime


@dataclass(frozen=True)
class FoldSpec:
    train_start: date
    first_test: date
    months: int
    embargo_sessions: int
    confirmatory_from: date
    last_test_end: date


@dataclass(frozen=True)
class Thresholds:
    min_cell_trades: int
    holm_alpha: float
    env_min_months: int
    env_min_trades: int
    min_minute_share: float


@dataclass(frozen=True)
class FilterTest:
    """Which walk-forward months the filter tests use, and which metric Holm decides on."""
    months: str = 'confirmatory'  # 'confirmatory' | 'all'
    metric: str = 'per_trade'  # 'per_trade' | 'per_month'


FILTER_TEST_VALUES = {'months': ('confirmatory', 'all'), 'metric': ('per_trade', 'per_month')}


@dataclass(frozen=True)
class Program:
    base: MomentumConfig
    base_regime: str
    grid: list[GridPoint]
    b0: GridPoint
    filters: dict[str, FilterSpec]
    folds: FoldSpec
    thresholds: Thresholds
    holdout: tuple[date, date]
    controls: list[str]
    cost_mult: list[float]
    n_boot: int
    seed: int
    budget_usd: float
    filter_test: FilterTest = FilterTest()


TOP = {'version', 'sample_start', 'holdout', 'base', 'base_regime', 'grid', 'b0', 'filters', 'folds', 'thresholds',
       'controls', 'cost_mult', 'n_boot', 'seed', 'budget_usd', 'filter_test'}
CONFIG_FIELDS = {f.name for f in fields(MomentumConfig)}


def _only(keys, allowed, where: str) -> None:
    unknown = set(keys) - set(allowed)
    if unknown:
        raise ValueError(f'{where}: unknown keys {sorted(unknown)}')


def _regime(value: str) -> str:
    if value not in REGIMES:
        raise ValueError(f'regime must be one of {REGIMES}, got {value!r}')
    return value


def _filter(name: str, raw: dict) -> FilterSpec:
    _only(raw, {'config', 'regime'}, f'filters.{name}')
    config = raw.get('config', {})
    _only(config, CONFIG_FIELDS, f'filters.{name}.config')
    return FilterSpec(name, dict(config), _regime(raw['regime']) if 'regime' in raw else None)


def _filter_test(raw: dict) -> FilterTest:
    _only(raw, FILTER_TEST_VALUES, 'filter_test')
    for key, value in raw.items():
        if value not in FILTER_TEST_VALUES[key]:
            raise ValueError(f'filter_test.{key} must be one of {FILTER_TEST_VALUES[key]}, got {value!r}')
    return FilterTest(**raw)


def _grid(raw: dict) -> list[GridPoint]:
    _only(raw, AXES, 'grid')
    if set(raw) != set(AXES):
        raise ValueError(f'grid: missing axes {sorted(set(AXES) - set(raw))}')
    return [GridPoint(*values) for values in itertools.product(*(raw[a] for a in AXES))]


def load_program(path: Path | str) -> Program:
    raw = yaml.safe_load(Path(path).read_text())
    _only(raw, TOP, 'program')
    _only(raw['base'], CONFIG_FIELDS, 'base')
    grid = _grid(raw['grid'])
    _only(raw['b0'], AXES, 'b0')
    b0 = GridPoint(**raw['b0'])
    if b0 not in grid:
        raise ValueError(f'b0 {b0} is not a grid point')
    _only(raw['folds'], {f.name for f in fields(FoldSpec)} - {'train_start'}, 'folds')
    _only(raw['thresholds'], {f.name for f in fields(Thresholds)}, 'thresholds')
    return Program(base=replace(MomentumConfig(), **raw['base']), base_regime=_regime(raw['base_regime']),
                   grid=grid, b0=b0, filters={n: _filter(n, f) for n, f in raw['filters'].items()},
                   folds=FoldSpec(train_start=raw['sample_start'], **raw['folds']),
                   thresholds=Thresholds(**raw['thresholds']),
                   holdout=(raw['holdout']['start'], raw['holdout']['end']), controls=list(raw['controls']),
                   cost_mult=list(raw['cost_mult']), n_boot=raw['n_boot'], seed=raw['seed'],
                   budget_usd=raw['budget_usd'], filter_test=_filter_test(raw.get('filter_test', {})))


def neighbours(point: GridPoint, grid: list[GridPoint]) -> list[GridPoint]:
    """Grid points differing from `point` in exactly one axis, by one step along that axis's value list."""
    values = {a: sorted({getattr(g, a) for g in grid}) for a in AXES}
    members = set(grid)
    out = []
    for axis in AXES:
        steps = values[axis]
        i = steps.index(getattr(point, axis))
        for j in (i - 1, i + 1):
            if 0 <= j < len(steps):
                candidate = replace(point, **{axis: steps[j]})
                if candidate in members:
                    out.append(candidate)
    return out


TABLE_COLUMNS = ['point_id', 'setup_id', 'ticker', 'signal_date', 'entry_date', 'exit_date', 'month', 'r_net',
                 'r_net_2x', 'entry_basis', 'covered', 'open_at_end']


def covered_setups(setups: list[Setup], panel: dict[str, DataFrame], minutes: MinuteLookup | None) -> set[str]:
    """setup_ids whose entry day has 1-minute bars matching the daily bar. Depends on no rule parameter, so every
    arm of a comparison is restricted to the same setups (spec resolution 3)."""
    out = set()
    for s in setups:
        bars = panel[s.ticker]
        t = bars.index.get_loc(s.t)
        if minutes is None or t + 1 >= len(bars):
            continue
        bars_d = minutes(s.ticker, bars.index[t + 1])
        if bars_d is not None and len(bars_d) and minute_matches(bars, t, bars_d):
            out.add(s.setup_id)
    return out


def table_rows(pairs: Pairs, covered: set[str], **tags) -> list[dict]:
    """One row per trade; month = the signal day's month (a trade belongs to the window of its signal day)."""
    return [tags | {'setup_id': s.setup_id, 'ticker': t.ticker, 'signal_date': t.signal_date,
                    'entry_date': t.entry_date, 'exit_date': t.exits[-1][0], 'month': t.signal_date.to_period('M'),
                    'r_net': t.r_net, 'r_net_2x': r_net_at(t, 2.0), 'entry_basis': t.entry_basis,
                    'covered': s.setup_id in covered, 'open_at_end': t.open_at_end}
            for s, t in pairs]


def trade_table(program: Program, u: Universe, minutes: MinuteLookup | None, lo, hi) -> DataFrame:
    """Every grid point simulated once over signal days lo..hi. Setups are found once per setup_key; `u` must be
    built with the loosest scan (lowest rs_min on the grid, the base adr_min) so that every point's setups exist."""
    regime = regime_filter(u, program.base_regime)
    keys = list(dict.fromkeys(p.setup_key for p in program.grid))
    first = {key: next(p for p in program.grid if p.setup_key == key) for key in keys}
    searched = find_setups_many(u, [(first[k].config(program.base), lo, hi) for k in keys])
    found = {k: (setups, covered_setups(setups, u.panel, minutes)) for k, setups in zip(keys, searched)}
    rows = []
    for point_id, point in enumerate(program.grid):
        setups, covered = found[point.setup_key]
        pairs = simulate_all(setups, u.panel, point.config(program.base), stop_mode='minute', regime=regime,
                             minutes=minutes)
        rows += table_rows(pairs, covered, point_id=point_id)
    return pd.DataFrame(rows, columns=TABLE_COLUMNS)
