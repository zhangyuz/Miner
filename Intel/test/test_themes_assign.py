import unittest
from datetime import timedelta
from unittest import mock

from intel.config import DEFAULTS
from intel.contracts import StageState, Story, utcnow
from intel.llm.fake import FakeLLM
from intel.process.embed import claim_rebuild_lease
from intel.store import find, get
from intel.store import rebuild_vectors
from intel.themes import assign as assign_mod
from intel.themes.assign import (BUDGET_NOTE, CURSOR, JUDGE_DOWN_NOTE, NO_VECTOR_NOTE, REBUILD_NOTE,
                                 refresh_theme, run_assign_round,
                                 set_story_themes, theme_centroid)

from _themes_testkit import (NOW, T0, JumpClock, ThemeDbTest, anchored, at_cos, cos, e, settings,
                             sid, tid, unit)


class ThemeAssignCfgTest(unittest.TestCase):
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
    out = {'verdicts': [{'story': label, 'theme_id': theme, 'reason': 'r'} for label, theme in verdicts]}
    return FakeLLM({'generate': {'theme_assign': [{'match': '', 'output': out}]}}, **kw)


class HelpersTest(ThemeDbTest):
    def test_story_batches_are_filled_up_to_the_limit(self):
        groups = {name: list(range(n)) for name, n in (('a', 2), ('b', 2), ('c', 2), ('d', 2), ('big', 5), ('e', 1))}
        self.assertEqual([list(batch) for batch in assign_mod._batches(groups, 4)],
                         [['a', 'b'], ['c', 'd'], ['big'], ['e']])

    def test_centroid_matches_rebuild(self):
        th = self.theme(1, e(0))
        self.story(1, unit((0, 1), (1, 0.5)), e(0), primary_theme_id=th)
        self.story(2, unit((0, 1), (2, 0.8)), primary_theme_id=th)
        old = self.story(3, e(3), minutes=-60 * 24 * 30, primary_theme_id=th)
        self.story(4, e(4), primary_theme_id=tid(2), secondary_theme_ids=[th])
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

    def test_refresh_does_not_revive_on_old_story(self):
        th = self.theme(1, e(0), status='dormant', last_active=NOW - timedelta(days=10))
        self.story(1, e(0), minutes=-60 * 24 * 8, primary_theme_id=th)
        self.assertFalse(refresh_theme(self.db, self.settings, self.vectors, th, utcnow()))
        got = self.get_theme(1)
        self.assertEqual(got.status, 'dormant')
        self.assertEqual(got.last_active, self.get_story(1).last_seen)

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
        self.assertVec(self.vectors.theme_vector(a), anchored(e(0), vec))
        self.assertEqual(res.themes, [a])
        self.assertIsNotNone(self.cursor())

    def test_secondary_themes(self):
        a, b = self.theme(1, e(0)), self.theme(2, e(1))
        self.theme(3, e(2))
        self.theme(4, e(3))
        vec = unit((0, 0.65), (1, 0.55), (2, 0.52), (5, 0.068))
        self.story(1, vec)
        self.run_round(s=settings(secondary_threshold=0.5, max_secondary=1))
        got = self.get_story(1)
        self.assertEqual((got.primary_theme_id, got.secondary_theme_ids), (a, [b]))
        self.assertEqual(self.get_theme(2).last_active, got.last_seen)
        self.assertVec(self.vectors.theme_vector(b), e(1))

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

    def test_borderline_story_does_not_drag_the_centroid(self):
        th = self.theme(1, e(0))
        self.story(1, at_cos(0, 1, 0.6))
        self.assertEqual(self.run_round().assigned, [sid(1)])
        self.story(2, unit((0, 0.36), (1, 0.93)))
        res = self.run_round()
        self.assertEqual(res.pooled, [sid(2)])
        self.assertGreater(cos(self.vectors.theme_vector(th), e(0)), 0.95)

    def test_hit_on_merged_theme_follows_survivor(self):
        survivor = self.theme(2, e(1))
        self.theme(1, e(0), status='merged', merged_into=survivor)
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

    def test_touch_found_through_a_merged_story(self):
        self.theme(1, e(0))
        self.story(1, e(0))
        self.run_round()
        self.story(2, e(0), merged_into=sid(1), item_count=0, author_count=0)
        res = self.run_round()
        self.assertEqual(res.assigned, [sid(1)])

    def test_sticky_primary(self):
        self.theme(1, e(0))
        self.theme(2, e(1))
        self.story(1, unit((0, 0.80), (1, 0.79)), primary_theme_id=tid(2))
        self.story(2, unit((0, 0.80), (1, 0.70)), primary_theme_id=tid(2))
        self.run_round()
        self.assertEqual(self.get_story(1).primary_theme_id, tid(2))
        self.assertEqual(self.get_story(1).secondary_theme_ids, [tid(1)])
        self.assertEqual(self.get_story(2).primary_theme_id, tid(1))

    def test_story_without_vectors_pool_and_note(self):
        self.theme(1, e(0))
        self.story(1)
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
        self.assertIsNotNone(self.cursor())
        self.assertVec(self.vectors.theme_vector(tid(1)), e(0))
        res = self.run_round()
        self.assertTrue(res.ok, res.errors)
        self.assertEqual((res.assigned, res.themes), ([], [tid(1)]))
        self.assertVec(self.vectors.theme_vector(tid(1)), anchored(e(0), vec))
        self.assertEqual(self.get_theme(1).last_active, self.get_story(1).last_seen)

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

    def test_time_budget_stops_the_round_and_the_next_round_continues(self):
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


