"""rebuild_vectors: both Qdrant collections recreated from Mongo."""
import math
import unittest
from datetime import datetime, timedelta
from unittest import mock

from intel.config import DEFAULTS
from intel.contracts import Item, Story, Theme, new_story_id, new_theme_id
from intel.store import insert_new, save_items
from intel.store import rebuild_vectors
from intel.store.vectors import ItemPoint, VectorStore

from _intel_testdb import IntelDbTestCase
from _intel_testqdrant import IntelQdrantTestCase
from fake_embedder import FakeEmbedder

T0 = datetime(2026, 12, 13, 14, 0)
DIM = 8


def tweet(n, text, at=T0, story_id=None):
    return Item(item_id=f'x:{n}', kind='tweet', source_key='xlist:L1', published_at=at,
                fetched_at=at, text=text, story_id=story_id, embedded_at=T0)


def story(theme_id=None):
    return Story(story_id=new_story_id(), first_seen=T0, last_seen=T0, item_count=1,
                 author_count=1, source_kinds=['x_list'], primary_theme_id=theme_id)


def theme(theme_id, status='active', last_active=T0, merged_into=None):
    return Theme(theme_id=theme_id, name_zh='主题', name_en='Theme', first_seen=T0 - timedelta(days=60),
                 last_active=last_active, status=status, merged_into=merged_into)


def normalised_mean(vecs):
    mean = [sum(col) / len(vecs) for col in zip(*vecs)]
    norm = math.sqrt(sum(v * v for v in mean))
    return [v / norm for v in mean]


class RebuildTest(IntelDbTestCase, IntelQdrantTestCase):

    def setUp(self):
        super().setUp()
        self.vectors = VectorStore(self.qdrant, DIM, prefix=self.qprefix)
        self.vectors.ensure_collections()
        self.embedder = FakeEmbedder(DIM)

    def rebuild(self):
        return rebuild_vectors.rebuild(self.db, DEFAULTS, self.embedder, self.vectors)

    def test_rebuild_recreates_and_embeds_all(self):
        save_items(self.db, [tweet(1, 'alpha beta'), tweet(2, 'gamma delta'),
                             tweet(3, 'https://t.co/x')])
        self.vectors.upsert_items([ItemPoint('x:stale', [1.0] + [0.0] * (DIM - 1), T0, 'tweet',
                                             'xlist:L1')])
        res = self.rebuild()
        self.assertTrue(res.ok, res.errors)
        self.assertEqual(res.saved, 2)
        self.assertEqual(sorted(k for k, _, _ in self.vectors.scroll_items()), ['x:1', 'x:2'])
        self.assertEqual(self.db.intel_item.count_documents({'embedded_at': None}), 0)
        self.assertGreater(self.db.intel_item.find_one({'item_id': 'x:1'})['embedded_at'], T0)

    def test_rebuild_theme_centroids(self):
        th_a, th_b, th_m = new_theme_id(), new_theme_id(), new_theme_id()
        s_a, s_b = story(th_a), story(th_b)
        insert_new(self.db, [s_a, s_b, theme(th_a), theme(th_b, status='dormant'),
                             theme(th_m, status='merged', merged_into=th_a)])
        old = T0 - timedelta(days=DEFAULTS.embed.centroid_days + 1)
        save_items(self.db, [tweet(1, 'nuclear power smr', story_id=s_a.story_id),
                             tweet(2, 'uranium nuclear fuel', story_id=s_a.story_id),
                             tweet(3, 'ancient nuclear story', at=old, story_id=s_a.story_id),
                             tweet(4, 'old only item', at=old, story_id=s_b.story_id),
                             tweet(5, 'no story at all')])
        res = self.rebuild()
        self.assertTrue(res.ok, res.errors)
        want_a = normalised_mean([self.embedder.vector('nuclear power smr'),
                                  self.embedder.vector('uranium nuclear fuel')])
        for got, want in zip(self.vectors.theme_vector(th_a), want_a):
            self.assertAlmostEqual(got, want, places=5)
        # nothing inside the window: all of the theme's items are used
        for got, want in zip(self.vectors.theme_vector(th_b), self.embedder.vector('old only item')):
            self.assertAlmostEqual(got, want, places=5)
        self.assertIsNone(self.vectors.theme_vector(th_m))
        hit, = self.vectors.search_themes(want_a, limit=1, statuses=['active'])
        self.assertEqual(hit.key, th_a)
        self.assertEqual(hit.payload['last_active'], T0)
        hits = self.vectors.search_items(want_a, limit=9, tickers=None)
        self.assertEqual(next(h for h in hits if h.key == 'x:1').payload['theme_ids'], [th_a])

    def test_rebuild_twice_same_counts(self):
        save_items(self.db, [tweet(n, f'text {n}') for n in range(5)])
        self.rebuild()
        res = self.rebuild()
        self.assertEqual(res.saved, 5)
        self.assertEqual(self.vectors.count_items(), 5)

    def test_embed_failure_leaves_backlog_for_the_regular_task(self):
        save_items(self.db, [tweet(1, 'a'), tweet(2, 'b')])
        res = rebuild_vectors.rebuild(self.db, DEFAULTS, FakeEmbedder(DIM, fail=RuntimeError('x')),
                                      self.vectors)
        self.assertFalse(res.ok)
        self.assertEqual(self.db.intel_item.count_documents({'embedded_at': None}), 2)


class MainTest(unittest.TestCase):

    def test_main_refuses_without_yes(self):
        with mock.patch('detonator.make_db_connection') as connect:
            self.assertEqual(rebuild_vectors.main([]), 2)
        connect.assert_not_called()


if __name__ == '__main__':
    unittest.main()
