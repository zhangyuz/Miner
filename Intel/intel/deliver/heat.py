from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import IntEnum
from functools import cached_property

from pymongo.database import Database

from intel.contracts import Item, ItemKind
from intel.process.stories import author_key
from intel.sources import PUBLISHER_OF
from intel.store import find

HEAT_WINDOW = timedelta(minutes=60)
SPEED_WINDOW = timedelta(minutes=30)
SPREAD_WINDOW = timedelta(hours=24)
OLD_WHEN_FETCHED = timedelta(hours=2)
HOT_HEAT, HOT_SPEED, RISING_HEAT = 4, 3, 2


class Level(IntEnum):
    LOW = 1
    RISING = 2
    HOT = 3


def outlet(item: Item) -> str:
    return PUBLISHER_OF.get(author_key(item), author_key(item))


def outlets(posts: Sequence[Item]) -> int:
    return len({outlet(p) for p in posts})


def level(heat: int, speed: int) -> Level:
    if heat >= HOT_HEAT or speed >= HOT_SPEED:
        return Level.HOT
    return Level.RISING if heat >= RISING_HEAT else Level.LOW


@dataclass(frozen=True)
class HotEvent:
    story_ids: tuple[str, ...]
    posts: tuple[Item, ...]
    since: datetime
    now: datetime

    @cached_property
    def new(self) -> tuple[Item, ...]:
        return tuple(p for p in self.posts if p.clustered_at > self.since)

    @cached_property
    def _of_a_day(self) -> list[Item]:
        return [p for p in self.posts if p.published_at > self.now - SPREAD_WINDOW]

    def _most_outlets_around_a_new_post(self, window: timedelta) -> int:
        new = {p.item_id for p in self.new}
        spans = ([p for p in self.posts if last.published_at - window < p.published_at <= last.published_at]
                 for last in self.posts)
        return max((outlets(span) for span in spans if any(p.item_id in new for p in span)), default=0)

    @cached_property
    def heat(self) -> int:
        return self._most_outlets_around_a_new_post(HEAT_WINDOW)

    @cached_property
    def speed(self) -> int:
        return self._most_outlets_around_a_new_post(SPEED_WINDOW)

    @cached_property
    def spread(self) -> int:
        return outlets(self._of_a_day)

    @property
    def level(self) -> Level:
        return level(self.heat, self.speed)

    @property
    def first(self) -> datetime:
        return self._of_a_day[0].published_at

    @property
    def rank(self) -> tuple:
        return self.level, self.heat, self.speed, self.spread, self.new[-1].published_at


def _in_order(posts: Sequence[Item]) -> tuple[Item, ...]:
    return tuple(sorted(posts, key=lambda p: (p.published_at, p.item_id)))


def joined(events: Sequence[HotEvent]) -> HotEvent:
    return HotEvent(tuple(s for e in events for s in e.story_ids), _in_order([p for e in events for p in e.posts]),
                    events[0].since, events[0].now)


def hot_events(db: Database, since: datetime, now: datetime) -> list[HotEvent]:
    earliest = min(since - OLD_WHEN_FETCHED - HEAT_WINDOW, now - SPREAD_WINDOW)
    by_story: dict[str, list[Item]] = defaultdict(list)
    for post in find(db, Item, {'published_at': {'$gt': earliest, '$lte': now}, 'clustered_at': {'$lte': now},
                                'kind': {'$ne': ItemKind.VIDEO.value}, 'retweeted_id': None,
                                'story_id': {'$ne': None}, 'ann.market_relevant': {'$ne': False},
                                'ann.is_fact': {'$ne': False}}):
        if post.fetched_at - post.published_at <= OLD_WHEN_FETCHED:
            by_story[post.story_id].append(post)
    events = (HotEvent((story_id,), _in_order(posts), since, now) for story_id, posts in by_story.items())
    return sorted((e for e in events if e.new), key=lambda e: e.rank, reverse=True)
