"""Momentum breakout: segments, month-block bootstrap, controls and veto rules (spec §6.6). No database."""
import warnings
from unittest import TestCase

import numpy as np
import pandas as pd
from dataminer.momentum import (MomentumConfig, Trade, add_features, assign_segment, block_bootstrap, control_setup,
                                donchian_signals, matched_controls, paired_diff, rs_trend_signals, segments,
                                simulate_from_entry, veto)
from momentum_fixtures import make_bars, trending

CFG = MomentumConfig()
SESSIONS = pd.bdate_range('2009-06-01', '2026-12-31')
IN_RANGE = SESSIONS[(SESSIONS >= '2010-01-01') & (SESSIONS <= '2026-11-30')]
N = len(IN_RANGE)
A, B = int(N * 0.6), int(N * 0.8)


def trade(entry, exits, marks, r_net=0.5):
    if marks is None:
        marks = pd.Series([e[1] for e in exits], index=pd.DatetimeIndex([e[0] for e in exits]))
    t = Trade(ticker='X', setup_id='s', signal_date=entry - pd.offsets.BDay(), entry_date=entry, entry_price=10.0,
              stop0=9.0, shares_frac=1.0, exits=exits, r_net=r_net, r_gross=r_net, cost_side=0.0, marks=marks)
    return t


def r_frame(per_month):
    """{month: [r, ...]} → frame like assign_segment's output."""
    rows = [(pd.Period(m, 'M'), r) for m, rs in per_month.items() for r in rs]
    return pd.DataFrame({'month': [m for m, _ in rows], 'r_net': [r for _, r in rows]})


class TestSegments(TestCase):
    def test_segments_60_20_20_with_embargo(self):
        segs = segments(SESSIONS)
        self.assertEqual(segs['train'], (IN_RANGE[0], IN_RANGE[A - 1]))
        self.assertEqual(segs['validation'], (IN_RANGE[A + 126], IN_RANGE[B - 1]))
        self.assertEqual(segs['final'], (IN_RANGE[B + 126], IN_RANGE[-1]))

    def test_too_short_for_the_embargo_is_an_error(self):
        with self.assertRaisesRegex(ValueError, 'embargo'):
            segments(pd.bdate_range('2016-01-01', periods=420))

    def test_final_segment_needs_at_least_one_session(self):
        with self.assertRaisesRegex(ValueError, 'embargo'):
            segments(pd.bdate_range('2016-01-01', periods=630))  # 630 − int(0.8 × 630) = 126 → final empty
        self.assertIn('final', segments(pd.bdate_range('2016-01-01', periods=631)))

    def test_start_is_a_parameter(self):
        segs = segments(SESSIONS, start=pd.Timestamp('2018-05-01'))
        self.assertEqual(segs['train'][0], SESSIONS[SESSIONS >= '2018-05-01'][0])

    def test_embargo_is_a_parameter(self):
        self.assertEqual(segments(SESSIONS, embargo=0)['validation'][0], IN_RANGE[A])

    def test_trade_in_embargo_dropped(self):
        segs = segments(SESSIONS)
        inside = trade(IN_RANGE[10], [(IN_RANGE[12], 11.0, 1.0, 'stop')], None)
        gap = trade(IN_RANGE[A + 10], [(IN_RANGE[A + 12], 11.0, 1.0, 'stop')], None)
        out = assign_segment([inside, gap], segs)
        self.assertEqual(out['segment'].tolist(), ['train'])
        self.assertEqual(list(out.columns), ['segment', 'ticker', 'entry_date', 'r_net', 'open_at_end', 'month'])
        self.assertEqual(out['month'].iloc[0], IN_RANGE[10].to_period('M'))

    def test_segment_bounds_are_inclusive(self):
        segs = segments(SESSIONS)
        first = trade(IN_RANGE[0], [(IN_RANGE[2], 11.0, 1.0, 'stop')], None)
        last = trade(IN_RANGE[A - 1], [(IN_RANGE[A - 1], 11.0, 1.0, 'stop')], None)
        self.assertEqual(assign_segment([first, last], segs)['segment'].tolist(), ['train', 'train'])

    def test_trade_crossing_segment_end_marked_at_boundary(self):
        segs = segments(SESSIONS)
        end = segs['train'][1]
        days = IN_RANGE[A - 3:A + 3]
        crossing = trade(days[0], [(days[-1], 12.0, 1.0, 'trend')], pd.Series(11.0, index=days))
        row = assign_segment([crossing], segs).iloc[0]
        self.assertTrue(row['open_at_end'])
        self.assertAlmostEqual(row['r_net'], (11.0 - 10.0) / 1.0)  # marked at the boundary close
        self.assertEqual(days[2], end)


