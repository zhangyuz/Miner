import unittest

import numpy as np
import pandas as pd

from dataminer.pit._features import entry_features, sector_breadth


def bars(close, volume=None, open_=None, high=None, low=None):
    close = np.asarray(close, float)
    n = len(close)
    idx = pd.bdate_range('2001-01-01', periods=n)
    return pd.DataFrame({'open': close if open_ is None else open_, 'high': close * 1.01 if high is None else high,
                         'low': close * 0.99 if low is None else low, 'close': close,
                         'volume': np.full(n, 1000.0) if volume is None else volume}, index=idx)


class TestEntryFeatures(unittest.TestCase):
    def test_f1_is_one_on_a_new_252_high(self):
        b = bars(np.linspace(10, 50, 300))
        b['high'] = b['close']
        self.assertAlmostEqual(entry_features(b)['F1'].iloc[-1], 1.0)

    def test_f2_ignores_the_signal_bar(self):
        v = np.full(120, 1000.0)
        v[-1] = 10000.0
        f = entry_features(bars(np.linspace(10, 20, 120), volume=v))
        self.assertAlmostEqual(f['F2'].iloc[-1], 1.0)
        self.assertAlmostEqual(f['F3'].iloc[-1], 10.0)

    def test_f4_is_absolute_gap(self):
        c = np.full(10, 100.0)
        o = c.copy()
        o[5], o[6] = 97.0, 103.0
        f = entry_features(bars(c, open_=o))
        self.assertAlmostEqual(f['F4'].iloc[5], 0.03)
        self.assertAlmostEqual(f['F4'].iloc[6], 0.03)

    def test_f5_flat_bar_is_half(self):
        c = np.full(5, 10.0)
        f = entry_features(bars(c, high=c, low=c))
        self.assertEqual(f['F5'].iloc[-1], 0.5)

    def test_f7_counts_sessions_since_high(self):
        c = np.concatenate([np.linspace(10, 50, 301), np.linspace(49, 40, 10)])
        b = bars(c)
        b['high'] = b['close']
        f = entry_features(b)
        self.assertEqual(f['F7'].iloc[310], 10)
        self.assertEqual(f['F7'].iloc[300], 0)

    def test_f7_high_set_before_the_first_full_window(self):
        c = np.concatenate([np.linspace(10, 50, 101), np.linspace(49, 30, 220)])  # max at bar 100, then falls
        b = bars(c)
        b['high'] = b['close']
        f = entry_features(b)
        self.assertEqual(f['F7'].iloc[300], 200)
        self.assertEqual(f['F7'].iloc[251], 151)

    def test_short_history_is_nan(self):
        f = entry_features(bars(np.linspace(10, 20, 100)))
        for k in ('F1', 'F6', 'F7'):
            self.assertTrue(np.isnan(f[k].iloc[-1]), k)
        self.assertTrue(f['F2'].iloc[:50].isna().all())
        self.assertTrue(f['F3'].iloc[:50].isna().all())
        self.assertFalse(np.isnan(f['F3'].iloc[50]))


class TestSectorBreadth(unittest.TestCase):
    def test_sector_breadth_share(self):
        idx = pd.bdate_range('2001-01-01', periods=80)
        up, down = np.linspace(10, 20, 80), np.linspace(20, 10, 80)
        short = np.r_[np.full(50, np.nan), np.linspace(10, 20, 30)]
        closes = pd.DataFrame({'a': up, 'b': up, 'c': down, 'd': short}, index=idx)
        out = sector_breadth(closes, {'a': 'A', 'b': 'A', 'c': 'A', 'd': 'A'})
        self.assertAlmostEqual(out['A'].iloc[-1], 2 / 3)


if __name__ == '__main__':
    unittest.main()
