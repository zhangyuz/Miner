import unittest
from datetime import date, datetime

from intel.scoring.signals import signals

from _intel_testdb import IntelDbTestCase
from _scoring_kit import DAILY, insert_bars, weekdays

DAYS = weekdays(date(2026, 8, 3), 60)
NOW = datetime(2026, 10, 24, 3)


class SignalsTest(IntelDbTestCase):
    def bars(self, ticker='AAA', closes=None, days=DAYS, **wedges):
        insert_bars(self.db, ticker, days, closes or [100.0] * len(days))
        for day, status in wedges.items():
            self.db[DAILY].update_one({'ticker': ticker, 'trade_date': {'$regex': f'^{days[int(day[1:]) - 60]:%Y,%m,%d}'}},
                                      {'$set': {'wedge_status': status}})

    def test_the_last_close_against_its_averages(self):
        self.bars(closes=[100.0] * 59 + [111.0])
        got = signals(self.db, ['AAA', 'NONE'], NOW)
        self.assertEqual([*got], ['AAA'])
        self.assertEqual((got['AAA'].trade_date, got['AAA'].close, got['AAA'].watched), ('20261023', 111.0, False))
        self.assertAlmostEqual(got['AAA'].ema10, 102.0)
        self.assertAlmostEqual(got['AAA'].ema20, 100 + 22 / 21)

    def test_the_last_wedge_of_ten_sessions(self):
        self.bars('OLD', _49='pop')
        self.bars('POP', _50='pop', _59='none')
        self.bars('TWO', _51='pop', _57='drop')
        got = signals(self.db, ['OLD', 'POP', 'TWO'], NOW)
        self.assertEqual({t: (s.wedge, s.wedge_date) for t, s in got.items()},
                         {'OLD': ('', ''), 'POP': ('pop', f'{DAYS[50]:%Y%m%d}'), 'TWO': ('drop', f'{DAYS[57]:%Y%m%d}')})

    def test_a_stock_of_the_watchlist_is_marked(self):
        self.bars()
        self.db.watchlist.insert_one({'_id': 'AAA'})
        self.assertTrue(signals(self.db, ['AAA'], NOW)['AAA'].watched)

    def test_the_fewest_and_the_oldest_bars_of_a_signal(self):
        self.bars(closes=[80.0] + [100.0] * 19, days=DAYS[-25:-5])
        got = signals(self.db, ['AAA'], NOW)['AAA']
        self.assertEqual(got.trade_date, '20261016')
        self.assertAlmostEqual(got.ema20, 100 - 20 * (19 / 21) ** 19)

    def test_an_average_starts_120_bars_back(self):
        days = weekdays(date(2026, 5, 7), 122)
        for ticker, bars in (('AAA', 120), ('BBB', 121)):
            self.bars(ticker, [130.0] + [100.0] * (bars - 1), days[-bars:])
        got = signals(self.db, ['AAA', 'BBB'], NOW)
        self.assertEqual({t: s.ema20 > 100 for t, s in got.items()}, {'AAA': True, 'BBB': False})

    def test_bars_that_mislead_are_no_signal(self):
        self.bars('GONE', days=DAYS[:50])
        self.bars('SPLIT', closes=[100.0] * 50 + [50.0] * 10)
        self.bars('NEW', days=DAYS[-19:])
        self.assertEqual(signals(self.db, ['GONE', 'SPLIT', 'NEW'], NOW), {})


if __name__ == '__main__':
    unittest.main()
