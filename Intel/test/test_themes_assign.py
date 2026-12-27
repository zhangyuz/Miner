"""Theme assignment (WP4.1): config, story vectors, centroids, run_assign_round on test Mongo + test Qdrant.

Vectors are crafted unit vectors written straight into the test Qdrant, so every cosine is exact."""
import unittest
import weakref
from datetime import timedelta
from unittest import mock

from intel.config import DEFAULTS
from intel.contracts import Item, StageState, Story, utcnow
from intel.llm.fake import FakeLLM
from intel.process.embed import claim_rebuild_lease
from intel.store import find, get
from intel.store import rebuild_vectors
from intel.themes import assign as assign_mod
from intel.themes.assign import (BUDGET_NOTE, CURSOR, JUDGE_DOWN_NOTE, NO_VECTOR_NOTE, REBUILD_NOTE,
                                 ThemeJudgeOut, mean_vector, refresh_theme, run_assign_round,
                                 set_story_themes, story_vectors, theme_centroid)

from _themes_testkit import (NOW, T0, JumpClock, ThemeDbTest, anchored, at_cos, cos, e, settings,
                             sid, tid, unit)


class ThemeAssignCfgTest(unittest.TestCase):

    def test_defaults_present(self):
        cfg = DEFAULTS.theme_assign
        self.assertLess(cfg.ambiguous_low, cfg.assign_threshold)
        self.assertGreaterEqual(cfg.secondary_threshold, cfg.ambiguous_low)
        self.assertGreater(cfg.merge_threshold, cfg.assign_threshold)
        self.assertGreaterEqual(cfg.max_per_round, 1)

    def test_judge_call_stays_small(self):
        # spec/review: one theme_assign call well under ~$0.05 (estimate in the plan)
        cfg = DEFAULTS.theme_assign
        self.assertLessEqual(cfg.judge_max_stories * cfg.judge_items_per_story * cfg.judge_item_chars, 2400)
        self.assertLessEqual(cfg.judge_theme_chars, 200)

    def test_rejects_bad_band(self):
        from intel.config.defaults import ThemeAssignCfg
        for bad in ({'ambiguous_low': 0.6, 'assign_threshold': 0.6},
                    {'ambiguous_low': 0.7, 'assign_threshold': 0.6},
                    {'assign_threshold': 1.2},
                    {'secondary_threshold': 0.3},
                    {'ambiguous_low': 0}):
            with self.assertRaises(ValueError, msg=bad):
                ThemeAssignCfg(**bad)


def judge_llm(*verdicts, **kw):
    """FakeLLM answering theme_assign with ``verdicts`` = (label, theme_id or None) pairs."""
    out = {'verdicts': [{'story': label, 'theme_id': theme, 'reason': 'r'} for label, theme in verdicts]}
    return FakeLLM({'generate': {'theme_assign': [{'match': '', 'output': out}]}}, **kw)


