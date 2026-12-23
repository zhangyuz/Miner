"""Story clustering (WP3.1): config, stats helpers, cluster_pending on test Mongo + test Qdrant.

Most cases write crafted unit vectors straight into the test Qdrant, so every cosine is exact;
one case runs embed_pending + cluster_pending end to end with the fake embedder."""
import math
import unittest
from datetime import datetime, timedelta
from unittest import mock

from pydantic import TypeAdapter

from intel.config import DEFAULTS
from intel.config.defaults import StoryClusterCfg
from intel.contracts import Item, Story, StoryId, new_theme_id
from intel.process import stories as stories_mod
from intel.process.embed import claim_rebuild_lease, embed_pending
from intel.process.stories import (Member, authors_between, author_key, cluster_pending,
                                   peak_authors, refresh_story, source_kind, story_id_for,
                                   story_members, story_stats)
from intel.store import find, get, insert_new, save_items, set_fields
from intel.store.vectors import ItemPoint, VectorStore

from _intel_testdb import IntelDbTestCase
from _intel_testqdrant import IntelQdrantTestCase
from fake_embedder import FakeEmbedder

T0 = datetime(2026, 12, 13, 14, 0)
DIM = 16


def e(i):
    v = [0.0] * DIM
    v[i] = 1.0
    return v


def mix(*parts):
    """sum of coefficient * basis vector, e.g. mix((0, 0.3), (1, 0.69))."""
    v = [0.0] * DIM
    for i, c in parts:
        v[i] += c
    return v


def rest(*parts):
    """``parts`` plus the component on e15 that makes the vector unit length."""
    norm2 = sum(c * c for _, c in parts)
    return mix(*parts, (15, math.sqrt(max(0.0, 1 - norm2))))


def settings(**stories):
    return DEFAULTS.model_copy(update={'stories': DEFAULTS.stories.model_copy(update=stories)})


def tweet(n, *, minutes=0, author=None, embedded=True, linked=True, **kw):
    t = T0 + timedelta(minutes=minutes)
    return Item(item_id=f'x:{n}', kind='tweet', source_key=f'x:{author or f"a{n}"}',
                author=author or f'a{n}', published_at=t, fetched_at=t,
                text=kw.pop('text', f'tweet {n}'), embedded_at=T0 if embedded else None,
                linked_at=T0 if linked else None, **kw)


class StoryClusterCfgTest(unittest.TestCase):

    def test_defaults_present(self):
        cfg = DEFAULTS.stories
        self.assertEqual((cfg.max_per_round, cfg.search_limit, cfg.centroid_min), (300, 20, 0.55))
        self.assertLess(cfg.centroid_min, DEFAULTS.embed.same_story_threshold)

    def test_rejects_bad_centroid_min(self):
        for bad in (0, 1.5, -0.1):
            with self.assertRaises(ValueError):
                StoryClusterCfg(centroid_min=bad)


