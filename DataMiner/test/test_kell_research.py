"""Research helpers for the Kell book-rules test: R outcomes, matched controls, statistics. No database."""
from unittest import TestCase

import numpy as np
import pandas as pd
from dataminer.swing._kell_research import (clustered_diff, clustered_mean, dose_response, fe_two_way, holm,
                                            match_controls, net_r, trade_r)

ATR = np.full(4, 4.0)


def path(opens, lows, closes, ema20=None):
    n = len(opens)
    e20 = np.full(n, 50.0) if ema20 is None else np.asarray(ema20, float)
    return np.asarray(opens, float), np.asarray(lows, float), np.asarray(closes, float), e20, np.full(n, 4.0)


class TradeRTest(TestCase):
    def test_stop_is_minus_one_r(self):
        o, lo, c, e20, atr = path([100, 100, 101, 101], [99, 94, 100, 100], [100, 98, 101, 101])
        ret, risk = trade_r(o, lo, c, e20, atr, 0, 95.0)
        self.assertAlmostEqual(ret / risk, -1.0)
        self.assertAlmostEqual(risk, 0.05)

    def test_gap_through_stop_fills_at_the_open(self):
        o, lo, c, e20, atr = path([100, 100, 93, 93], [99, 99, 92, 92], [100, 101, 93, 93])
        ret, risk = trade_r(o, lo, c, e20, atr, 0, 95.0)
        self.assertAlmostEqual(ret / risk, -1.4)

    def test_skipped_or_unfinished_is_nan(self):
        o, lo, c, e20, atr = path([100, 95.5, 96, 96], [99, 95.2, 95.5, 95.5], [100, 96, 96, 96])
        self.assertTrue(np.isnan(trade_r(o, lo, c, e20, atr, 0, 95.0)[0]))   # opens within 0.25 ATR of the stop
        o, lo, c, e20, atr = path([100, 100, 101, 102], [99, 99, 100, 101], [100, 101, 102, 103])
        self.assertTrue(np.isnan(trade_r(o, lo, c, e20, atr, 0, 95.0)[0]))   # still open at the last bar

    def test_net_r_subtracts_cost_in_r_units(self):
        self.assertAlmostEqual(net_r(0.10, 0.05, 0.001), 1.96)


def flat_data(n=40, price=100.0, dv=60e6):
    """A quiet ticker whose trades exit on the time cap; enough bars for any signal bar < 5."""
    o = np.full(n, price)
    lo = np.full(n, price * 0.995)
    c = np.full(n, price)
    return o, lo, c, np.full(n, price * 0.98), np.full(n, 1.0), np.full(n, dv)


class MatchControlsTest(TestCase):
    def setUp(self):
        self.date = pd.Timestamp('2020-03-02')
        self.data = {t: flat_data() for t in ('SIG', 'NEAR_UP', 'FAR_UP', 'NEAR_DOWN')}
        self.pool = {self.date: [('NEAR_UP', 2, 0.55, True), ('FAR_UP', 2, 0.80, True),
                                 ('NEAR_DOWN', 2, 0.52, False), ('SIG', 2, 0.50, True)]}

    def signals(self, uptrend):
        return pd.DataFrame([{'ticker': 'SIG', 'i': 2, 'date': self.date, 'rs': 0.50, 'd_atr': 2.0,
                              'uptrend': uptrend, 'ret': 0.04, 'risk': 0.02, 'dv': 60e6}])

    def test_same_date_rs_band_and_uptrend_rule(self):
        up = match_controls(self.signals(True), self.pool, self.data)
        self.assertEqual(up['n_ctrl'].iat[0], 1)                  # NEAR_UP only
        down = match_controls(self.signals(False), self.pool, self.data)
        self.assertEqual(down['n_ctrl'].iat[0], 2)                # NEAR_UP and NEAR_DOWN; FAR_UP out of band
        row = up.iloc[0]
        self.assertAlmostEqual(row['net'], 0.04 - 2 * 0.0005)
        self.assertAlmostEqual(row['net_r'], (0.04 - 0.001) / 0.02)
        self.assertAlmostEqual(row['lift'], row['net'] - row['ctrl_net'])
        self.assertAlmostEqual(row['lift_r'], row['net_r'] - row['ctrl_net_r'])

    def test_control_rows_are_kept_for_the_regression(self):
        kept = []
        out = match_controls(self.signals(False), self.pool, self.data, controls=kept)
        self.assertEqual(sorted(r['ticker'] for r in kept), ['NEAR_DOWN', 'NEAR_UP'])
        self.assertEqual(set(kept[0]), {'ticker', 'date', 'net_r', 'rs', 'd_atr', 'atr_pct', 'signal_ticker'})
        self.assertAlmostEqual(np.mean([r['net_r'] for r in kept]), out['ctrl_net_r'].iat[0])
        self.assertAlmostEqual(kept[0]['atr_pct'], 0.01)

    def test_signal_without_controls_is_dropped(self):
        pool = {self.date: [('FAR_UP', 2, 0.80, True)]}
        self.assertTrue(match_controls(self.signals(True), pool, self.data).empty)


