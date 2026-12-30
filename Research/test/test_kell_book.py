"""Research tags for the book's Kell rules (docs/superpowers/specs/2026-12-05-kell-book-rules-design.md).

No database.
"""
import sys
from pathlib import Path
from unittest import TestCase

import numpy as np
import pandas as pd
from dataminer.swing import kell_frame
from research.swing._kell_book import book_frame, extension_count

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'DataMiner' / 'test'))
from test_swing_kell import crossback_bars, ohlcv, wedge_pop_bars  # noqa: E402

NO_FILTERS = {'rs_rank': None, 'market_close': None}


def book(bars, **kw):
    return book_frame(bars, **{**NO_FILTERS, **kw})


def second_reclaim_bars():
    """Uptrend, a dip, a reclaim, a 4-bar drift, then a pop 5 bars after the first reclaim."""
    base = list(100 * np.exp(0.003 * np.arange(320)))
    top = base[-1]
    dip = [top * (1 - 0.012 * k) for k in range(1, 4)]
    reclaim = [top * 1.01]
    drift = [top * 1.01 * (1 - 0.012 * k) for k in range(1, 5)]
    closes = base + dip + reclaim + drift + [top * 1.03]
    vols = [1e6] * (len(closes) - 1) + [3e6]
    bars = ohlcv(closes, vols)
    for k in (-1, -6):
        bars.iloc[k, bars.columns.get_loc('high')] = bars['close'].iat[k] * 1.002
    return bars


def converging_bars(scale=1.0):
    """A noisy uptrend, then 40 flat sessions in which EMA10 and EMA20 converge."""
    rng = np.random.default_rng(0)
    trend = 100 * np.exp(np.cumsum(0.004 + 0.02 * rng.standard_normal(320)))
    closes = np.r_[trend, np.full(40, trend[-1])] * scale
    return ohlcv(closes)


class BookPopTest(TestCase):
    def test_pop_in_uptrend_is_a_book_pop(self):
        last = book(wedge_pop_bars()).iloc[-1]
        self.assertTrue(last['wedge_pop_book'])
        self.assertTrue(last['pop_uptrend'])

    def test_bottoming_pop_needs_no_uptrend(self):
        bars = wedge_pop_bars(trend=-1)
        self.assertFalse(kell_frame(bars, market_ok=None, **NO_FILTERS)['wedge_pop'].iat[-1])
        last = book(bars).iloc[-1]
        self.assertTrue(last['wedge_pop_book'])
        self.assertFalse(last['pop_uptrend'])

    def test_second_reclaim_within_10_sessions_is_not_a_book_pop(self):
        bars = second_reclaim_bars()
        frame = book(bars)
        self.assertTrue(frame['reclaim'].iat[-6])
        self.assertTrue(frame['wedge_pop'].iat[-1])        # production counts it
        self.assertFalse(frame['wedge_pop_book'].iat[-1])  # the book wants the first reclaim

    def test_ema_tight_uses_own_history(self):
        for scale in (1.0, 10.0):
            frame = book(converging_bars(scale))
            self.assertTrue(frame['ema_tight'].iat[-1], scale)
            self.assertLessEqual(frame['ema_gap_pct'].iat[-2], 0.20)
        noisy = book(converging_bars().iloc[:320])
        self.assertFalse(noisy['ema_tight'].iat[-1])

    def test_short_history_has_no_gap_percentile(self):
        frame = book(converging_bars().iloc[:200])
        self.assertTrue(frame['ema_gap_pct'].isna().all())
        self.assertFalse(frame['ema_tight'].any())

    def test_median_volume_ignores_one_spike(self):
        bars = wedge_pop_bars(pop_volume=2.5e6)
        bars.iloc[-21, bars.columns.get_loc('volume')] = 50e6
        frame = book(bars)
        self.assertFalse(frame['wedge_pop'].iat[-1])
        self.assertTrue(frame['wedge_pop_median'].iat[-1])
        self.assertAlmostEqual(frame['rvol_median'].iat[-1], 2.5)

    def test_zero_volume_history_is_not_a_pop(self):
        bars = wedge_pop_bars()
        bars.iloc[-51:-1, bars.columns.get_loc('volume')] = 0.0
        frame = book(bars)
        self.assertFalse(np.isfinite(frame['rvol_median'].iat[-1]))
        self.assertFalse(frame['wedge_pop_median'].iat[-1])


