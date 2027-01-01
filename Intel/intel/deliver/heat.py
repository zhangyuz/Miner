from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import IntEnum
from functools import cached_property
from itertools import chain

from pymongo.database import Database

from intel.contracts import Item, ItemKind
from intel.originals import Reach
from intel.process.stories import author_key
from intel.sources import PUBLISHER_OF, news_only
from intel.store import find

HEAT_WINDOW = timedelta(minutes=60)
SPEED_WINDOW = timedelta(minutes=30)
SPREAD_WINDOW = timedelta(hours=24)
HOUR = timedelta(hours=1)
LATE_AFTER = timedelta(hours=2)
LONGEST_DELAY = timedelta(days=6)
LONGEST_WAIT = timedelta(hours=1)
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


def _read_late(post: Item) -> bool:
    return post.fetched_at - post.published_at > LATE_AFTER


def _ready_at(post: Item) -> datetime:
    """A post waits for its annotation, but not longer than an hour."""
    latest = post.clustered_at + LONGEST_WAIT
    return min(max(post.clustered_at, post.ann.annotated_at), latest) if post.ann else latest


@dataclass(frozen=True)
class HotEvent:
    story_ids: tuple[str, ...]
    posts: tuple[Item, ...]
    since: datetime
    now: datetime
    reach: Mapping[str, Reach] = field(default_factory=dict)

    @cached_property
    def new(self) -> tuple[Item, ...]:
        return tuple(p for p in self.posts if _ready_at(p) > self.since)

    @property
    def known(self) -> tuple[Item, ...]:
        return tuple(p for p in self.posts if _ready_at(p) <= self.since)

    @cached_property
    def in_time(self) -> tuple[Item, ...]:
        return tuple(p for p in self.new if not _read_late(p))

    @property
    def late(self) -> bool:
        return not self.in_time

    @cached_property
    def _counted(self) -> Sequence[Item]:
        return self.posts if self.late else [p for p in self.posts if not _read_late(p)]

    @cached_property
    def _of_a_day(self) -> list[Item]:
        return [p for p in self.posts if p.published_at > self.posts[-1].published_at - SPREAD_WINDOW]

    def _most_outlets_around_a_new_post(self, window: timedelta) -> int:
        new = {p.item_id for p in self.new}
        spans = ([p for p in self._counted if last.published_at - window < p.published_at <= last.published_at]
                 for last in self._counted)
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

    def total(self, number: str) -> int:
        return sum(getattr(self.reach[p.item_id], number) or 0 for p in self._of_a_day if p.item_id in self.reach)

    @cached_property
    def _reposts_per_hour(self) -> float:
        read = ((p, self.reach[p.item_id]) for p in self._of_a_day if p.item_id in self.reach)
        return sum(r.reposts / max((r.read_at - p.published_at) / HOUR, 1) for p, r in read)

    @property
    def level(self) -> Level:
        return Level.LOW if self.late else level(self.heat, self.speed)

    @property
    def first(self) -> datetime:
        return self.new[0].published_at

    @property
    def rank(self) -> tuple:
        return (self.level, self.heat, self.speed, self._reposts_per_hour, self.spread, self.new[-1].published_at)


def _in_order(posts: Sequence[Item]) -> tuple[Item, ...]:
    return tuple(sorted(posts, key=lambda p: (p.published_at, p.item_id)))


def joined(events: Sequence[HotEvent]) -> HotEvent:
    return HotEvent(tuple(s for e in events for s in e.story_ids), _in_order([p for e in events for p in e.posts]),
                    events[0].since, events[0].now, events[0].reach)


def _last_readings(db: Database, posts: Iterable[Item], now: datetime) -> dict[str, Reach]:
    readings = find(db, Reach, {'item_id': {'$in': [p.item_id for p in posts]}, 'read_at': {'$lte': now}},
                    sort=[('read_at', 1)])
    return {r.item_id: r for r in readings}


def hot_events(db: Database, since: datetime, now: datetime) -> list[HotEvent]:
    by_story: dict[str, list[Item]] = defaultdict(list)
    lately = find(db, Item, {'clustered_at': {'$gt': since - LONGEST_WAIT, '$lte': now}, 'story_id': {'$ne': None}})
    for post in find(db, Item, {'story_id': {'$in': list({p.story_id for p in lately})}, 'published_at': {'$lte': now},
                                'clustered_at': {'$lte': now}, 'retweeted_id': None,
                                'kind': {'$ne': ItemKind.VIDEO.value}, 'ann.market_relevant': {'$ne': False},
                                'ann.is_fact': {'$ne': False}, **news_only(db)},
                     sort=[('story_id', 1), ('published_at', 1)]):
        if _ready_at(post) <= now and post.fetched_at - post.published_at <= LONGEST_DELAY:
            by_story[post.story_id].append(post)
    reach = _last_readings(db, chain.from_iterable(by_story.values()), now)
    events = (HotEvent((story_id,), _in_order(posts), since, now, reach) for story_id, posts in by_story.items())
    return sorted((e for e in events if e.new), key=lambda e: e.rank, reverse=True)