class HelpersTest(unittest.TestCase):

    def test_author_key_and_source_kind(self):
        self.assertEqual(author_key(tweet(1, author='Alice')), 'alice')
        news = Item(item_id='rss:1', kind='news', source_key='rss:feed', published_at=T0,
                    fetched_at=T0, text='t')
        self.assertEqual(author_key(news), 'rss:feed')
        self.assertEqual(source_kind(news), 'rss')
        self.assertEqual(source_kind(tweet(1)), 'x_account')
        self.assertEqual(source_kind(tweet(2).model_copy(update={'source_key': 'xlist:L1'})),
                         'x_list')
        odd = Item(item_id='yt:v', kind='video', source_key='channel', published_at=T0,
                   fetched_at=T0, text='t')
        self.assertEqual(source_kind(odd), 'youtube')

    def test_story_id_deterministic_and_valid(self):
        sid = story_id_for('x:1')
        self.assertEqual(sid, story_id_for('x:1'))
        self.assertNotEqual(sid, story_id_for('x:2'))
        TypeAdapter(StoryId).validate_python(sid)

    def test_peak_and_between_authors(self):
        def m(n, author, minutes):
            return Member(f'x:{n}', author, 'x_account', T0 + timedelta(minutes=minutes))
        ms = [m(1, 'a', 0), m(2, 'a', 5), m(3, 'b', 20), m(4, 'c', 30), m(5, 'd', 34),
              m(6, 'b', 35)]
        self.assertEqual(peak_authors(ms, 15), 3)          # b, c, d within [20, 35)
        self.assertEqual(peak_authors(ms, 6), 3)           # c, d, b within [30, 36)
        self.assertEqual(peak_authors(ms, 5), 2)           # [30, 35) excludes 35
        self.assertEqual(peak_authors(ms[:2], 15), 1)
        self.assertEqual(peak_authors([], 15), 0)
        self.assertEqual(authors_between(ms, T0, T0 + timedelta(minutes=30)), {'a', 'b'})

    def test_retweets_are_not_independent_authors(self):
        # 1 tweet + 2 retweets in 15 min is one independent author, not three
        ms = [Member('x:1', 'a', 'x_account', T0),
              Member('x:2', 'b', 'x_account', T0 + timedelta(minutes=1), retweet_of='x:1'),
              Member('x:3', 'c', 'x_account', T0 + timedelta(minutes=2), retweet_of='x:1')]
        self.assertEqual(peak_authors(ms, 15), 1)
        self.assertEqual(peak_authors(ms, 15, independent_only=False), 3)
        end = T0 + timedelta(minutes=15)
        self.assertEqual(authors_between(ms, T0, end), {'a'})
        self.assertEqual(authors_between(ms, T0, end, independent_only=False), {'a', 'b', 'c'})
        self.assertEqual(story_stats(ms)['author_count'], 3)       # spread keeps retweeters

    def test_story_stats(self):
        ms = [Member('x:1', 'a', 'x_account', T0 + timedelta(minutes=5), ('NVDA',)),
              Member('rss:1', 'rss:f', 'rss', T0, ('AMD', 'NVDA')),
              Member('x:2', 'a', 'x_list', T0 + timedelta(minutes=9))]
        self.assertEqual(story_stats(ms), {
            'item_count': 3, 'author_count': 2, 'source_kinds': ['x_list', 'x_account', 'rss'],
            'first_seen': T0, 'last_seen': T0 + timedelta(minutes=9),
            'tickers': ['AMD', 'NVDA']})
        with self.assertRaises(ValueError):
            story_stats([])


class StoryDbTest(IntelDbTestCase, IntelQdrantTestCase):

    def setUp(self):
        super().setUp()
        self.vectors = VectorStore(self.qdrant, DIM, prefix=self.qprefix)
        self.vectors.ensure_collections()
        self.settings = settings()

    def add(self, item, vec=None):
        """Store ``item`` and, when ``vec`` is given, its point (as embed_pending would)."""
        save_items(self.db, [item])
        if vec is not None:
            self.vectors.upsert_items([ItemPoint(item.item_id, vec, item.published_at, item.kind,
                                                 item.source_key, item.tickers)])
        return item

    def run_round(self, s=None):
        return cluster_pending(self.db, s or self.settings, self.vectors)

    def story_of(self, item_id):
        return get(self.db, Item, item_id=item_id).story_id

    def story(self, sid):
        return get(self.db, Story, story_id=sid)

    def pending(self):
        return sorted(d['item_id'] for d in self.db.intel_item.find(
            {'embedded_at': {'$ne': None}, 'clustered_at': None}))

    def payload_story(self, item_id):
        recs = self.vectors.client.scroll(self.vectors.items, with_payload=True, limit=100)[0]
        return {r.payload['item_id']: r.payload['story_id'] for r in recs}.get(item_id, 'no point')


