"""Replay grading and statistics (WP6.2; calib plan ruling 20).

A call's excess is signed by its direction (a fade hits when the basket lags the benchmark). Its matched
baseline is the mean signed excess of every replay theme's basket on the same date and horizon; lift = call -
baseline. Intervals are block t-intervals: calls in a block of whole weeks spanning ``replay.block_horizons``
horizons count as one observation, because calls whose forward windows overlap are not independent (calib plan
ruling 22).
"""
from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Callable, Hashable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from statistics import NormalDist, fmean

from intel.config.defaults import ReplayCfg
from intel.evaluate.replay_run import SIGN, ReplayCall
from intel.scoring.price import ForwardExcess

ExcessTable = Mapping[tuple[str, str, int], ForwardExcess]


def excess_of(table: ExcessTable, key: str, trade_date: str, horizon: int) -> float | None:
    forward = table.get((key, trade_date, horizon))
    return None if forward is None else forward.value


@dataclass(frozen=True)
class Graded:
    """``excess`` and ``baseline`` are signed by the call's direction; ``base_hit``: share of the date's
    theme baskets whose signed excess is above 0."""
    call: ReplayCall
    horizon: int
    excess: float
    baseline: float
    base_hit: float

    @property
    def lift(self) -> float:
        return self.excess - self.baseline

    @property
    def hit(self) -> bool:
        return self.excess > 0


def grade(calls: Iterable[ReplayCall], table: ExcessTable, keys: Sequence[str], horizon: int) -> list[Graded]:
    """The calls whose own basket has an excess at ``horizon`` (others are not yet or never gradable)."""
    out = []
    for call in calls:
        own = excess_of(table, call.key, call.trade_date, horizon)
        if own is None:
            continue
        sign = SIGN[call.direction]
        peers = [sign * v for k in keys if (v := excess_of(table, k, call.trade_date, horizon)) is not None]
        out.append(Graded(call, horizon, sign * own, fmean(peers), sum(1 for v in peers if v > 0) / len(peers)))
    return out


@dataclass(frozen=True)
class Interval:
    low: float
    high: float


BLOCK_ANCHOR = date(2024, 1, 1)


def block_of(trade_date: str, horizon: int, cfg: ReplayCfg) -> int:
    """The block of whole weeks (from the Monday ``BLOCK_ANCHOR``) at least ``block_horizons`` horizons long."""
    weeks = math.ceil(cfg.block_horizons * horizon / 5)
    days = (datetime.strptime(trade_date, '%Y%m%d').date() - BLOCK_ANCHOR).days
    return days // (7 * weeks)


def t_quantile(p: float, dof: int) -> float:
    """Student t quantile: exact for 1 and 2 degrees of freedom, else from the four-term Cornish-Fisher expansion
    around the normal (Abramowitz-Stegun 26.7.5; 95% two-sided: within 0.005 at 3 degrees, 0.001 from 10)."""
    if dof == 1:
        return math.tan(math.pi * (p - 0.5))
    if dof == 2:
        return (2 * p - 1) / math.sqrt(2 * p * (1 - p))
    z = NormalDist().inv_cdf(p)
    terms = ((z ** 3 + z) / 4,
             (5 * z ** 5 + 16 * z ** 3 + 3 * z) / 96,
             (3 * z ** 7 + 19 * z ** 5 + 17 * z ** 3 - 15 * z) / 384,
             (79 * z ** 9 + 776 * z ** 7 + 1482 * z ** 5 - 1920 * z ** 3 - 945 * z) / 92160)
    return z + sum(term / dof ** (i + 1) for i, term in enumerate(terms))


def block_interval(values: Sequence[float], trade_dates: Sequence[str], horizon: int, cfg: ReplayCfg) -> Interval:
    """t-interval of the mean with block sums as the observations (ratio estimator); unbounded with fewer than
    two blocks."""
    sums: dict[int, list[float]] = defaultdict(lambda: [0.0, 0])
    for value, trade_date in zip(values, trade_dates, strict=True):
        block = sums[block_of(trade_date, horizon, cfg)]
        block[0] += value
        block[1] += 1
    k = len(sums)
    if k < 2:
        return Interval(-math.inf, math.inf)
    n = sum(count for _, count in sums.values())
    mean = sum(total for total, _ in sums.values()) / n
    spread = k / (k - 1) * sum((total - mean * count) ** 2 for total, count in sums.values())
    half = t_quantile(1 - (1 - cfg.confidence) / 2, k - 1) * math.sqrt(spread) / n
    return Interval(mean - half, mean + half)


@dataclass(frozen=True)
class Summary:
    n: int
    themes: int
    blocks: int
    hit_rate: float
    base_hit_rate: float
    mean_excess: float
    mean_baseline: float
    mean_lift: float
    hit_ci: Interval
    lift_ci: Interval


def summarise(graded: Sequence[Graded], cfg: ReplayCfg) -> Summary | None:
    """One horizon's calls (the longest horizon present sets the blocks)."""
    if not graded:
        return None
    horizon = max(g.horizon for g in graded)
    dates = [g.call.trade_date for g in graded]
    hits = [float(g.hit) for g in graded]
    lifts = [g.lift for g in graded]
    return Summary(n=len(graded), themes=len({g.call.key for g in graded}),
                   blocks=len({block_of(d, horizon, cfg) for d in dates}),
                   hit_rate=fmean(hits), base_hit_rate=fmean(g.base_hit for g in graded),
                   mean_excess=fmean(g.excess for g in graded), mean_baseline=fmean(g.baseline for g in graded),
                   mean_lift=fmean(lifts), hit_ci=block_interval(hits, dates, horizon, cfg),
                   lift_ci=block_interval(lifts, dates, horizon, cfg))


def grouped(graded: Iterable[Graded], label: Callable[[Graded], Hashable],
            cfg: ReplayCfg) -> dict[Hashable, Summary]:
    groups: dict[Hashable, list[Graded]] = defaultdict(list)
    for g in graded:
        groups[label(g)].append(g)
    return {key: summarise(items, cfg) for key, items in sorted(groups.items(), key=lambda kv: str(kv[0]))}
