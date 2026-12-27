"""GDELT daily news breadth per theme (WP5.1 secondary feature; plan ruling 8).

The share (matching / monitored articles) of one UTC day is valid only when that day's ``norm`` is at least
``attention.gdelt_min_norm_ratio`` times the median norm of the days like it (weekend days, or the others: fewer
articles appear on a weekend) among the ``gdelt_baseline_days`` before it; otherwise,
or when GDELT has no point for the day, it is None (never 0 as a stand-in). Shares live in the ``intel_state``
row ``gdelt_breadth`` (``data['days'][YYYYMMDD][theme_id]``) for ``gdelt_keep_days`` days; metric rows copy
the share of the UTC day before their ``as_of``, and rows written before their day's share existed get it when
it is stored.
"""
from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta
from statistics import median
from typing import Protocol

from pymongo.database import Database

from intel.config.defaults import AttentionCfg, IntelSettings
from intel.contracts import Period, RoundResult, StageState, Theme, ThemeMetric, ThemeStatus, utcnow
from intel.ingest.gdelt import (GdeltBlocked, GdeltCoarseResolution, GdeltDeadlineExceeded, GdeltError,
                                GdeltQueryError, GdeltRateLimited, Resolution, VolumePoint, build_query)
from intel.store import find, get, set_fields, upsert

log = logging.getLogger(__name__)

STATE_NAME = 'gdelt_breadth'
DAYS_KEY = 'days'
FAILED_RUNS_KEY = 'failed_runs'
STOPPED_NOTE = 'gdelt_breadth: GDELT rate limit or deadline; the other themes wait for the next run'
QUERY_FAILED_NOTE = 'gdelt_breadth: a theme query failed; see the log'
NO_ANSWER_NOTE = 'gdelt_breadth: GDELT answered no query; see the log'


class Timeline(Protocol):
    def timeline(self, query: str, start: datetime, end: datetime, resolution: Resolution | str = ...,
                 *, deadline: datetime | None = ...) -> list[VolumePoint]: ...

STOPS_THE_RUN = (GdeltBlocked, GdeltRateLimited, GdeltDeadlineExceeded)
NEVER_ANSWERED = (GdeltQueryError, GdeltCoarseResolution)


def day_key(day: datetime) -> str:
    return day.strftime('%Y%m%d')


def share_for(state: StageState | None, theme_id: str, as_of: datetime) -> float | None:
    """The stored share of ``theme_id`` for the UTC day before ``as_of``'s date (complete by ``as_of``)."""
    if state is None:
        return None
    days: Mapping[str, Mapping[str, float | None]] = state.data.get(DAYS_KEY, {})
    value = days.get(day_key(as_of - timedelta(days=1)), {}).get(theme_id)
    return float(value) if isinstance(value, (int, float)) else None


def _on_weekend(day: datetime) -> bool:
    return day.weekday() >= 5


def gated_share(points: Sequence[VolumePoint], day: datetime, cfg: AttentionCfg) -> float | None:
    """``value / norm`` of ``day`` when its norm passes the rule (module docstring), else None."""
    point = next((p for p in points if p.ts == day), None)
    if point is None or point.norm <= 0:
        return None
    since = day - timedelta(days=cfg.gdelt_baseline_days)
    baseline = [p for p in points if since <= p.ts < day and p.norm > 0]
    alike = [p.norm for p in baseline if _on_weekend(p.ts) == _on_weekend(day)]
    if len(baseline) < cfg.gdelt_min_baseline_days or not alike:
        return None
    if point.norm < cfg.gdelt_min_norm_ratio * median(alike):
        return None
    return point.value / point.norm


def _save(db: Database, days: dict, failed_runs: dict[str, int], keep: int) -> None:
    newest = dict(sorted(days.items())[-keep:])
    upsert(db, StageState(name=STATE_NAME, data={DAYS_KEY: newest, FAILED_RUNS_KEY: failed_runs}))


def fill_rows(db: Database, theme_id: str, day: datetime, share: float) -> int:
    """Copy ``share`` into the theme's metric rows that read ``day`` and still hold None: hourly rows whose
    ``as_of`` falls on the next UTC day, and the daily row of that date (its ``as_of`` is that evening)."""
    reader_start = day + timedelta(days=1)
    hourly = {'period': Period.HOUR.value, 'ts': {'$gte': reader_start - timedelta(hours=1),
                                                  '$lt': reader_start + timedelta(hours=23)}}
    daily = {'period': Period.DAY.value, 'ts': reader_start}
    rows = find(db, ThemeMetric, {'theme_id': theme_id, 'gdelt_volume': None, '$or': [hourly, daily]})
    for row in rows:
        key = {'theme_id': theme_id, 'period': row.period, 'ts': row.ts}
        set_fields(db, ThemeMetric, key, gdelt_volume=share)
    return len(rows)


