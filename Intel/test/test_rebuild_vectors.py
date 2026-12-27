"""rebuild_vectors: a complete new index from Mongo, swapped in atomically; live index safe."""
import io
import math
import os
import unittest
from contextlib import redirect_stderr
from datetime import datetime, timedelta
from unittest import mock

from intel.config import DEFAULTS
from intel.contracts import Item, RoundResult, StageState, Story, Theme, new_story_id, new_theme_id
from intel.process.embed import REBUILD_LEASE, claim_rebuild_lease, embed_pending, rebuild_running
from intel.store import get, insert_new, save_items, set_fields
from intel.store import rebuild_vectors
from intel.store.vectors import ItemPoint, VectorStore, qdrant_url

from _intel_testdb import IntelDbTestCase
from _intel_testqdrant import IntelQdrantTestCase
from fake_embedder import FakeEmbedder

T0 = datetime(2026, 12, 13, 14, 0)
DIM = 8
DAYS = DEFAULTS.embed.centroid_days


def tweet(n, text, at=T0, story_id=None, embedded_at=T0):
    return Item(item_id=f'x:{n}', kind='tweet', source_key='xlist:L1', published_at=at,
                fetched_at=at, text=text, story_id=story_id, embedded_at=embedded_at)


def story(theme_id=None, first=T0, last=T0, secondary=()):
    return Story(story_id=new_story_id(), first_seen=first, last_seen=last, item_count=1,
                 author_count=1, source_kinds=['x_list'], primary_theme_id=theme_id,
                 secondary_theme_ids=list(secondary))


def theme(theme_id, status='active', first=T0 - timedelta(days=60), last_active=T0,
          merged_into=None):
    return Theme(theme_id=theme_id, name_zh='主题', name_en='Theme', first_seen=first,
                 last_active=last_active, status=status, merged_into=merged_into)


def mean(vecs):
    m = [sum(col) / len(vecs) for col in zip(*vecs)]
    n = math.sqrt(sum(v * v for v in m))
    return [v / n for v in m]


