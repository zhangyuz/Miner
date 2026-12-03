"""Momentum breakout: SCAN-01 universe and SCAN-02 strength filter. No database."""
import dataclasses
from unittest import TestCase

import numpy as np
import pandas as pd
from dataminer.momentum import MomentumConfig, prepare_panel, scan_all, scan_day
from momentum_fixtures import make_bars, to_long, trending

CFG = MomentumConfig()
N = 200
CAL = pd.bdate_range('2023-01-02', periods=N)
DAY = CAL[-1]


def crowd(n_names=120):
    """n names with steadily different growth: T119 strongest over every window (+47% over 126)."""
    return {f'T{i:03d}': make_bars(trending(N, 0.0002 + 0.00003 * i)) for i in range(n_names)}


def lead_on_r21_only():
    """Flat for 179 sessions, then +40% over the last 21: top r21, weak r126 relative to T119."""
    closes = np.r_[np.full(N - 21, 50.0), 50.0 * np.exp(np.linspace(0.016, 0.34, 21))]
    return make_bars(closes)


def run(bars, quote_type=None, day=DAY):
    panel = prepare_panel(to_long(bars), CAL, CFG)
    qt = quote_type if quote_type is not None else {t: 'EQUITY' for t in bars}
    return scan_day(panel, qt, day, CFG)


class TestScan(TestCase):
    def test_union_of_rs_windows(self):
        bars = crowd()
        bars['LEAD'] = lead_on_r21_only()
        out = run(bars).set_index('ticker')
        self.assertIn('LEAD', out.index)
        self.assertEqual(out.loc['LEAD', 'rs21'], 1.0)
        self.assertLess(out.loc['LEAD', 'rs126'], 0.98)
        self.assertEqual(out.loc['LEAD', 'rs_max'], 1.0)

    def test_strongest_name_kept_weak_names_dropped(self):
        out = run(crowd())
        self.assertIn('T119', set(out.ticker))
        self.assertNotIn('T000', set(out.ticker))

    def test_rejects_missing_or_non_equity_quote_type(self):
        bars = crowd()
        qt = {t: 'EQUITY' for t in bars}
        del qt['T119']
        qt['T118'] = 'ETF'
        out = run(bars, quote_type=qt)
        self.assertFalse({'T119', 'T118'} & set(out.ticker))

    def test_price_floor_uses_raw_close(self):
        bars = crowd()
        cheap = trending(N, 0.006, base=1.0)  # adjusted price ~3.3 at the end, traded price x10
        bars['SPLIT'] = make_bars(cheap, raw_close=cheap * 10)
        bars['PENNY'] = make_bars(cheap, volume=1e7)  # liquid enough; only the $5 floor excludes it
        out = set(run(bars).ticker)
        self.assertIn('SPLIT', out)
        self.assertNotIn('PENNY', out)

    def test_addv_floor(self):
        bars = crowd()
        bars['THIN'] = make_bars(trending(N, 0.0030), volume=50_000)  # ~$4M/day
        self.assertNotIn('THIN', set(run(bars).ticker))

    def test_adr_floor(self):
        bars = crowd()
        bars['CALM'] = make_bars(trending(N, 0.0030), high_mult=1.01, low_mult=0.995)
        self.assertNotIn('CALM', set(run(bars).ticker))

    def test_sma20_must_rise_over_5_sessions(self):
        bars = crowd()
        closes = np.r_[trending(N - 8, 0.004), np.full(8, 50 * np.exp(0.004 * (N - 9)) * 0.97)]
        bars['FADING'] = make_bars(closes)
        self.assertNotIn('FADING', set(run(bars).ticker))

    def test_close_must_be_at_or_above_sma20(self):
        bars = crowd()
        closes = trending(N, 0.004)
        closes[-1] = closes[-25]
        bars['DIP'] = make_bars(closes)
        self.assertNotIn('DIP', set(run(bars).ticker))

    def test_needs_127_sessions_of_history(self):
        bars = crowd()
        bars['NEW'] = make_bars(trending(120, 0.006), start=str(CAL[N - 120].date()))
        self.assertNotIn('NEW', set(run(bars).ticker))

    def test_gap_in_history_breaks_eligibility(self):
        bars = crowd()
        b = make_bars(trending(N, 0.006))
        bars['GAPPY'] = b.drop(index=b.index[150])
        self.assertNotIn('GAPPY', set(run(bars).ticker))

    def test_empty_when_universe_below_100(self):
        self.assertTrue(run(crowd(99)).empty)

    def test_rs_computed_on_eligible_set_only(self):
        base = run(crowd()).set_index('ticker')
        bars = crowd()
        bars['ROCKET'] = make_bars(trending(N, 0.02), raw_close=trending(N, 0.02) / 10_000)  # traded < $1: ineligible
        again = run(bars).set_index('ticker')
        self.assertEqual(again.loc['T119', 'rs126'], base.loc['T119', 'rs126'])

    def test_scan_all_matches_scan_day(self):
        bars = crowd()
        panel = prepare_panel(to_long(bars), CAL, CFG)
        qt = {t: 'EQUITY' for t in bars}
        every = scan_all(panel, qt, CFG)
        pd.testing.assert_frame_equal(every[every.date == DAY].reset_index(drop=True),
                                      scan_day(panel, qt, DAY, CFG).reset_index(drop=True))


