import unittest

import numpy as np
import pandas as pd

from dataminer.momentum import cost_per_side
from dataminer.pit._lift import match, pit_exit, trade, tradable
from dataminer.swing._kell_loose import loose_exit
from dataminer.swing._kell_research import net_r


def walk(seed, n=200, start=100.0):
    rng = np.random.default_rng(seed)
    c = start * np.exp(np.cumsum(rng.normal(0.001, 0.02, n)))
    o = c * (1 + rng.normal(0, 0.005, n))
    lo = np.minimum(o, c) * (1 - np.abs(rng.normal(0, 0.01, n)))
    ema20 = pd.Series(c).ewm(span=20, adjust=False).mean().to_numpy()
    sma50 = pd.Series(c).rolling(50).mean().to_numpy()
    return {'open': o, 'low': lo, 'close': c, 'ema20': ema20, 'sma50': sma50, 'atr': c * 0.02,
            'dv': np.full(n, 1e12)}


DAY = pd.Timestamp('2010-06-01')


class TestTradable(unittest.TestCase):
    def test_tradable_zero_cost_is_identity(self):
        ret, risk = tradable(0.1, 0.05, 0.0)
        self.assertAlmostEqual(ret, 0.1, places=12)
        self.assertAlmostEqual(risk, 0.05, places=12)

    def test_tradable_raises_entry(self):
        ret, risk = tradable(0.10, 0.05, 0.01)
        self.assertAlmostEqual(ret, 1.10 / 1.01 - 1, places=9)
        self.assertAlmostEqual(ret, 0.0891, places=4)
        self.assertAlmostEqual(risk, 1 - 0.95 / 1.01, places=9)

    def test_tradable_nan_passes_through(self):
        self.assertTrue(all(np.isnan(x) for x in tradable(np.nan, np.nan, 0.01)))


class TestTrade(unittest.TestCase):
    def test_trade_matches_loose_exit_with_tradable_fill(self):
        a = walk(1)
        i = 60
        stop = a['close'][i] - 2 * a['atr'][i]
        r = loose_exit(a['open'], a['low'], a['close'], a['ema20'], a['sma50'], a['atr'], i, stop, 'ema20', 30)
        c = cost_per_side(a['dv'][i])
        got = trade(a, i, stop, 'ema20', 30)
        self.assertEqual(got['exit_bar'], r.exit)
        self.assertAlmostEqual(got['net_r'], net_r(*tradable(r.ret, r.risk, c), c))

    def test_open_trade_is_none(self):
        a = walk(2)
        self.assertIsNone(trade(a, len(a['close']) - 1, a['close'][-1] * 0.9, 'ema20', 30))

    def test_skipped_trade_is_none(self):
        a = walk(3)
        i = 60
        self.assertIsNone(trade(a, i, a['open'][i + 1] - 0.01, 'ema20', 30))


def setup_pool(order):
    arrays = {t: walk(k + 10) for k, t in enumerate(['S', 'A', 'B', 'C', 'D'])}
    pool = {DAY: [(t, 60, 0.9) for t in order]}
    sig = pd.DataFrame([{'ticker': 'S', 'i': 60, 'date': DAY, 'rs': 0.9, 'd_atr': 2.0, 'net_r': 1.0}])
    return sig, pool, arrays