def reclaim_then_touch(gap: int, touches=(0,)):
    """Uptrend, a 3-bar dip, a reclaim, ``gap - 1`` bars rising above EMA10, then a touch.

    Returns (bars, reclaim position, touch positions). ``touches`` offsets are added to the
    first touch bar (``reclaim + gap``)."""
    base = list(100 * np.exp(0.003 * np.arange(320)))
    top = base[-1]
    closes = base + [top * (1 - 0.015 * k) for k in range(1, 4)] + [top * 1.01]
    r = len(closes) - 1
    last_touch = gap + max(touches)
    for k in range(1, last_touch + 3):
        closes.append(closes[-1] * (0.997 if k - gap in touches else 1.006))
    bars = ohlcv(closes, spread=0.002)
    bars.iloc[r, bars.columns.get_loc('high')] = closes[r] * 1.001
    frame = book(bars)
    lows = bars['low'].to_numpy().copy()
    e10, e20 = frame['ema10'].to_numpy(), frame['ema20'].to_numpy()
    for k in range(1, last_touch + 3):
        j = r + k
        lows[j] = e10[j] * (0.999 if k - gap in touches else 1.001)
        assert k - gap not in touches or bars['close'].iat[j] > e20[j]
    bars['low'] = lows
    return bars, r, [r + gap + t for t in touches]


class BookCrossbackTest(TestCase):
    def test_first_touch_after_reclaim_is_book_crossback(self):
        bars, r, (t,) = reclaim_then_touch(5)
        frame = book(bars)
        self.assertTrue(frame['reclaim'].iat[r])
        self.assertEqual(list(np.flatnonzero(frame['crossback_book'].to_numpy())), [t])

    def test_touch_16_sessions_after_reclaim_is_not(self):
        bars, r, (t,) = reclaim_then_touch(16)
        self.assertFalse(book(bars)['crossback_book'].any())
        bars, r, (t,) = reclaim_then_touch(15)
        self.assertTrue(book(bars)['crossback_book'].iat[t])

    def test_second_touch_after_reclaim_is_not(self):
        bars, r, (t1, t2) = reclaim_then_touch(4, touches=(0, 3))
        hits = list(np.flatnonzero(book(bars)['crossback_book'].to_numpy()))
        self.assertEqual(hits, [t1])

    def test_needs_250_bars_of_history_like_production(self):
        bars, r, (t,) = reclaim_then_touch(5)
        young = bars.iloc[150:]                      # the touch now sits at bar t - 150 < 250
        self.assertLess(t - 150, 250)
        self.assertFalse(book(young)['crossback_book'].any())

    def test_pullback_rule_is_production_crossback_without_rs(self):
        bars = crossback_bars()
        rs = pd.Series(0.1, index=bars.index)   # bottom of the RS ranks: production would drop it
        frame = book(bars, rs_rank=rs)
        expected = kell_frame(bars, market_ok=None, rs_rank=None, market_close=None)['ema_crossback']
        self.assertTrue(expected.any())
        self.assertTrue((frame['ema_pullback'] == expected).all())
        self.assertEqual(frame['rs'].iat[-1], 0.1)


class ExtensionCountTest(TestCase):
    def test_episodes_count_and_reset(self):
        close = np.array([100, 106, 107, 101, 106, 101, 101, 90, 106, 101], float)
        low = np.array([99, 104, 105, 99.5, 104, 99.5, 100.5, 89, 104, 100], float)
        ema10, atr, sma50 = np.full(10, 100.0), np.full(10, 2.5), np.full(10, 95.0)  # extension: close >= 105
        got = extension_count(close, low, ema10, atr, sma50)
        # episodes start at bars 1 and 4 (bar 2 continues the first; touches end them at 3 and 5);
        # bar 7 closes below SMA50, so bar 8 starts again from 0. A bar counts starts before it.
        self.assertEqual(list(got), [0, 0, 1, 1, 1, 2, 2, 2, 0, 1])


class TagTest(TestCase):
    def test_liquid_book_needs_price_and_shares(self):
        for price, vol, want in ((9.5, 2e6, False), (12.0, 9e5, False), (12.0, 1.2e6, True)):
            frame = book(ohlcv(np.full(300, price), np.full(300, vol)))
            self.assertEqual(bool(frame['liquid_book'].iat[-1]), want, (price, vol))

    def test_index_filters_missing_dates_fail(self):
        bars = wedge_pop_bars()
        qqq = pd.Series(np.linspace(100, 200, len(bars)), index=bars.index).drop(bars.index[-1])
        spx = pd.Series(np.linspace(100, 200, len(bars)), index=bars.index)
        frame = book(bars, spx_close=spx, qqq_close=qqq)
        self.assertTrue(frame['qqq_ok'].iat[-2])
        self.assertFalse(frame['qqq_ok'].iat[-1])
        self.assertTrue(frame['spx_ok'].iat[-1])
        self.assertFalse(frame['spx_ok'].iat[100])       # no 200-day average yet
        self.assertTrue(book(bars)['spx_ok'].all())
        self.assertTrue(book(bars)['qqq_ok'].all())
