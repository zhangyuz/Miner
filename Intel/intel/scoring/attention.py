from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from enum import StrEnum
from statistics import fmean, pstdev

from intel.config.defaults import AttentionCfg
from intel.contracts import Stance, Theme
from intel.market_time import utc_at

MIN_LONG_EWMA = 0.05
ACCEL_LAG_HOURS = 24
BASELINE_DAYS = 30
MIN_BASELINE_DAYS = 7
Z_STD_FLOOR = 1.0
NEW_AUTHOR_DAYS = 30
MIN_DIRECTIONAL_WEIGHT = 1.0
MIN_HISTORY_DAYS = 7
REACTIVATED_DAYS = 7
HOUR = timedelta(hours=1)
DAY_HOURS = 24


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
