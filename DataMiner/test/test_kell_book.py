"""Research tags for the book's Kell rules (docs/superpowers/specs/2026-12-05-kell-book-rules-design.md).

No database.
"""
from unittest import TestCase

import numpy as np
from dataminer.swing import kell_frame
from dataminer.swing._kell_book import book_frame
from test_swing_kell import ohlcv, wedge_pop_bars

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
