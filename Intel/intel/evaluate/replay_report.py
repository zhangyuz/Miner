"""The replay run end to end: replay every theme, grade, sweep the GDELT-adapted thresholds and render the
result (WP6.2; calib plan rulings 17-20)."""
from __future__ import annotations

import csv
import json
import math
from bisect import bisect_right
from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, field
from datetime import date, datetime
from pathlib import Path
from statistics import fmean, median

from intel.config.defaults import IntelSettings
from intel.contracts import Direction
from intel.evaluate.replay_data import PointSource, ReplayPlan
from intel.evaluate.replay_run import (GDELT, PRODUCTION, BarIndex, Day, ReplayCall, Rules, daily_shares,
                                       equal_basket, forward_on, prepare_days, replay_calls, streak_starts)
from intel.evaluate.replay_stats import ExcessTable, Graded, Summary, grade, grouped, summarise
from intel.ingest.gdelt import VolumePoint
from intel.scoring.price import ForwardExcess

WARMUP, SELECT, CHECK, BREAK = 'warmup', 'select', 'check', 'break'
FIT = (SELECT, CHECK)
RISE, FADE = Direction.RISE.value, Direction.FADE.value


def _ymd(day: date) -> str:
    return day.strftime('%Y%m%d')


def _midnight(day: date) -> datetime:
    return datetime(day.year, day.month, day.day)


def period_of(trade_date: str, plan: ReplayPlan) -> str:
    for start, name in ((plan.break_start, BREAK), (plan.check_start, CHECK), (plan.fit_start, SELECT)):
        if trade_date >= _ymd(start):
            return name
    return WARMUP


def replay_dates(bars: BarIndex, plan: ReplayPlan, settings: IntelSettings) -> list[str]:
    """The benchmark's sessions in ``[fetch_start, end)``."""
    first, end = _ymd(plan.fetch_start), _ymd(plan.end)
    return [d for d in bars.dates(settings.price.benchmark) if first <= d < end]


def prepare(plan: ReplayPlan, points: Mapping[str, Sequence[VolumePoint]], bars: BarIndex,
            trade_dates: Sequence[str], settings: IntelSettings) -> dict[str, list[Day]]:
    first, last = _midnight(plan.fetch_start), _midnight(plan.end)
    return {theme.key: prepare_days(theme, daily_shares(points[theme.key], first, last, settings.attention),
                                    bars, trade_dates, settings)
            for theme in plan.themes if theme.key in points}


def excess_table(plan: ReplayPlan, keys: Sequence[str], bars: BarIndex, trade_dates: Sequence[str],
                 settings: IntelSettings) -> dict[tuple[str, str, int], ForwardExcess]:
    graded_from = _ymd(plan.fit_start)
    out = {}
    for theme in plan.themes:
        if theme.key not in keys:
            continue
        basket = equal_basket(theme, settings)
        for trade_date in trade_dates:
            if trade_date >= graded_from:
                for horizon in settings.replay.horizons:
                    out[(theme.key, trade_date, horizon)] = forward_on(basket, bars, trade_date, horizon, settings)
    return out


def all_calls(plan: ReplayPlan, days: Mapping[str, Sequence[Day]], settings: IntelSettings,
              rules: Rules) -> list[ReplayCall]:
    first_seen = _midnight(plan.fetch_start)
    return [call for theme in plan.themes if theme.key in days
            for call in replay_calls(theme, days[theme.key], settings, rules, first_seen)[0]]


def graded_signals(starts: Sequence[ReplayCall], table: ExcessTable, keys: Sequence[str],
                   settings: IntelSettings) -> list[Graded]:
    """Streak starts graded at every horizon."""
    return [g for horizon in settings.replay.horizons for g in grade(starts, table, keys, horizon)]


