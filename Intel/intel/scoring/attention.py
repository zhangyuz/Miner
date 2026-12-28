from __future__ import annotations

import logging
import math
from collections import defaultdict
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from enum import StrEnum
from statistics import fmean, pstdev

from celery.exceptions import SoftTimeLimitExceeded
from pymongo.database import Database

from intel.config import IntelSettings
from intel.config.defaults import AttentionCfg
from intel.contracts import (Item, ItemKind, Period, RoundResult, Source, StageState, Stance, Story, Theme,
                             ThemeMetric, ThemeStatus, XAuthor, utcnow)
from intel.market_time import new_york, utc_at
from intel.process.stories import author_key
from intel.scoring import gdelt_breadth
from intel.scoring.price import BENCHMARK, load_bars
from intel.store import count, delete_where, find, get, upsert

log = logging.getLogger(__name__)

MIN_LONG_EWMA = 0.05
ACCEL_LAG_HOURS = 24
BASELINE_DAYS = 30
MIN_BASELINE_DAYS = 7
Z_STD_FLOOR = 1.0
NEW_AUTHOR_DAYS = 30
MIN_DIRECTIONAL_WEIGHT = 1.0
REFRESH_HOURS = 3
MIN_HISTORY_DAYS = 7
REACTIVATED_DAYS = 7
HOURLY_KEEP_DAYS = 63

HOUR = timedelta(hours=1)
DAY_HOURS = 24
RSS_PREFIX = 'rss:'
DEFAULT_SOURCE_WEIGHT = 1.0


class Tier(StrEnum):
    X_NICHE = 'x_niche'
    X_BIG = 'x_big'
    NEWS = 'news'
    YOUTUBE = 'youtube'


MAINSTREAM_TIERS = frozenset({Tier.X_BIG, Tier.NEWS, Tier.YOUTUBE})


@dataclass(frozen=True)
class Mention:
    item_id: str
    author: str
    tier: Tier
    weight: float
    published_at: datetime
    stance: str | None = None
    rss: bool = False
    person: bool = True


@dataclass(frozen=True)
class WindowCounts:
    mentions_w: float
    authors: int
    new_authors: int
    source_kinds: int
    diffusion: float | None
    sentiment: float | None
    disagreement: float | None
    sentiment_extreme: float | None
    rss_items: int


@dataclass(frozen=True)
class Trend:
    attn_ratio: float | None
    attn_accel: float | None
    attn_z30: float | None


def floor_hour(value: datetime) -> datetime:
    return value.replace(minute=0, second=0, microsecond=0)


def finite_or_none(value: float | None) -> float | None:
    return value if value is not None and math.isfinite(value) else None


def _in_window(mentions: Iterable[Mention], start: datetime, as_of: datetime) -> list[Mention]:
    return [m for m in mentions if start <= m.published_at < as_of]


def _author_hours(mentions: Iterable[Mention]) -> dict[tuple[str, datetime], list[Mention]]:
    groups: dict[tuple[str, datetime], list[Mention]] = defaultdict(list)
    for mention in mentions:
        groups[(mention.author, floor_hour(mention.published_at))].append(mention)
    return groups


def _heaviest(group: Sequence[Mention]) -> Mention:
    return max(group, key=lambda m: (m.weight, m.item_id))


def latest_sightings(prior: Mapping[str, datetime], mentions: Iterable[Mention],
                     before: datetime) -> dict[str, datetime]:
    out = dict(prior)
    for mention in mentions:
        if mention.published_at < before and mention.published_at > out.get(mention.author, datetime.min):
            out[mention.author] = mention.published_at
    return out


def is_new_author(last_seen: datetime | None, start: datetime) -> bool:
    return last_seen is None or last_seen < start - timedelta(days=NEW_AUTHOR_DAYS)


def _stance_votes(groups: Iterable[Sequence[Mention]]) -> tuple[float, float, float]:
    bull = bear = other = 0.0
    for group in groups:
        stances = [m.stance for m in group if m.stance is not None]
        if not stances:
            continue
        share = _heaviest(group).weight / len(stances)
        bull += share * stances.count(Stance.BULLISH.value)
        bear += share * stances.count(Stance.BEARISH.value)
        other += share * sum(1 for s in stances if s not in (Stance.BULLISH.value, Stance.BEARISH.value))
    return bull, bear, other


def sentiment_measures(bull: float, bear: float, other: float) -> tuple[float | None, float | None, float | None]:
    directional = bull + bear
    if directional < MIN_DIRECTIONAL_WEIGHT:
        return None, None, None
    return (bull / directional, 2 * min(bull, bear) / directional,
            (bull - bear) / (directional + other))


def window_counts(mentions: Iterable[Mention], start: datetime, as_of: datetime,
                  last_seen_before: Mapping[str, datetime]) -> WindowCounts:
    inside = _in_window(mentions, start, as_of)
    groups = _author_hours(inside)
    heaviest = [_heaviest(group) for group in groups.values()]
    mentions_w = sum(m.weight for m in heaviest)
    mainstream_w = sum(m.weight for m in heaviest if m.tier in MAINSTREAM_TIERS)
    authors = {m.author for m in inside if m.person}
    sentiment, disagreement, extreme = sentiment_measures(*_stance_votes(groups.values()))
    return WindowCounts(
        mentions_w=mentions_w,
        authors=len(authors),
        new_authors=sum(1 for a in authors if is_new_author(last_seen_before.get(a), start)),
        source_kinds=len({m.tier for m in inside}),
        diffusion=mainstream_w / mentions_w if mentions_w > 0 else None,
        sentiment=sentiment, disagreement=disagreement, sentiment_extreme=extreme,
        rss_items=len({m.item_id for m in inside if m.rss}))