class TestBootstrap(TestCase):
    def test_bootstrap_resamples_whole_months(self):
        out = block_bootstrap(r_frame({'2020-01': [2, 0], '2020-02': [2, 0], '2020-03': [0, 2]}), n_boot=500)
        self.assertEqual((out['mean'], out['lo95'], out['hi95']), (1.0, 1.0, 1.0))
        self.assertEqual((out['months'], out['trades']), (3, 6))

    def test_bootstrap_interval_brackets_mean(self):
        rng = np.random.default_rng(1)
        data = r_frame({f'2020-{m:02d}': list(rng.normal(0.2, 1, 5)) for m in range(1, 13)})
        out = block_bootstrap(data, n_boot=2000)
        self.assertLess(out['lo95'], out['mean'])
        self.assertGreater(out['hi95'], out['mean'])
        self.assertAlmostEqual(out['mean'], data['r_net'].mean())

    def test_bootstrap_deterministic_seed(self):
        data = r_frame({'2020-01': [1, -1], '2020-02': [3], '2020-03': [-2, 0, 1]})
        self.assertEqual(block_bootstrap(data, 300, seed=5), block_bootstrap(data, 300, seed=5))
        self.assertNotEqual(block_bootstrap(data, 300, seed=5)['lo95'], block_bootstrap(data, 300, seed=6)['lo95'])

    def test_empty_inputs_give_nan(self):
        empty = r_frame({})
        out = block_bootstrap(empty, n_boot=10)
        self.assertEqual((out['months'], out['trades']), (0, 0))
        self.assertTrue(np.isnan(out['mean']) and np.isnan(out['lo95']) and np.isnan(out['hi95']))
        with warnings.catch_warnings():
            warnings.simplefilter('error')  # no empty-mean RuntimeWarnings
            diff = paired_diff(r_frame({'2020-01': [1.0]}), empty, n_boot=10)
            block_bootstrap(empty, n_boot=10)
        self.assertTrue(np.isnan(diff['mean']) and np.isnan(diff['lo95']))

    def test_paired_diff_uses_same_months(self):
        main = r_frame({'2020-01': [3, 1], '2020-02': [-1], '2020-03': [5, 0, 0]})
        control = main.assign(r_net=main['r_net'] - 1)
        out = paired_diff(main, control, n_boot=500)
        self.assertAlmostEqual(out['mean'], 1.0)
        self.assertAlmostEqual(out['lo95'], 1.0)
        self.assertAlmostEqual(out['hi95'], 1.0)

    def test_paired_diff_months_without_control_trades(self):
        main = r_frame({'2020-01': [1.0], '2020-02': [1.0]})
        control = r_frame({'2020-01': [2.0]})  # February has no control trades: it adds nothing to the control
        out = paired_diff(main, control, n_boot=500)
        self.assertEqual((out['mean'], out['lo95'], out['hi95'], out['months']), (-1.0, -1.0, -1.0, 2))


def panel_of(**closes):
    return {t: add_features(make_bars(c), CFG) for t, c in closes.items()}