class StatsTest(TestCase):
    def test_clustered_mean(self):
        x = np.array([1.0, 2.0, 3.0, 6.0])
        clusters = np.array([0, 0, 1, 1])
        mean, t = clustered_mean(x, clusters)
        sums = np.array([(1 - 3) + (2 - 3), (3 - 3) + (6 - 3)])
        self.assertAlmostEqual(mean, 3.0)
        self.assertAlmostEqual(t, 3.0 / (np.sqrt((sums ** 2).sum()) / 4))

    def test_clustered_diff_is_two_means_with_hc0_per_row(self):
        rng = np.random.default_rng(1)
        x = rng.normal(size=60)
        kept = np.arange(60) < 25
        diff, t = clustered_diff(x, kept, np.arange(60))
        a, b = x[kept], x[~kept]
        self.assertAlmostEqual(diff, a.mean() - b.mean())
        se = np.sqrt(a.var() / len(a) + b.var() / len(b))
        self.assertAlmostEqual(t, diff / se)

    def test_fe_two_way_recovers_slope_with_date_effects(self):
        rng = np.random.default_rng(0)
        n = 2000
        date, ticker = rng.integers(0, 50, n), rng.integers(0, 40, n)
        x = rng.normal(size=n) + 0.5 * date / 50
        y = 3 * x + rng.normal(size=50)[date] * 5 + rng.normal(size=n)
        coef, se = fe_two_way(y, x[:, None], date, date, ticker)
        self.assertLess(abs(coef[0] - 3), 0.1)
        self.assertGreater(se[0], 0)

    def test_holm(self):
        p = {'a': 0.01, 'b': 0.04, 'c': 0.03}
        self.assertEqual(holm(p, 0.10), {'a': True, 'b': True, 'c': True})
        self.assertEqual(holm(p, 0.05), {'a': True, 'b': False, 'c': False})

    def test_dose_response_monotone(self):
        x = np.arange(100.0)
        table, rho, p = dose_response(x, x * 0.01)
        self.assertAlmostEqual(rho, 1.0)
        self.assertEqual(list(table['n']), [20] * 5)
        self.assertTrue(table['lift'].is_monotonic_increasing)

    def test_fe_two_way_with_one_dimension_twice_is_one_way(self):
        rng = np.random.default_rng(2)
        n = 300
        fe, cl = rng.integers(0, 10, n), rng.integers(0, 30, n)
        x = rng.normal(size=n)
        y = 2 * x + rng.normal(size=10)[fe] + rng.normal(size=30)[cl] + rng.normal(size=n)
        coef, se = fe_two_way(y, x[:, None], fe, cl, cl)
        xd = x - pd.Series(x).groupby(fe).transform('mean').to_numpy()
        yd = y - pd.Series(y).groupby(fe).transform('mean').to_numpy()
        b = (xd @ yd) / (xd @ xd)
        scores = pd.Series(xd * (yd - b * xd)).groupby(cl).sum().to_numpy()
        self.assertAlmostEqual(coef[0], b)
        self.assertAlmostEqual(se[0], np.sqrt((scores ** 2).sum()) / (xd @ xd))
