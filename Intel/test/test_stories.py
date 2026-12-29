import math
import unittest
from datetime import timedelta
from unittest import mock

from intel.contracts import Item, Story
from intel.process import stories as stories_mod
from intel.process.embed import claim_rebuild_lease, embed_pending
from intel.process.stories import NO_VECTOR_NOTE, REBUILD_NOTE, cluster_pending, story_id_for
from intel.store import find, set_fields
from intel.themes.discover import new_theme_id

from _index_kit import DIM, T0, IndexTestCase, at_cos, e, vec, with_settings
from fake_embedder import FakeEmbedder

S1, S2, S3, S6 = (story_id_for(f'x:{n}') for n in (1, 2, 3, 6))
NEAR_BOTH = vec((0, 0.65), (1, 0.75))
LIKE_FIRST = at_cos(0, 1, 0.8)
NEAR_BOTH_ALIKE = at_cos(0, 1, 0.95)


class ClusterTest(IndexTestCase):
    def cluster(self, settings=with_settings('story')):
        return cluster_pending(self.db, settings, self.vectors)

    def story_of(self, item_id):
        return self.get_item(item_id).story_id

    def test_a_near_item_joins_and_the_others_found_their_own_story(self):
        for item_id, vector, minutes in (('x:1', e(0), 0), ('x:2', at_cos(0, 5, 0.9), 5), ('x:3', at_cos(0, 6, 0.6), 6),
                                         ('x:4', e(0), 49 * 60)):
            self.add(item_id, vector, minutes=minutes)
        self.assertEqual(self.cluster().saved, 4)
        self.assertEqual([self.story_of(f'x:{n}') for n in (1, 2, 3, 4)], [S1, S1, S3, story_id_for('x:4')])
        self.assertEqual(self.payload(self.vectors.items, 'item_id')['x:2']['story_id'], S1)
        self.assertEqual(self.cluster().saved, 0)

    def test_an_item_near_one_member_but_far_from_the_centre_does_not_join(self):
        b = (0.7, math.sqrt(1 - 0.49))
        near_b_only = (0.7 - 0.7 * 0.3) / b[1]
        self.add('x:1', e(0))
        self.add('x:2', vec((0, b[0]), (1, b[1])), minutes=1)
        self.add('x:3', vec((0, 0.3), (1, near_b_only), (15, math.sqrt(1 - 0.09 - near_b_only ** 2))), minutes=2)
        self.cluster()
        self.assertEqual((self.story_of('x:2'), self.story_of('x:3')), (S1, S3))

    def test_the_story_tells_what_its_items_say_and_keeps_what_later_stages_wrote(self):
        self.add('x:1', e(0), author='Alice', tickers=['NVDA'])
        self.cluster()
        theme = new_theme_id()
        set_fields(self.db, Story, {'story_id': S1}, breaking=True, primary_theme_id=theme, assigned_at=T0)
        self.add('x:2', e(0), minutes=1, author='alice', tickers=['AMD'])
        self.add('rss:1', e(0), minutes=2, author='', source_key='rss:feed', tickers=['NVDA'])
        self.add('yt:v1', e(0), minutes=3, author='Chan')
        self.cluster()
        story = self.get_story(S1)
        self.assertEqual((story.item_count, story.author_count, story.source_kinds, story.tickers),
                         (4, 3, ['x_account', 'youtube', 'rss'], ['AMD', 'NVDA']))
        self.assertEqual((story.first_seen, story.last_seen), (T0, T0 + timedelta(minutes=3)))
        self.assertEqual((story.breaking, story.primary_theme_id, story.assigned_at), (True, theme, None))

    def test_an_item_near_two_stories_merges_them_into_the_older_one(self):
        self.add('x:1', e(0))
        self.add('x:6', LIKE_FIRST, minutes=5, story_id=S6)
        self.cluster()
        set_fields(self.db, Story, {'story_id': S6}, breaking=True, title_zh='突发', breaking_what='降息',
                   breaking_reason='利好')
        self.add('x:8', NEAR_BOTH_ALIKE, minutes=7)
        self.cluster()
        self.assertEqual({self.story_of(f'x:{n}') for n in (1, 6, 8)}, {S1})
        self.assertEqual({p['story_id'] for p in self.payload(self.vectors.items, 'item_id').values()}, {S1})
        winner, loser = self.get_story(S1), self.get_story(S6)
        self.assertEqual((winner.item_count, winner.breaking, winner.title_zh, winner.breaking_what,
                          winner.breaking_reason), (3, True, '突发', '降息', '利好'))
        self.assertEqual((loser.merged_into, loser.item_count, loser.source_kinds), (S1, 0, []))

    def test_an_item_near_two_different_events_joins_the_nearer_one_and_merges_nothing(self):
        self.add('x:1', e(0))
        self.add('x:6', at_cos(0, 1, 0.7), minutes=5, story_id=S6)
        self.cluster()
        self.add('x:8', at_cos(0, 1, 0.9), minutes=7)
        self.cluster()
        self.assertEqual([self.story_of(f'x:{n}') for n in (1, 6, 8)], [S1, S6, S6])

    def test_an_item_too_late_for_the_nearest_story_joins_the_next_one(self):
        self.add('x:1', at_cos(0, 2, 0.95))
        self.add('x:2', NEAR_BOTH_ALIKE, minutes=40 * 60, story_id=S1)
        self.add('x:6', e(1), minutes=41 * 60)
        self.cluster()
        self.add('x:8', NEAR_BOTH, minutes=60 * 60)
        self.cluster()
        self.assertEqual(self.story_of('x:8'), S6)

    def test_stories_are_not_merged_beyond_the_window(self):
        self.add('x:1', NEAR_BOTH_ALIKE)
        self.add('x:2', LIKE_FIRST, minutes=50 * 60)
        self.cluster()
        self.add('x:3', NEAR_BOTH_ALIKE, minutes=30 * 60)
        self.cluster()
        self.assertEqual((self.story_of('x:3'), self.story_of('x:2')), (S1, S2))

    def test_a_retweet_joins_the_story_of_its_original(self):
        self.add('x:1', e(0))
        self.add('x:2', e(5), minutes=40 * 60, retweeted_id='x:1')
        self.add('x:3', minutes=47 * 60, retweeted_id='x:1', text='')
        self.assertEqual(self.cluster().skipped, [])
        self.assertEqual({self.story_of(f'x:{n}') for n in (1, 2, 3)}, {S1})

    def test_an_item_whose_vector_is_missing_is_embedded_again(self):
        self.add('x:1')
        self.assertEqual(self.cluster().skipped, [NO_VECTOR_NOTE])
        self.assertEqual((self.get_item('x:1').embedded_at, self.get_item('x:1').clustered_at), (None, None))
        embed_pending(self.db, FakeEmbedder(DIM), self.vectors)
        self.assertEqual(self.cluster().saved, 1)

    def test_nothing_is_clustered_during_a_vector_rebuild(self):
        self.add('x:1', e(0))
        claim_rebuild_lease(self.db)
        self.assertEqual((self.cluster().skipped, self.story_of('x:1')), ([REBUILD_NOTE], None))


