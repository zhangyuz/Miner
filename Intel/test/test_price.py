import unittest
from datetime import date

from intel.contracts import BasketMember
from intel.scoring.price import (METRIC_FIELDS, Bar, basket_weights, confirm_from_bars, exchange_was_open,
                                 forward_excess, forward_excess_from_bars, load_bars, price_confirmation)

from _intel_testdb import IntelDbTestCase
from _scoring_kit import DAILY, insert_bars, weekdays

DAYS = weekdays(date(2026, 8, 3), 80)
AS_OF, CALL = 69, 40


def ymd(index: int) -> str:
    return f'{DAYS[index]:%Y%m%d}'


def growth(start: float, rate: float, n: int) -> list[float]:
    return [start * (1 + rate) ** i for i in range(n)]


def series(closes, first=0, volumes=None, splits=None) -> list[Bar]:
    return [Bar(ymd(first + i), close, volumes[i] if volumes else 1e6, splits[i] if splits else 0.0)
            for i, close in enumerate(closes)]


def members(*symbols) -> list[BasketMember]:
    return [BasketMember(symbol=s, weight=0.25) for s in symbols]


class BasketWeightsTest(unittest.TestCase):
    def test_weights_are_shares_of_the_mentions_up_to_the_cap(self):
        for counts, expected in (({f'T{i}': 3 for i in range(10)}, {f'T{i}': 0.1 for i in range(10)}),
                                 ({'A': 50, **dict.fromkeys('BCDEF', 10)}, {'A': 0.25, **dict.fromkeys('BCDEF', 0.15)}),
                                 ({'A': 1, 'B': 1}, {'A': 0.25, 'B': 0.25}), ({'A': 0}, {}), ({}, {})):
            with self.subTest(counts=counts):
                got = {m.symbol: m.weight for m in basket_weights(counts, 0.25)}
                self.assertEqual(got.keys(), expected.keys())
                for symbol, weight in expected.items():
                    self.assertAlmostEqual(got[symbol], weight)

    def test_only_the_most_mentioned_members_are_kept_the_heaviest_first(self):
        counts = {'A': 1, 'B': 2, 'C': 4, **dict.fromkeys('GFED', 3)}
        self.assertEqual([m.symbol for m in basket_weights(counts, 0.25, max_members=6)], [*'CDEFGB'])


class LoadBarsTest(IntelDbTestCase):
    def test_the_newest_bars_up_to_the_day_oldest_first(self):
        insert_bars(self.db, 'AAA', DAYS[:60], [10.0 + i for i in range(60)])
        self.db[DAILY].update_one({'ticker': 'AAA', 'close': 65.0},
                                  {'$set': {'trade_date': DAYS[55].strftime('%Y,%m,%d,16,00,00,000000')}})
        bars = load_bars(self.db, ['AAA', 'NONE'], ymd(54), 3)
        self.assertEqual(bars, {'AAA': [Bar(ymd(i), 10.0 + i, 1e6) for i in (52, 53, 54)]})

    def test_other_intervals_and_unreadable_rows_are_skipped(self):
        insert_bars(self.db, 'AAA', DAYS[:5], [1.0, 2.0, 3.0, 4.0, 5.0])
        for close, change in ((1.0, {'interval': '1wk'}), (2.0, {'volume': float('nan')}), (3.0, {'close': 0.0}),
                              (4.0, {'trade_date': 'garbage'})):
            self.db[DAILY].update_one({'close': close}, {'$set': change})
        self.assertEqual([(b.close, b.volume) for b in load_bars(self.db, ['AAA'], ymd(10), 50)['AAA']],
                         [(2.0, None), (5.0, 1e6)])

    def test_the_confirmation_and_the_grade_read_the_same_values_as_from_memory(self):
        closes = {'SPY': growth(100.0, 0.002, 80), 'AAA': growth(50.0, 0.01, 80), 'BBB': growth(20.0, -0.004, 80)}
        for symbol, values in closes.items():
            insert_bars(self.db, symbol, DAYS, values)
        basket, memory = members('AAA', 'BBB', 'ZZZ'), {s: series(values) for s, values in closes.items()}
        self.assertEqual(price_confirmation(self.db, basket, ymd(AS_OF)), confirm_from_bars(basket, memory, ymd(AS_OF)))
        for horizon in (1, 5, 20):
            self.assertEqual(forward_excess(self.db, basket, ymd(CALL), horizon),
                             forward_excess_from_bars(basket, memory, ymd(CALL), horizon))

    def test_the_calendar_keeps_a_missing_benchmark_bar_from_moving_the_end(self):
        for symbol in ('SPY', 'AAA'):
            insert_bars(self.db, symbol, DAYS[:CALL + 9], growth(50.0, 0.01, CALL + 9))
        whole = forward_excess(self.db, members('AAA'), ymd(CALL), 5)
        self.db['trade_calendar'].insert_many([
            {'country': country, 'exchange': exchange, 'cal_date': day, 'is_open': is_open}
            for country, exchange, is_open, days in (
                ('us', 'XNYS', True, [ymd(i) for i in range(CALL + 9)]), ('us', 'XNYS', False, ['20261003']),
                ('hk', 'XHKG', True, ['20261003', '20261004'])) for day in days])
        self.db[DAILY].delete_one({'ticker': 'SPY', 'trade_date': {'$regex': DAYS[CALL + 3].strftime('^%Y,%m,%d')}})
        self.assertEqual(forward_excess(self.db, members('AAA'), ymd(CALL), 5), whole)
        self.assertEqual([exchange_was_open(self.db, d) for d in (ymd(0), '20261003')], [True, False])
        for missing in (CALL + 5, CALL):
            self.db[DAILY].delete_one({'ticker': 'SPY', 'trade_date': {'$regex': DAYS[missing].strftime('^%Y,%m,%d')}})
            self.assertIsNone(forward_excess(self.db, members('AAA'), ymd(CALL), 5).value)