def with_thresholds(settings: IntelSettings, direction: str, ratio: float, min_score: float) -> IntelSettings:
    """``settings`` with one direction's stage threshold (emerging_min_ratio / fading_max_ratio) and minimum
    call score replaced."""
    if direction == RISE:
        lifecycle, calls = {'emerging_min_ratio': ratio}, {'rise_min_score': min_score}
    else:
        lifecycle, calls = {'fading_max_ratio': ratio}, {'fade_min_score': min_score}
    return settings.model_copy(update={'lifecycle': settings.lifecycle.model_copy(update=lifecycle),
                                       'calls': settings.calls.model_copy(update=calls)})


@dataclass(frozen=True)
class Attrition:
    """What became of one window's streak starts at one horizon; each start is in exactly one of the counts after
    ``starts``. ``embargoed``: the forward window reaches the next window; ``unfinished``: the bars end before
    the horizon; ``unpriced``: too few basket members have prices for a grade; ``partial``: graded without some
    members; ``complete``: graded with all. ``members``: basket members left out of the unpriced and partial
    ones, by reason (``price.ForwardExcess``)."""
    starts: int
    embargoed: int
    unfinished: int
    unpriced: int
    partial: int
    complete: int
    members: dict[str, int]


@dataclass
class SweepPoint:
    direction: str
    ratio: float
    min_score: float
    windows: dict[str, dict[int, Summary | None]] = field(default_factory=dict)
    attrition: dict[str, dict[int, Attrition]] = field(default_factory=dict)


def _grid(settings: IntelSettings) -> list[tuple[str, float, float]]:
    cfg = settings.replay
    return [(RISE, r, s) for r in cfg.sweep_emerging_min_ratio for s in cfg.sweep_rise_min_score] + \
        [(FADE, r, s) for r in cfg.sweep_fading_max_ratio for s in cfg.sweep_fade_min_score]


def horizon_end(trade_date: str, horizon: int, trade_dates: Sequence[str]) -> str | None:
    """The session a call's forward window ends on (``horizon`` sessions after it), or None past the dates."""
    after = bisect_right(trade_dates, trade_date) + horizon - 1
    return trade_dates[after] if after < len(trade_dates) else None


Window = tuple[tuple[str, ...], date | None]
Windows = Mapping[str, Window]


def sweep_windows(plan: ReplayPlan) -> dict[str, Window]:
    """Each sweep window's periods and the date its calls' forward windows must end before (an embargo: a
    selection call is never graded on check-window prices, nor a fit call on coverage-break prices)."""
    return {SELECT: ((SELECT,), plan.check_start), CHECK: ((CHECK,), plan.break_start), 'fit': (FIT, plan.break_start)}


def _embargoed(call: ReplayCall, horizon: int, embargo: date | None, trade_dates: Sequence[str]) -> bool:
    if embargo is None:
        return False
    limit = _ymd(embargo)
    return (horizon_end(call.trade_date, horizon, trade_dates) or limit) >= limit


def _outcome(forward: ForwardExcess) -> str:
    if forward.end_date is None:
        return 'unfinished'
    if forward.value is None:
        return 'unpriced'
    return 'complete' if forward.complete else 'partial'


def attrition(starts: Sequence[ReplayCall], table: ExcessTable, plan: ReplayPlan, horizons: Sequence[int],
              windows: Windows, trade_dates: Sequence[str]) -> dict[str, dict[int, Attrition]]:
    """Per window and horizon, how many streak starts were graded and why the others were not."""
    out: dict[str, dict[int, Attrition]] = {}
    for name, (periods, embargo) in windows.items():
        inside = [c for c in starts if period_of(c.trade_date, plan) in periods]
        out[name] = {}
        for horizon in horizons:
            kept = [table[(c.key, c.trade_date, horizon)] for c in inside
                    if not _embargoed(c, horizon, embargo, trade_dates)]
            outcomes = Counter(_outcome(forward) for forward in kept)
            members = Counter(reason for forward in kept for reason in forward.excluded.values())
            out[name][horizon] = Attrition(
                starts=len(inside), embargoed=len(inside) - len(kept), unfinished=outcomes['unfinished'],
                unpriced=outcomes['unpriced'], partial=outcomes['partial'], complete=outcomes['complete'],
                members=dict(sorted(members.items())))
    return out