class RebuildTest(IntelDbTestCase, IntelQdrantTestCase):

    def setUp(self):
        super().setUp()
        self.vectors = VectorStore(self.qdrant, DIM, prefix=self.qprefix)
        self.vectors.ensure_collections()
        self.embedder = FakeEmbedder(DIM)
        self.stale = ItemPoint('x:stale', [1.0] + [0.0] * (DIM - 1), T0, 'tweet', 'xlist:L1')
        self.vectors.upsert_items([self.stale])

    def rebuild(self, embedder=None):
        return rebuild_vectors.rebuild(self.db, DEFAULTS, embedder or self.embedder, self.vectors)

    def live_ids(self):
        return sorted(k for k, _, _ in self.vectors.scroll_items())

    def physical(self):
        return sorted(c.name for c in self.qdrant.get_collections().collections
                      if c.name.startswith(self.qprefix))

    def assertClose(self, got, want):
        for g, w in zip(got, want, strict=True):
            self.assertAlmostEqual(g, w, places=5)

    def test_swaps_in_every_embedded_item_without_touching_mongo(self):
        save_items(self.db, [tweet(1, 'alpha beta'), tweet(2, 'gamma delta'),
                             tweet(3, 'https://t.co/x'), tweet(4, 'pending one', embedded_at=None)])
        before = self.physical()
        seen_during = []

        class Probe(FakeEmbedder):
            def embed(inner, texts):
                seen_during.append(self.live_ids())        # live index while building
                return super().embed(texts)

        res = self.rebuild(Probe(DIM))
        self.assertTrue(res.ok, res.errors)
        self.assertEqual(res.saved, 2)
        self.assertEqual(seen_during[0], ['x:stale'])
        self.assertEqual(self.live_ids(), ['x:1', 'x:2'])
        self.assertEqual(get(self.db, Item, item_id='x:1').embedded_at, T0)     # untouched
        self.assertIsNone(get(self.db, Item, item_id='x:4').embedded_at)       # still pending
        self.assertFalse(set(before) & set(self.physical()))                    # old dropped
        self.assertFalse(rebuild_running(self.db, DEFAULTS))
        # the regular task then embeds the pending item into the new index
        embed_pending(self.db, DEFAULTS, self.embedder, self.vectors)
        self.assertEqual(self.live_ids(), ['x:1', 'x:2', 'x:4'])

    def test_failure_keeps_live_index_and_releases_lease(self):
        save_items(self.db, [tweet(1, 'a'), tweet(2, 'b')])
        before = self.physical()
        res = self.rebuild(FakeEmbedder(DIM, fail=RuntimeError('oom')))
        self.assertEqual((res.ok, res.saved), (False, 0))
        self.assertIn('live index unchanged', res.errors[0])
        self.assertEqual(self.live_ids(), ['x:stale'])
        self.assertEqual(self.physical(), before)                               # staging dropped
        self.assertFalse(rebuild_running(self.db, DEFAULTS))
        self.assertEqual(get(self.db, Item, item_id='x:1').embedded_at, T0)

    def test_a_failed_deletion_of_the_old_index_keeps_the_new_one_live(self):
        save_items(self.db, [tweet(1, 'a'), tweet(2, 'b')])
        with mock.patch.object(self.qdrant, 'delete_collection', side_effect=TimeoutError('qdrant slow')):
            res = self.rebuild()
        self.assertTrue(res.ok, res.errors)
        self.assertEqual(self.live_ids(), ['x:1', 'x:2'])

    def test_an_alias_switch_that_only_seemed_to_fail_keeps_the_new_index(self):
        save_items(self.db, [tweet(1, 'a'), tweet(2, 'b')])
        switch = self.qdrant.update_collection_aliases

        def lost_reply(**kwargs):
            switch(**kwargs)
            raise TimeoutError('no reply')
        with mock.patch.object(self.qdrant, 'update_collection_aliases', side_effect=lost_reply):
            res = self.rebuild()
        self.assertFalse(res.ok)
        self.assertEqual(self.live_ids(), ['x:1', 'x:2'])

    def test_lease_blocks_embed_pending_and_a_second_rebuild(self):
        save_items(self.db, [tweet(1, 'pending', embedded_at=None)])
        self.assertTrue(claim_rebuild_lease(self.db, DEFAULTS))
        res = embed_pending(self.db, DEFAULTS, self.embedder, self.vectors)
        self.assertEqual((res.ok, res.saved, self.embedder.calls), (True, 0, []))
        res = self.rebuild()
        self.assertFalse(res.ok)
        self.assertIn('lease', res.errors[0])
        self.assertEqual(self.live_ids(), ['x:stale'])
        # a lease not renewed for rebuild_lease_hours is stale and no longer blocks
        set_fields(self.db, StageState, {'name': REBUILD_LEASE},
                   watermark=T0 - timedelta(hours=DEFAULTS.embed.rebuild_lease_hours + 1))
        self.assertFalse(rebuild_running(self.db, DEFAULTS))
        self.assertTrue(embed_pending(self.db, DEFAULTS, self.embedder, self.vectors).saved)

    def test_item_marked_by_an_inflight_round_is_caught_up(self):
        # x:2 sorts before x:1, so the paged pass has already moved past it when it is marked
        save_items(self.db, [tweet(1, 'first'),
                             tweet(2, 'late', at=T0 - timedelta(hours=1), embedded_at=None)])
        db = self.db

        class InFlight(FakeEmbedder):
            def embed(inner, texts):
                if not inner.calls:   # an embed round that started before the lease marks x:2
                    from intel.contracts import utcnow
                    set_fields(db, Item, {'item_id': 'x:2'}, embedded_at=utcnow())
                return super().embed(texts)

        res = self.rebuild(InFlight(DIM))
        self.assertTrue(res.ok, res.errors)
        self.assertEqual(self.live_ids(), ['x:1', 'x:2'])

    def test_theme_centroid_and_seed_from_story_means(self):
        th, th_empty, th_m = new_theme_id(), new_theme_id(), new_theme_id()
        early = story(th, first=T0 - timedelta(days=59), last=T0 - timedelta(days=58))
        recent1 = story(th, first=T0 - timedelta(days=1), last=T0)
        recent2 = story(th, first=T0 - timedelta(days=3), last=T0 - timedelta(days=1))
        side = story(new_theme_id(), secondary=[th])          # secondary only: not used
        insert_new(self.db, [early, recent1, recent2, side, theme(th), theme(th_empty),
                             theme(th_m, status='merged', merged_into=th)])
        texts = {early.story_id: ['seed one', 'seed two', 'seed three'],
                 recent1.story_id: ['nuclear power'],
                 recent2.story_id: ['uranium fuel', 'reactor build', 'smr order'],
                 side.story_id: ['unrelated noise']}
        save_items(self.db, [tweet(f'{sid[-4:]}{i}', t, story_id=sid)
                             for sid, ts in texts.items() for i, t in enumerate(ts)])
        res = self.rebuild()
        self.assertTrue(res.ok, res.errors)
        story_mean = {sid: mean([self.embedder.vector(t) for t in ts]) for sid, ts in texts.items()}
        # centroid anchored to the seed: seed_weight stories' worth of seed + the recent story means
        w = DEFAULTS.theme_assign.seed_weight
        anchored = [w * a + b + c for a, b, c in zip(story_mean[early.story_id],
                                                     story_mean[recent1.story_id],
                                                     story_mean[recent2.story_id], strict=True)]
        self.assertClose(self.vectors.theme_vector(th), mean([anchored]))
        self.assertClose(self.vectors.theme_vector(th, using='seed'), story_mean[early.story_id])
        self.assertIsNone(self.vectors.theme_vector(th_empty))
        self.assertIsNone(self.vectors.theme_vector(th_m))
        hit, = self.vectors.search_themes(self.vectors.theme_vector(th), limit=1)
        self.assertEqual((hit.key, hit.payload['last_active']), (th, T0))

    def test_theme_vectors_anchor_to_seed(self):
        t = theme(new_theme_id())
        a = story(t.theme_id, first=T0 - timedelta(days=59), last=T0 - timedelta(days=58))
        b = story(t.theme_id)
        stories = {a.story_id: a, b.story_id: b}
        means = {a.story_id: [1.0, 0.0], b.story_id: [0.0, 1.0]}
        plain = rebuild_vectors.theme_vectors(t, stories, means, DAYS, seed_weight=0)
        self.assertClose(plain[0], [0.0, 1.0])                     # only b is recent
        self.assertClose(plain[1], [1.0, 0.0])                     # only a is early
        anchored = rebuild_vectors.theme_vectors(t, stories, means, DAYS, seed_weight=3)
        self.assertClose(anchored[0], mean([[3.0, 1.0]]))          # 3 x seed + b
        given = rebuild_vectors.theme_vectors(t, stories, means, DAYS, seed_weight=1,
                                              seed=[0.6, 0.8])
        self.assertClose(given[0], mean([[0.6, 1.8]]))
        self.assertClose(given[1], [0.6, 0.8])
        alone = rebuild_vectors.theme_vectors(t, {}, {}, DAYS, seed_weight=3, seed=[0.6, 0.8])
        self.assertClose(alone[0], [0.6, 0.8])                     # no story: the seed
        self.assertIsNone(rebuild_vectors.theme_vectors(t, {}, {}, DAYS, seed_weight=3))

    def test_rebuild_twice_same_counts(self):
        save_items(self.db, [tweet(n, f'text {n}') for n in range(5)])
        self.rebuild()
        res = self.rebuild()
        self.assertEqual(res.saved, 5)
        self.assertEqual(self.vectors.count_items(), 5)
        self.assertEqual(len(self.physical()), 2)


    def test_the_command_repairs_an_index_of_another_vector_size(self):
        save_items(self.db, [tweet(1, 'alpha beta'), tweet(2, 'gamma delta')])
        smaller = VectorStore(self.qdrant, DIM // 2, prefix=self.qprefix)
        with self.assertRaises(RuntimeError):
            smaller.ensure_collections()
        self.assertEqual(self.run_command(smaller), 0)
        smaller.ensure_collections()
        self.assertEqual(sorted(k for k, _, _ in smaller.scroll_items()), ['x:1', 'x:2'])
        self.assertEqual(len(self.physical()), 2)

    def test_the_command_builds_the_first_index(self):
        save_items(self.db, [tweet(1, 'alpha beta')])
        self.vectors.drop_collections()
        with redirect_stderr(io.StringIO()) as said:
            self.assertEqual(self.run_command(self.vectors), 0)
        self.assertIn('live item points 0;', said.getvalue())
        self.assertEqual(self.live_ids(), ['x:1'])

    def test_the_command_fails_when_the_rebuild_does(self):
        with mock.patch.object(rebuild_vectors, 'rebuild', return_value=RoundResult(ok=False, errors=['no space'])), \
                self.assertLogs('intel.store.rebuild_vectors', level='ERROR') as logs:
            self.assertEqual(self.run_command(self.vectors), 1)
        self.assertIn('no space', logs.output[0])

    def test_the_command_connects_to_the_given_qdrant(self):
        given = 'http://other:6333'
        for args, url in (((), DEFAULTS.embed.qdrant_url), (('--qdrant-url', given), given)):
            with self.subTest(args), mock.patch.dict(os.environ, {'INTEL_QDRANT_URL': ''}):
                self.run_command(self.vectors, *args)
                self.assertEqual(self.connected_to, url)

    def run_command(self, vectors, *args) -> int:
        with mock.patch.object(rebuild_vectors, '_mongo_target', return_value=('test', 'localhost', 27029)), \
                mock.patch('detonator.make_db_connection'), mock.patch('intel.store.intel_db', return_value=self.db), \
                mock.patch('intel.process.embed.FastEmbedder', return_value=FakeEmbedder(vectors.dim)), \
                mock.patch.object(VectorStore, 'connect', return_value=vectors) as connect:
            code = rebuild_vectors.main(['--yes', *args])
        self.connected_to = connect.call_args.args[0]
        return code


class MainTest(unittest.TestCase):

    def test_refuses_without_yes_before_connecting(self):
        with mock.patch('detonator.resolve_mongo_connection',
                        return_value=('scratch', 'localhost', 27028)), \
                mock.patch('detonator.make_db_connection') as connect:
            self.assertEqual(rebuild_vectors.main([]), 2)
        connect.assert_not_called()

    def test_refuses_production_port_outside_prod(self):
        env = {k: v for k, v in os.environ.items() if k not in ('MONGO_HOST', 'MONGO_PORT')}
        env['RUNTIME_ENV'] = 'DEV'
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch('detonator.resolve_mongo_connection',
                           return_value=('mongogo', 'localhost', 27017)), \
                mock.patch('detonator.make_db_connection') as connect:
            self.assertEqual(rebuild_vectors.main(['--yes']), 1)
        connect.assert_not_called()

    def test_cli_settings_use_the_volume_cache_dir(self):
        with mock.patch.dict(os.environ, {'INTEL_EMBED_CACHE_DIR': '/home/miner/models/fastembed'}), \
                mock.patch('intel.config.load_settings', return_value=DEFAULTS):
            settings = rebuild_vectors.cli_settings(object())
        self.assertEqual(settings.embed.cache_dir, '/home/miner/models/fastembed')

    def test_qdrant_url_env_wins_when_set(self):
        self.assertEqual(qdrant_url('http://qdrant:6333', {}), 'http://qdrant:6333')
        self.assertEqual(qdrant_url('http://qdrant:6333', {'INTEL_QDRANT_URL': ' '}),
                         'http://qdrant:6333')
        self.assertEqual(qdrant_url('http://qdrant:6333',
                                    {'INTEL_QDRANT_URL': 'http://miner-qdrant:6333'}),
                         'http://miner-qdrant:6333')


if __name__ == '__main__':
    unittest.main()
