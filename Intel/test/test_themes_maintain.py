import unittest
from datetime import timedelta
from unittest import mock

from intel.config import DEFAULTS
from intel.process.embed import claim_rebuild_lease
from intel.store import set_fields
from intel.contracts import Theme
from intel.themes import maintain
from intel.themes.maintain import REBUILD_NOTE, run_maintain_round

from _index_kit import NOW, T0, IndexTestCase, at_cos, e, tid

DAY = timedelta(days=1)


class MaintainTest(IndexTestCase):
    def setUp(self):
        super().setUp()
        self.add('x:999', fetched_at=NOW)
        self.db.ticker.insert_many([{'ticker': symbol} for symbol in ('AAA', 'BBB', 'CCC')])

    def run_round(self, now=NOW):
        result = run_maintain_round(self.db, DEFAULTS, self.vectors, now)
        self.assertEqual(result.errors, [])
        return result

    def history(self, n):
        return [(event.op, event.other_id) for event in self.get_theme(n).lineage]

    def test_a_silent_theme_becomes_dormant_and_a_new_story_wakes_it(self):
        self.theme(1, e(0), last_active=NOW - timedelta(hours=80), stage='mainstream')
        self.theme(2, e(1), last_active=NOW - timedelta(hours=10))
        self.run_round()
        self.run_round()
        theme = self.get_theme(1)
        self.assertEqual((theme.status, theme.stage, self.get_theme(2).status), ('dormant', 'mainstream', 'active'))
        self.assertEqual(self.payload(self.vectors.themes, 'theme_id')[tid(1)]['status'], 'dormant')
        self.story(1, e(0), primary_theme_id=tid(1))
        self.run_round()
        theme = self.get_theme(1)
        self.assertEqual((theme.status, theme.reactivated_at, theme.last_active), ('active', NOW, T0))
        self.assertEqual(self.history(1), [('dormant', None), ('reactivate', None)])

    def test_silence_during_a_collector_outage_does_not_count(self):
        self.theme(1, e(0), last_active=NOW - DAY)
        self.run_round(NOW + 10 * DAY)
        self.assertEqual(self.get_theme(1).status, 'active')

    def two_close_themes(self):
        self.theme(1, e(0), last_active=T0)
        self.theme(2, at_cos(0, 5, 0.95), first_seen=T0 - 90 * DAY)
        self.theme(3, e(3))
        for n, vector, themes in ((1, e(0), (1,)), (2, e(0), (1,)), (3, at_cos(0, 5, 0.95), (2,)), (4, e(3), (3, 2))):
            self.story(n, vector)
            self.set_story(n, primary_theme_id=tid(themes[0]), secondary_theme_ids=[tid(t) for t in themes[1:]])

    def assert_merged(self):
        loser, winner = self.get_theme(2), self.get_theme(1)
        self.assertEqual((loser.status, loser.merged_into), ('merged', tid(1)))
        self.assertEqual(self.get_story(3).primary_theme_id, tid(1))
        self.assertEqual((self.get_story(4).primary_theme_id, self.get_story(4).secondary_theme_ids),
                         (tid(3), [tid(1)]))
        self.assertIsNone(self.vectors.theme_vector(tid(2)))
        return loser, winner

    def test_close_themes_merge_into_the_one_with_more_stories(self):
        self.two_close_themes()
        self.assertEqual(self.run_round().merged, [(tid(2), tid(1))])
        loser, winner = self.assert_merged()
        self.assertEqual(winner.first_seen, loser.first_seen)
        self.assertEqual((self.history(2), self.history(1)), ([('merged_into', tid(1))], [('merge_in', tid(2))]))
        self.assertEqual((self.run_round().merged, len(self.history(1))), ([], 1))

    def test_a_merge_cut_short_is_completed(self):
        self.two_close_themes()
        set_fields(self.db, Theme, {'theme_id': tid(2)}, status='merged', merged_into=tid(1))
        self.run_round()
        self.assert_merged()

    def test_themes_that_are_not_close_stay_apart(self):
        self.theme(1, e(0))
        self.theme(2, at_cos(0, 5, 0.8))
        self.assertEqual(self.run_round().merged, [])

    def test_the_basket_follows_the_mentions_once_there_are_enough_stories(self):
        self.theme(1, e(0), basket=[{'symbol': 'OLD', 'weight': 0.25}])
        symbols = ['AAA'] * 2 + ['TSM'] * 2 + ['CCC']
        self.assertEqual(len(symbols), maintain.STORIES_TO_REPLACE_A_BASKET)
        for n, symbol in enumerate(symbols):
            if n == len(symbols) - 1:
                self.run_round()
                self.assertEqual([m.symbol for m in self.get_theme(1).basket], ['OLD'])
            self.story(n, e(0), tickers=[symbol], primary_theme_id=tid(1))
        self.run_round()
        self.assertEqual({m.symbol: m.weight for m in self.get_theme(1).basket}, {'AAA': 0.25})

    def test_a_ticker_that_few_stories_of_the_theme_name_is_not_in_its_basket(self):
        self.theme(1, e(0), basket=[{'symbol': 'OLD', 'weight': 0.25}])
        for n in range(20):
            tickers = [symbol for symbol, stories in (('AAA', 3), ('BBB', 2)) if n < stories]
            self.story(n, e(0), tickers=tickers, primary_theme_id=tid(1))
        self.run_round()
        self.assertEqual([m.symbol for m in self.get_theme(1).basket], ['AAA'])
        self.set_story(0, tickers=[])
        self.run_round()
        self.assertEqual(self.get_theme(1).basket, [])

    def test_a_theme_that_drifted_from_its_seed_is_a_split_candidate(self):
        self.theme(1, e(0))
        self.theme(2, e(2), split_candidate=True)
        for n in range(8):
            self.story(10 + n, e(1), primary_theme_id=tid(1))
        self.story(2, at_cos(2, 6, 0.9), primary_theme_id=tid(2))
        self.run_round()
        self.assertEqual([self.get_theme(n).split_candidate for n in (1, 2)], [True, False])

    def test_one_broken_theme_does_not_stop_the_others(self):
        for n in (1, 2):
            self.theme(n, e(n), last_active=NOW - timedelta(hours=80))
        refresh = maintain.refresh_theme

        def broken(db, cfg, store, theme_id, now):
            if theme_id == tid(1):
                raise RuntimeError('boom')
            refresh(db, cfg, store, theme_id, now)
        with mock.patch.object(maintain, 'refresh_theme', broken):
            result = run_maintain_round(self.db, DEFAULTS, self.vectors, NOW)
        self.assertEqual((result.errors, self.get_theme(2).status),
                         ([f'refresh {tid(1)}: RuntimeError: boom'], 'dormant'))

    def test_nothing_changes_during_a_vector_rebuild(self):
        self.theme(1, e(0), last_active=NOW - timedelta(hours=80))
        claim_rebuild_lease(self.db)
        self.assertEqual((self.run_round().skipped, self.get_theme(1).status), ([REBUILD_NOTE], 'active'))


if __name__ == '__main__':
    unittest.main()
