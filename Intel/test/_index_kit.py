from __future__ import annotations

import math
from datetime import datetime, timedelta

from intel.config import DEFAULTS
from intel.contracts import Item, Story, Theme
from intel.process.stories import refresh_story
from intel.store import get, insert_new, save_items, set_fields
from intel.store.vectors import ItemPoint, VectorStore

from _intel_testdb import IntelDbTestCase
from _intel_testqdrant import IntelQdrantTestCase

DIM = 16
NOW = datetime(2026, 12, 13, 16, 0)
T0 = NOW - timedelta(hours=2)
KIND = {'x': 'tweet', 'rss': 'news', 'yt': 'video'}


def vec(*parts):
    """A unit vector with these (axis, weight) parts."""
    out = [0.0] * DIM
    for axis, weight in parts:
        out[axis] += weight
    norm = math.sqrt(sum(v * v for v in out))
    return [v / norm for v in out]


def e(axis):
    return vec((axis, 1.0))


def at_cos(axis, other, cosine):
    return vec((axis, cosine), (other, math.sqrt(1 - cosine ** 2)))


def sid(n):
    return f'st_{n:012x}'


def tid(n):
    return f'th_{n:012x}'


def with_settings(section, **changes):
    return DEFAULTS.model_copy(update={section: getattr(DEFAULTS, section).model_copy(update=changes)})


def make_item(item_id, *, minutes=0, author=None, **fields):
    at = T0 + timedelta(minutes=minutes)
    prefix, n = item_id.split(':')
    author = f'a{n}' if author is None else author
    return Item(**{'item_id': item_id, 'kind': KIND[prefix], 'source_key': f'{prefix}:{author}', 'author': author,
                   'published_at': at, 'fetched_at': at, 'text': f'text {n}', 'embedded_at': T0, 'linked_at': T0,
                   **fields})


class IndexTestCase(IntelDbTestCase, IntelQdrantTestCase):
    def setUp(self):
        super().setUp()
        self.vectors = VectorStore(self.qdrant, DIM, prefix=self.qprefix)
        self.vectors.ensure_collections()

    def add(self, item_id, vector=None, **fields):
        item = make_item(item_id, **fields)
        save_items(self.db, [item])
        if vector is not None:
            self.vectors.upsert_items([ItemPoint(item.item_id, vector, item.published_at, item.story_id)])
        return item

    def indexed(self) -> int:
        return self.qdrant.count(self.vectors.items, exact=True).count

    def story(self, n, *vectors, minutes=0, tickers=(), **fields):
        for k, vector in enumerate(vectors or [None]):
            self.add(f'x:{n}{k:02}{minutes}', vector, minutes=minutes + k, tickers=list(tickers), story_id=sid(n),
                     clustered_at=T0)
        refresh_story(self.db, sid(n), **fields)
        return sid(n)

    def theme(self, n, centroid, *, seed=None, last_active=T0, status='active', **fields):
        insert_new(self.db, [Theme(**{'theme_id': tid(n), 'name_zh': f'主题{n}', 'name_en': f'Theme {n}',
                                      'description': f'description {n}', 'keywords': [f'kw{n}'],
                                      'first_seen': last_active - timedelta(days=30), 'last_active': last_active,
                                      'status': status, **fields})])
        self.vectors.upsert_theme(tid(n), centroid=centroid, seed=seed or centroid, status=status)
        return tid(n)

    def get_item(self, item_id):
        return get(self.db, Item, item_id=item_id)

    def get_story(self, story_id):
        return get(self.db, Story, story_id=story_id if isinstance(story_id, str) else sid(story_id))

    def get_theme(self, n):
        return get(self.db, Theme, theme_id=n if isinstance(n, str) else tid(n))

    def set_story(self, n, **fields):
        set_fields(self.db, Story, {'story_id': sid(n)}, **fields)

    def payload(self, collection, key):
        found = self.qdrant.scroll(collection, with_payload=True, limit=1000)[0]
        return {point.payload[key]: point.payload for point in found}

    def assert_vector(self, got, want):
        self.assertAlmostEqual(sum(a * b for a, b in zip(got, want, strict=True)), 1.0, places=5)
