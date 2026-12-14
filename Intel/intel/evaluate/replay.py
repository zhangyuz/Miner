"""GDELT historical replay (WP6.2; spec §6 历史回放; plan docs/superpowers/plans/2026-12-14-intel-calib.md,
rulings 17-20).

A versioned list of curated past themes (``replay_themes.json``: GDELT keywords, a US basket, polarity) is
replayed day by day: GDELT's daily news share is the only attention input, price confirmation and forward
excess come from daily bars, and stages, scores and calls come from the WP5.1-5.3 functions. Research only:
nothing here writes to Mongo.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import logging
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from intel.config import DEFAULTS
from intel.config.defaults import IntelSettings
from intel.contracts import Symbol
from intel.ingest.gdelt import GdeltClient, GdeltError, Resolution, VolumePoint, build_query
from intel.scoring.gdelt_breadth import Timeline

log = logging.getLogger(__name__)

REPLAY_THEMES = Path(__file__).with_name('replay_themes.json')
MIN_BASKET, MAX_BASKET = 5, 15


class ReplayTheme(BaseModel):
    """``polarity``: +1 when heat around the theme is good for its basket, -1 when it is bad."""
    model_config = ConfigDict(extra='forbid', frozen=True)
    key: str = Field(pattern=r'^[a-z0-9_]+$')
    name_zh: str
    name_en: str
    polarity: Literal[1, -1]
    keywords: list[str] = Field(min_length=1)
    basket: list[Symbol] = Field(min_length=MIN_BASKET, max_length=MAX_BASKET)

    @model_validator(mode='after')
    def _distinct_symbols(self) -> ReplayTheme:
        if len(set(self.basket)) != len(self.basket):
            raise ValueError(f'{self.key}: basket repeats a symbol')
        return self


class ReplayPlan(BaseModel):
    """Fetch from ``fetch_start`` (gate baseline and EWMA warm-up), fit on ``[fit_start, break_start)``,
    report ``[break_start, end]`` apart (GDELT coverage break), fetch up to ``end`` (exclusive)."""
    model_config = ConfigDict(extra='forbid', frozen=True)
    version: int
    fetch_start: date
    fit_start: date
    break_start: date
    end: date
    themes: list[ReplayTheme] = Field(min_length=1)

    @model_validator(mode='after')
    def _ordered_and_distinct(self) -> ReplayPlan:
        if not self.fetch_start < self.fit_start < self.break_start < self.end:
            raise ValueError('dates must be fetch_start < fit_start < break_start < end')
        keys = [t.key for t in self.themes]
        if len(set(keys)) != len(keys):
            raise ValueError('theme keys repeat')
        for theme in self.themes:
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


@dataclass
class Fetched:
    """``points``: theme key → daily points; ``missing``: keys GDELT gave no answer for (rate limit after the
    client's retries, or an error; a rerun asks only what the disk cache lacks)."""
    points: dict[str, list[VolumePoint]] = field(default_factory=dict)
    missing: list[str] = field(default_factory=list)


def fetch_all(client: Timeline, plan: ReplayPlan, settings: IntelSettings,
              themes: Sequence[ReplayTheme] | None = None) -> Fetched:
    out = Fetched()
    for theme in themes or plan.themes:
        try:
            out.points[theme.key] = fetch_points(client, theme, plan, settings)
        except GdeltError as exc:
            log.warning('GDELT gave no answer for %s: %r', theme.key, exc)
            out.missing.append(theme.key)
    return out


def settings_with_cache(cache_dir: str, base: IntelSettings = DEFAULTS,
                        min_interval_s: float | None = None) -> IntelSettings:
    """``base`` with the GDELT disk cache at ``cache_dir`` and, when given, another request spacing (the CLI
    accepts only a slower one; retries unchanged)."""
    raw = base.model_dump()
    raw['gdelt_client']['cache_dir'] = cache_dir
    if min_interval_s is not None:
        raw['gdelt']['min_interval_s'] = min_interval_s
    return IntelSettings.model_validate(raw)


def _fetch(args: argparse.Namespace) -> int:
    plan = load_plan(args.themes)
    settings = settings_with_cache(args.cache, min_interval_s=args.min_interval)
    got = fetch_all(GdeltClient(settings), plan, settings)
    log.info('fetched %d themes; missing %s', len(got.points), got.missing)
    return 1 if got.missing else 0


def _spacing(text: str) -> float:
    value = float(text)
    if value < DEFAULTS.gdelt.min_interval_s:
        raise argparse.ArgumentTypeError(f'at least {DEFAULTS.gdelt.min_interval_s} s')
    return value


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog='python -m intel.evaluate.replay', description=__doc__.split('\n')[0])
    sub = parser.add_subparsers(dest='command', required=True)
    fetch = sub.add_parser('fetch', help='fetch (and cache) every theme\'s GDELT daily points')
    fetch.add_argument('--themes', default=str(REPLAY_THEMES))
    fetch.add_argument('--cache', required=True, help='GDELT disk cache directory')
    fetch.add_argument('--min-interval', type=_spacing, help='seconds between GDELT requests (>= the default)')
    fetch.set_defaults(run=_fetch)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')
    args = _parser().parse_args(argv)
    return args.run(args)


if __name__ == '__main__':
    raise SystemExit(main())