class TestControls(TestCase):
    def test_donchian_close_above_prior_n_day_high(self):
        c = np.r_[np.full(25, 10.0), 12.0, 11.0]
        sig = donchian_signals(panel_of(X=c), 20)
        self.assertEqual(sig, {'X': [25]})  # day 26: 11.0 < 12.36 (day-25 high)

    def test_close_equal_to_prior_high_is_not_a_breakout(self):
        bars = panel_of(X=np.r_[np.full(25, 10.0), 12.0])['X']
        bars.iloc[25, bars.columns.get_loc('close')] = bars['high'].iloc[5:25].max()
        self.assertEqual(donchian_signals({'X': bars}, 20), {})

    def test_control_setup_pivot_is_window_high(self):
        bars = panel_of(X=np.r_[np.full(25, 10.0), 12.0])['X']
        bars.iloc[5, bars.columns.get_loc('high')] = 99.0  # just outside the 20-session window ending at 25
        s = control_setup(bars, 25, 'X', 20, CFG)
        self.assertAlmostEqual(s.pivot, 12.0 * 1.03)
        self.assertEqual((s.ticker, s.t, s.adr20), ('X', bars.index[25], bars['adr20'].iloc[25]))

    def test_rs_trend_signals_are_scan_rows(self):
        panel = panel_of(X=trending(40, 0.01), Y=trending(40, 0.01))
        days = panel['X'].index
        scans = pd.DataFrame({'date': [days[30], days[35], days[31]], 'ticker': ['X', 'X', 'Y']})
        self.assertEqual(rs_trend_signals(panel, scans), {'X': [30, 35], 'Y': [31]})

    def test_matched_controls_same_day_rs_band(self):
        panel = panel_of(X=trending(60, 0.01), Y=trending(60, 0.008), Z=trending(60, 0.012))
        t = panel['X'].index[50]
        scans = pd.DataFrame({'date': [t] * 3, 'ticker': ['X', 'Y', 'Z'], 'rs_max': [0.99, 0.95, 0.80],
                              'adr20': [0.05, 0.04, 0.04]})
        main = Trade(ticker='X', setup_id='s', signal_date=t, entry_date=panel['X'].index[51], entry_price=50.26,
                     stop0=49.79, shares_frac=1.0)
        out = matched_controls([main], panel, scans, CFG)
        self.assertEqual(out[['ticker', 'matched_to', 'entry_date']].values.tolist(),
                         [['Y', 'X', panel['Y'].index[51]]])
        units = (50.26 - 49.79) / (50.26 * 0.05)
        entry = np.floor(panel['Y']['open'].iloc[51] * 100 + 1e-9) / 100
        stop = np.floor(entry * (1 - units * 0.04) * 100 + 1e-9) / 100
        expected = simulate_from_entry(panel['Y'], 50, entry, stop, CFG, ticker='Y', setup_id='m')
        self.assertAlmostEqual(out['r_net'].iloc[0], expected.r_net)

    def scans_xy(self, panel, t):
        return pd.DataFrame({'date': [t, t], 'ticker': ['X', 'Y'], 'rs_max': [0.99, 0.95], 'adr20': [0.05, 0.04]})

    def main_trade(self, panel, t):
        return Trade(ticker='X', setup_id='s', signal_date=t, entry_date=t, entry_price=50.26, stop0=49.79,
                     shares_frac=1.0)

    def test_matched_entry_uses_traded_scale(self):
        panel = panel_of(X=trending(60, 0.01), Y=trending(60, 0.008))
        panel['Y']['raw_close'] = panel['Y']['close'] * 2  # Y later split 2:1; it traded at twice the price
        t = panel['X'].index[50]
        out = matched_controls([self.main_trade(panel, t)], panel, self.scans_xy(panel, t), CFG)
        units = (50.26 - 49.79) / (50.26 * 0.05)
        entry = np.floor(panel['Y']['open'].iloc[51] * 2 * 100 + 1e-9) / 100
        stop = np.floor(entry * (1 - units * 0.04) * 100 + 1e-9) / 100
        expected = simulate_from_entry(panel['Y'], 50, entry, stop, CFG, ticker='Y', setup_id='m')
        self.assertAlmostEqual(out['r_net'].iloc[0], expected.r_net)

    def test_no_match_without_a_next_session(self):
        panel = panel_of(X=trending(60, 0.01), Y=trending(60, 0.008))
        last = panel['X'].index[-1]
        self.assertTrue(matched_controls([self.main_trade(panel, last)], panel, self.scans_xy(panel, last), CFG).empty)
        t = panel['X'].index[50]
        panel['Y'].iloc[51, panel['Y'].columns.get_loc('open')] = np.nan
        self.assertTrue(matched_controls([self.main_trade(panel, t)], panel, self.scans_xy(panel, t), CFG).empty)

    def test_matched_controls_empty_without_candidates(self):
        panel = panel_of(X=trending(60, 0.01))
        t = panel['X'].index[50]
        scans = pd.DataFrame({'date': [t], 'ticker': ['X'], 'rs_max': [0.99], 'adr20': [0.05]})
        main = Trade(ticker='X', setup_id='s', signal_date=t, entry_date=panel['X'].index[51], entry_price=50.26,
                     stop0=49.79, shares_frac=1.0)
        out = matched_controls([main], panel, scans, CFG)
        self.assertTrue(out.empty)
        self.assertEqual(list(out.columns), ['ticker', 'entry_date', 'r_net', 'matched_to'])


