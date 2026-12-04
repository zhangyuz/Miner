"""Research-program registry: the pre-registered grid, baseline B0, filters, fold calendar and thresholds.

Spec: docs/superpowers/specs/2026-12-03-momentum-research-program-design.md. The registry file is parsed once here;
everything downstream trusts the parsed `Program`.
"""
from __future__ import annotations

import itertools
from dataclasses import asdict, dataclass, fields, replace
from datetime import date
from pathlib import Path

import yaml

from ._config import MomentumConfig

REGIMES = ('off', 'spy', 'qqq', 'both')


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


TOP = {'version', 'sample_start', 'holdout', 'base', 'base_regime', 'grid', 'b0', 'filters', 'folds', 'thresholds',
       'controls', 'cost_mult', 'n_boot', 'seed', 'budget_usd'}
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
                   budget_usd=raw['budget_usd'])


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
