"""Theme attention metrics (WP5.1; spec §2.3 关注趋势/扩散度/情绪与分歧; plan
docs/superpowers/plans/2026-12-14-intel-scoring.md, rulings 1-8).

Pure functions take an explicit window ``[start, as_of)`` and never read a mention or an hourly row at or
after ``as_of``. A ``Mention`` is one item counted for a theme: its author identity, voice tier, weight
(source weight x theme weight), publication time and annotated stance.
"""
from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from statistics import fmean, pstdev

from intel.config.defaults import AttentionCfg
from intel.contracts import Stance

HOUR = timedelta(hours=1)
DAY_HOURS = 24


class Tier(StrEnum):
    """Voice tier of a mention (spec §2.3: X 小众账户 → 大 V → 新闻机构 → YouTube)."""
    X_NICHE = 'x_niche'
    X_BIG = 'x_big'
    NEWS = 'news'
    YOUTUBE = 'youtube'


MAINSTREAM_TIERS = frozenset({Tier.X_BIG, Tier.NEWS, Tier.YOUTUBE})


@dataclass(frozen=True)
class Mention:
    """``rss``: the item came from one of our RSS feeds (``news_share`` numerator)."""
    item_id: str
    author: str
    tier: Tier
    weight: float
    published_at: datetime
    stance: str | None = None
    rss: bool = False


@dataclass(frozen=True)
class WindowCounts:
    """Attention of one theme over one window. ``rss_items``: distinct RSS items of the theme."""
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
    """Latest time each author was seen for the theme strictly before ``before``: the ``prior`` sightings
    (read before the loaded mentions start) merged with the loaded mentions earlier than ``before``."""
    out = dict(prior)
    for mention in mentions:
        if mention.published_at < before and mention.published_at > out.get(mention.author, datetime.min):
            out[mention.author] = mention.published_at
    return out


def is_new_author(last_seen: datetime | None, start: datetime, cfg: AttentionCfg) -> bool:
    return last_seen is None or last_seen < start - timedelta(days=cfg.new_author_days)


def _stance_votes(groups: Iterable[Sequence[Mention]]) -> tuple[float, float, float]:
    """(bullish, bearish, other) vote weight: each author-hour with annotated items votes its stance
    fractions with its weight."""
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


def sentiment_measures(bull: float, bear: float, other: float,
                       cfg: AttentionCfg) -> tuple[float | None, float | None, float | None]:
    """(bull share, disagreement, one-sided bullishness) of the votes; all None when the directional
    weight is below ``min_directional_weight``."""
    directional = bull + bear
    if directional < cfg.min_directional_weight:
        return None, None, None
    return (bull / directional, 2 * min(bull, bear) / directional,
            (bull - bear) / (directional + other))


def window_counts(mentions: Iterable[Mention], start: datetime, as_of: datetime,
                  last_seen_before: Mapping[str, datetime], cfg: AttentionCfg) -> WindowCounts:
    """Counts over ``[start, as_of)``; ``last_seen_before`` maps an author to their latest sighting for
    the theme before ``start`` (``latest_sightings``)."""
    inside = _in_window(mentions, start, as_of)
    groups = _author_hours(inside)
    heaviest = [_heaviest(group) for group in groups.values()]
    mentions_w = sum(m.weight for m in heaviest)
    mainstream_w = sum(m.weight for m in heaviest if m.tier in MAINSTREAM_TIERS)
    authors = {m.author for m in inside}
    sentiment, disagreement, extreme = sentiment_measures(*_stance_votes(groups.values()), cfg)
    return WindowCounts(
        mentions_w=mentions_w,
        authors=len(authors),
        new_authors=sum(1 for a in authors if is_new_author(last_seen_before.get(a), start, cfg)),
        source_kinds=len({m.tier for m in inside}),
        diffusion=mainstream_w / mentions_w if mentions_w > 0 else None,
        sentiment=sentiment, disagreement=disagreement, sentiment_extreme=extreme,
        rss_items=len({m.item_id for m in inside if m.rss}))


def news_share(theme_rss_items: int, all_rss_items: int) -> float | None:
    """The theme's share of our RSS items in the window; None when there were none at all."""
    return min(1.0, theme_rss_items / all_rss_items) if all_rss_items > 0 else None


def ewma(values: Sequence[float], half_life_hours: float) -> float:
    """Exponentially weighted mean of an hourly series, oldest first, starting from 0."""
    alpha = 1 - 0.5 ** (1 / half_life_hours)
    level = 0.0
    for value in values:
        level = alpha * value + (1 - alpha) * level
    return level


def _ratio(values: Sequence[float], cfg: AttentionCfg) -> float | None:
    long = ewma(values, cfg.long_half_life_hours)
    if long < cfg.min_long_ewma:
        return None
    return ewma(values, cfg.short_half_life_hours) / long


def hourly_series(rows: Mapping[datetime, float], first_hour: datetime, as_of: datetime,
                  cfg: AttentionCfg) -> list[float]:
    """``mentions_w`` per hour, oldest first, for the hours from the later of ``first_hour`` and
    ``baseline_days + 1`` days before ``as_of`` up to the hour before ``as_of``; no row reads as 0."""
    end = floor_hour(as_of)
    hour = max(floor_hour(first_hour), end - timedelta(days=cfg.baseline_days + 1))
    values = []
    while hour < end:
        values.append(rows.get(hour) or 0.0)
        hour += HOUR
    return values


def _z_score(values: Sequence[float], cfg: AttentionCfg) -> float | None:
    """Last 24 h against the preceding full 24 h blocks (``baseline_days`` at most)."""
    blocks = [sum(values[end - DAY_HOURS:end])
              for end in range(len(values) - DAY_HOURS, DAY_HOURS - 1, -DAY_HOURS)][:cfg.baseline_days]
    if len(blocks) < cfg.min_baseline_days:
        return None
    spread = max(pstdev(blocks), cfg.z_std_floor)
    return (sum(values[-DAY_HOURS:]) - fmean(blocks)) / spread


def attention_trend(rows: Mapping[datetime, float], first_hour: datetime, as_of: datetime,
                    cfg: AttentionCfg) -> Trend:
    """``attn_ratio`` (short/long EWMA), ``attn_accel`` (ratio change over ``accel_lag_hours``) and
    ``attn_z30`` from the hourly ``mentions_w`` rows before ``as_of`` (ruling 6)."""
    values = hourly_series(rows, first_hour, as_of, cfg)
    ratio = _ratio(values, cfg)
    lag = cfg.accel_lag_hours
    earlier = _ratio(values[:-lag], cfg) if len(values) > lag else None
    accel = ratio - earlier if ratio is not None and earlier is not None else None
    return Trend(attn_ratio=finite_or_none(ratio), attn_accel=finite_or_none(accel),
                 attn_z30=finite_or_none(_z_score(values, cfg)))


def age_days(first_seen: datetime, as_of: datetime) -> float:
    return max(0.0, (as_of - first_seen).total_seconds() / 86400)


def is_reactivated(reactivated_at: datetime | None, as_of: datetime, cfg: AttentionCfg) -> bool:
    return reactivated_at is not None and \
        timedelta(0) <= as_of - reactivated_at <= timedelta(days=cfg.reactivated_days)
