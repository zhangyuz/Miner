from __future__ import annotations

import logging
from collections import defaultdict
from collections.abc import Iterable, Mapping
from datetime import datetime, timedelta

from celery.exceptions import SoftTimeLimitExceeded
from pymongo.database import Database

from intel.config import IntelSettings
from intel.config.defaults import AttentionCfg
from intel.contracts import (Item, ItemKind, Period, RoundResult, Source, StageState, Story, Theme, ThemeMetric,
                             ThemeStatus, XAuthor, utcnow)
from intel.market_time import new_york
from intel.process.stories import author_key
from intel.scoring import gdelt_breadth
from intel.scoring.attention import (HOUR, NEW_AUTHOR_DAYS, Mention, Tier, WindowCounts, attention_fields,
                                     attention_trend, floor_hour, known_since, latest_sightings, quiet_dates,
                                     quiet_hours, trend_start, window_counts)
from intel.scoring.price import BENCHMARK, load_bars
from intel.store import count, delete_where, find, get, upsert

log = logging.getLogger(__name__)

REFRESH_HOURS = 3
HOURLY_KEEP_DAYS = 63
RSS_PREFIX = 'rss:'
DEFAULT_SOURCE_WEIGHT = 1.0
FAMILY_STATE = 'theme_metric_family:'
_MEMBERS = 'members'
THEME_FAILED = 'theme_metrics: a theme failed; see the log'


def theme_families(themes: Iterable[Theme]) -> dict[str, frozenset[str]]:
    by_id = {t.theme_id: t for t in themes}

    def root(theme_id: str) -> str | None:
        seen: set[str] = set()
        while theme_id in by_id and theme_id not in seen:
            seen.add(theme_id)
            nxt = by_id[theme_id].merged_into
            if nxt is None:
                return theme_id
            theme_id = nxt
        return None

    families: dict[str, set[str]] = defaultdict(set)
    for theme_id in by_id:
        live = root(theme_id)
        if live is not None:
            families[live].add(theme_id)
    return {live: frozenset(ids) for live, ids in families.items()}


def is_person(author: str) -> bool:
    return bool(author.strip())


def _tier(item: Item, followers: Mapping[str, int], cfg: AttentionCfg) -> Tier:
    if item.kind == ItemKind.VIDEO.value:
        return Tier.YOUTUBE
    if item.kind == ItemKind.NEWS.value:
        return Tier.NEWS
    big = followers.get(item.author.strip().lower(), 0) >= cfg.big_account_followers
    return Tier.X_BIG if big else Tier.X_NICHE


def _story_weight(story: Story, family: frozenset[str], cfg: AttentionCfg) -> float:
    return 1.0 if story.primary_theme_id in family else cfg.secondary_weight


def count_rss_items(db: Database, start: datetime, end: datetime) -> int:
    return count(db, Item, {'source_key': {'$regex': f'^{RSS_PREFIX}'}, 'published_at': {'$gte': start, '$lt': end}})


class ThemeData:
    def __init__(self, db: Database, settings: IntelSettings, family: frozenset[str], start: datetime,
                 end: datetime, source_weights: Mapping[str, float]):
        cfg = settings.attention
        lookback = start - timedelta(days=NEW_AUTHOR_DAYS)
        in_family = {'$in': sorted(family)}
        stories = find(db, Story, {'merged_into': None, 'last_seen': {'$gte': lookback},
                                   'first_seen': {'$lt': end},
                                   '$or': [{'primary_theme_id': in_family},
                                           {'secondary_theme_ids': in_family}]})
        weight = {s.story_id: _story_weight(s, family, cfg) for s in stories}
        items = find(db, Item, {'story_id': {'$in': sorted(weight)},
                                'published_at': {'$gte': start, '$lt': end}}) if weight else []
        handles = sorted({i.author.strip().lower() for i in items if i.kind == ItemKind.TWEET.value})
        followers = {a.username: a.followers or 0
                     for a in find(db, XAuthor, {'username': {'$in': handles}})} if handles else {}
        self.mentions = [Mention(
            item_id=i.item_id, author=author_key(i), tier=_tier(i, followers, cfg),
            weight=source_weights.get(i.source_key, DEFAULT_SOURCE_WEIGHT) * weight[i.story_id],
            published_at=i.published_at, stance=i.ann.stance if i.ann else None,
            rss=i.source_key.startswith(RSS_PREFIX), person=is_person(i.author)) for i in items]
        self.prior = self._sightings(db, sorted(weight), lookback, start) if weight else {}

    @staticmethod
    def _sightings(db: Database, story_ids: list[str], lookback: datetime,
                   start: datetime) -> dict[str, datetime]:
        items = find(db, Item, {'story_id': {'$in': story_ids}, 'published_at': {'$gte': lookback, '$lt': start}},
                     sort=[('published_at', 1)], omit=['ann'])
        return {author_key(i): i.published_at for i in items}

    def counts(self, start: datetime, as_of: datetime) -> WindowCounts:
        return window_counts(self.mentions, start, as_of,
                             latest_sightings(self.prior, self.mentions, start))


