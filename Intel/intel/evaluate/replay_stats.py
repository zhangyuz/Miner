"""Replay grading and statistics (WP6.2; calib plan ruling 20).

A call's excess is signed by its direction (a fade hits when the basket lags the benchmark). Its matched
baseline is the mean signed excess of every replay theme's basket on the same date and horizon; lift = call -
baseline. Intervals come from a seeded bootstrap that resamples ISO weeks (calls of one week share most of
their forward window).
"""
from __future__ import annotations

import random
from collections import defaultdict
from collections.abc import Callable, Hashable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from statistics import fmean

from intel.config.defaults import ReplayCfg
from intel.evaluate.replay_run import SIGN, ReplayCall

ExcessTable = Mapping[tuple[str, str, int], float | None]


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
        own = table.get((call.key, call.trade_date, horizon))
        if own is None:
            continue
        sign = SIGN[call.direction]
        peers = [sign * v for k in keys if (v := table.get((k, call.trade_date, horizon))) is not None]
        out.append(Graded(call, horizon, sign * own, fmean(peers), sum(1 for v in peers if v > 0) / len(peers)))
    return out


@dataclass(frozen=True)
class Interval:
    low: float
    high: float


def iso_week(trade_date: str) -> str:
    year, week, _ = datetime.strptime(trade_date, '%Y%m%d').isocalendar()
    return f'{year}-W{week:02d}'


def _quantile(ordered: Sequence[float], q: float) -> float:
    return ordered[min(len(ordered) - 1, max(0, round(q * (len(ordered) - 1))))]


def cluster_interval(values: Sequence[float], clusters: Sequence[Hashable], cfg: ReplayCfg) -> Interval:
    """Percentile interval of the mean, resampling whole clusters with replacement (seeded)."""
    sums: dict[Hashable, list[float]] = defaultdict(lambda: [0.0, 0])
    for value, cluster in zip(values, clusters, strict=True):
        sums[cluster][0] += value
        sums[cluster][1] += 1
    groups = list(sums.values())
    rng = random.Random(cfg.bootstrap_seed)
    means = []
    for _ in range(cfg.bootstrap_reps):
        picked = [groups[rng.randrange(len(groups))] for _ in groups]
        means.append(sum(g[0] for g in picked) / sum(g[1] for g in picked))
    means.sort()
    tail = (1 - cfg.confidence) / 2
    return Interval(_quantile(means, tail), _quantile(means, 1 - tail))


@dataclass(frozen=True)
class Summary:
    n: int
    themes: int
    weeks: int
    hit_rate: float
    base_hit_rate: float
    mean_excess: float
    mean_baseline: float
    mean_lift: float
    hit_ci: Interval
    lift_ci: Interval


def summarise(graded: Sequence[Graded], cfg: ReplayCfg) -> Summary | None:
    if not graded:
        return None
    weeks = [iso_week(g.call.trade_date) for g in graded]
    hits = [float(g.hit) for g in graded]
    lifts = [g.lift for g in graded]
    return Summary(n=len(graded), themes=len({g.call.key for g in graded}), weeks=len(set(weeks)),
                   hit_rate=fmean(hits), base_hit_rate=fmean(g.base_hit for g in graded),
                   mean_excess=fmean(g.excess for g in graded), mean_baseline=fmean(g.baseline for g in graded),
                   mean_lift=fmean(lifts), hit_ci=cluster_interval(hits, weeks, cfg),
                   lift_ci=cluster_interval(lifts, weeks, cfg))


def grouped(graded: Iterable[Graded], label: Callable[[Graded], Hashable],
            cfg: ReplayCfg) -> dict[Hashable, Summary]:
    groups: dict[Hashable, list[Graded]] = defaultdict(list)
    for g in graded:
        groups[label(g)].append(g)
    return {key: summarise(items, cfg) for key, items in sorted(groups.items(), key=lambda kv: str(kv[0]))}
