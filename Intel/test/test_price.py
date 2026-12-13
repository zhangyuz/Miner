"""WP5.2 basket weights and price confirmation (synthetic bars in the per-test database)."""
import math
import random
import unittest
from datetime import date, datetime, timedelta

from intel.config import DEFAULTS, load_settings, save_overrides
from intel.contracts import BasketMember, Theme, ThemeMetric
from intel.scoring.price import basket_weights

from _intel_testdb import IntelDbTestCase

CAP = DEFAULTS.theme.basket_max_weight


def _sums(members):
    return sum(m.weight for m in members)


class BasketWeightsTest(unittest.TestCase):
    def test_proportional_when_cap_not_binding(self):
        counts = {f'T{i}': 3 for i in range(10)}
        members = basket_weights(counts, max_weight=CAP)
        self.assertEqual(len(members), 10)
        for m in members:
            self.assertAlmostEqual(m.weight, 0.1)
        self.assertAlmostEqual(_sums(members), 1.0)

    def test_cap_redistributes(self):
        counts = {'A': 50, 'B': 10, 'C': 10, 'D': 10, 'E': 10, 'F': 10}
        weights = {m.symbol: m.weight for m in basket_weights(counts, max_weight=CAP)}
        self.assertEqual(weights['A'], 0.25)
        for sym in 'BCDEF':
            self.assertAlmostEqual(weights[sym], 0.15)
        self.assertAlmostEqual(sum(weights.values()), 1.0)

    def test_cap_cascades(self):
        counts = {'A': 40, 'B': 30, 'C': 10, 'D': 10, 'E': 10}
        weights = {m.symbol: m.weight for m in basket_weights(counts, max_weight=CAP)}
        self.assertEqual(weights['A'], 0.25)
        self.assertEqual(weights['B'], 0.25)
        for sym in 'CDE':
            self.assertAlmostEqual(weights[sym], 1 / 6)
        self.assertAlmostEqual(sum(weights.values()), 1.0)

    def test_small_basket_sums_below_one(self):
        members = basket_weights({'A': 3, 'B': 1}, max_weight=CAP)
        self.assertEqual([(m.symbol, m.weight) for m in members], [('A', 0.25), ('B', 0.25)])
        self.assertAlmostEqual(_sums(members), 0.5)

    def test_deterministic_order(self):
        counts = {'MU': 5, 'AMD': 9, 'NVDA': 9, 'TSM': 2, 'AVGO': 5, 'INTC': 1}
        expected = basket_weights(counts, max_weight=CAP)
        rng = random.Random(7)
        for _ in range(5):
            keys = list(counts)
            rng.shuffle(keys)
            self.assertEqual(basket_weights({k: counts[k] for k in keys}, max_weight=CAP), expected)
        order = [(-m.weight, m.symbol) for m in expected]
        self.assertEqual(order, sorted(order))
        self.assertEqual([m.symbol for m in expected][:2], ['AMD', 'NVDA'])

    def test_bad_counts_dropped_and_symbols_merged(self):
        counts = {'$nvda': 2, 'NVDA': 2, 'ZERO': 0, 'NEG': -1, 'NAN': float('nan'),
                  'INF': float('inf'), 'AMD': 4, 'MU': 4, 'TSM': 4}
        members = basket_weights(counts, max_weight=CAP)
        self.assertEqual(sorted(m.symbol for m in members), ['AMD', 'MU', 'NVDA', 'TSM'])
        for m in members:
            self.assertAlmostEqual(m.weight, 0.25)

    def test_max_members_keeps_top(self):
        counts = {'A': 9, 'B': 5, 'C': 5, 'D': 5, 'E': 1}
        members = basket_weights(counts, max_weight=CAP, max_members=3)
        self.assertEqual(sorted(m.symbol for m in members), ['A', 'B', 'C'])
        self.assertAlmostEqual(_sums(members), 0.75)

    def test_min_members_returns_empty(self):
        self.assertEqual(basket_weights({'A': 1, 'B': 1}, max_weight=CAP, min_members=3), [])
        self.assertEqual(basket_weights({}, max_weight=CAP), [])
        self.assertEqual(basket_weights({'A': 0}, max_weight=CAP), [])

    def test_output_valid_for_theme(self):
        rng = random.Random(11)
        for n in range(1, 25):
            counts = {f'S{i}': rng.choice([1, 1, 2, 3, 50, 0.5]) for i in range(n)}
            members = basket_weights(counts, max_weight=CAP)
            self.assertTrue(all(0 < m.weight <= CAP for m in members))
            self.assertLessEqual(_sums(members), 1.0 + 1e-9)
            if n >= 4:
                self.assertAlmostEqual(_sums(members), 1.0)
            now = datetime(2026, 12, 11)
            Theme(theme_id='th_0123456789ab', name_zh='主题', name_en='Theme', basket=members,
                  first_seen=now, last_active=now)


class PriceCfgTest(IntelDbTestCase):
    def test_price_cfg_defaults_and_override(self):
        cfg = DEFAULTS.price
        self.assertEqual((cfg.benchmark, cfg.short_window, cfg.long_window, cfg.change_lag),
                         ('SPY', 5, 20, 5))
        self.assertEqual((cfg.ma_short, cfg.ma_long, cfg.volume_recent, cfg.volume_baseline),
                         (20, 50, 5, 50))
        save_overrides(self.db, {'price': {'change_lag': 10}})
        self.assertEqual(load_settings(self.db).price.change_lag, 10)
        with self.assertRaises(ValueError):
            save_overrides(self.db, {'price': {'rs_basis': 'median'}})
        with self.assertRaises(ValueError):
            save_overrides(self.db, {'price': {'min_coverage': 0}})


if __name__ == '__main__':
    unittest.main()
