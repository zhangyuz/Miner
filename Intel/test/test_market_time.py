from __future__ import annotations

import unittest
from datetime import date

from intel.market_time import trading_day


class TradingDayTest(unittest.TestCase):
    def test_weekends_and_holidays_are_no_trading_days(self):
        for day, expected in (
                (date(2026, 12, 24), True), (date(2026, 12, 25), False), (date(2026, 12, 26), False),
                (date(2026, 12, 31), True), (date(2027, 1, 1), False), (date(2027, 1, 3), False), (date(2027, 1, 4), True),
                (date(2027, 3, 26), False), (date(2027, 7, 5), False)):
            with self.subTest(day=day):
                self.assertIs(trading_day(day), expected)


if __name__ == '__main__':
    unittest.main()
