"""Loose exits for the Kell loose-exits test (docs/superpowers/specs/2026-12-06-kell-loose-exits-design.md). No database."""
from unittest import TestCase

import numpy as np
import pandas as pd
from dataminer.swing import kell_frame
from dataminer.swing._kell_loose import GRID, loose_exit, parse
from dataminer.swing._kell_research import trade_r


def flat(n, close=100.0, ema20=99.0, sma50=98.0):
    """Flat bars: open = close = 100, low 99.5, ATR 1; trail lines below the close."""
    c = np.full(n, close)
    return dict(o=c.copy(), lo=c - 0.5, c=c, ema20=np.full(n, ema20), sma50=np.full(n, sma50), atr=np.ones(n))


def run(bars, trail, cap, i=0, stop=90.0):
    return loose_exit(bars['o'], bars['lo'], bars['c'], bars['ema20'], bars['sma50'], bars['atr'], i, stop, trail, cap)


class LooseExitTest(TestCase):
    def test_grid_names(self):
        self.assertEqual(len(GRID), 8)
        self.assertIn('ema20/30', GRID)
        self.assertEqual(parse('sma50/none'), ('sma50', None))
        self.assertEqual(parse('ema20/120'), ('ema20', 120))

    def test_e0_parity_with_trade_r(self):
        rng = np.random.default_rng(11)
        checked = 0
        for _ in range(300):
            n = 300
            c = 100 * np.exp(np.cumsum(rng.normal(0, 0.02, n)))
            o = c * np.exp(rng.normal(0, 0.01, n))
            h = np.maximum(o, c) * (1 + rng.uniform(0, 0.02, n))
            lo = np.minimum(o, c) * (1 - rng.uniform(0, 0.02, n))
            raw = pd.DataFrame({'open': o, 'high': h, 'low': lo, 'close': c, 'volume': rng.uniform(1e5, 1e6, n)},
                               index=pd.bdate_range('2020-01-01', periods=n))
            f = kell_frame(raw, market_ok=None, rs_rank=None, market_close=None)
            a = {k: f[k].to_numpy(float) for k in ('open', 'low', 'close', 'ema20', 'sma50', 'atr')}
            for i in range(250, n, 7):
                stop = a['low'][i] - 0.5 * a['atr'][i]
                res = loose_exit(a['open'], a['low'], a['close'], a['ema20'], a['sma50'], a['atr'], i, stop, 'ema20', 30)
                ref = trade_r(a['open'], a['low'], a['close'], a['ema20'], a['atr'], i, stop)
                np.testing.assert_allclose([res.ret, res.risk], ref, rtol=0, atol=1e-12, equal_nan=True)
                checked += not np.isnan(ref[0])
        self.assertGreater(checked, 1000)

    def test_sma50_holds_through_ema20_break(self):
        b = flat(100)
        b['c'][10] = 98.5                      # below EMA20 (99), above SMA50 (98)
        b['c'][20] = 97.5                      # below SMA50
        self.assertEqual(run(b, 'ema20', 60).exit, 11)
        res = run(b, 'sma50', 60)
        self.assertEqual((res.exit, res.reason), (21, 'trail'))

    def test_sma50_trail_is_min_of_both(self):
        b = flat(100, ema20=98.0, sma50=101.0)   # close 100: above EMA20, below SMA50
        b['c'][10] = 97.5                         # first close below EMA20
        self.assertEqual(run(b, 'sma50', 60).exit, 11)
        self.assertEqual(run(b, 'ema20', 60).exit, 11)

    def test_sma50_nan_falls_back_to_ema20(self):
        b = flat(100)
        b['sma50'][:] = np.nan
        b['c'][10] = 98.5
        self.assertEqual(run(b, 'sma50', 60), run(b, 'ema20', 60))

    def test_cap_time_exit(self):
        b = flat(200)
        for cap in (60, 120):
            res = run(b, 'sma50', cap)
            self.assertEqual((res.exit, res.reason), (cap + 1, 'time'))

    def test_no_cap_runs_past_120(self):
        b = flat(400)
        b['c'][200] = 97.0
        res = run(b, 'ema20', None)
        self.assertEqual((res.exit, res.reason), (201, 'trail'))

    def test_no_cap_runs_to_data_end_is_open(self):
        res = run(flat(400), 'sma50', None)
        self.assertEqual((res.exit, res.reason), (-1, 'open'))
        self.assertTrue(np.isnan(res.ret))

    def test_stop_fills_at_min_stop_open(self):
        b = flat(100)
        b['o'][5], b['lo'][5] = 85.0, 84.0
        res = run(b, 'ema20', None)
        self.assertEqual((res.exit, res.reason), (5, 'stop'))
        self.assertAlmostEqual(res.ret, 85.0 / 100 - 1)

    def test_skipped_within_quarter_atr(self):
        self.assertEqual(run(flat(100), 'ema20', 60, stop=99.9).reason, 'skipped')

    def test_unknown_trail_raises(self):
        with self.assertRaises(ValueError):
            run(flat(100), 'sma200', 60)