GOOD = {'mean': 0.2, 'lo95': 0.05, 'hi95': 0.4, 'trades': 300, 'months': 24}


class TestVeto(TestCase):
    def test_veto_empty_when_all_pass(self):
        self.assertEqual(veto(GOOD, {'mean': 0.1}, {'mean': 0.05}, {'mean': 0.01}), [])

    def test_veto_rules_each_trigger(self):
        cases = [('few_trades', dict(final=GOOD | {'trades': 299})),
                 ('few_trades', dict(final=GOOD | {'months': 23})),
                 ('negative_ci', dict(final=GOOD | {'hi95': 0.0})),
                 ('nonpositive_mean', dict(final=GOOD | {'mean': 0.0})),
                 ('cost_2x', dict(final_2x={'mean': 0.0})),
                 ('no_gain_vs_donchian', dict(vs_donchian={'mean': 0.0})),
                 ('no_gain_vs_rs_trend', dict(vs_rs_trend={'mean': 0.0}))]
        for code, override in cases:
            args = dict(final=GOOD, final_2x={'mean': 0.1}, vs_donchian={'mean': 0.05}, vs_rs_trend={'mean': 0.01})
            self.assertEqual(veto(**(args | override)), [code], override)

    def test_nan_counts_as_failure(self):
        self.assertIn('nonpositive_mean', veto(GOOD | {'mean': float('nan')}, {'mean': 0.1}, {'mean': 0.1},
                                               {'mean': 0.1}))


class TestPairedMonthTest(TestCase):
    MONTHS = [pd.Period(m, 'M') for m in ('2024-01', '2024-02', '2024-03')]

    @staticmethod
    def rows(*pairs):
        return pd.DataFrame([(pd.Period(m, 'M'), r) for m, r in pairs], columns=['month', 'r_net'])

    def test_r_per_month_counts_empty_months_as_zero(self):
        from dataminer.momentum._validate import paired_month_test
        main = self.rows(('2024-01', 1.5), ('2024-01', 1.0))  # sum 2.5 ≠ 2 trades
        control = self.rows(('2024-01', 0.5), ('2024-02', -1.0))
        out = paired_month_test(main, control, self.MONTHS, n_boot=4000, seed=0)
        self.assertAlmostEqual(out['month_mean'], (2.0 + 1.0 + 0.0) / 3)
        self.assertEqual(out['month_lo95'], 0.0)  # an all-March resample is exactly 0
        self.assertGreater(out['month_hi95'], 1.0)
        self.assertAlmostEqual(out['month_p'], 1 / 27, delta=0.012)  # only all-March resamples (ties count) are ≤ 0

    def test_a_gate_that_blocks_everything_is_still_measured(self):
        from dataminer.momentum._validate import paired_month_test
        control = self.rows(('2024-01', 3.0))
        out = paired_month_test(self.rows(), control, self.MONTHS, n_boot=500, seed=0)
        self.assertAlmostEqual(out['month_mean'], -1.0)
        self.assertGreater(out['month_p'], 0.5)