class StoryRefreshTest(StoryDbTest):

    def test_refresh_story_recomputes_and_keeps_other_fields(self):
        sid = story_id_for('x:1')
        th = new_theme_id()
        insert_new(self.db, [Story(story_id=sid, first_seen=T0, last_seen=T0, item_count=9,
                                   author_count=9, source_kinds=['rss'], breaking=True,
                                   title_zh='标题', primary_theme_id=th)])
        self.add(tweet(1, story_id=sid, tickers=['NVDA']))
        self.add(tweet(2, minutes=3, story_id=sid, author='a1'))
        got = refresh_story(self.db, sid)
        self.assertEqual((got.item_count, got.author_count, got.source_kinds, got.tickers,
                          got.last_seen), (2, 1, ['x_account'], ['NVDA'], T0 + timedelta(minutes=3)))
        self.assertEqual((got.breaking, got.title_zh, got.primary_theme_id), (True, '标题', th))
        self.assertEqual([m.item_id for m in story_members(self.db, sid)], ['x:1', 'x:2'])
        self.assertIsNone(refresh_story(self.db, story_id_for('x:99')))


class ClusterPendingTest(StoryDbTest):

    def test_backlog_only_embedded_linked_unclustered(self):
        self.add(tweet(1), e(0))
        self.add(tweet(2, embedded=False), e(0))
        self.add(tweet(4, linked=False), e(0))              # tickers not linked yet
        done = self.add(tweet(3), e(0))
        set_fields(self.db, Item, {'item_id': done.item_id}, clustered_at=T0)
        res = self.run_round()
        self.assertEqual((res.ok, res.saved), (True, 1))
        self.assertIsNone(get(self.db, Item, item_id='x:2').clustered_at)
        self.assertIsNone(get(self.db, Item, item_id='x:4').clustered_at)
        self.assertIsNone(self.story_of('x:3'))
        self.assertEqual(self.run_round().saved, 0)
        set_fields(self.db, Item, {'item_id': 'x:4'}, linked_at=T0)
        self.run_round()
        self.assertEqual(self.story_of('x:4'), story_id_for('x:1'))

    def test_new_story_then_same_round_join(self):
        self.add(tweet(1), e(0))
        self.add(tweet(2, minutes=5), rest((0, 0.9)))
        res = self.run_round()
        sid = story_id_for('x:1')
        self.assertEqual((self.story_of('x:1'), self.story_of('x:2')), (sid, sid))
        self.assertEqual((res.saved, res.touched, res.created), (2, [sid], [sid]))
        st = self.story(sid)
        self.assertEqual((st.item_count, st.author_count, st.first_seen, st.last_seen),
                         (2, 2, T0, T0 + timedelta(minutes=5)))
        self.assertEqual((self.payload_story('x:1'), self.payload_story('x:2')), (sid, sid))
        self.assertEqual(self.pending(), [])

    def test_joins_story_from_earlier_round(self):
        self.add(tweet(1), e(0))
        self.run_round()
        self.add(tweet(2, minutes=5), rest((0, 0.8)))
        res = self.run_round()
        self.assertEqual(self.story_of('x:2'), story_id_for('x:1'))
        self.assertEqual((res.touched, res.created), ([story_id_for('x:1')], []))

    def test_below_threshold_new_story(self):
        self.add(tweet(1), e(0))
        self.add(tweet(2, minutes=5), rest((0, 0.6)))          # threshold 0.62
        self.run_round()
        self.assertEqual(self.story_of('x:2'), story_id_for('x:2'))
        self.assertEqual(self.story(story_id_for('x:1')).item_count, 1)

    def test_outside_window_new_story(self):
        self.add(tweet(1), e(0))
        self.add(tweet(2, minutes=49 * 60), e(0))
        self.run_round()
        self.assertEqual(self.story_of('x:2'), story_id_for('x:2'))

    def test_older_late_item_joins_newer_story(self):
        self.add(tweet(2, minutes=60), e(0))
        self.run_round()
        self.add(tweet(1, minutes=0), e(0))                    # published earlier, arrives later
        self.run_round()
        self.assertEqual(self.story_of('x:1'), story_id_for('x:2'))
        self.assertEqual(self.story(story_id_for('x:2')).first_seen, T0)

    def test_span_cap(self):
        self.add(tweet(1), e(0))
        self.add(tweet(2, minutes=30 * 60), e(0))
        self.add(tweet(3, minutes=50 * 60), e(0))              # within 48 h of x:2, not of x:1
        self.run_round()
        self.assertEqual(self.story_of('x:2'), story_id_for('x:1'))
        self.assertEqual(self.story_of('x:3'), story_id_for('x:3'))

    def test_anti_chaining(self):
        # A.B = 0.7, B.C = 0.7, A.C = 0.3: C passes the item threshold through B, but its cosine
        # to the {A, B} centroid is (0.3 + 0.7) / sqrt(3.4) = 0.54 < 0.55, so C founds a story.
        b = (0.7, math.sqrt(1 - 0.49))
        c1 = (0.7 - 0.7 * 0.3) / b[1]
        self.add(tweet(1), e(0))
        self.add(tweet(2, minutes=1), mix((0, b[0]), (1, b[1])))
        self.add(tweet(3, minutes=2), rest((0, 0.3), (1, c1)))
        self.run_round()
        self.assertEqual(self.story_of('x:2'), story_id_for('x:1'))
        self.assertEqual(self.story_of('x:3'), story_id_for('x:3'))
        # without the guard it would have chained
        self.vectors.set_item_payload(['x:3'], story_id=None)
        self.db.intel_item.update_one({'item_id': 'x:3'},
                                      {'$set': {'story_id': None, 'clustered_at': None}})
        self.db.intel_story.delete_one({'story_id': story_id_for('x:3')})
        self.run_round(settings(centroid_min=0.5))
        self.assertEqual(self.story_of('x:3'), story_id_for('x:1'))

    def test_cross_member_join_passes_guard(self):
        # same geometry, but A.C = 0.45: centroid cosine (0.45 + 0.7) / sqrt(3.4) = 0.62 -> joins
        b = (0.7, math.sqrt(1 - 0.49))
        c1 = (0.7 - 0.7 * 0.45) / b[1]
        self.add(tweet(1), e(0))
        self.add(tweet(2, minutes=1), mix((0, b[0]), (1, b[1])))
        self.add(tweet(3, minutes=2), rest((0, 0.45), (1, c1)))
        self.run_round()
        self.assertEqual({self.story_of(f'x:{n}') for n in (1, 2, 3)}, {story_id_for('x:1')})

    def test_falls_back_to_next_candidate_story(self):
        # S1 = {A, A2, B} (A = A2 = e0, A.B = 0.7); S2 = {D}. X's best hit is B (0.714) but its
        # cosine to S1's centroid is 0.714 / |2A + B| = 0.26; its next hit D (0.65) is accepted.
        self.add(tweet(1), e(0))
        self.add(tweet(2, minutes=1), e(0))
        self.add(tweet(3, minutes=2), mix((0, 0.7), (1, math.sqrt(0.51))))
        self.add(tweet(4, minutes=3), rest((1, 0.65)))
        self.run_round()
        self.assertEqual(self.story_of('x:3'), story_id_for('x:1'))
        self.assertEqual(self.story_of('x:4'), story_id_for('x:4'))
        self.add(tweet(5, minutes=4), e(1))
        self.run_round()
        self.assertEqual(self.story_of('x:5'), story_id_for('x:4'))

    def merge_setup(self):
        """S1 = {x:1 (e0, T0)}, S6 = {x:6 (e1, T0+5m), x:7 retweet of x:6}; returns their ids."""
        self.add(tweet(1), e(0))
        self.add(tweet(6, minutes=5), e(1))
        self.add(tweet(7, minutes=6, retweeted_id='x:6'), e(1))
        self.run_round()
        s1, s6 = story_id_for('x:1'), story_id_for('x:6')
        self.assertEqual((self.story_of('x:6'), self.story_of('x:7')), (s6, s6))
        return s1, s6

    def test_item_matching_two_stories_merges_them_into_the_oldest(self):
        s1, s6 = self.merge_setup()
        th = new_theme_id()
        set_fields(self.db, Story, {'story_id': s6}, primary_theme_id=th)
        # x:8: best hit x:6 (0.75, S6), next x:1 (0.65, S1); passes both guards -> S6 folds into
        # S1, the older story, although S6 had the best hit
        self.add(tweet(8, minutes=7), rest((0, 0.65), (1, 0.75)))
        res = self.run_round()
        self.assertTrue(res.ok)
        for n in (1, 6, 7, 8):
            self.assertEqual(self.story_of(f'x:{n}'), s1)
            self.assertEqual(self.payload_story(f'x:{n}'), s1)
        survivor, loser = self.story(s1), self.story(s6)
        self.assertEqual((survivor.item_count, survivor.author_count, survivor.first_seen,
                          survivor.last_seen, survivor.merged_into),
                         (4, 4, T0, T0 + timedelta(minutes=7), None))
        self.assertEqual((loser.merged_into, loser.item_count, loser.author_count,
                          loser.source_kinds, loser.primary_theme_id), (s1, 0, 0, [], th))
        self.assertEqual((res.merged, res.touched, res.created), ([(s6, s1)], [s1], []))

    def test_merged_story_is_never_a_candidate_again(self):
        s1, s6 = self.merge_setup()
        self.add(tweet(8, minutes=7), rest((0, 0.65), (1, 0.75)))
        self.run_round()
        # a stale payload still naming the merged story must lead to its survivor
        self.vectors.set_item_payload(['x:6'], story_id=s6)
        self.add(tweet(9, minutes=8), e(1))
        res = self.run_round()
        self.assertEqual(self.story_of('x:9'), s1)
        self.assertEqual((self.story(s6).item_count, self.story(s6).merged_into), (0, s1))
        self.assertEqual(res.merged, [])

    def test_no_merge_beyond_the_span(self):
        # S1 at T0, S2 at T0+50h; x:3 at T0+30h fits each alone but not both together
        self.add(tweet(1), e(0))
        self.add(tweet(2, minutes=50 * 60), e(1))
        self.run_round()
        self.add(tweet(3, minutes=30 * 60), rest((0, 0.65), (1, 0.75)))
        res = self.run_round()
        self.assertEqual(self.story_of('x:3'), story_id_for('x:1'))     # the oldest candidate
        self.assertEqual(self.story_of('x:2'), story_id_for('x:2'))
        self.assertEqual(res.merged, [])

    def test_retweet_joins_original_story(self):
        self.add(tweet(1), e(0))
        self.run_round()
        self.add(tweet(2, minutes=60 * 40, retweeted_id='x:1', text='RT @a1: tweet 1'), e(5))
        self.add(tweet(3, minutes=60 * 47, retweeted_id='x:1', text=''))  # blank, no point
        res = self.run_round()
        sid = story_id_for('x:1')
        self.assertEqual((self.story_of('x:2'), self.story_of('x:3')), (sid, sid))
        self.assertEqual(res.skipped, [])
        self.assertEqual(self.story(sid).author_count, 3)                # retweeters count
        self.assertEqual(self.payload_story('x:2'), sid)

    def test_late_retweet_outside_span_takes_vector_path(self):
        # original at T0, retweet at T0+72h: joining would stretch the story to 3 days
        self.add(tweet(1), e(0))
        self.add(tweet(4, minutes=60 * 71), e(0))       # an unrelated-in-time story near the retweet
        self.run_round()
        self.add(tweet(2, minutes=60 * 72, retweeted_id='x:1'), e(0))
        self.add(tweet(3, minutes=60 * 73, retweeted_id='x:1', text=''))  # blank, no point
        self.run_round()
        sid = story_id_for('x:1')
        self.assertEqual(self.story_of('x:2'), story_id_for('x:4'))    # joined by vector
        self.assertIsNone(self.story_of('x:3'))                         # no vector, no story
        st = self.story(sid)
        self.assertEqual((st.item_count, st.last_seen), (1, T0))

    def test_retweet_of_unclustered_original_uses_vector(self):
        self.add(tweet(1, embedded=False))
        self.add(tweet(2, retweeted_id='x:1'), e(0))
        self.run_round()
        self.assertEqual(self.story_of('x:2'), story_id_for('x:2'))

    def test_retweet_excluded_from_centroid(self):
        # story {A, 5 retweets of A, B}: centroid is (A + B) normalised, not pulled to A
        self.add(tweet(1), e(0))
        self.add(tweet(2, minutes=1), mix((0, 0.7), (1, math.sqrt(0.51))))
        for n in range(10, 15):
            self.add(tweet(n, minutes=2, retweeted_id='x:1'), e(0))
        self.run_round()
        sid = story_id_for('x:1')
        self.assertEqual(self.story(sid).item_count, 7)
        rnd = stories_mod._Round(self.db, self.settings, self.vectors, stories_mod.ClusterResult())
        centroid = rnd.state(sid).centroid()
        self.assertAlmostEqual(float(centroid[0]), (1 + 0.7) / math.sqrt(3.4), places=5)

    def test_an_item_whose_vector_is_lost_again_and_again_is_given_up(self):
        most = self.settings.embed.max_vector_losses
        self.add(tweet(1, text='real words here'))
        for _ in range(most):
            self.assertEqual(self.run_round().skipped, [stories_mod.NO_VECTOR_NOTE])
            self.assertIsNone(get(self.db, Item, item_id='x:1').embedded_at)
            set_fields(self.db, Item, {'item_id': 'x:1'}, embedded_at=T0)
        with self.assertLogs(stories_mod.log, 'ERROR') as logs:
            last = self.run_round()
        self.assertEqual((last.ok, last.skipped), (True, [stories_mod.VECTOR_LOST_NOTE]))
        self.assertIn('x:1', logs.output[0])
        given_up = get(self.db, Item, item_id='x:1')
        self.assertEqual((given_up.embedded_at, given_up.vector_losses, given_up.story_id), (T0, most, None))
        self.assertIsNotNone(given_up.clustered_at)
        self.assertEqual(self.run_round().skipped, [])

    def test_blank_item_marked_no_story(self):
        self.add(tweet(1, text='https://t.co/x'))                         # blank: no point
        self.add(tweet(2, text='real words here'))                        # point lost
        self.add(tweet(3, minutes=1, text='more real words'))             # point lost
        with self.assertLogs(stories_mod.log, 'WARNING') as logs:
            res = self.run_round()
        self.assertTrue(res.ok)
        self.assertEqual((res.saved, self.pending()), (0, []))
        self.assertIsNotNone(get(self.db, Item, item_id='x:1').embedded_at)
        for n in (2, 3):                                                  # embedded again, then clustered
            lost = get(self.db, Item, item_id=f'x:{n}')
            self.assertEqual((lost.embedded_at, lost.clustered_at), (None, None))
        for n in (1, 2, 3):
            self.assertIsNone(self.story_of(f'x:{n}'))
        # one stable note per round (health mails each distinct note once); ids go to the log
        self.assertEqual(res.skipped, [stories_mod.NO_VECTOR_NOTE])
        self.assertEqual(len(logs.output), 1)
        self.assertIn('2 ', logs.output[0])
        self.assertIn('x:2', logs.output[0])
        self.assertIn('x:3', logs.output[0])
        self.assertEqual(self.db.intel_story.count_documents({}), 0)

    def test_skip_notes_are_stable(self):
        self.add(tweet(1, text='words'))
        first = self.run_round().skipped
        self.add(tweet(2, minutes=1, text='other words'))
        self.assertEqual(self.run_round().skipped, first)
        claim_rebuild_lease(self.db, self.settings)
        self.assertEqual(self.run_round().skipped, self.run_round().skipped)

    def test_stats_distinct_authors_kinds_tickers(self):
        self.add(tweet(1, author='Alice', tickers=['NVDA']), e(0))
        self.add(tweet(2, minutes=1, author='alice', tickers=['AMD']), e(0))
        self.add(Item(item_id='rss:1', kind='news', source_key='rss:feed', published_at=T0
                      + timedelta(minutes=2), fetched_at=T0, title='t', text='x',
                      embedded_at=T0, linked_at=T0, tickers=['NVDA']), e(0))
        self.add(Item(item_id='yt:v1', kind='video', source_key='yt:c1', author='Chan',
                      published_at=T0 + timedelta(minutes=3), fetched_at=T0, text='x',
                      embedded_at=T0, linked_at=T0), e(0))
        self.run_round()
        st = self.story(story_id_for('x:1'))
        self.assertEqual((st.item_count, st.author_count, st.source_kinds, st.tickers),
                         (4, 3, ['x_account', 'youtube', 'rss'], ['AMD', 'NVDA']))

    def test_stats_recomputed_from_mongo_at_write_time(self):
        # x:1's tickers change mid-round (another writer); x:3's write must see them
        self.add(tweet(1), e(0))
        self.run_round()
        self.add(tweet(2, minutes=1), e(0))
        self.add(tweet(3, minutes=2), e(0))
        real = self.vectors.set_item_payload
        changed = []

        def payload_then_relink(ids, **kw):
            real(ids, **kw)
            if not changed:
                changed.append(1)
                set_fields(self.db, Item, {'item_id': 'x:1'}, tickers=['TSLA'])
        with mock.patch.object(self.vectors, 'set_item_payload', payload_then_relink):
            self.run_round()
        self.assertEqual(self.story(story_id_for('x:1')).tickers, ['TSLA'])

    def test_keeps_fields_of_later_stages(self):
        self.add(tweet(1), e(0))
        self.run_round()
        sid = story_id_for('x:1')
        th = new_theme_id()
        set_fields(self.db, Story, {'story_id': sid}, breaking=True, primary_theme_id=th)
        self.add(tweet(2, minutes=1), e(0))
        self.run_round()
        st = self.story(sid)
        self.assertEqual((st.item_count, st.breaking, st.primary_theme_id), (2, True, th))

    def test_max_per_round_oldest_first(self):
        for n, minutes in ((1, 30), (2, 10), (3, 20)):
            self.add(tweet(n, minutes=minutes), e(n))
        res = self.run_round(settings(max_per_round=2))
        self.assertEqual(res.saved, 2)
        self.assertEqual(self.pending(), ['x:1'])

    def test_skipped_during_rebuild(self):
        self.add(tweet(1), e(0))
        claim_rebuild_lease(self.db, self.settings)
        res = self.run_round()
        self.assertTrue(res.ok)
        self.assertEqual((res.saved, len(res.skipped), self.pending()), (0, 1, ['x:1']))

    def test_rebuild_starting_mid_round_stops_it(self):
        self.add(tweet(1), e(0))
        self.add(tweet(2, minutes=1), e(1))
        real = self.vectors.set_item_payload

        def payload_then_rebuild(ids, **kw):
            real(ids, **kw)
            claim_rebuild_lease(self.db, self.settings)
        with mock.patch.object(self.vectors, 'set_item_payload', payload_then_rebuild):
            res = self.run_round()
        self.assertTrue(res.ok)
        self.assertEqual((res.saved, res.skipped, self.pending()),
                         (1, [stories_mod.REBUILD_NOTE], ['x:2']))

    def test_vector_read_failure_fails_round(self):
        self.add(tweet(1), e(0))
        with mock.patch.object(self.vectors, 'item_vectors', side_effect=RuntimeError('down')):
            res = self.run_round()
        self.assertFalse(res.ok)
        self.assertIn('down', res.errors[0])
        self.assertEqual(self.pending(), ['x:1'])