class TestMatch(unittest.TestCase):
    def test_control_order_is_sorted_then_seeded(self):
        s1, p1, a = setup_pool(['A', 'B', 'C', 'D'])
        s2, p2, _ = setup_pool(['D', 'C', 'B', 'A'])
        m1 = match(s1, p1, a, 'ema20', 30, k=2)
        m2 = match(s2, p2, a, 'ema20', 30, k=2)
        self.assertEqual(m1['ctrl_r'].iloc[0], m2['ctrl_r'].iloc[0])
        self.assertEqual(m1.attrs['controls'], m2.attrs['controls'])

    def test_seed_is_utf8_ticker_and_iso_date(self):
        import zlib
        s, p, a = setup_pool(['A', 'B', 'C', 'D'])
        cands = sorted(p[DAY])
        np.random.default_rng(zlib.crc32('S2010-06-01'.encode('utf-8'))).shuffle(cands)
        m = match(s, p, a, 'ema20', 30, k=1)
        self.assertEqual(m.attrs['controls'][0][1], cands[0][0])

    def test_band_and_self_excluded(self):
        arrays = {t: walk(k + 10) for k, t in enumerate(['S', 'A'])}
        sig = pd.DataFrame([{'ticker': 'S', 'i': 60, 'date': DAY, 'rs': 0.9, 'd_atr': 2.0, 'net_r': 1.0}])
        m = match(sig, {DAY: [('S', 60, 0.9), ('A', 60, 0.79)]}, arrays, 'ema20', 30)
        self.assertEqual(len(m), 0)
        self.assertEqual(m.attrs['no_control'], 1)

    def test_first_k_finished_only(self):
        s, p, a = setup_pool(['A', 'B', 'C', 'D'])
        a['A'] = walk(99, n=62)            # bar 60 + 1 is the last bar: the trade never finishes
        m = match(s, p, a, 'ema20', 30, k=3)
        self.assertEqual(m['n_ctrl'].iloc[0], 3)
        self.assertNotIn('A', [c for _, c in m.attrs['controls']])

    def test_lift_is_signal_minus_mean_control(self):
        s, p, a = setup_pool(['A', 'B'])
        m = match(s, p, a, 'ema20', 30, k=10)
        self.assertAlmostEqual(m['lift'].iloc[0], 1.0 - m['ctrl_r'].iloc[0])

    def test_no_control_signal_counted(self):
        s, _, a = setup_pool([])
        m = match(s, {}, a, 'ema20', 30)
        self.assertEqual(len(m), 0)
        self.assertEqual(m.attrs['no_control'], 1)


def flat(n=60, price=100.0):
    """Flat bars with EMA20 below the close (no trail exit) and a 2% ATR."""
    c = np.full(n, price)
    return {'open': c.copy(), 'low': c * 0.99, 'close': c.copy(), 'ema20': c * 0.9, 'sma50': c * 0.9,
            'atr': c * 0.02, 'dv': np.full(n, 1e12)}


