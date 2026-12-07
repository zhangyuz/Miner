import unittest

import numpy as np
import pandas as pd

from dataminer.pit._perf import holm, monthly, sharpe_diff_test, summary


def curve(rets_by_day):
    idx = pd.bdate_range('2020-01-01', periods=len(rets_by_day))
    return pd.Series(np.cumprod(1 + np.asarray(rets_by_day, float)), idx)


class TestSummary(unittest.TestCase):
    def test_monthly_first_month_from_one(self):
        e = curve(np.r_[np.full(23, 0.0), 0.10, np.zeros(21)])      # Jan has 23 sessions in 2020 bdays
        m = monthly(e)
        self.assertAlmostEqual(m.iloc[0], e[e.index.month == 1].iloc[-1] - 1)

    def test_sharpe_and_maxdd_known_series(self):
        e = pd.Series([1.0, 1.2, 0.9, 1.1, 1.5], pd.date_range('2020-01-31', periods=5, freq='ME'))
        s = summary(e, e)
        m = np.array([0.0, 0.2, -0.25, 1.1 / 0.9 - 1, 1.5 / 1.1 - 1])
        self.assertAlmostEqual(s['sharpe'], m.mean() / m.std(ddof=1) * np.sqrt(12))
        self.assertAlmostEqual(s['maxdd'], 0.9 / 1.2 - 1)
        self.assertAlmostEqual(s['beta'], 1.0)
        self.assertAlmostEqual(s['alpha_ann'], 0.0)


class TestSharpeDiff(unittest.TestCase):
    def setUp(self):
        rng = np.random.default_rng(3)
        self.base = rng.normal(0.008, 0.04, 120)

    def test_sharpe_diff_detects_better_series(self):
        r = sharpe_diff_test(self.base + 0.01, self.base, draws=2000)
        self.assertGreater(r['diff'], 0)
        self.assertLess(r['p'], 0.01)
        self.assertLess(r['lo'], r['diff'])
        self.assertGreater(r['hi'], r['diff'])

    def test_identical_series_not_significant(self):
        r = sharpe_diff_test(self.base, self.base, draws=2000)
        self.assertEqual(r['diff'], 0.0)
        self.assertGreater(r['p'], 0.4)

    def test_bootstrap_reproducible(self):
        a = sharpe_diff_test(self.base * 1.1 + 0.001, self.base, draws=500)
        self.assertEqual(a, sharpe_diff_test(self.base * 1.1 + 0.001, self.base, draws=500))


class TestHolm(unittest.TestCase):
    def test_holm_step_down(self):
        self.assertEqual(holm({'A': 0.01, 'B': 0.04, 'C': 0.2}, 0.10), {'A': True, 'B': True, 'C': False})
        self.assertEqual(holm({'A': 0.04, 'B': 0.06}, 0.10), {'A': True, 'B': True})
        self.assertEqual(holm({'A': 0.06, 'B': 0.07}, 0.10), {'A': False, 'B': False})


if __name__ == '__main__':
    unittest.main()
