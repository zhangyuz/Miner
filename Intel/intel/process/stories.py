"""Every step can be repeated: ``Item.clustered_at`` is written last, and a merge that was cut short is finished at the
start of the next round.
"""
from __future__ import annotations

import hashlib
import logging
from collections.abc import Sequence
from datetime import timedelta

import numpy as np
from pymongo.database import Database

from intel.config import IntelSettings
from intel.contracts import Item, ItemKind, RoundResult, SourceKind, Story, utcnow
from intel.process.embed import item_text, rebuild_running
from intel.store import find, get, insert_new, set_fields, survivor
from intel.store.vectors import VectorStore, unit

log = logging.getLogger(__name__)

MAX_PER_ROUND = 300
SEARCH_LIMIT = 20
SAME_EVENT_CENTRES = 0.75
NO_VECTOR_NOTE = 'stories: embedded items without a vector; embedding them again'
REBUILD_NOTE = 'stories: vector rebuild in progress; clustering skipped'

_KIND_BY_PREFIX = {'xlist': SourceKind.X_LIST, 'x': SourceKind.X_ACCOUNT, 'yt': SourceKind.YOUTUBE,
                   'rss': SourceKind.RSS, 'gdelt': SourceKind.GDELT}
_KIND_BY_ITEM = {ItemKind.TWEET: SourceKind.X_ACCOUNT, ItemKind.VIDEO: SourceKind.YOUTUBE,
                 ItemKind.NEWS: SourceKind.RSS}
FAMILY = {SourceKind.X_LIST: 'x', SourceKind.X_ACCOUNT: 'x', SourceKind.RSS: 'news', SourceKind.GDELT: 'news',
          SourceKind.YOUTUBE: 'youtube'}


def author_key(item: Item) -> str:
    return item.author.strip().lower() or item.source_key


def source_kind(item: Item) -> SourceKind:
    return _KIND_BY_PREFIX.get(item.source_key.split(':', 1)[0]) or _KIND_BY_ITEM[ItemKind(item.kind)]


def story_id_for(item_id: str) -> str:
    return 'st_' + hashlib.sha1(('intel:story:' + item_id).encode()).hexdigest()[:12]


def story_items(db: Database, story_id: str) -> list[Item]:
    return find(db, Item, {'story_id': story_id}, sort=[('published_at', 1), ('item_id', 1)])


def story_stats(items: Sequence[Item]) -> dict:
    return {'item_count': len(items), 'author_count': len({author_key(i) for i in items}),
            'source_kinds': sorted({source_kind(i) for i in items}, key=list(SourceKind).index),
            'first_seen': min(i.published_at for i in items), 'last_seen': max(i.published_at for i in items),
            'tickers': sorted({t for i in items for t in i.tickers})}


def refresh_story(db: Database, story_id: str, **fields) -> None:
    items = story_items(db, story_id)
    if items:
        fields |= story_stats(items)
        if not insert_new(db, [Story(story_id=story_id, **fields)]):
            set_fields(db, Story, {'story_id': story_id}, **fields)