class HelpersTest(ThemeDbTest):

    def test_mean_vector(self):
        self.assertVec(mean_vector([e(0), e(1)]), unit((0, 1), (1, 1)))
        self.assertIsNone(mean_vector([]))
        self.assertIsNone(mean_vector([e(0), [-x for x in e(0)]]))

    def test_story_vector_skips_retweets_of_members(self):
        orig = self.item(sid(1), e(0))
        self.item(sid(1), e(0), retweet_of=orig.item_id)       # duplicate of a member
        self.item(sid(1), e(1))
        self.item(sid(2), e(2), retweet_of='x:elsewhere')       # original not in the story: kept
        self.item(sid(3), None)                                 # no point: no vector
        got = story_vectors(self.db, self.vectors, [sid(1), sid(2), sid(3)], max_items=10)
        self.assertVec(got[sid(1)], unit((0, 1), (1, 1)))
        self.assertVec(got[sid(2)], e(2))
        self.assertNotIn(sid(3), got)
        capped = story_vectors(self.db, self.vectors, [sid(1)], max_items=1)
        self.assertVec(capped[sid(1)], e(1))                    # the newest items

    def test_story_vectors_hold_one_batch_of_item_vectors_at_a_time(self):
        class Vector(list):
            __hash__ = object.__hash__
        alive, most, requests = weakref.WeakSet(), [], []

        class Store:
            def item_vectors(self, ids):
                requests.append(len(ids))
                got = {i: Vector(e(int(i[2:]) % 3)) for i in ids}
                alive.update(got.values())
                most.append(len(alive))
                return got
        members = {sid(n): [Item(item_id=f'x:{100 * n + k}', kind='tweet', source_key='xlist:L1', published_at=T0,
                                 fetched_at=T0, text='t') for k in range(4)] for n in range(1, 8)}
        with mock.patch.object(assign_mod, '_ITEM_VECTORS_PER_QDRANT_REQUEST', 6):
            got = assign_mod._vectors_from_members(Store(), members, max_items=4)
        self.assertEqual(sorted(got), sorted(members))
        for story_id, items in members.items():
            self.assertVec(got[story_id], mean_vector([e(int(i.item_id[2:]) % 3) for i in items]))
        self.assertEqual(sum(requests), 28)
        self.assertLessEqual(max(requests), 6)
        self.assertLessEqual(max(most), 6 + 4)

    def test_story_batches_are_filled_up_to_the_limit(self):
        groups = {name: list(range(n)) for name, n in (('a', 2), ('b', 2), ('c', 2), ('d', 2), ('big', 5), ('e', 1))}
        self.assertEqual([list(batch) for batch in assign_mod._batches(groups, 4)],
                         [['a', 'b'], ['c', 'd'], ['big'], ['e']])

    def test_centroid_matches_rebuild(self):
        th = self.theme(1, e(0))
        self.story(1, unit((0, 1), (1, 0.5)), e(0), primary_theme_id=th)
        self.story(2, unit((0, 1), (2, 0.8)), primary_theme_id=th)
        old = self.story(3, e(3), minutes=-60 * 24 * 30, primary_theme_id=th)   # outside the window
        self.story(4, e(4), primary_theme_id=tid(2), secondary_theme_ids=[th])  # secondary only
        for s in (sid(1), sid(2), old, sid(4)):
            set_story_themes(self.db, self.vectors, s, self.get_story(s).primary_theme_id,
                             self.get_story(s).secondary_theme_ids, NOW)
        theme = self.get_theme(1)
        mine = theme_centroid(self.db, self.settings, self.vectors, theme)
        stories = {s.story_id: s for s in find(self.db, Story, {'primary_theme_id': th})}
        means = rebuild_vectors._story_means(self.vectors, th, stories)  # pylint: disable=protected-access
        theirs = rebuild_vectors.theme_vectors(
            theme, stories, means, DEFAULTS.embed.centroid_days,
            seed_weight=DEFAULTS.theme_assign.seed_weight, seed=self.vectors.theme_vector(th, 'seed'))[0]
        self.assertVec(mine, theirs)
        self.assertLess(cos(mine, e(3)), 0.01)

    def test_seeded_theme_keeps_centroid_without_stories(self):
        self.theme(1, e(0), seed=e(0))
        self.assertVec(theme_centroid(self.db, self.settings, self.vectors, self.get_theme(1)), e(0))
        refresh_theme(self.db, self.settings, self.vectors, tid(1), utcnow())
        self.assertVec(self.vectors.theme_vector(tid(1)), e(0))

    def test_refresh_reactivates_recent_dormant(self):
        th = self.theme(1, e(0), status='dormant', stage='dormant',
                        last_active=NOW - timedelta(days=5))
        self.story(1, e(1), primary_theme_id=th)
        now = utcnow()
        self.assertTrue(refresh_theme(self.db, self.settings, self.vectors, th, now))
        got = self.get_theme(1)
        # stage belongs to WP5.3: reactivation leaves it alone
        self.assertEqual((got.status, got.stage, got.reactivated_at), ('active', 'dormant', now))
        self.assertEqual(got.last_active, self.get_story(1).last_seen)
        self.assertEqual([ev.op for ev in got.lineage], ['reactivate'])
        self.assertEqual(self.theme_payload(1)['status'], 'active')
        self.assertVec(self.vectors.theme_vector(th), anchored(e(0), e(1)))   # one step to its story
        self.assertVec(self.vectors.theme_vector(th, 'seed'), e(0))      # seed never moves
        self.assertFalse(refresh_theme(self.db, self.settings, self.vectors, th, utcnow()))
        self.assertEqual(len(self.get_theme(1).lineage), 1)

    def test_refresh_does_not_revive_on_old_story(self):
        th = self.theme(1, e(0), status='dormant', last_active=NOW - timedelta(days=10))
        self.story(1, e(0), minutes=-60 * 24 * 8, primary_theme_id=th)
        self.assertFalse(refresh_theme(self.db, self.settings, self.vectors, th, utcnow()))
        got = self.get_theme(1)
        self.assertEqual(got.status, 'dormant')
        self.assertEqual(got.last_active, self.get_story(1).last_seen)  # moved forward, still old

    def test_refresh_ignores_merged_and_missing(self):
        self.theme(2, e(1))
        self.theme(1, e(0), status='merged', merged_into=tid(2))
        self.assertFalse(refresh_theme(self.db, self.settings, self.vectors, tid(1), utcnow()))
        self.assertFalse(refresh_theme(self.db, self.settings, self.vectors, tid(9), utcnow()))

    def test_set_story_themes_writes_payload_then_story(self):
        self.story(1, e(0), e(1))
        set_story_themes(self.db, self.vectors, sid(1), tid(1), [tid(2)], NOW)
        self.assertEqual(set(map(tuple, self.payload_themes().values())), {(tid(1), tid(2))})
        got = self.get_story(1)
        self.assertEqual((got.primary_theme_id, got.secondary_theme_ids, got.assigned_at),
                         (tid(1), [tid(2)], NOW))
        set_story_themes(self.db, self.vectors, sid(1), None, [], NOW)
        self.assertEqual(set(map(tuple, self.payload_themes().values())), {()})
        with self.assertRaises(ValueError):
            set_story_themes(self.db, self.vectors, sid(1), None, [tid(2)], NOW)


