"""Replay inputs (WP6.2; calib plan ruling 17): the versioned theme file and each theme's GDELT daily points."""
from __future__ import annotations

import hashlib
import json
import logging
import os
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from intel.config import DEFAULTS
from intel.config.defaults import IntelSettings
from intel.contracts import Symbol, utcnow
from intel.ingest.gdelt import (GdeltBlocked, GdeltCoarseResolution, GdeltDeadlineExceeded, GdeltError,
                                GdeltRateLimited, Resolution, VolumePoint, build_query)
from intel.scoring.gdelt_breadth import Timeline

log = logging.getLogger(__name__)

REPLAY_THEMES = Path(__file__).with_name('replay_themes.json')
MIN_BASKET, MAX_BASKET = 5, 15


class ReplayTheme(BaseModel):
    """``polarity``: +1 when heat around the theme is good for its basket, -1 when it is bad. ``keywords``: the
    GDELT query terms (at most ``replay.max_keywords``); ``dropped_keywords``: terms left out of the query to
    keep it light; only ``articles --wide`` counts them."""
    model_config = ConfigDict(extra='forbid', frozen=True)
    key: str = Field(pattern=r'^[a-z0-9_]+$')
    name_zh: str
    name_en: str
    polarity: Literal[1, -1]
    keywords: list[str] = Field(min_length=1)
    dropped_keywords: list[str] = []
    basket: list[Symbol] = Field(min_length=MIN_BASKET, max_length=MAX_BASKET)

    @model_validator(mode='after')
    def _distinct_symbols(self) -> ReplayTheme:
        if len(set(self.basket)) != len(self.basket):
            raise ValueError(f'{self.key}: basket repeats a symbol')
        return self


class ReplayPlan(BaseModel):
    """Fetch from ``fetch_start`` (gate baseline and EWMA warm-up), fit on ``[fit_start, break_start)`` (the
    sweep selects on ``[fit_start, check_start)`` and checks on ``[check_start, break_start)``), report
    ``[break_start, end)`` apart (GDELT coverage break); fetch up to ``end`` (exclusive)."""
    model_config = ConfigDict(extra='forbid', frozen=True)
    version: int
    fetch_start: date
    fit_start: date
    check_start: date
    break_start: date
    end: date
    themes: list[ReplayTheme] = Field(min_length=1)

    @model_validator(mode='after')
    def _ordered_and_distinct(self) -> ReplayPlan:
        if not self.fetch_start < self.fit_start < self.check_start < self.break_start < self.end:
            raise ValueError('dates must be fetch_start < fit_start < check_start < break_start < end')
        keys = [t.key for t in self.themes]
        if len(set(keys)) != len(keys):
            raise ValueError('theme keys repeat')
        for theme in self.themes:
            if len(theme.keywords) > DEFAULTS.replay.max_keywords:
                raise ValueError(f'{theme.key}: more than {DEFAULTS.replay.max_keywords} query keywords')
            build_query(theme.keywords, DEFAULTS.gdelt_client)
        return self


def load_plan(path: Path | str = REPLAY_THEMES) -> ReplayPlan:
    return ReplayPlan.model_validate(json.loads(Path(path).read_text()))


def theme_id(key: str) -> str:
    """A stable contract theme id for a replay theme key."""
    return 'th_' + hashlib.sha256(key.encode()).hexdigest()[:12]


def _midnight(day: date) -> datetime:
    return datetime(day.year, day.month, day.day)


def fetch_windows(start: date, end: date, max_days: int) -> list[tuple[datetime, datetime]]:
    """``[start, end)`` cut into consecutive windows of at most ``max_days`` days, oldest first."""
    out, lo, stop = [], _midnight(start), _midnight(end)
    while lo < stop:
        hi = min(lo + timedelta(days=max_days), stop)
        out.append((lo, hi))
        lo = hi
    return out


def fetch_points(client: Timeline, theme: ReplayTheme, plan: ReplayPlan,
                 settings: IntelSettings) -> list[VolumePoint]:
    """The theme's daily GDELT points over ``[fetch_start, end)``, oldest first."""
    query = build_query(theme.keywords, settings.gdelt_client)
    points: list[VolumePoint] = []
    for lo, hi in fetch_windows(plan.fetch_start, plan.end, settings.replay.gdelt_window_days):
        points.extend(client.timeline(query, lo, hi, Resolution.DAY.value))
    return sorted({p.ts: p for p in points}.values(), key=lambda p: p.ts)


PointSource = Literal['api', 'articles', 'articles-wide']