def by_window(graded: Sequence[Graded], plan: ReplayPlan, settings: IntelSettings, windows: Windows,
              trade_dates: Sequence[str]) -> dict[str, dict[int, Summary | None]]:
    out = {}
    for name, (periods, embargo) in windows.items():
        inside = [g for g in graded if period_of(g.call.trade_date, plan) in periods
                  and not _embargoed(g.call, g.horizon, embargo, trade_dates)]
        out[name] = {h: summarise([g for g in inside if g.horizon == h], settings.replay)
                     for h in settings.replay.horizons}
    return out


def sweep(plan: ReplayPlan, days: Mapping[str, Sequence[Day]], table: ExcessTable, keys: Sequence[str],
          trade_dates: Sequence[str], settings: IntelSettings) -> list[SweepPoint]:
    out = []
    for direction, ratio, min_score in _grid(settings):
        varied = with_thresholds(settings, direction, ratio, min_score)
        calls = [c for c in all_calls(plan, days, varied, GDELT) if c.direction == direction]
        starts = streak_starts(calls, trade_dates, settings.replay.streak_gap_sessions)
        graded = graded_signals(starts, table, keys, settings)
        windows = sweep_windows(plan)
        out.append(SweepPoint(direction, ratio, min_score, by_window(graded, plan, settings, windows, trade_dates),
                              attrition(starts, table, plan, settings.replay.horizons, windows, trade_dates)))
    return out


def suggest(points: Sequence[SweepPoint], settings: IntelSettings) -> dict[str, SweepPoint | None]:
    """Per direction, the grid point with the highest lower bound of selection-window lift at
    ``replay.suggest_horizon`` among those with at least ``replay.min_suggest_calls`` selection calls in at least
    ``replay.min_suggest_blocks`` blocks and a bounded interval (many calls in a few weeks are few observations,
    and an interval over few blocks is too narrow). The pick is the best of ``grid_points`` tries (a multiple comparison): read its check-window result, not its own
    bound."""
    cfg = settings.replay
    out: dict[str, SweepPoint | None] = {RISE: None, FADE: None}
    for point in points:
        got = point.windows[SELECT][cfg.suggest_horizon]
        if got is None or got.n < cfg.min_suggest_calls or got.blocks < cfg.min_suggest_blocks \
                or not math.isfinite(got.lift_ci.low):
            continue
        best = out[point.direction]
        if best is None or got.lift_ci.low > best.windows[SELECT][cfg.suggest_horizon].lift_ci.low:
            out[point.direction] = point
    return out


def weekday_profile(days: Mapping[str, Sequence[Day]], calls: Sequence[ReplayCall],
                    plan: ReplayPlan) -> dict[str, dict[str, float]]:
    """Per weekday of the fit window: mean ``attn_ratio`` and calls per 100 theme-days (a Monday reads
    Sunday's news share)."""
    ratios: dict[str, list[float]] = defaultdict(list)
    theme_days: dict[str, int] = defaultdict(int)
    for seq in days.values():
        for day in seq:
            if period_of(day.trade_date, plan) in FIT:
                weekday = datetime.strptime(day.trade_date, '%Y%m%d').strftime('%a')
                theme_days[weekday] += 1
                if day.row.attn_ratio is not None:
                    ratios[weekday].append(day.row.attn_ratio)
    counts: dict[str, int] = defaultdict(int)
    for call in calls:
        if period_of(call.trade_date, plan) in FIT:
            counts[datetime.strptime(call.trade_date, '%Y%m%d').strftime('%a')] += 1
    return {wd: {'theme_days': n, 'mean_attn_ratio': fmean(ratios[wd]) if ratios[wd] else None,
                 'calls_per_100': 100 * counts[wd] / n} for wd, n in theme_days.items()}


