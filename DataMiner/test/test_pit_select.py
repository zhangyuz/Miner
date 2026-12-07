import json
import tempfile
import unittest
from pathlib import Path

import numpy as np
import pandas as pd

from dataminer.pit._select import (block_bootstrap, cutoffs, explore_window, favourable, monotone, pick, quintile,
                                  write_picks)


class TestQuintiles(unittest.TestCase):
    def test_cutoffs_are_20_to_80_percent(self):
        np.testing.assert_allclose(cutoffs(np.r_[np.arange(1, 101.0), np.nan]), np.percentile(np.arange(1, 101.0),
                                                                                               [20, 40, 60, 80]))

    def test_tie_on_cutoff_goes_lower(self):
        self.assertEqual(quintile(np.array([2.0]), np.array([1.0, 2, 3, 4]))[0], 1)

    def test_nan_is_minus_one(self):
        self.assertEqual(quintile(np.array([np.nan]), np.array([1.0, 2, 3, 4]))[0], -1)

    def test_favourable_low_direction(self):
        q = np.arange(5)
        self.assertEqual(favourable(q, -1).tolist(), [True, True, False, False, False])
        self.assertEqual(favourable(q, +1).tolist(), [False, False, False, True, True])
        self.assertFalse(favourable(np.array([-1]), -1)[0])

    def test_monotone_none_on_empty_quintile(self):
        self.assertIsNone(monotone(np.ones(4), np.array([0, 1, 2, 3]), +1))

    def test_monotone_direction(self):
        q = np.repeat(np.arange(5), 3)
        lift = q * 0.1
        self.assertTrue(monotone(lift, q, +1))
        self.assertFalse(monotone(lift, q, -1))
        self.assertTrue(monotone(-lift, q, -1))


def panel(n_dates=400, per=3, seed=0):
    rng = np.random.default_rng(seed)
    dates = np.repeat(pd.bdate_range('2001-01-01', periods=n_dates).to_numpy(), per)
    return dates, rng


class TestBootstrap(unittest.TestCase):
    def test_bootstrap_detects_clear_difference(self):
        dates, rng = panel()
        kept = rng.random(len(dates)) < 0.5
        x = np.where(kept, 1.0, 0.0) + rng.normal(0, 0.1, len(dates))
        r = block_bootstrap(dates, x, kept, draws=2000)
        self.assertEqual(r['status'], 'ok')
        self.assertAlmostEqual(r['est'], 1.0, delta=0.05)
        self.assertLess(r['p'], 0.01)

    def test_bootstrap_null_is_not_significant(self):
        dates, rng = panel(seed=1)
        kept = rng.random(len(dates)) < 0.5
        r = block_bootstrap(dates, rng.normal(0, 1, len(dates)), kept, draws=2000)
        self.assertGreater(r['p'], 0.05)

    def test_bootstrap_empty_group_inconclusive(self):
        dates, rng = panel()
        r = block_bootstrap(dates, rng.normal(0, 1, len(dates)), np.ones(len(dates), bool), draws=200)
        self.assertEqual(r['status'], 'inconclusive')

    def test_bootstrap_high_redraw_share_inconclusive(self):
        dates, rng = panel(per=1)
        kept = np.zeros(len(dates), bool)
        kept[7] = True
        r = block_bootstrap(dates, rng.normal(0, 1, len(dates)), kept, draws=500)
        self.assertGreater(r['redraw_share'], 0.01)
        self.assertEqual(r['status'], 'inconclusive')

    def test_bootstrap_is_reproducible(self):
        dates, rng = panel()
        kept = rng.random(len(dates)) < 0.5
        x = rng.normal(0, 1, len(dates))
        self.assertEqual(block_bootstrap(dates, x, kept, draws=300), block_bootstrap(dates, x, kept, draws=300))


def table(feature, design_lifts, explored_lifts, p, status='ok'):
    rows = [{'feature': feature, 'universe': u, 'quintile': q, 'lift_mean': v, 'n': 10}
            for u, lifts in (('design', design_lifts), ('explored', explored_lifts)) for q, v in enumerate(lifts)]
    rows.append({'feature': feature, 'universe': 'pooled', 'quintile': -1, 'p': p, 'status': status})
    return pd.DataFrame(rows)


UP, FLAT_BREAK = [0.0, 0.1, 0.2, 0.3, 0.4], [0.0, 0.3, 0.2, 0.3, 0.4]


class TestPick(unittest.TestCase):
    def test_pick_requires_both_universes_and_p(self):
        self.assertFalse(pick(table('F1', UP, FLAT_BREAK, 0.001))['F1']['picked'])
        self.assertFalse(pick(table('F1', UP, UP, 0.03))['F1']['picked'])
        self.assertTrue(pick(table('F1', UP, UP, 0.01))['F1']['picked'])

    def test_pick_follows_feature_direction(self):
        self.assertFalse(pick(table('F2', UP, UP, 0.001))['F2']['picked'])
        self.assertTrue(pick(table('F2', UP[::-1], UP[::-1], 0.001))['F2']['picked'])

    def test_inconclusive_bootstrap_not_picked(self):
        self.assertFalse(pick(table('F1', UP, UP, 0.001, 'inconclusive'))['F1']['picked'])

    def test_empty_quintile_not_picked(self):
        t = table('F1', UP, UP, 0.001)
        t = t[~((t.universe == 'explored') & (t.quintile == 2))]
        res = pick(t)['F1']
        self.assertFalse(res['picked'])
        self.assertIn('inconclusive', res['reason'])

    def test_f8_never_picked(self):
        self.assertFalse(pick(table('F8', UP, UP, 0.0001))['F8']['picked'])


class TestExploreWindow(unittest.TestCase):
    def test_explore_window(self):
        T = pd.Timestamp
        self.assertTrue(explore_window(T('2018-02-28'), T('2018-04-30')))
        self.assertFalse(explore_window(T('2018-02-28'), T('2018-05-01')))
        self.assertFalse(explore_window(T('2018-03-01'), T('2018-03-20')))
        self.assertFalse(explore_window(T('2018-02-28'), pd.NaT))


class TestWritePicks(unittest.TestCase):
    def test_write_picks_once(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / 'entry_picks.json'
            write_picks(path, {'F1': {'direction': 1}})
            self.assertEqual(json.loads(path.read_text())['F1']['direction'], 1)
            with self.assertRaises(FileExistsError):
                write_picks(path, {'F1': {'direction': -1}})
            self.assertEqual(json.loads(path.read_text())['F1']['direction'], 1)


if __name__ == '__main__':
    unittest.main()