class RoundBase(ThemeDbTest):

    def run_round(self, client=None, s=None):
        return run_assign_round(self.db, s or self.settings, self.vectors, client)

    def cursor(self):
        state = get(self.db, StageState, name=CURSOR)
        return state.watermark if state else None


class AssignRoundTest(RoundBase):

    def test_primary_above_threshold(self):
        a = self.theme(1, e(0))
        self.theme(2, e(1))
        vec = at_cos(0, 5, 0.9)
        self.story(1, vec, vec)
        res = self.run_round()
        self.assertTrue(res.ok, res.errors)
        self.assertEqual((res.assigned, res.pooled, res.saved), ([sid(1)], [], 1))
        got = self.get_story(1)
        self.assertEqual((got.primary_theme_id, got.secondary_theme_ids), (a, []))
        self.assertIsNotNone(got.assigned_at)
        self.assertEqual(set(map(tuple, self.payload_themes().values())), {(a,)})
        self.assertEqual(self.get_theme(1).last_active, got.last_seen)
        self.assertEqual(self.theme_payload(1)['last_active'],
                         got.last_seen.isoformat(timespec='microseconds') + 'Z')
        self.assertVec(self.vectors.theme_vector(a), anchored(e(0), vec))  # seed-anchored step
        self.assertEqual(res.themes, [a])
        self.assertIsNotNone(self.cursor())

    def test_secondary_themes(self):
        a, b = self.theme(1, e(0)), self.theme(2, e(1))
        self.theme(3, e(2))
        self.theme(4, e(3))
        vec = unit((0, 0.65), (1, 0.55), (2, 0.52), (5, 0.068))      # 0.65 / 0.55 / 0.52 / 0
        self.story(1, vec)
        self.run_round(s=settings(secondary_threshold=0.5, max_secondary=1))
        got = self.get_story(1)
        self.assertEqual((got.primary_theme_id, got.secondary_theme_ids), (a, [b]))
        self.assertEqual(self.get_theme(2).last_active, got.last_seen)   # secondary counts as active
        self.assertVec(self.vectors.theme_vector(b), e(1))               # centroid: primary stories only

    def test_below_band_goes_to_pool(self):
        self.theme(1, e(0))
        self.story(1, at_cos(0, 5, 0.3))
        llm = judge_llm(('S1', tid(1)))
        res = self.run_round(llm)
        got = self.get_story(1)
        self.assertEqual((got.primary_theme_id, got.secondary_theme_ids), (None, []))
        self.assertIsNotNone(got.assigned_at)
        self.assertEqual((res.pooled, res.judged, llm.calls), ([sid(1)], 0, 0))

    def test_new_story_reactivates_dormant_theme(self):
        th = self.theme(1, e(0), status='dormant', stage='dormant', last_active=NOW - timedelta(days=5))
        self.story(1, at_cos(0, 5, 0.9))
        res = self.run_round()
        self.assertEqual((res.assigned, res.reactivated), ([sid(1)], [th]))
        self.assertEqual((self.get_theme(1).status, self.theme_payload(1)['status']), ('active', 'active'))

    def test_replay_clock(self):
        # a replay of old days passes its own clock: the old story is recent at that time
        th = self.theme(1, e(0), status='dormant', last_active=NOW - timedelta(days=12))
        self.story(1, e(0), minutes=-60 * 24 * 10)
        then = self.get_story(1).last_seen + timedelta(hours=1)
        res = run_assign_round(self.db, self.settings, self.vectors, None, now=then)
        self.assertEqual((res.assigned, res.reactivated), ([sid(1)], [th]))
        self.assertEqual((self.get_story(1).assigned_at, self.get_theme(1).reactivated_at), (then, then))

    def test_borderline_story_does_not_drag_the_centroid(self):
        # spec §9.3 "small step": the centroid stays anchored to the seed, so one borderline story
        # (0.6 to the seed) does not pull in a story at 0.36 to the seed (0.96 to that story)
        th = self.theme(1, e(0))
        self.story(1, at_cos(0, 1, 0.6))
        self.assertEqual(self.run_round().assigned, [sid(1)])
        self.story(2, unit((0, 0.36), (1, 0.93)))
        res = self.run_round()
        self.assertEqual(res.pooled, [sid(2)])
        self.assertGreater(cos(self.vectors.theme_vector(th), e(0)), 0.95)

    def test_merged_story_ignored(self):
        self.theme(1, e(0))
        self.story(1, e(0))
        self.story(2, e(0), merged_into=sid(1), item_count=0, author_count=0)
        res = self.run_round()
        self.assertEqual(res.assigned, [sid(1)])
        self.assertIsNone(self.get_story(2).assigned_at)

    def test_hit_on_merged_theme_follows_survivor(self):
        survivor = self.theme(2, e(1))
        self.theme(1, e(0), status='merged', merged_into=survivor)
        # the merged theme's point still says active (stale payload): followed to the survivor
        self.vectors.update_theme(tid(1), status='active')
        self.story(1, at_cos(0, 5, 0.9))
        self.run_round()
        self.assertEqual(self.get_story(1).primary_theme_id, survivor)
        self.assertEqual(self.get_theme(1).status, 'merged')

    def test_point_without_mongo_theme_ignored(self):
        self.vectors.upsert_theme(tid(7), centroid=e(0), seed=e(0), status='active', last_active=T0)
        self.story(1, e(0))
        res = self.run_round()
        self.assertTrue(res.ok, res.errors)
        self.assertEqual(res.pooled, [sid(1)])

    def test_second_round_is_a_noop(self):
        self.theme(1, e(0))
        self.story(1, e(0))
        self.story(2, e(5))
        first = self.run_round()
        self.assertEqual((len(first.assigned), len(first.pooled)), (1, 1))
        before = {s.story_id: s.assigned_at for s in find(self.db, Story, {})}
        again = self.run_round()
        self.assertTrue(again.ok)
        self.assertEqual((again.assigned, again.pooled, again.saved), ([], [], 0))
        self.assertEqual({s.story_id: s.assigned_at for s in find(self.db, Story, {})}, before)

    def test_touched_story_is_reassigned(self):
        self.theme(1, e(0))
        self.theme(2, e(1))
        self.story(1, e(1))
        self.story(2, e(5))
        self.run_round()
        self.assertEqual(self.get_story(1).primary_theme_id, tid(2))
        # two new members pull story 1 towards theme 1; story 2 is untouched
        self.item(sid(1), e(0), minutes=5)
        self.item(sid(1), e(0), minutes=6)
        res = self.run_round()
        self.assertEqual(res.assigned, [sid(1)])
        self.assertEqual(self.get_story(1).primary_theme_id, tid(1))
        self.assertEqual(sorted(res.themes), [tid(1), tid(2)])          # old theme refreshed too
        self.assertEqual(set(map(tuple, self.payload_themes().values())) - {()}, {(tid(1),)})

    def test_touch_found_through_a_merged_story(self):
        self.theme(1, e(0))
        self.story(1, e(0))
        self.run_round()
        self.story(2, e(0), merged_into=sid(1), item_count=0, author_count=0)  # item clustered later
        res = self.run_round()
        self.assertEqual(res.assigned, [sid(1)])

    def test_sticky_primary(self):
        self.theme(1, e(0))
        self.theme(2, e(1))
        self.story(1, unit((0, 0.80), (1, 0.79)), primary_theme_id=tid(2))
        self.story(2, unit((0, 0.80), (1, 0.70)), primary_theme_id=tid(2))
        self.run_round()
        self.assertEqual(self.get_story(1).primary_theme_id, tid(2))      # within keep_margin
        self.assertEqual(self.get_story(1).secondary_theme_ids, [tid(1)])
        self.assertEqual(self.get_story(2).primary_theme_id, tid(1))      # beyond the margin

    def test_story_without_vectors_pool_and_note(self):
        self.theme(1, e(0))
        self.story(1)                                    # member without a point
        res = self.run_round()
        self.assertEqual((res.pooled, res.skipped), ([sid(1)], [NO_VECTOR_NOTE]))
        self.assertIsNotNone(self.get_story(1).assigned_at)

    def test_rebuild_lease_skips(self):
        self.theme(1, e(0))
        self.story(1, e(0))
        claim_rebuild_lease(self.db, self.settings)
        res = self.run_round()
        self.assertEqual((res.ok, res.saved, res.skipped), (True, 0, [REBUILD_NOTE]))
        self.assertIsNone(self.get_story(1).assigned_at)

    def test_crash_before_theme_refresh_is_repaired(self):
        self.theme(1, e(0))
        vec = at_cos(0, 5, 0.9)
        self.story(1, vec)
        with mock.patch.object(assign_mod, 'refresh_theme', side_effect=RuntimeError('boom')):
            res = self.run_round()
        self.assertFalse(res.ok)
        self.assertEqual(self.get_story(1).primary_theme_id, tid(1))
        self.assertIsNotNone(self.cursor())          # the story was written: the refresh is owed instead
        self.assertVec(self.vectors.theme_vector(tid(1)), e(0))         # not refreshed yet
        res = self.run_round()
        self.assertTrue(res.ok, res.errors)
        self.assertEqual((res.assigned, res.themes), ([], [tid(1)]))
        self.assertVec(self.vectors.theme_vector(tid(1)), anchored(e(0), vec))
        self.assertEqual(self.get_theme(1).last_active, self.get_story(1).last_seen)

    def test_crash_after_a_move_refreshes_old_and_new_theme(self):
        self.theme(1, e(0))
        self.theme(2, e(1))
        self.story(1, e(1))
        self.run_round()
        self.assertEqual(self.get_story(1).primary_theme_id, tid(2))
        for minutes in (5, 6, 7, 8):
            self.item(sid(1), e(0), minutes=minutes)          # the story moves to theme 1
        with mock.patch.object(assign_mod, 'refresh_theme', side_effect=RuntimeError('boom')):
            self.assertFalse(self.run_round().ok)
        self.assertEqual(self.get_story(1).primary_theme_id, tid(1))
        res = self.run_round()
        self.assertTrue(res.ok, res.errors)
        self.assertEqual(sorted(res.themes), [tid(1), tid(2)])    # the theme it left too
        self.assertEqual(self.run_round().themes, [])

    def test_failed_story_write_does_not_stop_the_others(self):
        self.theme(1, e(0))
        self.story(1, e(0))
        self.story(2, e(0))
        real = assign_mod.set_story_themes

        def flaky(db, vectors, story_id, *args, **kw):
            if story_id == sid(1):
                raise RuntimeError('boom')
            return real(db, vectors, story_id, *args, **kw)
        with mock.patch.object(assign_mod, 'set_story_themes', side_effect=flaky):
            res = self.run_round()
        self.assertFalse(res.ok)
        self.assertEqual(res.assigned, [sid(2)])
        self.assertEqual(self.run_round().assigned, [sid(1)])

    def test_touched_scan_is_paged(self):
        self.theme(1, e(0))
        self.story(1, e(0))
        self.story(2, e(0))
        self.run_round()
        first = self.cursor()
        self.item(sid(1), e(0), minutes=5)
        self.item(sid(2), e(0), minutes=5)
        s = settings(touched_scan_limit=1)
        res = self.run_round(s=s)
        self.assertEqual(res.assigned, [sid(1)])
        self.assertGreater(self.cursor(), first)
        self.assertEqual(self.run_round(s=s).assigned, [sid(2)])
        self.assertEqual(self.run_round(s=s).assigned, [])

    def test_cap_keeps_cursor(self):
        self.theme(1, e(0))
        self.story(1, e(0))
        self.story(2, e(0))
        self.run_round()
        first = self.cursor()
        self.item(sid(1), e(0), minutes=5)
        self.item(sid(2), e(0), minutes=5)
        capped = settings(max_per_round=1)
        res = self.run_round(s=capped)
        self.assertEqual(len(res.assigned), 1)
        self.assertEqual(self.cursor(), first)                           # one touched story left
        res = self.run_round(s=capped)
        self.assertEqual(len(res.assigned), 1)
        self.assertGreater(self.cursor(), first)
        self.assertEqual(self.run_round(s=capped).assigned, [])

    def test_touched_stories_do_not_starve_new_ones(self):
        self.theme(1, e(0))
        self.story(1, e(0))
        self.story(2, e(0))
        s = settings(max_per_round=2)
        self.run_round(s=s)
        for n in range(3):
            self.item(sid(1), e(0), minutes=10 + n)           # both touched every round
            self.item(sid(2), e(0), minutes=10 + n)
            self.story(10 + n, e(0), minutes=n)                # and one new story
            res = self.run_round(s=s)
            self.assertIn(sid(10 + n), res.assigned)
        self.assertTrue(self.run_round(s=settings(max_per_round=5)).assigned)   # the touched backlog

    def test_time_budget_stops_the_round_and_the_next_round_continues(self):
        """Theme rounds share the single process worker with breaking: they stop at their
        wall-clock budget (after at least one story) and the rest waits for the next round."""
        self.theme(1, e(0))
        self.theme(2, e(1))
        for n, vec in ((1, e(0)), (2, e(0)), (3, e(1))):
            self.story(n, vec, minutes=n)
        res = run_assign_round(self.db, self.settings, self.vectors, None, clock=JumpClock())
        self.assertTrue(res.ok, res.errors)
        self.assertEqual((res.assigned, res.skipped), ([sid(1)], [BUDGET_NOTE]))
        self.assertEqual(len(res.themes), 1)
        res = self.run_round()
        self.assertEqual(sorted(res.assigned), [sid(2), sid(3)])
        self.assertEqual(sorted(res.themes), [tid(1), tid(2)])

    def test_pending_backlog_does_not_hold_cursor(self):
        self.theme(1, e(0))
        for n in range(3):
            self.story(n, e(0))
        res = self.run_round(s=settings(max_per_round=2))
        self.assertEqual(len(res.assigned), 2)
        self.assertIsNotNone(self.cursor())