def level_counts(days: Mapping[str, Sequence[Day]], plan: ReplayPlan, settings: IntelSettings) -> dict[str, int]:
    """Fit-window theme-days whose GDELT level saturates a production level rule: ``mentions_w`` at or above
    ``scores.high_level_mentions`` (rise damping full), a recent peak below ``lifecycle.fading_min_peak_mentions``
    (fading closed), and a known level without ``attn_ratio`` (below ``attention.min_long_ewma``)."""
    fit = [d for seq in days.values() for d in seq if period_of(d.trade_date, plan) in FIT]
    high, gate = settings.scores.high_level_mentions, settings.lifecycle.fading_min_peak_mentions
    return {'theme_days': len(fit),
            'high_level': sum(1 for d in fit if (d.row.mentions_w or 0.0) >= high),
            'below_fading_peak': sum(1 for d in fit if (d.stage_inputs.peak_mentions or 0.0) < gate),
            'no_ratio': sum(1 for d in fit if d.row.mentions_w is not None and d.row.attn_ratio is None)}


@dataclass(frozen=True)
class ThemeLevel:
    """One theme's fit days: ``no_share`` without a gated share, ``ratio_days`` with an ``attn_ratio``;
    ``max_peak``: the highest recent peak (articles per ``replay.share_scale``)."""
    days: int
    no_share: int
    ratio_days: int
    max_peak: float


def theme_levels(days: Mapping[str, Sequence[Day]], plan: ReplayPlan,
                 settings: IntelSettings) -> dict[str, ThemeLevel]:
    out = {}
    for key, seq in days.items():
        fit = [d for d in seq if period_of(d.trade_date, plan) in FIT]
        out[key] = ThemeLevel(days=len(fit), no_share=sum(1 for d in fit if d.row.mentions_w is None),
                              ratio_days=sum(1 for d in fit if d.row.attn_ratio is not None),
                              max_peak=max((d.stage_inputs.peak_mentions or 0.0 for d in fit), default=0.0))
    return out


def quiet_themes(levels: Mapping[str, ThemeLevel], settings: IntelSettings) -> dict[str, list[str]]:
    """The themes with too few articles to say anything, per direction: no rise without an ``attn_ratio`` (known on
    fewer than ``replay.min_ratio_days`` of the days), no fade when the peak never reached
    ``lifecycle.fading_min_peak_mentions``."""
    share, gate = settings.replay.min_ratio_days, settings.lifecycle.fading_min_peak_mentions
    return {RISE: sorted(k for k, lv in levels.items() if not lv.days or lv.ratio_days < share * lv.days),
            FADE: sorted(k for k, lv in levels.items() if lv.max_peak < gate)}


def monthly_norm(points: Mapping[str, Sequence[VolumePoint]]) -> dict[str, float]:
    """Median daily ``norm`` (articles GDELT monitored) per month across themes: the coverage break."""
    months: dict[str, list[int]] = defaultdict(list)
    for seq in points.values():
        for p in seq:
            months[p.ts.strftime('%Y-%m')].append(p.norm)
    return {month: median(values) for month, values in sorted(months.items())}


def _summaries(graded: Sequence[Graded], plan: ReplayPlan, settings: IntelSettings) -> dict[str, dict]:
    cfg = settings.replay
    fit = [g for g in graded if period_of(g.call.trade_date, plan) in FIT]
    late = [g for g in graded if period_of(g.call.trade_date, plan) == BREAK]
    return {
        'fit': grouped(fit, lambda g: (g.call.direction, g.horizon), cfg),
        'break': grouped(late, lambda g: (g.call.direction, g.horizon), cfg),
        'fit_by_stage': grouped(fit, lambda g: (g.call.direction, g.call.stage, g.horizon), cfg),
        'fit_by_trigger': grouped(fit, lambda g: (g.call.direction, g.call.trigger, g.horizon), cfg),
        'fit_by_polarity': grouped(fit, lambda g: (g.call.direction, _polarity(plan)[g.call.key], g.horizon), cfg),
    }


