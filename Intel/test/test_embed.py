"""Batch embedder: text prep, pending backlog -> Qdrant points -> embedded_at, idempotent re-runs."""
import unittest
from datetime import datetime, timedelta
from unittest import mock

import numpy as np

from intel.config import DEFAULTS
from intel.contracts import Item, Story, new_story_id, new_theme_id
from intel.process import embed as embed_mod
from intel.process.embed import FastEmbedder, embed_pending, item_point, item_text
from intel.store import get, insert_new, save_items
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

    def test_title_repeated_in_text_is_skipped(self):
        self.assertEqual(item_text(news(1, 'Fed holds rates', 'Fed holds rates steady today'),
                                   self.cfg), 'Fed holds rates steady today')
        self.assertEqual(item_text(news(2, 'Only title', ''), self.cfg), 'Only title')

    def test_cut_to_max_chars_then_prefix(self):
        cfg = self.cfg.model_copy(update={'max_chars': 10, 'text_prefix': 'query: '})
        self.assertEqual(item_text(tweet(1, text='abcdefghijklmnop'), cfg), 'query: abcdefghij')

    def test_blank_text_gives_empty_string_even_with_prefix(self):
        cfg = self.cfg.model_copy(update={'text_prefix': 'query: '})
        self.assertEqual(item_text(tweet(1, text='  https://t.co/x  '), cfg), '')


class ItemPointTest(unittest.TestCase):

    def test_payload_has_story_theme_ids(self):
        th1, th2 = new_theme_id(), new_theme_id()
        story = Story(story_id=new_story_id(), first_seen=T0, last_seen=T0, item_count=1,
                      author_count=1, source_kinds=['x_list'], primary_theme_id=th1,
                      secondary_theme_ids=[th2])
        item = tweet(1, tickers=['NVDA'], story_id=story.story_id)
        p = item_point(item, [1.0] * DIM, story)
        self.assertEqual((p.item_id, p.kind, p.source_key, list(p.tickers), p.story_id,
                          list(p.theme_ids), p.published_at),
                         ('x:1', 'tweet', 'xlist:L1', ['NVDA'], story.story_id, [th1, th2],
                          item.published_at))
        self.assertEqual(list(item_point(tweet(2), [1.0] * DIM, None).theme_ids), [])


class FakeTokenizer:
    """The part of ``tokenizers.Tokenizer`` FastEmbedder touches: fastembed loads it capped at 512."""

    def __init__(self, obey=True):
        self.obey = obey
        self.truncation = {'max_length': 512, 'stride': 0, 'strategy': 'longest_first',
                           'direction': 'right'}

    def enable_truncation(self, max_length, stride=0, strategy='longest_first', direction='right'):
        if self.obey:
            self.truncation = {'max_length': max_length, 'stride': stride, 'strategy': strategy,
                               'direction': direction}


class FastEmbedderTest(unittest.TestCase):
    """No model is loaded: the fastembed class is replaced by a stub."""

    def _stub(self, size, tokenizer=None):
        model = mock.Mock(embedding_size=size)
        model.embed.side_effect = lambda texts, batch_size: (np.ones(size) for _ in texts)
        model.model.tokenizer = tokenizer if tokenizer is not None else FakeTokenizer()
        return mock.Mock(return_value=model)

    def test_caps_tokens_after_load(self):
        tok = FakeTokenizer()
        emb = FastEmbedder(DEFAULTS.embed, factory=self._stub(768, tok))
        emb.embed(['a'])
        self.assertEqual(tok.truncation['max_length'], DEFAULTS.embed.max_tokens)
        self.assertEqual(tok.truncation['direction'], 'right')      # kept, not reset

    def test_refuses_a_tokenizer_that_ignores_the_cap(self):
        emb = FastEmbedder(DEFAULTS.embed, factory=self._stub(768, FakeTokenizer(obey=False)))
        with self.assertRaisesRegex(RuntimeError, 'max_tokens'):
            emb.embed(['a'])

    def test_lazy_load_and_batch_size(self):
        factory = self._stub(768)
        emb = FastEmbedder(DEFAULTS.embed.model_copy(update={'threads': 2}), factory=factory)
        factory.assert_not_called()
        out = emb.embed(['a', 'b'])
        self.assertEqual(len(out), 2)
        self.assertIsInstance(out[0][0], float)
        args, kwargs = factory.call_args
        self.assertEqual(args[0], DEFAULTS.embed.model)
        self.assertEqual(kwargs['threads'], 2)
        self.assertNotIn('~', kwargs['cache_dir'])
        self.assertEqual(factory.return_value.embed.call_args.kwargs['batch_size'], 32)
        emb.embed(['c'])
        factory.assert_called_once()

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
        self.assertEqual(get(self.db, Item, item_id='x:4').embedded_at, T0)      # untouched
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

    def test_blank_text_marked_without_vector(self):
        save_items(self.db, [tweet(1, text='https://t.co/only-a-link'), tweet(2)])
        res = embed_pending(self.db, self.settings, self.embedder, self.vectors)
        self.assertTrue(res.ok)
        self.assertEqual(res.saved, 1)
        self.assertEqual(self.pending(), [])
        self.assertEqual(list(self.vectors.item_vectors(['x:1', 'x:2'])), ['x:2'])
        self.assertEqual(self.embedder.calls, [['Nvidia beats estimates $NVDA']])

    def test_payload_carries_story_themes(self):
        th = new_theme_id()
        story = Story(story_id=new_story_id(), first_seen=T0, last_seen=T0, item_count=1,
                      author_count=1, source_kinds=['x_list'], primary_theme_id=th)
        insert_new(self.db, [story])
        save_items(self.db, [tweet(1, story_id=story.story_id)])
        embed_pending(self.db, self.settings, self.embedder, self.vectors)
        hit, = self.vectors.search_items(self.embedder.vector('x'), limit=1)
        self.assertEqual((hit.payload['story_id'], hit.payload['theme_ids']), (story.story_id, [th]))

    def test_respects_max_per_round_and_batches_oldest_first(self):
        save_items(self.db, [tweet(n) for n in (5, 1, 4, 2, 3)])
        res = embed_pending(self.db, settings(batch_size=2, max_per_round=3), self.embedder,
                            self.vectors)
        self.assertEqual(res.saved, 3)
        self.assertEqual([len(c) for c in self.embedder.calls], [2, 1])
        self.assertEqual(self.pending(), ['x:4', 'x:5'])


if __name__ == '__main__':
    unittest.main()
