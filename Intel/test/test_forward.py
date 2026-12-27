"""WP6.1 forward grading of calls: 5/20 sessions, bars strictly after the call date, idempotent."""
import unittest
from datetime import date, datetime, timedelta

from intel.config import DEFAULTS, IntelSettings
from intel.contracts import BasketMember, Call
from intel.evaluate.forward import PARTIAL_NOTE, UNGRADABLE_NOTE, HitRate, hit_rates, run_grade_calls_round
from intel.store import find, insert_new

from _intel_testdb import IntelDbTestCase
from _scoring_kit import hexid, insert_bars, weekdays
from test_price import drop_bar, insert_calendar

CALL_DAY = date(2026, 12, 10)
DAYS = weekdays(date(2026, 11, 2), 60)
AFTER = [d for d in DAYS if d > CALL_DAY]


def call(direction='rise', trade_date='20261210', basket=(('AAA', 0.25), ('BBB', 0.25)), n=1,
         stage='emerging', created_at=datetime(2026, 12, 10, 22, 20), **grades):
    return Call(theme_id=hexid('th', n), trade_date=trade_date, as_of=datetime(2026, 12, 10, 22),
                created_at=created_at, direction=direction, score=0.6, stage=stage,
                reasons=['理由'], contributions={'attn_ratio': 0.6},
                basket=[BasketMember(symbol=s, weight=w) for s, w in basket], **grades)


class GradeTest(IntelDbTestCase):
    def setUp(self):
        super().setUp()
        self.n_after = 0

    def market(self, sessions_after: int, skip_end_for=None):
        """SPY +0.1%/session; AAA and BBB jump 10% on the call day (look-ahead trap), then +1%/session."""
        days = [d for d in DAYS if d <= CALL_DAY] + AFTER[:sessions_after]
        self.db['ticker_daily_info'].delete_many({})
        insert_bars(self.db, 'SPY', days, [100 * 1.001 ** i for i in range(len(days))])
        for sym in ('AAA', 'BBB'):
            closes = []
            for d in days:
                price = 50.0 if d < CALL_DAY else 55.0 * 1.01 ** sum(1 for a in AFTER if a <= d)
                closes.append(price)
            keep = [(d, c) for d, c in zip(days, closes) if not (sym == skip_end_for and d > CALL_DAY)]
            insert_bars(self.db, sym, [d for d, _ in keep], [c for _, c in keep])

    def graded(self):
        stored, = find(self.db, Call, {})
        return stored

    def expected(self, horizon):
        return 1.01 ** horizon - 1 - (1.001 ** horizon - 1)

    def test_partial_window_is_not_graded(self):
        insert_new(self.db, [call()])
        self.market(4)
        result = run_grade_calls_round(self.db, DEFAULTS, now=datetime(2026, 12, 16, 23))
        self.assertEqual(result.saved, 0)
        self.assertIsNone(self.graded().excess_5d)

    def test_five_sessions_graded_from_the_call_day_close(self):
        insert_new(self.db, [call()])
        self.market(5)
        now = datetime(2026, 12, 17, 23)
        result = run_grade_calls_round(self.db, DEFAULTS, now=now)
        got = self.graded()
        self.assertEqual(result.saved, 1)
        self.assertAlmostEqual(got.excess_5d, self.expected(5))
        self.assertEqual(got.graded_5d_at, now)
        self.assertIsNone(got.excess_20d)

    def test_rerun_is_idempotent_and_twenty_follows(self):
        insert_new(self.db, [call()])
        self.market(5)
        first = datetime(2026, 12, 17, 23)
        run_grade_calls_round(self.db, DEFAULTS, now=first)
        again = run_grade_calls_round(self.db, DEFAULTS, now=first + timedelta(hours=1))
        self.assertEqual(again.saved, 0)
        self.assertEqual(self.graded().graded_5d_at, first)
        self.market(20)
        later = datetime(2027, 1, 8, 23)
        run_grade_calls_round(self.db, DEFAULTS, now=later)
        got = self.graded()
        self.assertEqual((got.graded_5d_at, got.graded_20d_at), (first, later))
        self.assertAlmostEqual(got.excess_20d, self.expected(20))

    def test_partial_coverage_waits_for_the_grace_sessions(self):
        insert_new(self.db, [call()])
        grace = DEFAULTS.calls.grade_grace_sessions
        self.market(5 + grace - 1, skip_end_for='BBB')
        result = run_grade_calls_round(self.db, DEFAULTS, now=datetime(2026, 12, 23, 23))
        self.assertIsNone(self.graded().excess_5d)
        self.market(5 + grace, skip_end_for='BBB')
        result = run_grade_calls_round(self.db, DEFAULTS, now=datetime(2026, 12, 24, 23))
        self.assertAlmostEqual(self.graded().excess_5d, self.expected(5))
        self.assertEqual(result.skipped, [PARTIAL_NOTE])

    def test_a_grade_waits_for_the_benchmarks_own_end_bar(self):
        insert_new(self.db, [call()])
        self.market(5 + DEFAULTS.calls.grade_grace_sessions)
        insert_calendar(self.db, [d for d in DAYS if d <= AFTER[7]])
        drop_bar(self.db, 'SPY', AFTER[4])
        waiting = run_grade_calls_round(self.db, DEFAULTS, now=datetime(2026, 12, 24, 23))
        self.assertEqual((waiting.saved, waiting.skipped, self.graded().graded_5d_at), (0, [], None))
        self.market(5 + DEFAULTS.calls.grade_grace_sessions)
        run_grade_calls_round(self.db, DEFAULTS, now=datetime(2026, 12, 25, 23))
        self.assertAlmostEqual(self.graded().excess_5d, self.expected(5))

    def test_a_call_whose_basket_stays_unpriced_is_closed_with_a_note_after_the_grace(self):
        insert_new(self.db, [call(basket=(('AAA', 0.25), ('ZZZ', 0.25), ('YYY', 0.25)))])
        grace = DEFAULTS.calls.grade_grace_sessions
        self.market(5 + grace - 1)
        waiting = run_grade_calls_round(self.db, DEFAULTS, now=datetime(2026, 12, 23, 23))
        self.assertEqual((waiting.saved, waiting.skipped, self.graded().graded_5d_at), (0, [], None))
        self.market(5 + grace)
        closed_at = datetime(2026, 12, 24, 23)
        closed = run_grade_calls_round(self.db, DEFAULTS, now=closed_at)
        got = self.graded()
        self.assertEqual((got.excess_5d, got.graded_5d_at, closed.skipped), (None, closed_at, [UNGRADABLE_NOTE]))
        self.assertEqual(run_grade_calls_round(self.db, DEFAULTS, now=closed_at + timedelta(days=1)).skipped, [])

    def test_calls_older_than_the_grading_age_are_left(self):
        insert_new(self.db, [call()])
        self.market(5)
        settings = IntelSettings.model_validate({'calls': {'max_grade_age_days': 3}})
        self.assertEqual(run_grade_calls_round(self.db, settings, now=datetime(2026, 12, 17, 23)).saved, 0)

    def test_a_late_call_is_graded_from_the_close_of_its_creation_date(self):
        insert_new(self.db, [call(created_at=datetime(2026, 12, 11, 23, 0))])
        self.market(5)
        self.assertEqual(run_grade_calls_round(self.db, DEFAULTS, now=datetime(2026, 12, 17, 23)).saved, 0)
        self.market(6)
        run_grade_calls_round(self.db, DEFAULTS, now=datetime(2026, 12, 18, 23))
        self.assertAlmostEqual(self.graded().excess_5d, self.expected(5))

    def test_fade_call_graded_the_same_way(self):
        insert_new(self.db, [call(direction='fade', stage='fading')])
        self.market(5)
        run_grade_calls_round(self.db, DEFAULTS, now=datetime(2026, 12, 17, 23))
        self.assertAlmostEqual(self.graded().excess_5d, self.expected(5))