class RoundContext:
    def __init__(self, db: Database, settings: IntelSettings):
        self.db, self.settings = db, settings
        self.covered_from = collection_start(db)
        self.source_weights = {s.key: s.weight for s in find(db, Source, {})}
        self.families = theme_families(find(db, Theme, {}))
        self.gdelt = get(db, StageState, name=gdelt_breadth.STATE_NAME)
        self.recorded: dict[str, list[str]] = {
            row.name.removeprefix(FAMILY_STATE): row.data[_MEMBERS]
            for row in find(db, StageState, {'name': {'$regex': f'^{FAMILY_STATE}'}})}
        self._rss: dict[tuple[datetime, datetime], int] = {}
        self._sessions: set[str] | None = None

    def quiet(self, start: datetime, end: datetime) -> frozenset[datetime]:
        first, last = new_york(start).date(), new_york(end).date()
        if self._sessions is None:
            bars = load_bars(self.db, [BENCHMARK], f'{last:%Y%m%d}', HOURLY_KEEP_DAYS)
            self._sessions = {b.date for b in bars.get(BENCHMARK, [])}
        return quiet_hours(start, end, quiet_dates(first, last, self._sessions))

    def family(self, theme_id: str) -> frozenset[str]:
        return self.families.get(theme_id, frozenset({theme_id}))

    def family_changed(self, theme_id: str) -> bool:
        return set(self.recorded.get(theme_id, [theme_id])) != self.family(theme_id)

    def record_family(self, theme_id: str) -> None:
        self.recorded[theme_id] = sorted(self.family(theme_id))
        upsert(self.db, StageState(name=f'{FAMILY_STATE}{theme_id}', data={_MEMBERS: self.recorded[theme_id]}))

    def rss_total(self, start: datetime, end: datetime) -> int:
        if (start, end) not in self._rss:
            self._rss[(start, end)] = count_rss_items(self.db, start, end)
        return self._rss[(start, end)]

    def data(self, theme: Theme, start: datetime, end: datetime) -> ThemeData:
        return ThemeData(self.db, self.settings, self.family(theme.theme_id), start, end,
                         self.source_weights)


def stored_hours(db: Database, theme_id: str, start: datetime, end: datetime) -> dict[datetime, float]:
    rows = find(db, ThemeMetric, {'theme_id': theme_id, 'period': Period.HOUR.value,
                                  'ts': {'$gte': start, '$lt': end}})
    return {row.ts: row.mentions_w or 0.0 for row in rows}


def has_hours_from(db: Database, theme_id: str, start: datetime) -> bool:
    return bool(find(db, ThemeMetric, {'theme_id': theme_id, 'period': Period.HOUR.value, 'ts': {'$gte': start}},
                     limit=1))


def collection_start(db: Database) -> datetime | None:
    first = find(db, Item, {}, sort=[('fetched_at', 1)], limit=1)
    return first[0].fetched_at if first else None


def trend_rows(db: Database, theme_id: str, as_of: datetime) -> dict[datetime, float]:
    return stored_hours(db, theme_id, trend_start(as_of), as_of)


def due_hours(stored: Iterable[datetime], first_hour: datetime, end: datetime,
              covered_from: datetime | None = None) -> list[datetime]:
    have = set(stored)
    hour = max(floor_hour(first_hour), known_since(end, covered_from))
    refresh_from = end - REFRESH_HOURS * HOUR
    due = []
    while hour < end:
        if hour >= refresh_from or hour not in have:
            due.append(hour)
        hour += HOUR
    return due


def update_hourly(ctx: RoundContext, theme: Theme, end: datetime) -> int:
    cfg = ctx.settings.attention
    first_hour = floor_hour(theme.first_seen)
    window_start = known_since(end, ctx.covered_from)
    rows = stored_hours(ctx.db, theme.theme_id, window_start, end)
    merged = ctx.family_changed(theme.theme_id)
    due = due_hours({} if merged else rows, first_hour, end, ctx.covered_from)
    if not due:
        return 0
    reads_from = trend_start(due[0] + HOUR)
    if reads_from < window_start:
        rows.update(stored_hours(ctx.db, theme.theme_id, reads_from, window_start))
    quiet = ctx.quiet(reads_from, end)
    data = ctx.data(theme, due[0], end)
    for hour in due:
        as_of = hour + HOUR
        counts = data.counts(hour, as_of)
        rows[hour] = counts.mentions_w
        trend = attention_trend(rows, first_hour, as_of, cfg, ctx.covered_from, quiet)
        fields = attention_fields(theme, counts, trend,
                                  ctx.rss_total(hour, as_of),
                                  gdelt_breadth.share_for(ctx.gdelt, theme.theme_id, as_of), as_of)
        upsert(ctx.db, ThemeMetric(theme_id=theme.theme_id, period=Period.HOUR, ts=hour, **fields))
    if merged and not has_hours_from(ctx.db, theme.theme_id, end):
        ctx.record_family(theme.theme_id)
    return len(due)


def prune_hourly(db: Database, before: datetime) -> int:
    return delete_where(db, ThemeMetric, {'period': Period.HOUR.value, 'ts': {'$lt': before}})


def run_theme_metrics_round(db: Database, settings: IntelSettings,
                            now: datetime | None = None) -> RoundResult:
    end = floor_hour(now or utcnow())
    ctx = RoundContext(db, settings)
    result = RoundResult()
    for theme in find(db, Theme, {'status': ThemeStatus.ACTIVE.value}, sort=[('theme_id', 1)]):
        try:
            result.saved += update_hourly(ctx, theme, end)
        except SoftTimeLimitExceeded:
            raise
        except Exception:  # pylint: disable=broad-exception-caught
            log.exception('theme metrics failed for %s', theme.theme_id)
            result.fail(THEME_FAILED)
    pruned = prune_hourly(db, end - timedelta(days=HOURLY_KEEP_DAYS))
    log.info('theme metrics: %d rows written, %d old hourly rows deleted', result.saved, pruned)
    return result