@dataclass
class Fetched:
    """``points``: theme key → daily points; ``missing``: keys GDELT gave no answer for (rate limit after the
    client's retries, or an error; a rerun asks only what the disk cache lacks); ``source``: GDELT's search API, or
    our count of its article lists (``articles-wide``: with the dropped keywords)."""
    points: dict[str, list[VolumePoint]] = field(default_factory=dict)
    missing: list[str] = field(default_factory=list)
    source: PointSource = 'api'


def fetch_all(client: Timeline, plan: ReplayPlan, settings: IntelSettings, *,
              pause: Callable[[float], None] = time.sleep, clock: Callable[[], datetime] = utcnow,
              until: datetime | None = None) -> Fetched:
    """Every theme in plan order, one request at a time. A rate limit or deadline pauses the whole fetch for
    the next ``replay.cool_off_minutes`` and retries the theme; a cool-off that would end after ``until`` stops
    the fetch with the rest missing, and so do ``replay.max_rate_limits_in_a_row`` refusals, a block and a window
    GDELT will not serve by day. Another error leaves only its theme missing."""
    out = Fetched()
    cool_offs = settings.replay.cool_off_minutes
    strikes = 0
    themes = list(plan.themes)
    for index, theme in enumerate(themes):
        while True:
            try:
                out.points[theme.key] = fetch_points(client, theme, plan, settings)
                strikes = 0
                break
            except (GdeltRateLimited, GdeltDeadlineExceeded) as exc:
                minutes = cool_offs[min(strikes, len(cool_offs) - 1)]
                resume = clock() + timedelta(minutes=minutes)
                if until is not None and resume > until:
                    out.missing.extend(t.key for t in themes[index:])
                    log.info('stopping at %s: the next request (%s) would be after %s', theme.key, resume, until)
                    return out
                strikes += 1
                if strikes >= settings.replay.max_rate_limits_in_a_row:
                    out.missing.extend(t.key for t in themes[index:])
                    log.warning('stopping at %s: %d refusals in a row', theme.key, strikes)
                    return out
                log.info('GDELT rate limited at %s (%r); next request at %s', theme.key, exc, resume)
                pause(minutes * 60)
            except (GdeltBlocked, GdeltCoarseResolution) as exc:
                out.missing.extend(t.key for t in themes[index:])
                log.error('stopping at %s: %r', theme.key, exc)
                return out
            except GdeltError as exc:
                log.warning('GDELT gave no answer for %s: %r', theme.key, exc)
                out.missing.append(theme.key)
                break
        log.info('%d/%d themes fetched, %d missing', len(out.points), len(themes), len(out.missing))
    return out


def settings_with_cache(cache_dir: str, base: IntelSettings = DEFAULTS,
                        min_interval_s: float | None = None, window_days: int | None = None) -> IntelSettings:
    """``base`` for the replay fetch: the GDELT disk cache at ``cache_dir``, ``replay.client_attempts`` tries per
    request, the span cap raised to ``window_days`` (default ``replay.gdelt_window_days``) and, when given, another
    request spacing (the CLI accepts only a slower one)."""
    raw = base.model_dump()
    raw['gdelt_client']['cache_dir'] = cache_dir
    raw['gdelt_client']['max_attempts'] = base.replay.client_attempts
    window = base.replay.gdelt_window_days if window_days is None else window_days
    raw['replay']['gdelt_window_days'] = window
    if window > base.gdelt.max_timespan_days:
        raw['gdelt']['max_timespan_days'] = window
        raw['gdelt_client']['chunk_hours']['day'] = window * 24
    if min_interval_s is not None:
        raw['gdelt']['min_interval_s'] = min_interval_s
    return IntelSettings.model_validate(raw)


def write_whole(path: Path, text: str) -> None:
    """``path`` holds all of ``text`` or what it held before."""
    fresh = path.with_suffix('.new')
    fresh.write_text(text)
    os.replace(fresh, path)


def write_points(path: Path | str, fetched: Fetched) -> None:
    """``{"source": ..., "points": {key: [[iso day, value, norm], ...]}, "missing": [...]}``."""
    body = {'source': fetched.source,
            'points': {key: [[p.ts.isoformat(), p.value, p.norm] for p in pts] for key, pts in fetched.points.items()},
            'missing': fetched.missing}
    write_whole(Path(path), json.dumps(body))


def read_points(path: Path | str) -> Fetched:
    body = json.loads(Path(path).read_text())
    points = {key: [VolumePoint(datetime.fromisoformat(ts), value, norm) for ts, value, norm in rows]
              for key, rows in body['points'].items()}
    return Fetched(points=points, missing=list(body['missing']), source=body.get('source', 'api'))