class CrashTest(IndexTestCase):
    def fill(self):
        self.db.intel_item.delete_many({})
        self.db.intel_story.delete_many({})
        for n, vector, fields in ((1, e(0), {'tickers': ['NVDA']}), (2, at_cos(0, 5, 0.9), {}),
                                  (3, e(0), {'retweeted_id': 'x:1'}),
                                  (4, e(4), {}), (5, None, {'text': ''}), (6, LIKE_FIRST, {'story_id': S6}),
                                  (7, e(1), {'retweeted_id': 'x:6'}),
                                  (8, NEAR_BOTH_ALIKE, {})):
            self.add(f'x:{n}', vector, minutes=n, **fields)

    def cluster(self, crash_at=0):
        writes = 0

        def wrap(write):
            def run(*args, **kwargs):
                nonlocal writes
                writes += 1
                if writes == crash_at:
                    raise RuntimeError('crash')
                return write(*args, **kwargs)
            return run
        with mock.patch.object(stories_mod, 'set_fields', wrap(stories_mod.set_fields)), \
                mock.patch.object(stories_mod, 'insert_new', wrap(stories_mod.insert_new)), \
                mock.patch.object(self.vectors, 'set_story', wrap(self.vectors.set_story)):
            cluster_pending(self.db, with_settings('story'), self.vectors)
        return writes

    def state(self):
        return ({i.item_id: (i.story_id, i.clustered_at is not None) for i in find(self.db, Item, {})},
                {s.story_id: s.model_dump() for s in find(self.db, Story, {})},
                {key: p['story_id'] for key, p in self.payload(self.vectors.items, 'item_id').items()})

    def test_the_next_round_completes_a_round_that_crashed_at_any_write(self):
        self.fill()
        writes = self.cluster()
        expected = self.state()
        self.assertEqual(expected[1][S6]['merged_into'], S1)
        for crash_at in range(1, writes + 1):
            with self.subTest(crash_at=crash_at):
                self.fill()
                with self.assertRaises(RuntimeError):
                    self.cluster(crash_at)
                self.cluster()
                self.assertEqual(self.state(), expected)


if __name__ == '__main__':
    unittest.main()