class ReplayTest(StoryDbTest):
    """A crash at any write, then a clean replay, ends exactly where a clean run ends."""

    def scenario(self):
        self.add(tweet(1, author='a', tickers=['NVDA']), e(0))
        self.add(tweet(2, minutes=1, author='b'), rest((0, 0.9)))
        self.add(tweet(3, minutes=2, author='c', retweeted_id='x:1'), e(0))
        self.add(tweet(4, minutes=3, author='a'), e(4))
        self.add(tweet(5, minutes=4, text=''))                             # blank
        self.add(tweet(6, minutes=5, author='d'), e(1))                    # own story ...
        self.add(tweet(7, minutes=6, author='e', retweeted_id='x:6'), e(1))
        self.add(tweet(8, minutes=7, author='f'), rest((0, 0.65), (1, 0.75)))  # ... merged

    def snapshot(self):
        items = {i.item_id: (i.story_id, i.clustered_at is not None)
                 for i in find(self.db, Item, {})}
        stories = {s.story_id: s.model_dump() for s in find(self.db, Story, {})}
        payloads = {i: self.payload_story(i) for i in items}
        return items, stories, payloads

    def reset(self):
        self.db.intel_item.delete_many({})
        self.db.intel_story.delete_many({})
        self.vectors.delete_items([f'x:{n}' for n in range(1, 9)])

    def crashing(self, crash_at):
        """Patch every write; the ``crash_at``-th (1-based) raises. Returns the call counter."""
        calls = [0]

        def wrap(fn):
            def inner(*args, **kw):
                calls[0] += 1
                if calls[0] == crash_at:
                    raise RuntimeError(f'crash at write {crash_at}')
                return fn(*args, **kw)
            return inner
        patches = [mock.patch.object(stories_mod, 'set_fields', wrap(stories_mod.set_fields)),
                   mock.patch.object(stories_mod, 'insert_new', wrap(stories_mod.insert_new)),
                   mock.patch.object(self.vectors, 'set_item_payload',
                                     wrap(self.vectors.set_item_payload))]
        return calls, patches

    def test_replay_keeps_committed_decision(self):
        # a crash after Item.story_id was written: the replay keeps that story even though the
        # index now has a closer one (the decision is committed once written)
        self.add(tweet(9), e(3))
        self.add(tweet(1, minutes=1), e(0))
        self.run_round()
        s9 = story_id_for('x:9')
        self.add(tweet(2, minutes=2, story_id=s9), e(0))
        res = self.run_round()
        self.assertEqual(self.story_of('x:2'), s9)
        self.assertEqual(self.story(s9).item_count, 2)
        self.assertEqual(self.story(story_id_for('x:1')).item_count, 1)
        self.assertEqual((res.touched, res.created), ([s9], []))

    def test_replay_after_crash_at_each_write(self):
        self.scenario()
        calls, patches = self.crashing(0)
        for p in patches:
            p.start()
        self.run_round()
        for p in patches:
            p.stop()
        total = calls[0]
        clean = self.snapshot()
        self.assertGreater(total, 10)
        self.assertEqual(len(clean[1]), 3)
        self.assertEqual(clean[1][story_id_for('x:6')]['merged_into'], story_id_for('x:1'))
        self.assertEqual(clean[0]['x:7'], (story_id_for('x:1'), True))
        for crash_at in range(1, total + 1):
            with self.subTest(crash_at=crash_at):
                self.reset()
                self.scenario()
                _, patches = self.crashing(crash_at)
                for p in patches:
                    p.start()
                try:
                    res = self.run_round()
                finally:
                    for p in patches:
                        p.stop()
                self.assertFalse(res.ok)
                self.run_round()
                self.assertEqual(self.snapshot(), clean)
                self.assertEqual(self.pending(), [])


class EndToEndTest(StoryDbTest):

    def test_embed_then_cluster_with_fake_embedder(self):
        vectors = VectorStore(self.qdrant, 64, prefix=self.qprefix + 'e2e_')
        vectors.ensure_collections()
        s = DEFAULTS.model_copy(update={'embed': DEFAULTS.embed.model_copy(update={'dim': 64})})
        save_items(self.db, [
            tweet(1, text='Fed holds rates steady', embedded=False),
            tweet(2, minutes=2, text='Fed holds rates steady today', embedded=False),
            tweet(3, minutes=4, text='Apple launches new iPhone model', embedded=False)])
        embed_pending(self.db, s, FakeEmbedder(64), vectors)
        res = cluster_pending(self.db, s, vectors)
        self.assertEqual((res.ok, res.saved), (True, 3))
        self.assertEqual(self.story_of('x:2'), story_id_for('x:1'))
        self.assertEqual(self.story_of('x:3'), story_id_for('x:3'))
        self.assertEqual(sorted(res.created), sorted([story_id_for('x:1'), story_id_for('x:3')]))


if __name__ == '__main__':
    unittest.main()