def news_share(theme_rss_items: int, all_rss_items: int) -> float | None:
    return min(1.0, theme_rss_items / all_rss_items) if all_rss_items > 0 else None


def ewma(values: Sequence[float], half_life_hours: float, seed: float = 0.0) -> float:
    alpha = 1 - 0.5 ** (1 / half_life_hours)
    level = seed
    for value in values:
        level = alpha * value + (1 - alpha) * level
    return level


def _ratio(values: Sequence[float], seed: float, cfg: AttentionCfg, steps_per_day: int) -> float | None:
    per_step = steps_per_day / DAY_HOURS
    long = ewma(values, cfg.long_half_life_hours * per_step, seed)
    if long < MIN_LONG_EWMA / per_step:
        return None
    return ewma(values, cfg.short_half_life_hours * per_step, seed) / long


def trend_start(as_of: datetime) -> datetime:
    return floor_hour(as_of) - timedelta(days=BASELINE_DAYS + 1)


def known_since(as_of: datetime, covered_from: datetime | None) -> datetime:
    start = trend_start(as_of)
    return start if covered_from is None else max(start, floor_hour(covered_from))


def quiet_dates(first: date, last: date, sessions: Collection[str]) -> set[date]:
    newest = max(sessions) if sessions else ''
    out, day = set(), first
    while day <= last:
        key = day.strftime('%Y%m%d')
        if day.weekday() >= 5 or (key < newest and key not in sessions):
            out.add(day)
        day += timedelta(days=1)
    return out


def quiet_hours(start: datetime, end: datetime, quiet: Iterable[date]) -> frozenset[datetime]:
    out = set()
    for day in quiet:
        hour, stop = utc_at(day), utc_at(day + timedelta(days=1))
        while hour < stop:
            if start <= hour < end:
                out.add(hour)
            hour += HOUR
    return frozenset(out)


def hourly_series(rows: Mapping[datetime, float], first_hour: datetime, as_of: datetime,
                  covered_from: datetime | None = None,
                  quiet: Collection[datetime] = frozenset()) -> list[float]:
    end = floor_hour(as_of)
    hour = max(floor_hour(first_hour), known_since(as_of, covered_from))
    values = []
    while hour < end:
        if hour not in quiet:
            values.append(rows.get(hour) or 0.0)
        hour += HOUR
    return values


def _z_score(values: Sequence[float], steps_per_day: int) -> float | None:
    day = steps_per_day
    blocks = [sum(values[end - day:end]) for end in range(len(values) - day, day - 1, -day)][:BASELINE_DAYS]
    if len(blocks) < MIN_BASELINE_DAYS:
        return None
    spread = max(pstdev(blocks), Z_STD_FLOOR)
    return (sum(values[-day:]) - fmean(blocks)) / spread


def series_trend(values: Sequence[float], seeded: bool, cfg: AttentionCfg,
                 steps_per_day: int = DAY_HOURS) -> Trend:
    seed = fmean(values[:steps_per_day]) if seeded and values else 0.0
    ratio = _ratio(values, seed, cfg, steps_per_day)
    lag = max(1, round(ACCEL_LAG_HOURS * steps_per_day / DAY_HOURS))
    earlier = _ratio(values[:-lag], seed, cfg, steps_per_day) if len(values) > lag else None
    accel = ratio - earlier if ratio is not None and earlier is not None else None
    return Trend(attn_ratio=finite_or_none(ratio), attn_accel=finite_or_none(accel),
                 attn_z30=finite_or_none(_z_score(values, steps_per_day)))


def attention_trend(rows: Mapping[datetime, float], first_hour: datetime, as_of: datetime,
                    cfg: AttentionCfg, covered_from: datetime | None = None,
                    quiet: Collection[datetime] = frozenset()) -> Trend:
    known = known_since(as_of, covered_from)
    if floor_hour(as_of) - known < timedelta(days=MIN_HISTORY_DAYS):
        return Trend(attn_ratio=None, attn_accel=None, attn_z30=None)
    values = hourly_series(rows, first_hour, as_of, covered_from, quiet)
    return series_trend(values, seeded=floor_hour(first_hour) < known, cfg=cfg)


def age_days(first_seen: datetime, as_of: datetime) -> float:
    return max(0.0, (as_of - first_seen).total_seconds() / 86400)


def is_reactivated(reactivated_at: datetime | None, as_of: datetime) -> bool:
    return reactivated_at is not None and \
        timedelta(0) <= as_of - reactivated_at <= timedelta(days=REACTIVATED_DAYS)


def is_person(author: str) -> bool:
    return bool(author.strip())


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


FAMILY_STATE = 'theme_metric_family:'
_MEMBERS = 'members'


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


def attention_fields(theme: Theme, counts: WindowCounts, trend: Trend, rss_total: int,
                     gdelt_volume: float | None, as_of: datetime) -> dict:
    fields = {
        'mentions_w': counts.mentions_w, 'authors': float(counts.authors),
        'new_authors': float(counts.new_authors), 'source_kinds': float(counts.source_kinds),
        'diffusion': counts.diffusion, 'sentiment': counts.sentiment,
        'disagreement': counts.disagreement, 'sentiment_extreme': counts.sentiment_extreme,
        'news_share': news_share(counts.rss_items, rss_total), 'gdelt_volume': gdelt_volume,
        'age_days': age_days(theme.first_seen, as_of), 'attn_ratio': trend.attn_ratio,
        'attn_accel': trend.attn_accel, 'attn_z30': trend.attn_z30}
    out = {name: finite_or_none(value) for name, value in fields.items()}
    out['reactivated'] = is_reactivated(theme.reactivated_at, as_of)
    return out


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


THEME_FAILED = 'theme_metrics: a theme failed; see the log'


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
