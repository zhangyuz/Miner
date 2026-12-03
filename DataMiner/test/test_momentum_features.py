"""Momentum breakout: PRD §04 features and RS percentile. No database."""
from unittest import TestCase

import numpy as np
import pandas as pd
from dataminer.momentum import MomentumConfig, add_features, rs_percentile

CFG = MomentumConfig()


def bars(closes, high_mult=1.0, low_mult=1.0, raw_close=None, raw_volume=1.0, start='2024-01-01'):
    c = pd.Series(np.asarray(closes, float), index=pd.bdate_range(start, periods=len(closes)))
    return pd.DataFrame({'open': c, 'high': c * high_mult, 'low': c * low_mult, 'close': c,
                         'volume': 1.0, 'raw_close': c if raw_close is None else raw_close,
                         'raw_volume': raw_volume})


class TestRsPercentile(TestCase):
    def test_strongest_is_one_weakest_is_zero(self):
        p = rs_percentile(pd.DataFrame([[0.10, 0.50, 0.30]], columns=list('ABC')), min_n=2).iloc[0]
        self.assertEqual(p['B'], 1.0)
        self.assertEqual(p['A'], 0.0)
        self.assertEqual(p['C'], 0.5)

    def test_ties_share_average_rank(self):
        p = rs_percentile(pd.DataFrame([[0.10, 0.50, 0.30, 0.30]], columns=list('ABCD')), min_n=2).iloc[0]
        self.assertAlmostEqual(p['C'], (2.5 - 1) / 3)
        self.assertAlmostEqual(p['D'], p['C'])

    def test_nan_names_are_not_counted(self):
        p = rs_percentile(pd.DataFrame([[0.1, np.nan, 0.3]], columns=list('ABC')), min_n=2).iloc[0]
        self.assertEqual(p['C'], 1.0)
        self.assertTrue(np.isnan(p['B']))

    def test_rs_needs_100_names(self):
        r = pd.DataFrame(np.random.default_rng(0).normal(size=(2, 99)))
        self.assertTrue(rs_percentile(r, min_n=100).isna().all().all())

    def test_exactly_100_names_is_enough(self):
        r = pd.DataFrame(np.arange(100, dtype=float)[None, :])
        p = rs_percentile(r, min_n=100).iloc[0]
        self.assertEqual(p[99], 1.0)


class TestAddFeatures(TestCase):
    def test_returns_over_each_window(self):
        f = add_features(bars(np.arange(1, 201)), CFG)
        self.assertAlmostEqual(f['r21'].iloc[150], 151 / 130 - 1)
        self.assertAlmostEqual(f['r63'].iloc[150], 151 / 88 - 1)
        self.assertAlmostEqual(f['r126'].iloc[150], 151 / 25 - 1)
        self.assertTrue(np.isnan(f['r21'].iloc[20]))

    def test_sma_values(self):
        f = add_features(bars(np.arange(1, 101)), CFG)
        self.assertAlmostEqual(f['sma10'].iloc[9], 5.5)
        self.assertAlmostEqual(f['sma20'].iloc[19], 10.5)
        self.assertAlmostEqual(f['sma50'].iloc[49], 25.5)
        self.assertTrue(np.isnan(f['sma10'].iloc[8]))

    def test_adr_is_mean_high_over_low_minus_one(self):
        f = add_features(bars(np.full(30, 100.0), high_mult=1.05, low_mult=1.0), CFG)
        self.assertAlmostEqual(f['adr20'].iloc[25], 0.05)

    def test_addv_uses_raw_close_and_raw_volume(self):
        b = bars(np.full(30, 10.0), raw_close=40.0, raw_volume=25_000.0)
        f = add_features(b, CFG)
        self.assertAlmostEqual(f['addv20'].iloc[25], 1_000_000.0)
        self.assertAlmostEqual(f['adv20'].iloc[25], 25_000.0)

    def test_atr_is_wilder_seeded_with_simple_mean(self):
        closes = np.full(16, 100.0)
        b = bars(closes)
        spans = np.arange(1, 17, dtype=float)
        b['high'], b['low'] = 100 + spans / 2, 100 - spans / 2
        f = add_features(b, CFG)
        self.assertAlmostEqual(f['tr'].iloc[4], 5.0)
        self.assertTrue(np.isnan(f['atr14'].iloc[12]))
        self.assertAlmostEqual(f['atr14'].iloc[13], 7.5)
        self.assertAlmostEqual(f['atr14'].iloc[14], (7.5 * 13 + 15) / 14)

    def test_true_range_uses_previous_close_gap(self):
        b = bars([100.0, 110.0])
        b.loc[b.index[1], ['high', 'low']] = [112.0, 108.0]
        f = add_features(b, CFG)
        self.assertAlmostEqual(f['tr'].iloc[1], 12.0)  # high - prev close

    def test_nan_inside_window_propagates_never_zero(self):
        closes = np.arange(1, 81, dtype=float)
        closes[30] = np.nan
        f = add_features(bars(closes), CFG)
        self.assertTrue(np.isnan(f['r21'].iloc[30]))
        self.assertTrue(np.isnan(f['r21'].iloc[51]))
        self.assertFalse(np.isnan(f['r21'].iloc[52]))
        self.assertTrue(f['sma10'].iloc[30:40].isna().all())
        self.assertFalse(np.isnan(f['sma10'].iloc[40]))