class JudgeTest(RoundBase):
    def setUp(self):
        super().setUp()
        self.a = self.theme(1, e(0))
        self.b = self.theme(2, e(1))
        self.band = unit((0, 0.5), (1, 0.49), (5, 0.71))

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
        res = self.run_round(judge_llm(('S1', tid(3)), ('S9', self.a)))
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
                self.assertLessEqual(len(llm.requests), 1)

    def test_band_keeps_current_primary_without_a_call(self):
        self.story(1, e(0))
        llm = judge_llm(('S1', self.b))
        self.run_round(llm)
        self.assertEqual(self.get_story(1).primary_theme_id, self.a)
        for minutes in (5, 6, 7):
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
                for minutes in (5, 6, 7, 8):
                    self.item(sid(1), v, minutes=minutes)
                res = self.run_round(client)
                self.assertTrue(res.ok, res.errors)
                self.assertEqual((res.assigned, res.pooled), ([sid(1)], []))
                self.assertEqual(self.get_story(1).primary_theme_id, self.a)
                self.assertEqual(res.skipped, [JUDGE_DOWN_NOTE])

    def test_touches_with_unchanged_candidates_are_not_rejudged(self):
        self.story(1, self.band)
        llm = judge_llm()
        self.assertEqual(self.run_round(llm).pooled, [sid(1)])
        self.assertEqual(llm.calls, 1)
        for n in range(3):
            self.item(sid(1), self.band, minutes=5 + n)
            res = self.run_round(llm)
            self.assertEqual(res.pooled, [sid(1)])
        self.assertEqual(llm.calls, 1)
        self.theme(3, unit((5, 0.7), (2, 0.714)))
        self.item(sid(1), self.band, minutes=20)
        self.run_round(llm)
        self.assertEqual(llm.calls, 2)

    def test_deferral_is_bounded(self):
        for n in (1, 2, 3):
            self.story(n, self.band, minutes=n)
        s = settings(judge_max_stories=1, judge_calls_per_round=1, judge_max_defers=1)
        llm = judge_llm()
        res = self.run_round(llm, s)
        self.assertEqual((res.pooled, res.deferred), ([sid(1)], [sid(2), sid(3)]))
        res = self.run_round(llm, s)
        self.assertEqual((res.pooled, res.deferred), ([], []))
        res = self.run_round(llm, s)
        self.assertEqual((sorted(res.pooled), res.deferred), ([sid(2), sid(3)], []))
        self.assertEqual(llm.calls, 2)

    def test_judge_off_pools_the_band(self):
        self.story(1, self.band)
        llm = judge_llm(('S1', self.a))
        res = self.run_round(llm, settings(judge_calls_per_round=0))
        self.assertEqual((res.pooled, llm.calls, res.skipped), ([sid(1)], 0, []))


if __name__ == '__main__':
    unittest.main()
