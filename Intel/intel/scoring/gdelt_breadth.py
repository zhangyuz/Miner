"""GDELT daily news breadth per theme (WP5.1 secondary feature; plan ruling 8).

The share (matching / monitored articles) of one UTC day is valid only when that day's ``norm`` is at least
``attention.gdelt_min_norm_ratio`` times the median norm of the ``gdelt_baseline_days`` before it; otherwise,
or when GDELT has no point for the day, it is None (never 0 as a stand-in). Shares live in the ``intel_state``
row ``gdelt_breadth`` (``data['days'][YYYYMMDD][theme_id]``) for ``gdelt_keep_days`` days; metric rows copy
the share of the UTC day before their ``as_of``.
"""
from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta
from statistics import median
from typing import Protocol

from pymongo.database import Database

from intel.config.defaults import AttentionCfg, IntelSettings
from intel.contracts import RoundResult, StageState, Theme, ThemeStatus, utcnow
from intel.ingest.gdelt import (GdeltDeadlineExceeded, GdeltError, GdeltRateLimited, Resolution,
                                VolumePoint, build_query)
from intel.store import find, get, upsert

log = logging.getLogger(__name__)

STATE_NAME = 'gdelt_breadth'
DAYS_KEY = 'days'
STOPPED_NOTE = 'gdelt_breadth: GDELT rate limit or deadline; the other themes wait for the next run'
QUERY_FAILED_NOTE = 'gdelt_breadth: a theme query failed; see the log'


class Timeline(Protocol):
    def timeline(self, query: str, start: datetime, end: datetime, resolution: Resolution | str = ...,
                 *, deadline: datetime | None = ...) -> list[VolumePoint]: ...


def day_key(day: datetime) -> str:
    return day.strftime('%Y%m%d')


def share_for(state: StageState | None, theme_id: str, as_of: datetime) -> float | None:
    """The stored share of ``theme_id`` for the UTC day before ``as_of``'s date (complete by ``as_of``)."""
    if state is None:
        return None
    days: Mapping[str, Mapping[str, float | None]] = state.data.get(DAYS_KEY, {})
    value = days.get(day_key(as_of - timedelta(days=1)), {}).get(theme_id)
    return float(value) if isinstance(value, (int, float)) else None


def gated_share(points: Sequence[VolumePoint], day: datetime, cfg: AttentionCfg) -> float | None:
    """``value / norm`` of ``day`` when its norm passes the rule (module docstring), else None."""
    point = next((p for p in points if p.ts == day), None)
    if point is None or point.norm <= 0:
        return None
    since = day - timedelta(days=cfg.gdelt_baseline_days)
    baseline = [p.norm for p in points if since <= p.ts < day and p.norm > 0]
    if len(baseline) < cfg.gdelt_min_baseline_days or point.norm < cfg.gdelt_min_norm_ratio * median(baseline):
        return None
    return point.value / point.norm


def _save(db: Database, days: dict, keep: int) -> None:
    newest = dict(sorted(days.items())[-keep:])
    upsert(db, StageState(name=STATE_NAME, data={DAYS_KEY: newest}))


def run_gdelt_breadth_round(db: Database, settings: IntelSettings, client: Timeline,
                            now: datetime | None = None) -> RoundResult:
    """The previous UTC day's share for every active theme with a usable English keyword (spec §3.3 GDELT
    row: once a day, D-1). Progress is saved after each theme; a rerun skips the themes already done; a rate
    limit or deadline stops the run (``ok`` False)."""
    cfg = settings.attention
    today = (now or utcnow()).replace(hour=0, minute=0, second=0, microsecond=0)
    day = today - timedelta(days=1)
    state = get(db, StageState, name=STATE_NAME)
    days = dict(state.data.get(DAYS_KEY, {})) if state else {}
    shares = dict(days.get(day_key(day), {}))
    result = RoundResult()
    for theme in find(db, Theme, {'status': ThemeStatus.ACTIVE.value}, sort=[('theme_id', 1)]):
        if theme.theme_id in shares:
            continue
        try:
            query = build_query(theme.keywords, settings.gdelt_client)
            points = client.timeline(query, day - timedelta(days=cfg.gdelt_baseline_days), today,
                                     Resolution.DAY.value)
        except ValueError:
            shares[theme.theme_id] = None
        except (GdeltRateLimited, GdeltDeadlineExceeded) as exc:
            log.warning('gdelt breadth stopped at %s: %r', theme.theme_id, exc)
            result.fail(STOPPED_NOTE)
            break
        except GdeltError:
            log.exception('gdelt breadth query failed for %s', theme.theme_id)
            shares[theme.theme_id] = None
            if QUERY_FAILED_NOTE not in result.skipped:
                result.skip(QUERY_FAILED_NOTE)
        else:
            shares[theme.theme_id] = gated_share(points, day, cfg)
            result.saved += 1
        days[day_key(day)] = shares
        _save(db, days, cfg.gdelt_keep_days)
    return result