class ConfirmationTest(unittest.TestCase):
    def confirm(self, basket, as_of=AS_OF, **bars):
        return confirm_from_bars(basket, {'SPY': series([100.0] * 70), **bars}, ymd(as_of))

    def test_known_values(self):
        got = self.confirm(members('AAA', 'BBB'), AAA=series(growth(50.0, 0.01, 70)), BBB=series([20.0] * 70))
        expected = {'rs_spy_5d': (1.01 ** 5 - 1) / 2, 'rs_spy_20d': (1.01 ** 20 - 1) / 2, 'rs_change': 0.0,
                    'pct_above_ma20': 0.5, 'pct_above_ma50': 0.5, 'volume_ratio': 1.0}
        self.assertEqual(got.keys(), expected.keys())
        for name, value in expected.items():
            self.assertAlmostEqual(got[name], value, msg=name)

    def test_a_turn_shows_in_the_strength_change(self):
        got = self.confirm(members('AAA'), SPY=series(growth(100.0, 0.001, 70)),
                           AAA=series([10.0] * 65 + growth(10.2, 0.02, 5)))
        jump = 1.02 ** 5 - 1
        self.assertAlmostEqual(got['rs_spy_5d'], jump - (1.001 ** 5 - 1))
        self.assertAlmostEqual(got['rs_change'], jump)

    def test_the_averages_are_those_of_the_last_20_and_50_sessions(self):
        got = self.confirm(members('AAA'), AAA=series([15.0] * 20 + [13.0] * 30 + [10.0] * 19 + [11.0]))
        self.assertEqual((got['pct_above_ma20'], got['pct_above_ma50']), (1.0, 0.0))

    def test_later_bars_change_nothing(self):
        early = {'AAA': growth(50.0, 0.01, 70), 'BBB': growth(20.0, -0.004, 70)}
        later = {s: series([*closes, *[1.0] * 10]) for s, closes in early.items()}
        basket = members('AAA', 'BBB')
        self.assertEqual(self.confirm(basket, **later),
                         self.confirm(basket, **{s: series(c) for s, c in early.items()}))

    def test_a_member_with_a_split_that_was_not_adjusted_is_left_out(self):
        recorded = [0.0] * 66 + [0.1] + [0.0] * 3
        adjusted = [0.0] * 66 + [2.0] + [0.0] * 3
        for name, bars, left_out in (
                ('2:1', series([20.0] * 66 + [10.0] * 4), True),
                ('recorded, far from its ratio', series([0.3802] * 66 + [4.16] * 4, splits=recorded), True),
                ('recorded and adjusted', series([10.0] * 70, splits=adjusted), False),
                ('earnings moves', series([10.0] * 60 + [15.0] * 5 + [10.0] * 5), False)):
            with self.subTest(name):
                other = 1.002 ** 20 - 1
                got = self.confirm(members('AAA', 'BBB'), AAA=bars, BBB=series(growth(20.0, 0.002, 70)))
                self.assertAlmostEqual(got['rs_spy_20d'], other if left_out else other / 2)

    def test_the_volume_ratio_is_the_median_against_the_sessions_before(self):
        got = self.confirm(members('AAA', 'BBB', 'CCC'), **{
            s: series([10.0] * 70, volumes=[1e6] * 65 + [recent] * 5)
            for s, recent in (('AAA', 2e6), ('BBB', 3e6), ('CCC', 1e6))})
        self.assertEqual(got['volume_ratio'], 2.0)

    def test_values_covering_less_than_half_of_the_basket_are_missing(self):
        bars = {'AAA': series(growth(50.0, 0.01, 70)), 'CCC': series([10.0] * 68),
                'DDD': series(growth(10.0, 0.02, 10), first=60)}
        got = self.confirm(members('AAA', 'BBB', 'CCC', 'DDD'), **bars)
        self.assertAlmostEqual(got['rs_spy_5d'], ((1.01 ** 5 - 1) + (1.02 ** 5 - 1)) / 2)
        self.assertEqual({name for name, value in got.items() if value is not None}, {'rs_spy_5d'})

    def test_nothing_without_a_benchmark_or_a_basket(self):
        rising = series(growth(50.0, 0.01, 70))
        self.assertEqual(self.confirm(members('AAA'), SPY=[], AAA=rising), dict.fromkeys(METRIC_FIELDS))
        self.assertEqual(self.confirm([], AAA=rising), dict.fromkeys(METRIC_FIELDS))
        young = self.confirm(members('AAA'), SPY=series([100.0] * 10, first=60), AAA=rising)
        self.assertEqual({name for name, value in young.items() if value is None}, {'rs_spy_20d', 'rs_change'})
        month = self.confirm(members('AAA'), SPY=series([100.0] * 25, first=45), AAA=rising)
        self.assertEqual({name for name, value in month.items() if value is None}, {'rs_change'})


