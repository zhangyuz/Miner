import unittest

from pandas import DataFrame

from browserscraper._hsi_pe import derive_daily_pe, parse_pe_table

ANCHORS = {'20261101': 12.0, '20261201': 13.0}           # 11-01 is a Sunday
CLOSES = {'20261030': 25000.0, '20261102': 25500.0, '20261103': 25250.0,
          '20261201': 26000.0, '20261202': 26520.0}
DAYS = ['20261030', '20261102', '20261103', '20261104', '20261201', '20261202']


class HsiPeDeriveTest(unittest.TestCase):
    def test_weekend_anchor_uses_previous_trading_close(self):
        self.assertEqual(derive_daily_pe(ANCHORS, CLOSES, DAYS)['20261102'], 12.24)   # 12 * 25500 / 25000

    def test_anchor_day_itself_is_not_derived(self):
        self.assertNotIn('20261201', derive_daily_pe(ANCHORS, CLOSES, DAYS))

    def test_new_anchor_takes_over(self):
        self.assertEqual(derive_daily_pe(ANCHORS, CLOSES, DAYS)['20261202'], 13.26)   # 13 * 26520 / 26000

    def test_day_without_close_is_skipped(self):
        self.assertNotIn('20261104', derive_daily_pe(ANCHORS, CLOSES, DAYS))

    def test_no_value_before_first_anchor(self):
        self.assertNotIn('20261030', derive_daily_pe(ANCHORS, CLOSES, DAYS))

    def test_parse_pe_table(self):
        raw = DataFrame({'Date': ['2026-12-01', '2026-11-01', '2026-10-01'], 'Value': ['13.0', '12.0', '11.5'],
                         'YOY (%)': ['5.2%', '-', '-3.1%']})
        self.assertEqual(parse_pe_table(raw).to_dict('records'),
                         [{'day': '20261001', 'pe': 11.5, 'yoy_change': -3.1},
                          {'day': '20261101', 'pe': 12.0, 'yoy_change': 0.0},
                          {'day': '20261201', 'pe': 13.0, 'yoy_change': 5.2}])


if __name__ == '__main__':
    unittest.main()
