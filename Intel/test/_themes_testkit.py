"""Shared builders for the theme assignment (WP4.1) and maintenance (WP4.3) tests.

Vectors are crafted (``e``/``mix``/``unit``) and written straight into the test Qdrant, so every cosine
is exact; stories are written the way WP3.1 writes them (members first, then recomputed stats)."""
from __future__ import annotations

import math
from datetime import timedelta

from intel.config import DEFAULTS
from intel.contracts import Item, Story, Theme, utcnow
from intel.process.stories import story_members, write_story
from intel.store import get, insert_new, save_items, set_fields
from intel.store.vectors import ItemPoint, VectorStore

from _intel_testdb import UNHURRIED, IntelDbTestCase
from _intel_testqdrant import IntelQdrantTestCase

DIM = 16
NOW = utcnow()
T0 = NOW - timedelta(hours=2)        # recent event time: within the dormancy window


def e(i):
    v = [0.0] * DIM
    v[i] = 1.0
    return v


def unit(*parts):
    """Normalised sum of coefficient * basis vector, e.g. unit((0, 0.8), (1, 0.6))."""
    v = [0.0] * DIM
    for i, c in parts:
        v[i] += c
    n = math.sqrt(sum(x * x for x in v))
    return [x / n for x in v]


def cos(a, b):
    return sum(x * y for x, y in zip(a, b, strict=True)) / math.sqrt(sum(x * x for x in a) * sum(y * y for y in b))


def anchored(seed, *story_vecs, w=None):
    """The centroid a theme with ``seed`` and these window story vectors gets (seed-anchored mean)."""
    w = DEFAULTS.theme_assign.seed_weight if w is None else w
    total = [w * x for x in seed]
    for vec in story_vecs:
        total = [a + b for a, b in zip(total, vec, strict=True)]
    n = math.sqrt(sum(x * x for x in total))
    return [x / n for x in total]


def at_cos(i, j, c):
    """Unit vector with cosine ``c`` to e(i), the rest on e(j)."""
    return unit((i, c), (j, math.sqrt(1 - c * c)))


class JumpClock:
    """A round's wall clock: 0 when the round starts, then far past any time budget."""

    def __init__(self):
        self.calls = 0

    def __call__(self) -> float:
        self.calls += 1
        return 0.0 if self.calls == 1 else 1e9


def sid(n):
    return f'st_{n:012x}'


def tid(n):
    return f'th_{n:012x}'


def settings(**theme_assign):
    return UNHURRIED.model_copy(update={
        'theme_assign': UNHURRIED.theme_assign.model_copy(update=theme_assign)})


class ThemeDbTest(IntelDbTestCase, IntelQdrantTestCase):

    def setUp(self):
        super().setUp()
        self.vectors = VectorStore(self.qdrant, DIM, prefix=self.qprefix)
        self.vectors.ensure_collections()
        self.settings = settings()
        self._item_seq = 0

    # ------------------------------------------------------------ builders

    def item(self, story, vec, *, minutes=0, author=None, tickers=(), retweet_of=None, text=None,
             clustered_at=None):
        """One clustered member of ``story`` with its point (``vec`` None: no point)."""
        self._item_seq += 1
        n = self._item_seq
        t = T0 + timedelta(minutes=minutes)
        item = Item(item_id=f'x:{n}', kind='tweet', source_key=f'x:{author or f"a{n}"}',
                    author=author or f'a{n}', published_at=t, fetched_at=t,
                    text=text or f'tweet {n}', tickers=list(tickers), story_id=story,
                    retweeted_id=retweet_of, embedded_at=t, linked_at=t,
                    clustered_at=clustered_at or utcnow())
        save_items(self.db, [item])
        if vec is not None:
            self.vectors.upsert_items([ItemPoint(item.item_id, vec, t, 'tweet', item.source_key,
                                                 item.tickers, story_id=story)])
        return item

    def story(self, n, *vecs, minutes=0, tickers=(), **fields):
        """Story ``sid(n)`` with one member per vector (each a minute apart); extra Story fields set."""
        for k, vec in enumerate(vecs or [None]):
            self.item(sid(n), vec, minutes=minutes + k, tickers=tickers)
        write_story(self.db, sid(n), story_members(self.db, sid(n)))
        if fields:
            set_fields(self.db, Story, {'story_id': sid(n)}, **fields)
        return sid(n)

    def theme(self, n, centroid, *, seed=None, status='active', last_active=None, first_seen=None,
              point=True, **fields):
        last_active = last_active or T0 - timedelta(hours=1)
        theme = Theme(theme_id=tid(n), name_zh=f'主题{n}', name_en=f'Theme {n}',
                      description=f'description {n}', keywords=[f'kw{n}'],
                      first_seen=first_seen or last_active - timedelta(days=30),
                      last_active=last_active, status=status, **fields)
        insert_new(self.db, [theme])
        if point:
            self.vectors.upsert_theme(tid(n), centroid=centroid, seed=seed or centroid,
                                      status=status, last_active=last_active)
        return tid(n)

    # ------------------------------------------------------------ reads

    def get_story(self, n_or_id):
        return get(self.db, Story, story_id=n_or_id if isinstance(n_or_id, str) else sid(n_or_id))

    def get_theme(self, n_or_id):
        return get(self.db, Theme, theme_id=n_or_id if isinstance(n_or_id, str) else tid(n_or_id))

    def payload_themes(self):
        recs = self.vectors.client.scroll(self.vectors.items, with_payload=True, limit=1000)[0]
        return {r.payload['item_id']: r.payload['theme_ids'] for r in recs}

    def theme_payload(self, n):
        recs = self.vectors.client.scroll(self.vectors.themes, with_payload=True, limit=100)[0]
        return {r.payload['theme_id']: r.payload for r in recs}.get(tid(n))

    def assertVec(self, got, want, places=5):
        self.assertIsNotNone(got)
        for a, b in zip(got, want, strict=True):
            self.assertAlmostEqual(a, b, places=places)