class RoundMemoryTest(ThemeDbTest):
    def test_memory_lives_in_the_state_data_field(self):
        memory = assign_mod._Memory()          # pylint: disable=protected-access
        memory.refresh.add(tid(1))
        memory.remember(sid(1), [tid(1), tid(2)], tid(1))
        memory.save(self.db, NOW, keep=10)
        row = get(self.db, StageState, name=assign_mod.MEMORY)
        self.assertEqual(row.last_error, '')                   # not an error, never alerted on
        self.assertEqual(row.data['refresh'], [tid(1)])
        again = assign_mod._Memory.load(self.db)  # pylint: disable=protected-access
        self.assertEqual((again.refresh, again.judged[sid(1)]['v']), ({tid(1)}, tid(1)))


class JudgeTest(RoundBase):

    def setUp(self):
        super().setUp()
        self.a = self.theme(1, e(0))
        self.b = self.theme(2, e(1))
        self.band = unit((0, 0.5), (1, 0.49), (5, 0.71))          # 0.5 / 0.49: band for both

    def test_schema_is_strict(self):
        schema = ThemeJudgeOut.model_json_schema()
        self.assertEqual(schema['additionalProperties'], False)
        verdict = schema['$defs']['JudgeVerdict']
        self.assertEqual(set(verdict['required']), {'story', 'theme_id', 'reason'})

    def test_band_judged_by_llm(self):
        self.story(1, self.band, title_zh='减肥药新数据')
        llm = judge_llm(('S1', self.b))
        res = self.run_round(llm)
        self.assertTrue(res.ok, res.errors)
        self.assertEqual((res.assigned, res.judged, llm.calls), ([sid(1)], 1, 1))
        self.assertEqual(self.get_story(1).primary_theme_id, self.b)
        prompt = llm.requests[0][1]
        for text in ('[S1]', '减肥药新数据', 'tweet 1', 'Theme 1', '主题2', 'description 1', 'kw2',
                     self.a, self.b):
            self.assertIn(text, prompt)

    def test_verdict_outside_candidates_goes_to_pool(self):
        self.theme(3, e(2))
        self.story(1, self.band)
        self.story(2, self.band)
        res = self.run_round(judge_llm(('S1', tid(3)), ('S9', self.a)))   # S2 gets no verdict
        self.assertEqual(sorted(res.pooled), [sid(1), sid(2)])
        self.assertEqual(self.get_story(1).primary_theme_id, None)
        self.assertIsNotNone(self.get_story(2).assigned_at)

    def test_llm_unavailable_degrades(self):
        for client in (None, judge_llm(('S1', self.a), available=False)):
            with self.subTest(client=client):
                self.db.intel_story.delete_many({})
                self.story(1, self.band)
                res = self.run_round(client)
                self.assertTrue(res.ok)
                self.assertEqual((res.pooled, res.judged, res.skipped),
                                 ([sid(1)], 0, [JUDGE_DOWN_NOTE]))
                self.assertIsNotNone(self.get_story(1).assigned_at)

    def test_llm_failure_degrades(self):
        for kw in ({'rate_limit_after': 0}, {'over_budget': ['theme_assign']},
                   {'refuse': ['theme_assign']}):
            with self.subTest(**kw):
                self.db.intel_story.delete_many({})
                self.story(1, self.band)
                self.story(2, self.band)
                llm = judge_llm(('S1', self.a), ('S2', self.a), **kw)
                res = self.run_round(llm, settings(judge_max_stories=1, judge_calls_per_round=2))
                self.assertTrue(res.ok)
                self.assertEqual(sorted(res.pooled), [sid(1), sid(2)])
                self.assertEqual(res.skipped, [JUDGE_DOWN_NOTE])
                self.assertLessEqual(len(llm.requests), 1)                # no second call

    def test_band_beyond_budget_is_deferred(self):
        self.story(1, self.band)
        self.story(2, self.band)
        llm = judge_llm(('S1', self.a))
        s = settings(judge_max_stories=1, judge_calls_per_round=1)
        res = self.run_round(llm, s)
        self.assertEqual((res.assigned, res.deferred), ([sid(1)], [sid(2)]))
        self.assertIsNone(self.get_story(2).assigned_at)
        self.assertEqual(self.run_round(llm, s).assigned, [])      # sits out one window
        self.assertEqual(self.run_round(llm, s).assigned, [sid(2)])

    def test_band_keeps_current_primary_without_a_call(self):
        self.story(1, e(0))
        llm = judge_llm(('S1', self.b))
        self.run_round(llm)
        self.assertEqual(self.get_story(1).primary_theme_id, self.a)
        for minutes in (5, 6, 7):                              # cosine to A falls into the band (0.55)
            self.item(sid(1), at_cos(0, 5, 0.3), minutes=minutes)
        res = self.run_round(llm)
        self.assertEqual((res.assigned, llm.calls), ([sid(1)], 0))
        self.assertEqual(self.get_story(1).primary_theme_id, self.a)

    def test_outage_keeps_the_existing_assignment(self):
        for client in (None, judge_llm(('S1', None), rate_limit_after=0),
                       judge_llm(('S1', None), over_budget=['theme_assign'])):
            with self.subTest(client=client):
                self.db.intel_story.delete_many({})
                self.db.intel_item.delete_many({})
                self.story(1, e(0), secondary_theme_ids=[])
                self.run_round(client)
                self.assertEqual(self.get_story(1).primary_theme_id, self.a)
                v = unit((1, 0.5), (5, 0.866))
                for minutes in (5, 6, 7, 8):                   # now only B is near, in the band
                    self.item(sid(1), v, minutes=minutes)
                res = self.run_round(client)
                self.assertTrue(res.ok, res.errors)
                self.assertEqual((res.assigned, res.pooled), ([sid(1)], []))
                self.assertEqual(self.get_story(1).primary_theme_id, self.a)    # not un-assigned
                self.assertEqual(res.skipped, [JUDGE_DOWN_NOTE])

    def test_touches_with_unchanged_candidates_are_not_rejudged(self):
        self.story(1, self.band)
        llm = judge_llm()                                       # declines every story
        self.assertEqual(self.run_round(llm).pooled, [sid(1)])
        self.assertEqual(llm.calls, 1)
        for n in range(3):
            self.item(sid(1), self.band, minutes=5 + n)
            res = self.run_round(llm)
            self.assertEqual(res.pooled, [sid(1)])
        self.assertEqual(llm.calls, 1)
        self.theme(3, unit((5, 0.7), (2, 0.714)))               # a new band candidate: judged again
        self.item(sid(1), self.band, minutes=20)
        self.run_round(llm)
        self.assertEqual(llm.calls, 2)

    def test_band_backlog_does_not_block_a_clear_story(self):
        # a band backlog (6) larger than the window (3) and a judge draining 1 a round: stories deferred
        # last round leave the window, so a newer clear story gets in by the second round
        s = settings(max_per_round=3, judge_max_stories=1, judge_calls_per_round=1)
        llm = judge_llm()
        for n in range(6):
            self.story(100 + n, self.band, minutes=n)
        self.run_round(llm, s)
        self.story(1, e(0), minutes=50)                         # clear for theme 1, newest
        rounds = 0
        while sid(1) not in self.run_round(llm, s).assigned and rounds < 5:
            rounds += 1
        self.assertLessEqual(rounds, 1)
        self.assertEqual(self.get_story(1).primary_theme_id, self.a)

    def test_deferral_is_bounded(self):
        for n in (1, 2, 3):
            self.story(n, self.band, minutes=n)
        s = settings(judge_max_stories=1, judge_calls_per_round=1, judge_max_defers=1)
        llm = judge_llm()
        res = self.run_round(llm, s)
        self.assertEqual((res.pooled, res.deferred), ([sid(1)], [sid(2), sid(3)]))
        res = self.run_round(llm, s)                         # deferred last round: out of the window
        self.assertEqual((res.pooled, res.deferred), ([], []))
        res = self.run_round(llm, s)
        self.assertEqual((sorted(res.pooled), res.deferred), ([sid(2), sid(3)], []))
        self.assertEqual(llm.calls, 2)                       # story 3 pooled without a call

    def test_judge_off_pools_the_band(self):
        self.story(1, self.band)
        llm = judge_llm(('S1', self.a))
        res = self.run_round(llm, settings(judge_calls_per_round=0))
        self.assertEqual((res.pooled, llm.calls, res.skipped), ([sid(1)], 0, []))


if __name__ == '__main__':
    unittest.main()