class TestPitExit(unittest.TestCase):
    def test_entry_day_low_does_not_stop(self):
        a = flat()
        a['low'][11] = 90.0                                   # may be a pre-market print, before the fill
        r = pit_exit(a, 10, 95.0, 'ema20', 30, 'low')
        self.assertEqual(r.reason, 'time')
        self.assertEqual(r.exit, 41)                          # bar 10 + 30 -> sells at the next open

    def test_entry_day_close_below_stop_fills_at_close(self):
        a = flat()
        a['close'][11], a['low'][11] = 94.0, 93.0
        r = pit_exit(a, 10, 95.0, 'ema20', 30, 'low')
        self.assertEqual((r.reason, r.exit), ('stop', 11))
        self.assertAlmostEqual(r.ret, 94.0 / 100.0 - 1)

    def test_later_low_fills_at_min_stop_open(self):
        a = flat()
        a['low'][13], a['open'][13] = 90.0, 93.0               # gap below the stop
        r = pit_exit(a, 10, 95.0, 'ema20', 30, 'low')
        self.assertEqual((r.reason, r.exit), ('stop', 13))
        self.assertAlmostEqual(r.ret, 93.0 / 100.0 - 1)

    def test_close_mode_ignores_low(self):
        a = flat()
        a['low'][13] = 90.0
        a['close'][15] = 94.0
        a['ema20'][15] = 90.0
        r = pit_exit(a, 10, 95.0, 'ema20', 30, 'close')
        self.assertEqual((r.reason, r.exit), ('stop', 15))
        self.assertAlmostEqual(r.ret, 94.0 / 100.0 - 1)

    def test_ended_series_exits_at_last_close(self):
        a = flat(20)
        a['close'][-1] = 110.0
        a['ended'] = True
        r = pit_exit(a, 10, 95.0, 'ema20', 30, 'low')
        self.assertEqual((r.reason, r.exit), ('ended', 19))
        self.assertAlmostEqual(r.ret, 0.10)

    def test_ended_zero_payoff(self):
        a = flat(20)
        a['ended'] = True
        r = pit_exit(a, 10, 95.0, 'ema20', 30, 'low', zero=True)
        self.assertEqual(r.reason, 'ended')
        self.assertAlmostEqual(r.ret, -1.0)

    def test_trail_on_last_bar_of_ended_series_exits_at_close(self):
        a = flat(20)
        a['ended'] = True
        a['close'][-1] = 89.5                                  # below ema20 (90) but above the stop
        r = pit_exit(a, 10, 85.0, 'ema20', 30, 'low')
        self.assertEqual((r.reason, r.exit), ('ended', 19))
        self.assertAlmostEqual(r.ret, 89.5 / 100.0 - 1)

    def test_last_bar_signal_is_no_bar(self):
        a = flat(20)
        a['ended'] = True
        self.assertEqual(pit_exit(a, 19, 95.0, 'ema20', 30, 'low').reason, 'no_bar')

    def test_missing_next_session_is_no_bar(self):
        a = flat()
        for k in ('open', 'low', 'close'):
            a[k][11] = np.nan
        self.assertEqual(pit_exit(a, 10, 95.0, 'ema20', 30, 'low').reason, 'no_bar')

    def test_cap_on_missing_session_fills_at_next_valid_open(self):
        a = flat()
        for k in ('open', 'low', 'close'):
            a[k][40:42] = np.nan                                # sessions 40 (the cap) and 41 missing
        a['open'][42] = 101.0
        r = pit_exit(a, 10, 95.0, 'ema20', 30, 'low')
        self.assertEqual((r.reason, r.exit), ('time', 42))
        self.assertAlmostEqual(r.ret, 0.01)

    def test_trail_before_gap_fills_at_next_valid_open(self):
        a = flat()
        a['close'][15] = 89.0
        a['low'][15] = 89.0
        for k in ('open', 'low', 'close'):
            a[k][16] = np.nan
        r = pit_exit(a, 10, 85.0, 'ema20', 30, 'low')
        self.assertEqual((r.reason, r.exit), ('trail', 17))

    def test_open_at_panel_end_is_open(self):
        r = pit_exit(flat(20), 10, 95.0, 'ema20', 30, 'low')
        self.assertEqual(r.reason, 'open')

    def test_trade_routes_pit_modes_and_counts_ended(self):
        a = flat(20)
        a['ended'] = True
        got = trade(a, 10, 95.0, 'ema20', 30, stop_mode='low')
        self.assertEqual(got['reason'], 'ended')
        self.assertIsNone(trade(flat(20), 10, 95.0, 'ema20', 30, stop_mode='low'))

    def test_match_passes_stop_mode_to_controls(self):
        arrays = {t: flat(120) for t in ('S', 'A')}
        arrays['A']['low'][61] = 90.0                           # control's entry-day low only
        sig = pd.DataFrame([{'ticker': 'S', 'i': 60, 'date': DAY, 'rs': 0.9, 'd_atr': 2.0, 'net_r': 1.0}])
        pool = {DAY: [('A', 60, 0.9)]}
        pit = match(sig, pool, arrays, 'ema20', 30, stop_mode='low')
        old = match(sig, pool, arrays, 'ema20', 30)
        self.assertGreater(pit['ctrl_r'].iloc[0], old['ctrl_r'].iloc[0])


class TestPitMatch(unittest.TestCase):
    def test_control_chosen_at_entry_and_unresolved_counted(self):
        arrays = {t: flat(120) for t in ('S', 'A', 'B')}
        arrays['A'] = flat(70)                                   # enters at bar 61, still open at its last bar
        sig = pd.DataFrame([{'ticker': 'S', 'i': 60, 'date': DAY, 'rs': 0.9, 'd_atr': 2.0, 'net_r': 1.0}])
        m = match(sig, {DAY: [('A', 60, 0.9)]}, arrays, 'ema20', 30, k=1, stop_mode='low')
        self.assertEqual(m.attrs['controls'], [('S', 'A')])     # chosen though it never resolves
        self.assertEqual(m.attrs['unresolved'], 1)
        self.assertEqual((len(m), m.attrs['no_control']), (0, 1))
        m = match(sig, {DAY: [('A', 60, 0.9), ('B', 60, 0.9)]}, arrays, 'ema20', 30, k=1, stop_mode='low')
        self.assertEqual(len(m.attrs['controls']), 1)            # k=1: the first entered, resolved or not


if __name__ == '__main__':
    unittest.main()