class TestThresholdsAreInclusive(TestCase):
    """Set a threshold exactly to one ticker's own value on DAY: it must stay in (≥), not drop (>)."""

    @classmethod
    def setUpClass(cls):
        cls.bars = crowd()
        cls.panel = prepare_panel(to_long(cls.bars), CAL, CFG)
        cls.qt = {t: 'EQUITY' for t in cls.bars}

    def kept(self, cfg, ticker='T119'):
        return ticker in set(scan_day(self.panel, self.qt, DAY, cfg).ticker)

    def value(self, column, ticker='T119'):
        return float(self.panel[ticker].loc[DAY, column])

    def exactly_100_eligible(self, **override):
        """100 names; threshold = the weakest name's own value. ≥ keeps 100 (scan runs), > leaves 99 (empty)."""
        bars = crowd(100)
        panel = prepare_panel(to_long(bars), CAL, CFG)
        cfg = dataclasses.replace(CFG, **{k: float(panel['T000'].loc[DAY, col]) for k, col in override.items()})
        return not scan_day(panel, {t: 'EQUITY' for t in bars}, DAY, cfg).empty

    def test_min_price_inclusive(self):
        self.assertTrue(self.exactly_100_eligible(min_price='raw_close'))

    def test_min_addv_inclusive(self):
        self.assertTrue(self.exactly_100_eligible(min_addv='addv20'))

    def test_adr_min_inclusive(self):
        self.assertTrue(self.kept(dataclasses.replace(CFG, adr_min=self.value('adr20'))))

    def test_rs_min_inclusive(self):
        third = scan_day(self.panel, self.qt, DAY, CFG).set_index('ticker').loc['T117', 'rs_max']
        self.assertTrue(self.kept(dataclasses.replace(CFG, rs_min=float(third)), 'T117'))

    def test_flat_sma20_is_not_rising(self):
        bars = crowd()
        closes = trending(N, 0.01)
        closes[-26:] = closes[-27]  # strong rally, then flat: sma20 today == sma20 five sessions ago
        bars['FLAT'] = make_bars(closes, high_mult=1.05, low_mult=0.99)
        panel = prepare_panel(to_long(bars), CAL, CFG)
        flat = panel['FLAT']
        self.assertEqual(flat['sma20'].iloc[-1], flat['sma20'].iloc[-6])  # precondition: exactly flat
        self.assertGreaterEqual(flat['close'].iloc[-1], flat['sma20'].iloc[-1])
        rising = dataclasses.replace(CFG, rs_min=0.0)  # isolate the SMA rule from RS
        self.assertNotIn('FLAT', set(scan_day(panel, {t: 'EQUITY' for t in bars}, DAY, rising).ticker))

    def test_panel_keeps_first_and_last_session(self):
        self.assertEqual(self.panel['T000'].index[0], CAL[0])
        self.assertEqual(self.panel['T000'].index[-1], CAL[-1])

    def test_output_columns(self):
        out = scan_day(self.panel, self.qt, DAY, CFG)
        self.assertEqual(list(out.columns),
                         ['date', 'ticker', 'rs21', 'rs63', 'rs126', 'rs_max', 'adr20', 'close', 'sma20'])