class _Round:
    def __init__(self, db: Database, settings: IntelSettings, store: VectorStore):
        self.db, self.cfg, self.store = db, settings.story, store
        self.window = timedelta(hours=settings.story.window_hours)

    def _centre(self, story: Story) -> np.ndarray | None:
        items = story_items(self.db, story.story_id)
        ids = {i.item_id for i in items}
        vecs = self.store.item_vectors([i.item_id for i in items if i.retweeted_id not in ids])
        return unit(np.sum(list(vecs.values()), axis=0)) if vecs else None

    def _joined(self, first: Story, others: Sequence[Story], item: Item) -> list[Story]:
        """The first story and those of the others that together with it and the item stay within the window."""
        out = []
        start = end = item.published_at
        for story in (first, *others):
            earliest, latest = min(start, story.first_seen), max(end, story.last_seen)
            if latest - earliest <= self.window:
                out.append(story)
                start, end = earliest, latest
        return out

    def _retweeted_story(self, item: Item) -> list[Story]:
        original = get(self.db, Item, item_id=item.retweeted_id) if item.retweeted_id else None
        story = survivor(self.db, Story, story_id=original.story_id) if original and original.story_id else None
        return self._joined(story, [], item) if story else []

    def _similar_stories(self, item: Item, vec: np.ndarray) -> list[Story]:
        hits = self.store.search_items(
            vec, limit=SEARCH_LIMIT, since=item.published_at - self.window, until=item.published_at + self.window,
            exclude_ids=[item.item_id], score_threshold=self.cfg.same_story_threshold)
        near = (survivor(self.db, Story, story_id=sid) for sid in dict.fromkeys(h.payload['story_id'] for h in hits))
        centres = {s.story_id: (s, centre) for s in near if s and self._joined(s, [], item)
                   and (centre := self._centre(s)) is not None and centre @ vec >= self.cfg.centroid_min}
        if not centres:
            return []
        nearest, centre = max(centres.values(), key=lambda pair: float(pair[1] @ vec))
        same_event = [s for s, other in centres.values() if s is not nearest and other @ centre >= SAME_EVENT_CENTRES]
        return sorted(self._joined(nearest, same_event, item), key=lambda s: (s.first_seen, s.story_id))

    def _move_items(self, merged: Story) -> None:
        target = survivor(self.db, Story, story_id=merged.story_id)
        ids = [i.item_id for i in story_items(self.db, merged.story_id)]
        self.store.set_story(ids, target.story_id)
        for item_id in ids:
            set_fields(self.db, Item, {'item_id': item_id}, story_id=target.story_id)
        inherited = {} if target.breaking or not merged.breaking else {
            'breaking': True, 'breaking_confirmed_at': merged.breaking_confirmed_at,
            'breaking_what': merged.breaking_what, 'breaking_reason': merged.breaking_reason,
            'title_zh': target.title_zh or merged.title_zh}
        refresh_story(self.db, target.story_id, assigned_at=None, **inherited)
        set_fields(self.db, Story, {'story_id': merged.story_id}, item_count=0, author_count=0, source_kinds=[],
                   tickers=[])

    def finish_merges(self) -> None:
        for story in find(self.db, Story, {'merged_into': {'$ne': None}, 'item_count': {'$gt': 0}}):
            self._move_items(story)

    def cluster(self, item: Item, vec: np.ndarray | None) -> bool:
        """Whether the item could be handled."""
        key = {'item_id': item.item_id}
        if item.story_id:
            decided = survivor(self.db, Story, story_id=item.story_id)
            stories = [decided] if decided else []
        else:
            stories = self._retweeted_story(item) or ([] if vec is None else self._similar_stories(item, vec))
        if stories or item.story_id or vec is not None:
            story_id = stories[0].story_id if stories else item.story_id or story_id_for(item.item_id)
            for other in stories[1:]:
                set_fields(self.db, Story, {'story_id': other.story_id}, merged_into=story_id)
            set_fields(self.db, Item, key, story_id=story_id)
            self.store.set_story([item.item_id], story_id)
            refresh_story(self.db, story_id, assigned_at=None)
            for other in stories[1:]:
                self._move_items(other)
        elif item_text(item):
            set_fields(self.db, Item, key, embedded_at=None)
            return False
        set_fields(self.db, Item, key, clustered_at=utcnow())
        return True


def cluster_pending(db: Database, settings: IntelSettings, store: VectorStore) -> RoundResult:
    result = RoundResult()
    if rebuild_running(db):
        result.skip(REBUILD_NOTE)
        return result
    rnd = _Round(db, settings, store)
    rnd.finish_merges()
    items = find(db, Item, {'embedded_at': {'$ne': None}, 'linked_at': {'$ne': None}, 'clustered_at': None},
                 sort=[('published_at', 1), ('item_id', 1)], limit=MAX_PER_ROUND)
    vecs = store.item_vectors([i.item_id for i in items])
    for item in items:
        if rnd.cluster(item, vecs.get(item.item_id)):
            result.saved += 1
        else:
            result.skip(NO_VECTOR_NOTE)
    return result
