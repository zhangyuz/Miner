import unittest
from datetime import datetime, timedelta
from unittest import mock

import numpy as np

from intel.config import DEFAULTS
from intel.contracts import Item
from intel.process import embed as embed_mod
from intel.process.embed import FastEmbedder, embed_pending, item_text
from intel.store import get, save_items
from intel.store.vectors import VectorStore

from _intel_testdb import IntelDbTestCase
from _intel_testqdrant import IntelQdrantTestCase
from fake_embedder import FakeEmbedder

T0 = datetime(2026, 12, 13, 14, 0)
DIM = 8


def settings(**embed):
    return DEFAULTS.model_copy(update={'embed': DEFAULTS.embed.model_copy(update=embed)})


def tweet(n, text='Nvidia beats estimates $NVDA', **kw):
    return Item(item_id=f'x:{n}', kind='tweet', source_key='xlist:L1', author='a',
                published_at=T0 + timedelta(minutes=n), fetched_at=T0 + timedelta(minutes=n),
                text=text, **kw)


def news(n, title, text, **kw):
    return Item(item_id=f'rss:{n}', kind='news', source_key='rss:feed', published_at=T0,
                fetched_at=T0, title=title, text=text, **kw)


class ItemTextTest(unittest.TestCase):
    cfg = DEFAULTS.embed

    def test_tweet_uses_text_without_urls_or_rt_marker(self):
        item = tweet(1, text='RT @someone:  Fed   holds\nrates https://t.co/abc steady')
        self.assertEqual(item_text(item, self.cfg), 'Fed holds rates steady')

    def test_news_and_video_prefix_title(self):
        self.assertEqual(item_text(news(1, 'Fed holds', 'Rates unchanged at 4.5%.'), self.cfg),
                         'Fed holds\nRates unchanged at 4.5%.')
        video = Item(item_id='yt:v1', kind='video', source_key='yt:c', published_at=T0,
                     fetched_at=T0, title='美联储议息', text='视频摘要：维持利率不变。')
        self.assertEqual(item_text(video, self.cfg), '美联储议息\n视频摘要：维持利率不变。')


class FakeTokenizer:
    def __init__(self, obey=True):
        self.obey = obey
        self.truncation = {'max_length': 512, 'stride': 0, 'strategy': 'longest_first',
                           'direction': 'right'}

    def enable_truncation(self, max_length, stride=0, strategy='longest_first', direction='right'):
        if self.obey:
            self.truncation = {'max_length': max_length, 'stride': stride, 'strategy': strategy,
                               'direction': direction}


class FastEmbedderTest(unittest.TestCase):
    def _stub(self, size, tokenizer=None):
        model = mock.Mock(embedding_size=size)
        model.embed.side_effect = lambda texts, batch_size: (np.ones(size) for _ in texts)
        model.model.tokenizer = tokenizer if tokenizer is not None else FakeTokenizer()
        return mock.Mock(return_value=model)

    def test_refuses_a_tokenizer_that_ignores_the_cap(self):
        emb = FastEmbedder(DEFAULTS.embed, factory=self._stub(768, FakeTokenizer(obey=False)))
        with self.assertRaisesRegex(RuntimeError, 'max_tokens'):
            emb.embed(['a'])

    def test_rejects_dim_mismatch(self):
        emb = FastEmbedder(DEFAULTS.embed.model_copy(update={'dim': 1024}), factory=self._stub(768))
        with self.assertRaisesRegex(RuntimeError, '768'):
            emb.embed(['a'])


class EmbedPendingTest(IntelDbTestCase, IntelQdrantTestCase):
    def setUp(self):
        super().setUp()
        self.vectors = VectorStore(self.qdrant, DIM, prefix=self.qprefix)
        self.vectors.ensure_collections()
        self.embedder = FakeEmbedder(DIM)
        self.settings = settings()

    def pending(self):
        return sorted(d['item_id'] for d in self.db.intel_item.find({'embedded_at': None}))

    def test_embed_pending_writes_points_then_marks(self):
        save_items(self.db, [tweet(1), tweet(2, tickers=['NVDA']),
                             news(3, 'Fed holds', 'rates steady'),
                             tweet(4, embedded_at=T0)])
        res = embed_pending(self.db, self.settings, self.embedder, self.vectors)
        self.assertTrue(res.ok, res.errors)
        self.assertEqual(res.saved, 3)
        self.assertEqual(self.vectors.count_items(), 3)
        self.assertEqual(self.pending(), [])
        self.assertEqual(get(self.db, Item, item_id='x:4').embedded_at, T0)
        self.assertIsNotNone(get(self.db, Item, item_id='x:1').embedded_at)
        hits = self.vectors.search_items(self.embedder.vector('Fed holds\nrates steady'), limit=1)
        self.assertEqual(hits[0].key, 'rss:3')
        self.assertAlmostEqual(hits[0].score, 1.0, places=4)

    def test_second_run_is_noop(self):
        save_items(self.db, [tweet(1), tweet(2)])
        embed_pending(self.db, self.settings, self.embedder, self.vectors)
        res = embed_pending(self.db, self.settings, self.embedder, self.vectors)
        self.assertEqual((res.ok, res.saved), (True, 0))
        self.assertEqual(len(self.embedder.calls), 1)
        self.assertEqual(self.vectors.count_items(), 2)

    def test_crash_after_upsert_reembeds_same_point(self):
        save_items(self.db, [tweet(1)])
        with mock.patch.object(embed_mod, 'set_fields', side_effect=RuntimeError('mongo down')):
            res = embed_pending(self.db, self.settings, self.embedder, self.vectors)
        self.assertFalse(res.ok)
        self.assertIn('mongo down', res.errors[0])
        self.assertEqual(self.vectors.count_items(), 1)
        self.assertEqual(self.pending(), ['x:1'])
        res = embed_pending(self.db, self.settings, self.embedder, self.vectors)
        self.assertTrue(res.ok)
        self.assertEqual(self.vectors.count_items(), 1)
        self.assertEqual(self.pending(), [])

    def test_embedder_error_leaves_items_pending(self):
        save_items(self.db, [tweet(1), tweet(2)])
        res = embed_pending(self.db, self.settings, FakeEmbedder(DIM, fail=RuntimeError('oom')),
                            self.vectors)
        self.assertFalse(res.ok)
        self.assertIn('oom', res.errors[0])
        self.assertEqual(res.saved, 0)
        self.assertEqual(self.pending(), ['x:1', 'x:2'])
        self.assertEqual(self.vectors.count_items(), 0)

    def test_embedder_dim_mismatch_fails_before_writing(self):
        save_items(self.db, [tweet(1)])
        res = embed_pending(self.db, self.settings, FakeEmbedder(DIM + 1), self.vectors)
        self.assertFalse(res.ok)
        self.assertEqual(self.pending(), ['x:1'])


if __name__ == '__main__':
    unittest.main()
