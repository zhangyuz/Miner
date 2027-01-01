from datetime import timedelta
from unittest import mock

from intel.config import DEFAULTS
from intel.process.embed import claim_rebuild_lease
from intel.themes import assign as assign_mod
from intel.themes.assign import JUDGE_WAIT, NO_VECTOR_NOTE, NOT_JUDGED_NOTE, REBUILD_NOTE, run_assign_round

from _fake_llm import FakeLLM
from _index_kit import NOW, T0, IndexTestCase, at_cos, e, sid, tid, vec


def judge(*verdicts, **kw):
    out = {'verdicts': [{'story': label, 'theme_id': theme, 'reason': 'r'} for label, theme in verdicts]}
    return FakeLLM({'generate': {'theme_assign': [{'match': '', 'output': out}]}}, **kw)


class AssignTestCase(IndexTestCase):
    def run_round(self, client=None, now=NOW):
        return run_assign_round(self.db, DEFAULTS, self.vectors, client or FakeLLM(available=False), now)

    def themes_of(self, n):
        story = self.get_story(n)
        return story.primary_theme_id, story.secondary_theme_ids


class AssignTest(AssignTestCase):
    def test_a_near_story_joins_its_theme_and_moves_the_centroid(self):
        self.theme(1, e(0), last_active=T0 - timedelta(hours=1))
        self.theme(2, e(1))
        self.story(1, at_cos(0, 5, 0.9))
        result = self.run_round()
        self.assertEqual((result.assigned, result.pooled, self.themes_of(1)), ([sid(1)], [], (tid(1), [])))
        self.assertEqual(self.get_story(1).assigned_at, NOW)
        self.assertEqual(self.get_theme(1).last_active, T0)
        self.assert_vector(self.vectors.theme_vector(tid(1)), vec((0, 3.9), (5, (1 - 0.81) ** 0.5)))
        self.assertEqual(self.run_round().saved, 0)

    def test_other_near_themes_are_secondary(self):
        for n, cosine in enumerate((0.7, 0.9, 0.8, 0.85), 1):
            self.theme(n, at_cos(0, n, cosine))
        self.story(1, e(0))
        self.run_round()
        self.assertEqual(self.themes_of(1), (tid(2), [tid(4), tid(3)]))

    def test_a_far_story_waits_in_the_pool_without_asking_the_model(self):
        self.theme(1, e(0))
        self.story(1, at_cos(0, 5, 0.3))
        client = judge(('S1', tid(1)))
        self.assertEqual((self.run_round(client).pooled, client.calls), ([sid(1)], 0))
        self.assertEqual((self.themes_of(1), self.get_story(1).assigned_at), ((None, []), NOW))

    def test_a_new_story_wakes_a_dormant_theme(self):
        self.theme(1, e(0), status='dormant', last_active=T0 - timedelta(days=5))
        self.story(1, e(0))
        self.run_round()
        self.assertEqual(self.get_theme(1).status, 'active')
        self.assertEqual(self.payload(self.vectors.themes, 'theme_id')[tid(1)]['status'], 'active')

    def test_a_hit_on_a_merged_theme_goes_to_the_survivor_and_an_orphan_point_is_ignored(self):
        self.theme(2, e(1))
        self.theme(1, e(0), status='merged', merged_into=tid(2))
        for n, axis in ((1, 0), (7, 3)):
            self.vectors.upsert_theme(tid(n), centroid=e(axis), seed=e(axis), status='active')
        self.story(1, e(0))
        self.story(2, e(3))
        self.run_round()
        self.assertEqual((self.themes_of(1), self.themes_of(2)), ((tid(2), []), (None, [])))

    def test_a_story_leaves_its_theme_only_for_a_clearly_nearer_one(self):
        self.theme(1, e(0))
        self.theme(2, e(1))
        for n, own in ((1, 0.79), (2, 0.70)):
            self.story(n, vec((0, 0.80), (1, own)))
            self.set_story(n, primary_theme_id=tid(2))
        self.run_round()
        self.assertEqual((self.themes_of(1), self.themes_of(2)), ((tid(2), [tid(1)]), (tid(1), [tid(2)])))

    def test_a_story_without_vectors_keeps_what_it_has(self):
        self.theme(1, e(0))
        self.story(1)
        self.story(2)
        self.set_story(2, primary_theme_id=tid(1))
        result = self.run_round()
        self.assertEqual((result.skipped, result.pooled, result.assigned), ([NO_VECTOR_NOTE], [sid(1)], [sid(2)]))

    def test_nothing_is_assigned_during_a_vector_rebuild(self):
        self.theme(1, e(0))
        self.story(1, e(0))
        claim_rebuild_lease(self.db)
        self.assertEqual((self.run_round().skipped, self.get_story(1).assigned_at), ([REBUILD_NOTE], None))