def _polarity(plan: ReplayPlan) -> dict[str, int]:
    return {t.key: t.polarity for t in plan.themes}


@dataclass
class ReplayResult:
    themes: list[str]
    missing: list[str]
    trade_dates: int
    rules: dict[str, dict[str, dict]]
    raw_calls: dict[str, dict[str, int]]
    sweep: list[SweepPoint]
    suggested: dict[str, SweepPoint | None]
    grid_points: dict[str, int]
    levels: dict[str, int]
    theme_levels: dict[str, ThemeLevel]
    quiet: dict[str, list[str]]
    attrition: dict[str, dict[str, dict[str, dict[int, Attrition]]]]
    weekdays: dict[str, dict[str, float]]
    norm_by_month: dict[str, float]
    calls: dict[str, list[ReplayCall]]


def run_replay(plan: ReplayPlan, points: Mapping[str, Sequence[VolumePoint]], bars: BarIndex,
               settings: IntelSettings) -> ReplayResult:
    trade_dates = replay_dates(bars, plan, settings)
    days = prepare(plan, points, bars, trade_dates, settings)
    keys = [t.key for t in plan.themes if t.key in days]
    table = excess_table(plan, keys, bars, trade_dates, settings)
    rules, raw, kept, lost = {}, {}, {}, {}
    reported: Windows = {'fit': (FIT, None), 'break': ((BREAK,), None)}
    for name in (PRODUCTION, GDELT):
        calls = all_calls(plan, days, settings, name)
        kept[name] = streak_starts(calls, trade_dates, settings.replay.streak_gap_sessions)
        rules[name] = _summaries(graded_signals(kept[name], table, keys, settings), plan, settings)
        lost[name] = {d: attrition([c for c in kept[name] if c.direction == d], table, plan,
                                   settings.replay.horizons, reported, trade_dates) for d in (RISE, FADE)}
        raw[name] = {d: sum(1 for c in calls if c.direction == d and period_of(c.trade_date, plan) in FIT)
                     for d in (RISE, FADE)}
    points_swept = sweep(plan, days, table, keys, trade_dates, settings)
    levels = theme_levels(days, plan, settings)
    return ReplayResult(themes=keys, missing=[t.key for t in plan.themes if t.key not in days],
                        trade_dates=len(trade_dates), rules=rules, raw_calls=raw, sweep=points_swept,
                        suggested=suggest(points_swept, settings),
                        grid_points={d: sum(1 for p in points_swept if p.direction == d) for d in (RISE, FADE)},
                        levels=level_counts(days, plan, settings), theme_levels=levels,
                        quiet=quiet_themes(levels, settings), attrition=lost,
                        weekdays=weekday_profile(days, kept[GDELT], plan), norm_by_month=monthly_norm(points),
                        calls=kept)


def _jsonable(value):
    if isinstance(value, dict):
        return {(k if isinstance(k, str) else '|'.join(map(str, k)) if isinstance(k, tuple) else str(k)):
                _jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(v) for v in value]
    if hasattr(value, '__dataclass_fields__'):
        return _jsonable(asdict(value))
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value


def write_outputs(out_dir: Path | str, result: ReplayResult, source: PointSource) -> None:
    """``source``: where the points came from; results of different sources are not comparable."""
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    summary = {'source': source} | {k: v for k, v in asdict(result).items() if k != 'calls'}
    (out / 'summary.json').write_text(json.dumps(_jsonable(summary), allow_nan=False))
    with (out / 'calls.csv').open('w', newline='') as fh:
        writer = csv.writer(fh)
        writer.writerow(['rules', 'key', 'trade_date', 'direction', 'stage', 'score', 'trigger'])
        for rules, calls in result.calls.items():
            for c in calls:
                writer.writerow([rules, c.key, c.trade_date, c.direction, c.stage, f'{c.score:.4f}', c.trigger])