def _missing_days(days: dict, theme_id: str, wanted: list[datetime]) -> list[datetime]:
    return [day for day in wanted if theme_id not in days.get(day_key(day), {})]


def _theme_points(client: Timeline, theme: Theme, start: datetime, end: datetime, settings: IntelSettings,
                  result: RoundResult, failed_runs: dict[str, int]) -> list[VolumePoint] | None:
    """The theme's daily points: none without a usable keyword or when GDELT will never answer the query. None after
    a failure that may pass, so that the next run asks again. ``failed_runs`` counts a theme's failures in a row: only
    the first ``attention.gdelt_failed_runs_noted`` are noted. A rate limit, block or deadline propagates."""
    try:
        query = build_query(theme.keywords, settings.gdelt_client)
    except ValueError:
        return []
    try:
        points = client.timeline(query, start, end, Resolution.DAY.value)
    except STOPS_THE_RUN:
        raise
    except GdeltError as exc:
        log.exception('gdelt breadth query failed for %s', theme.theme_id)
        failed_runs[theme.theme_id] = failed_runs.get(theme.theme_id, 0) + 1
        news = failed_runs[theme.theme_id] <= settings.attention.gdelt_failed_runs_noted
        if news and QUERY_FAILED_NOTE not in result.skipped:
            result.skip(QUERY_FAILED_NOTE)
        return [] if isinstance(exc, NEVER_ANSWERED) else None
    failed_runs.pop(theme.theme_id, None)
    result.saved += 1
    return points


def _store_days(db: Database, days: dict, theme_id: str, missing: Sequence[datetime],
                points: Sequence[VolumePoint], cfg: AttentionCfg) -> None:
    for day in missing:
        share = gated_share(points, day, cfg)
        days.setdefault(day_key(day), {})[theme_id] = share
        if share is not None:
            fill_rows(db, theme_id, day, share)


def run_gdelt_breadth_round(db: Database, settings: IntelSettings, client: Timeline,
                            now: datetime | None = None) -> RoundResult:
    """Each active theme's share of the last ``attention.gdelt_catch_up_days`` UTC days that it misses (spec
    §3.3 GDELT row: once a day, D-1; a stopped run's days are caught up the next run), with one request per
    theme covering all of them; themes without a usable English keyword get None. Each share is also copied
    into the metric rows that read its day and still hold None. Progress is saved after each theme; a rate
    limit, block or deadline stops the run (``ok`` False). So does not a failed query, but a run in which several
    failed and none was answered fails too."""
    cfg = settings.attention
    today = (now or utcnow()).replace(hour=0, minute=0, second=0, microsecond=0)
    wanted = [today - timedelta(days=n) for n in range(cfg.gdelt_catch_up_days, 0, -1)]
    state = get(db, StageState, name=STATE_NAME)
    days = {key: dict(value) for key, value in state.data.get(DAYS_KEY, {}).items()} if state else {}
    themes = find(db, Theme, {'status': ThemeStatus.ACTIVE.value}, sort=[('theme_id', 1)])
    failed_before = state.data.get(FAILED_RUNS_KEY, {}) if state else {}
    failed_runs = {t.theme_id: failed_before[t.theme_id] for t in themes if t.theme_id in failed_before}
    result, unanswered = RoundResult(), 0
    for theme in themes:
        missing = _missing_days(days, theme.theme_id, wanted)
        if not missing:
            continue
        try:
            points = _theme_points(client, theme, missing[0] - timedelta(days=cfg.gdelt_baseline_days), today,
                                   settings, result, failed_runs)
        except STOPS_THE_RUN as exc:
            log.warning('gdelt breadth stopped at %s: %r', theme.theme_id, exc)
            result.fail(STOPPED_NOTE)
            break
        if points is None:
            unanswered += 1
        else:
            _store_days(db, days, theme.theme_id, missing, points, cfg)
        _save(db, days, failed_runs, cfg.gdelt_keep_days)
    if unanswered > 1 and not result.saved:
        result.fail(NO_ANSWER_NOTE)
    return result
