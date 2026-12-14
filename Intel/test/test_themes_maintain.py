"""Theme maintenance (WP4.3): dormancy, reactivation, merges, baskets, split flags on test Mongo + Qdrant."""
import unittest
from datetime import timedelta
from unittest import mock

from intel.contracts import BasketMember, Theme
from intel.process.embed import claim_rebuild_lease
from intel.scoring.price import basket_weights
from intel.store import set_fields
from intel.themes import maintain as maintain_mod
from intel.themes.assign import set_story_themes
from intel.themes.maintain import (BUDGET_NOTE, DORMANCY_PAUSED_NOTE, REBUILD_NOTE,
                                   run_maintain_round)

from _themes_testkit import NOW, JumpClock, ThemeDbTest, at_cos, e, sid, tid


class MaintainTest(ThemeDbTest):

    def run_round(self, s=None):
        res = run_maintain_round(self.db, s or self.settings, self.vectors)
        self.assertTrue(res.ok, res.errors)
        return res

    def assign(self, n, primary, secondary=()):
        set_story_themes(self.db, self.vectors, sid(n), primary, list(secondary), NOW)

    # ------------------------------------------------------------ dormancy

    def setUp(self):
        super().setUp()
        self.item(sid(999), None)                     # collection is alive: an item fetched 2 h ago

    def test_dormant_after_72h(self):
        old = self.theme(1, e(0), last_active=NOW - timedelta(hours=80), stage='mainstream')
        fresh = self.theme(2, e(1), last_active=NOW - timedelta(hours=10))
        res = self.run_round()
        self.assertEqual(res.dormant, [old])
        got = self.get_theme(1)
        self.assertEqual((got.status, got.stage), ('dormant', 'mainstream'))   # stage: WP5.3's
        self.assertEqual([ev.op for ev in got.lineage], ['dormant'])
        self.assertEqual(self.theme_payload(1)['status'], 'dormant')
        self.assertEqual(self.get_theme(fresh).status, 'active')
        again = self.run_round()
        self.assertEqual((again.dormant, again.reactivated), ([], []))
        self.assertEqual(len(self.get_theme(1).lineage), 1)

    def test_no_dormancy_while_collection_is_down(self):
        self.db.intel_item.delete_many({})
        self.item(sid(999), None, minutes=-60 * 10)        # last fetch 12 h ago: collection is down
        self.theme(1, e(0), last_active=NOW - timedelta(hours=80))
        res = self.run_round()
        self.assertEqual((res.dormant, res.skipped), ([], [DORMANCY_PAUSED_NOTE]))
        self.assertEqual(self.get_theme(1).status, 'active')
        self.item(sid(998), None)                          # collection is back
        self.assertEqual(self.run_round().dormant, [tid(1)])

    def test_replay_clock(self):
        old = NOW - timedelta(days=10)
        self.theme(1, e(0), last_active=old)
        res = run_maintain_round(self.db, self.settings, self.vectors, now=old + timedelta(hours=10))
        self.assertEqual(res.dormant, [])
        res = run_maintain_round(self.db, self.settings, self.vectors, now=old + timedelta(hours=73))
        self.assertEqual(res.dormant, [tid(1)])
        self.assertEqual(self.get_theme(1).lineage[0].at, old + timedelta(hours=73))

    def test_reactivates_recent(self):
        th = self.theme(1, e(0), status='dormant', stage='dormant',
                        last_active=NOW - timedelta(days=6))
        self.story(1, e(0), primary_theme_id=th)
        res = self.run_round()
        self.assertEqual(res.reactivated, [th])
        got = self.get_theme(1)
        self.assertEqual((got.status, got.stage), ('active', 'dormant'))
        self.assertIsNotNone(got.reactivated_at)

    def test_time_budget_rotates_the_refresh_through_every_theme(self):
        """Each round refreshes at least one theme within its budget and starts after the last
        one refreshed, so a long theme list is covered over rounds instead of its head only."""
        themes = []
        for n in (1, 2, 3):
            th = self.theme(n, e(n), status='dormant', stage='dormant',
                            last_active=NOW - timedelta(days=6))
            self.story(n, e(n), primary_theme_id=th)
            themes.append(th)
        reactivated = []
        for _ in themes:
            res = run_maintain_round(self.db, self.settings, self.vectors, clock=JumpClock())
            self.assertTrue(res.ok, res.errors)
            self.assertIn(BUDGET_NOTE, res.skipped)
            reactivated += res.reactivated
        self.assertEqual(reactivated, themes)

    # ------------------------------------------------------------ merges

    def merge_fixture(self):
        big = self.theme(1, e(0))
        small = self.theme(2, at_cos(0, 5, 0.95), first_seen=NOW - timedelta(days=90))
        other = self.theme(3, e(3))
        for n in (1, 2):
            self.story(n, e(0))
            self.assign(n, big)
        self.story(3, at_cos(0, 5, 0.95))
        self.assign(3, small)
        self.story(4, e(3))
        self.assign(4, other, [small])
        return big, small, other

    def test_merge_close_themes(self):
        big, small, other = self.merge_fixture()
        res = self.run_round()
        self.assertEqual(res.merged, [(small, big)])
        loser, survivor = self.get_theme(small), self.get_theme(big)
        self.assertEqual((loser.status, loser.merged_into), ('merged', big))
        self.assertEqual([(ev.op, ev.other_id) for ev in loser.lineage], [('merged_into', big)])
        self.assertEqual([(ev.op, ev.other_id) for ev in survivor.lineage], [('merge_in', small)])
        self.assertEqual(survivor.first_seen, loser.first_seen)          # the older history
        self.assertEqual(self.get_story(3).primary_theme_id, big)
        self.assertEqual((self.get_story(4).primary_theme_id, self.get_story(4).secondary_theme_ids),
                         (other, [big]))
        payloads = set(map(tuple, self.payload_themes().values()))
        self.assertEqual(payloads, {(big,), (other, big)})
        self.assertIsNone(self.vectors.theme_vector(small))              # loser point gone
        self.assertEqual(self.get_theme(other).status, 'active')
        again = self.run_round()
        self.assertEqual(again.merged, [])
        self.assertEqual(len(self.get_theme(big).lineage), 1)
        self.assertEqual(len(self.get_theme(small).lineage), 1)

    def test_merge_repair_after_crash(self):
        big, small, other = self.merge_fixture()
        # crash right after the commit point: loser marked, nothing else done
        set_fields(self.db, Theme, {'theme_id': small}, status='merged', merged_into=big)
        res = self.run_round()
        self.assertEqual(res.repaired, [small])
        self.assertEqual(self.get_story(3).primary_theme_id, big)
        self.assertEqual(self.get_story(4).secondary_theme_ids, [big])
        self.assertIsNone(self.vectors.theme_vector(small))
        self.assertEqual([(ev.op, ev.other_id) for ev in self.get_theme(big).lineage],
                         [('merge_in', small)])
        self.assertEqual(self.run_round().repaired, [])

    def test_far_themes_not_merged(self):
        self.theme(1, e(0))
        self.theme(2, at_cos(0, 5, 0.8))
        self.assertEqual(self.run_round().merged, [])

    # ------------------------------------------------------------ baskets

    def test_basket_from_window_stories(self):
        th = self.theme(1, e(0))
        self.story(1, e(0), tickers=['NVDA', 'AMD'], primary_theme_id=th)
        self.story(2, e(0), e(0), tickers=['NVDA'], primary_theme_id=th)       # one vote per story
        self.story(3, e(0), minutes=-60 * 24 * 30, tickers=['OLD'], primary_theme_id=th)
        self.story(4, e(1), tickers=['XYZ'], primary_theme_id=tid(9), secondary_theme_ids=[th])
        res = self.run_round()
        self.assertEqual(res.baskets, [th])
        # AMD has one vote: below theme_assign.basket_min_stories (2)
        want = basket_weights({'NVDA': 2}, max_weight=self.settings.theme.basket_max_weight,
                              min_members=self.settings.price.basket_min_members,
                              max_members=self.settings.price.basket_max_members)
        self.assertEqual(self.get_theme(1).basket, want)
        self.assertEqual({m.symbol for m in want}, {'NVDA'})
        self.assertEqual(self.run_round().baskets, [])                         # unchanged: not rewritten

    def test_basket_weights_follow_mentions(self):
        th = self.theme(1, e(0))
        symbols = ['AAA'] * 4 + ['BBB'] * 2 + ['CCC', 'DDD', 'EEE', 'FFF']
        for n, sym in enumerate(symbols):
            self.story(n, e(0), tickers=[sym], primary_theme_id=th)
        self.run_round()
        weights = {m.symbol: m.weight for m in self.get_theme(1).basket}
        self.assertEqual(weights, {'AAA': 0.25, 'BBB': 0.25})       # single mentions left out

    def test_seeded_basket_kept_until_enough_stories(self):
        th = self.theme(1, e(0), basket=[BasketMember(symbol='LLY', weight=0.2)])
        for n in range(3):
            self.story(n, e(0), tickers=['NVDA'], primary_theme_id=th)
        self.assertEqual(self.run_round().baskets, [])
        self.assertEqual([m.symbol for m in self.get_theme(1).basket], ['LLY'])
        for n in range(3, 5):
            self.story(n, e(0), tickers=['NVDA'], primary_theme_id=th)
        self.assertEqual(self.run_round().baskets, [th])
        self.assertEqual([m.symbol for m in self.get_theme(1).basket], ['NVDA'])

    def test_empty_basket_keeps_current(self):
        th = self.theme(1, e(0), basket=[BasketMember(symbol='LLY', weight=0.2)])
        self.story(1, e(0), primary_theme_id=th)
        self.assertEqual(self.run_round().baskets, [])
        self.assertEqual([m.symbol for m in self.get_theme(1).basket], ['LLY'])

    # ------------------------------------------------------------ split flag

    def test_split_candidate_flag(self):
        drifted = self.theme(1, e(0), seed=e(0))
        steady = self.theme(2, e(2), seed=e(2), split_candidate=True)
        for n in range(8):                                   # many stories at e(1): far from the seed
            self.story(10 + n, e(1), primary_theme_id=drifted)
        self.story(2, at_cos(2, 6, 0.9), primary_theme_id=steady)
        res = self.run_round()
        self.assertEqual(res.split_flagged, [drifted])
        self.assertTrue(self.get_theme(1).split_candidate)
        self.assertFalse(self.get_theme(2).split_candidate)                     # cleared
        self.assertEqual(self.run_round().split_flagged, [])

    def test_one_story_does_not_flag_a_split(self):
        th = self.theme(1, e(0), seed=e(0))
        self.story(1, at_cos(0, 1, 0.3), primary_theme_id=th)   # a far story alone
        self.assertEqual(self.run_round().split_flagged, [])

    # ------------------------------------------------------------ guards

    def test_rebuild_lease_skips_maintenance(self):
        self.theme(1, e(0), last_active=NOW - timedelta(hours=80))
        claim_rebuild_lease(self.db, self.settings)
        res = self.run_round()
        self.assertEqual((res.skipped, res.dormant), ([REBUILD_NOTE], []))
        self.assertEqual(self.get_theme(1).status, 'active')

    def test_rebuild_starting_mid_round_stops_the_next_steps(self):
        self.theme(1, e(0), last_active=NOW - timedelta(hours=80))

        def claim(*_args, **_kw):
            claim_rebuild_lease(self.db, self.settings)
            return False
        with mock.patch.object(maintain_mod, 'refresh_theme', side_effect=claim):
            res = run_maintain_round(self.db, self.settings, self.vectors)
        self.assertEqual((res.dormant, res.skipped), ([], [REBUILD_NOTE]))
        self.assertEqual(self.get_theme(1).status, 'active')

    def test_merge_search_failure_does_not_skip_baskets(self):
        th = self.theme(1, e(0))
        for n in range(2):
            self.story(n, e(0), tickers=['NVDA'], primary_theme_id=th)
        with mock.patch.object(self.vectors, 'search_themes', side_effect=RuntimeError('qdrant')):
            res = run_maintain_round(self.db, self.settings, self.vectors)
        self.assertFalse(res.ok)
        self.assertEqual(res.baskets, [th])
        self.assertTrue(any(err.startswith('merges') for err in res.errors), res.errors)

    def test_merged_stories_do_not_count(self):
        th = self.theme(1, e(0), status='dormant', last_active=NOW - timedelta(days=6))
        self.story(1, e(0), tickers=['NVDA'], primary_theme_id=th, merged_into=sid(2),
                   item_count=0, author_count=0)
        res = self.run_round()
        self.assertEqual((res.reactivated, res.baskets), ([], []))
        self.assertEqual(self.get_theme(1).status, 'dormant')


if __name__ == '__main__':
    unittest.main()
