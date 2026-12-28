import unittest
from unittest import mock

import numpy as np

from intel.contracts import Item
from intel.process import embed
from intel.process.embed import FastEmbedder, embed_pending, item_text
from intel.store import find

from _index_kit import DIM, T0, IndexTestCase, make_item
from fake_embedder import FakeEmbedder


class ItemTextTest(unittest.TestCase):
    def test_only_the_words_are_embedded(self):
        for item_id, fields, expected in (
                ('x:1', {'text': 'RT @someone:  Fed   holds\nrates https://t.co/abc steady'}, 'Fed holds rates steady'),
                ('rss:1', {'title': 'Fed holds', 'text': 'Rates unchanged at 4.5%.'},
                 'Fed holds\nRates unchanged at 4.5%.'),
                ('rss:2', {'title': 'Fed holds', 'text': 'Fed holds rates'}, 'Fed holds rates')):
            with self.subTest(item_id):
                self.assertEqual(item_text(make_item(item_id, **fields)), expected)


class FastEmbedderTest(unittest.TestCase):
    def test_long_texts_are_cut_to_the_token_limit(self):
        model = mock.Mock()
        model.embed.side_effect = lambda texts, batch_size: (np.ones(3) for _ in texts)
        model.model.tokenizer.truncation = {'direction': 'right', 'max_length': 512}
        with mock.patch('fastembed.TextEmbedding', return_value=model) as load:
            embedder = FastEmbedder()
            self.assertEqual(embedder.embed(['a', 'b']), [[1.0] * 3] * 2)
            embedder.embed(['c'])
        load.assert_called_once()
        model.model.tokenizer.enable_truncation.assert_called_once_with(max_length=embed.MAX_TOKENS, direction='right')


class EmbedPendingTest(IndexTestCase):
    def run_round(self, embedder=None):
        return embed_pending(self.db, embedder or FakeEmbedder(DIM), self.vectors)

    def pending(self):
        return sorted(i.item_id for i in find(self.db, Item, {'embedded_at': None}))

    def test_pending_items_get_a_vector_once(self):
        self.add('x:1', embedded_at=None)
        self.add('x:2', embedded_at=None, text='https://t.co/x')
        self.add('x:3', embedded_at=T0)
        self.assertEqual(self.run_round().saved, 1)
        self.assertEqual(self.pending(), [])
        self.assertEqual(self.get_item('x:3').embedded_at, T0)
        self.assertEqual(set(self.vectors.item_vectors(['x:1', 'x:2', 'x:3'])), {'x:1'})
        embedder = FakeEmbedder(DIM)
        self.run_round(embedder)
        self.assertEqual(embedder.calls, [])

    def test_items_stay_pending_when_a_vector_cannot_be_made_or_stored(self):
        self.add('x:1', embedded_at=None)
        for embedder, error in ((FakeEmbedder(DIM, fail=RuntimeError('oom')), 'oom'),
                                (FakeEmbedder(DIM + 1), 'dimensions')):
            with self.subTest(error):
                result = self.run_round(embedder)
                self.assertIn(error, result.errors[0])
                self.assertEqual(self.pending(), ['x:1'])

    def test_a_crash_before_the_stamp_embeds_the_item_again(self):
        self.add('x:1', embedded_at=None)
        with mock.patch.object(embed, 'set_fields', side_effect=RuntimeError('mongo down')), \
                self.assertRaises(RuntimeError):
            self.run_round()
        self.run_round()
        self.assertEqual((self.vectors.count_items(), self.pending()), (1, []))


if __name__ == '__main__':
    unittest.main()