class JudgeTest(AssignTestCase):
    def setUp(self):
        super().setUp()
        self.theme(1, e(0))
        self.theme(2, e(1))
        self.band = vec((0, 0.5), (1, 0.49), (5, 0.71))

    def test_the_model_decides_an_ambiguous_story(self):
        self.story(1, self.band)
        self.set_story(1, title_zh='减肥药新数据')
        client = judge(('S1', tid(2)))
        self.run_round(client)
        self.assertEqual(self.themes_of(1), (tid(2), []))
        prompt = client.requests[0][1]
        for text in ('[S1]', '减肥药新数据', 'text 1', 'Theme 1', '主题2', 'description 1', 'kw2', tid(1), tid(2)):
            self.assertIn(text, prompt)

    def test_only_a_candidate_of_the_story_is_accepted(self):
        self.theme(3, e(2))
        self.story(1, self.band)
        self.story(2, self.band)
        self.assertEqual(self.run_round(judge(('S1', tid(3)), ('S9', tid(1)))).pooled, [sid(1), sid(2)])

    def test_without_the_model_an_ambiguous_story_keeps_its_theme_and_waits_a_day(self):
        self.theme(3, e(2))
        self.story(1, self.band)
        self.story(2, self.band)
        self.set_story(2, primary_theme_id=tid(3))
        for outcome, client in (('unavailable', judge(available=False)), ('rate_limited', judge(rate_limit_after=0)),
                                ('over_budget', judge(over_budget=['theme_assign']))):
            for now, waiting in ((NOW, [sid(1), sid(2)]), (T0 + JUDGE_WAIT, [])):
                with self.subTest(outcome, now=now):
                    self.db.intel_story.update_many({}, {'$set': {'assigned_at': None}})
                    result = self.run_round(client, now)
                    self.assertEqual((result.skipped, result.waiting), ([NOT_JUDGED_NOTE.format(outcome)], waiting))
                    self.assertEqual((self.themes_of(1), self.themes_of(2)), ((None, []), (tid(3), [])))
                    self.assertEqual(self.get_story(1).assigned_at, None if waiting else now)

    def test_stories_without_a_usable_answer_are_not_asked_about_again(self):
        self.story(1, self.band, minutes=1)
        self.story(2, self.band, minutes=2)
        for outcome, kw in (('refused', {'refuse': ['theme_assign']}), ('truncated', {'truncate': ['theme_assign']}),
                            ('no_answer', {'lost': ['[S1]']})):
            self.db.intel_story.update_many({}, {'$set': {'assigned_at': None}})
            client = judge(**kw)
            for pooled, waiting in (([sid(2)], [sid(1)]), ([sid(1)], [])):
                with self.subTest(outcome, pooled=pooled), mock.patch.object(assign_mod, 'JUDGE_STORIES', 1):
                    result = self.run_round(client)
                    self.assertEqual((result.pooled, result.waiting, result.skipped),
                                     (pooled, waiting, [NOT_JUDGED_NOTE.format(outcome)]))

    def test_an_ambiguous_story_stays_in_a_theme_that_is_still_near(self):
        self.story(1, self.band)
        self.set_story(1, primary_theme_id=tid(2))
        client = judge(('S1', tid(1)))
        self.run_round(client)
        self.assertEqual((self.themes_of(1)[0], client.calls), (tid(2), 0))

    def test_the_latest_stories_are_judged_first_and_the_others_wait_a_day_after_their_last_post(self):
        for n in (1, 2, 3):
            self.story(n, self.band, minutes=n)
        for n in (1, 3):
            self.set_story(n, first_seen=NOW - 2 * JUDGE_WAIT)
        client = judge(('S1', None))
        with mock.patch.object(assign_mod, 'JUDGE_STORIES', 1):
            result = self.run_round(client)
            self.assertEqual((result.pooled, result.waiting), ([sid(3)], [sid(2), sid(1)]))
            self.assertIsNone(self.get_story(2).assigned_at)
            result = self.run_round(client, NOW + JUDGE_WAIT)
        self.assertEqual((result.pooled, result.waiting, result.saved, client.calls), ([sid(2), sid(1)], [], 2, 2))