class ForwardExcessTest(unittest.TestCase):
    def grade(self, basket, upto, horizon=5, call=CALL, **bars):
        return forward_excess_from_bars(basket, {
            'SPY': series(growth(100.0, 0.005, upto)), 'AAA': series(growth(50.0, 0.01, upto)),
            'BBB': series([20.0] * upto), **bars}, ymd(call), horizon)

    def test_the_excess_from_the_close_of_the_day_once_the_horizon_is_complete(self):
        basket = members('AAA', 'BBB')
        self.assertIsNone(self.grade(basket, CALL + 5).value)
        self.assertIsNone(self.grade(basket, 50, SPY=series([100.0] * 30, first=CALL + 1)).value)
        for upto in (CALL + 6, CALL + 30):
            got = self.grade(basket, upto)
            self.assertAlmostEqual(got.value, (1.01 ** 5 - 1) / 2 - (1.005 ** 5 - 1))
            self.assertEqual((got.complete, got.base_date, got.end_date), (True, ymd(CALL), ymd(CALL + 5)))

    def test_members_that_cannot_be_priced_are_left_out_down_to_half_of_the_basket(self):
        split = series([20.0] * 43 + [10.0] * 7)
        for basket, bars, excluded, priced in (
                (members('AAA', 'BBB', 'ZZZ'), {}, {'ZZZ': 'no_bars'}, True),
                (members('AAA', 'YYY', 'ZZZ'), {}, {'YYY': 'no_bars', 'ZZZ': 'no_bars'}, False),
                (members('AAA', 'BBB'), {'BBB': split}, {'BBB': 'suspect_split'}, True),
                (members('AAA', 'BBB'), {'BBB': series([20.0] * 43)}, {'BBB': 'missing_end'}, True),
                (members('AAA', 'BBB'), {'BBB': series([20.0] * 9, first=41)}, {'BBB': 'stale'}, True)):
            with self.subTest(excluded=excluded):
                got = self.grade(basket, 50, **bars)
                self.assertEqual((got.excluded, got.value is not None, got.complete), (excluded, priced, False))
        self.assertEqual(self.grade(members('BBB'), 50, call=44, BBB=split).excluded, {})


if __name__ == '__main__':
    unittest.main()