class HitRateTest(unittest.TestCase):
    def test_rise_hits_on_positive_fade_on_negative(self):
        calls = [call('rise', excess_5d=0.02), call('rise', excess_5d=-0.01, n=2),
                 call('fade', stage='fading', excess_5d=-0.03, n=3), call('fade', stage='crowded', n=4),
                 call('rise', stage='mainstream', excess_5d=0.0, n=5)]
        got = hit_rates(calls, 5)
        for key, (n, hits, mean) in {('rise', 'emerging'): (2, 1, 0.005), ('rise', 'mainstream'): (1, 0, 0.0),
                                     ('fade', 'fading'): (1, 1, -0.03), ('fade', 'all'): (1, 1, -0.03),
                                     ('rise', 'all'): (3, 1, 0.01 / 3)}.items():
            with self.subTest(key=key):
                self.assertEqual((got[key].calls, got[key].hits), (n, hits))
                self.assertAlmostEqual(got[key].mean_excess, mean)
        self.assertNotIn(('fade', 'crowded'), got)
        self.assertIsNone(HitRate(calls=0, hits=0, mean_excess=None).rate)
        self.assertAlmostEqual(got[('rise', 'emerging')].rate, 0.5)

    def test_flat_or_rising_fade_is_a_miss(self):
        calls = [call('fade', stage='fading', excess_5d=0.0), call('fade', stage='fading', excess_5d=0.02, n=2)]
        self.assertEqual(hit_rates(calls, 5)[('fade', 'all')].hits, 0)

    def test_twenty_day_horizon_and_unknown_horizon(self):
        self.assertEqual(hit_rates([call(excess_20d=0.1)], 20)[('rise', 'all')].hits, 1)
        with self.assertRaises(ValueError):
            hit_rates([], 10)


if __name__ == '__main__':
    unittest.main()
