import unittest
from contextlib import redirect_stdout
from datetime import timedelta
from io import StringIO
from unittest import mock

from intel import rebuild_vectors
from intel.contracts import Item, RoundResult, StageState, utcnow
from intel.process.embed import (REBUILD_LEASE, REBUILD_LEASE_LASTS, claim_rebuild_lease, embed_pending,
                                 rebuild_running)
from intel.process.stories import refresh_story
from intel.store import set_fields
from intel.store.vectors import ItemPoint, VectorStore

from _index_kit import DIM, T0, IndexTestCase, e, sid
from fake_embedder import FakeEmbedder

IDS = [f'x:{n}' for n in range(1, 5)]


class HookedEmbedder(FakeEmbedder):
    def __init__(self, hook):
        super().__init__(DIM)
        self.hook = hook

    def embed(self, texts):
        if not self.calls:
            self.hook()
        return super().embed(texts)


class RebuildTest(IndexTestCase):
    def setUp(self):
        super().setUp()
        self.vectors.upsert_items([ItemPoint('x:stale', e(0), T0)])

    def rebuild(self, embedder=None):
        return rebuild_vectors.rebuild(self.db, embedder or FakeEmbedder(DIM), self.vectors)

    def live(self):
        return sorted(self.vectors.item_vectors(['x:stale', *IDS]))

    def collections(self):
        return {c.name for c in self.qdrant.get_collections().collections if c.name.startswith(self.qprefix)}

    def test_every_embedded_item_is_in_the_new_index_which_goes_live_at_the_end(self):
        self.add('x:1', story_id=sid(1))
        self.add('x:2')
        self.add('x:3', text='https://t.co/x')
        self.add('x:4', embedded_at=None)
        before, seen = self.collections(), []
        self.assertEqual(self.rebuild(HookedEmbedder(lambda: seen.append(self.live()))).saved, 2)
        self.assertEqual((seen, self.live()), ([['x:stale']], ['x:1', 'x:2']))
        self.assertEqual(self.payload(self.vectors.items, 'item_id')['x:1']['story_id'], sid(1))
        self.assertFalse(before & self.collections())
        embed_pending(self.db, FakeEmbedder(DIM), self.vectors)
        self.assertEqual(self.live(), ['x:1', 'x:2', 'x:4'])

    def test_all_pages_are_read(self):
        for n, minutes in ((3, 0), (1, 0), (2, 0), (4, -5)):
            self.add(f'x:{n}', minutes=minutes)
        for page, batch in ((1, 1), (3, 2)):
            with self.subTest(page=page), \
                    mock.patch.multiple(rebuild_vectors, MAX_PER_ROUND=page, BATCH_SIZE=batch):
                self.assertEqual(self.rebuild().saved, 4)
            self.assertEqual(self.live(), IDS)

    def test_an_item_embedded_meanwhile_is_caught_up(self):
        self.add('x:1')
        self.add('x:2', minutes=-60, embedded_at=None)
        self.rebuild(HookedEmbedder(lambda: set_fields(self.db, Item, {'item_id': 'x:2'}, embedded_at=utcnow())))
        self.assertEqual(self.live(), ['x:1', 'x:2'])

    def test_a_failure_leaves_the_live_index_and_releases_the_lease(self):
        self.add('x:1')
        before = self.collections()
        result = self.rebuild(FakeEmbedder(DIM, fail=RuntimeError('oom')))
        self.assertIn('oom', result.errors[0])
        self.assertEqual((self.live(), self.collections()), (['x:stale'], before))
        self.assertFalse(rebuild_running(self.db))

    def test_the_new_index_stays_when_only_the_answer_or_the_cleanup_failed(self):
        self.add('x:1')
        switch = self.qdrant.update_collection_aliases

        def lost_reply(**kwargs):
            switch(**kwargs)
            raise TimeoutError('no reply')
        for name, effect, ok in (('delete_collection', TimeoutError('slow'), True),
                                 ('update_collection_aliases', lost_reply, False)):
            with self.subTest(name), mock.patch.object(self.qdrant, name, side_effect=effect):
                self.assertEqual(self.rebuild().ok, ok)
            self.assertEqual(self.live(), ['x:1'])

    def test_one_rebuild_at_a_time_and_nothing_is_embedded_meanwhile(self):
        self.add('x:4', embedded_at=None)
        self.assertTrue(claim_rebuild_lease(self.db))
        self.assertEqual(embed_pending(self.db, FakeEmbedder(DIM), self.vectors).saved, 0)
        self.assertIn('lease', self.rebuild().errors[0])
        set_fields(self.db, StageState, {'name': REBUILD_LEASE}, watermark=utcnow() - REBUILD_LEASE_LASTS)
        self.assertEqual(embed_pending(self.db, FakeEmbedder(DIM), self.vectors).saved, 1)

    def test_theme_vectors_are_made_from_the_stories(self):
        old, recent = 'alpha beta', 'gamma delta'
        theme = self.theme(1, e(0), last_active=T0, first_seen=T0 - timedelta(days=60))
        empty, merged = self.theme(2, e(0)), self.theme(3, e(0), status='merged', merged_into=theme)
        for n, days, text in ((1, 59, old), (2, 0, recent)):
            self.add(f'x:{n}', text=text, minutes=-days * 24 * 60, story_id=sid(n))
            refresh_story(self.db, sid(n), primary_theme_id=theme)
        self.rebuild()
        embedder = FakeEmbedder(DIM)
        seed = embedder.vector(old)
        self.assert_vector(self.vectors.theme_vector(theme, 'seed'), seed)
        self.assertGreater(self.vectors.theme_vector(theme) @ seed, 0.9)
        self.assertGreater(self.vectors.theme_vector(theme) @ embedder.vector(recent), 0.1)
        self.assertEqual([self.vectors.theme_vector(t) for t in (empty, merged)], [None, None])


class CommandTest(IndexTestCase):
    def run_command(self):
        with redirect_stdout(StringIO()) as said, \
                mock.patch.object(rebuild_vectors, 'connect_for_command', return_value=self.db), \
                mock.patch.object(rebuild_vectors, 'FastEmbedder', return_value=FakeEmbedder(DIM)), \
                mock.patch.object(VectorStore, 'connect', return_value=self.vectors):
            code = rebuild_vectors.main(['--yes'])
        return code, said.getvalue()

    def test_the_command_builds_the_first_index(self):
        self.add('x:1')
        self.vectors.drop_collections()
        code, said = self.run_command()
        self.assertEqual(code, 0)
        self.assertIn('rebuilt: 1 item points, ok=True', said)
        self.assertEqual(self.vectors.count_items(), 1)

    def test_the_command_fails_when_the_rebuild_does(self):
        with mock.patch.object(rebuild_vectors, 'rebuild', return_value=RoundResult(ok=False, errors=['no space'])), \
                self.assertLogs(rebuild_vectors.log, level='ERROR'):
            self.assertEqual(self.run_command()[0], 1)


if __name__ == '__main__':
    unittest.main()
