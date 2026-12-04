"""Momentum breakout: daily-proxy single-trade simulation (spec §6.4). No database."""
import dataclasses
from unittest import TestCase

import numpy as np
import pandas as pd
from dataminer.momentum import MomentumConfig, Setup, cost_per_side, mark_at, simulate_from_entry, simulate_trade

CFG = MomentumConfig()
HIST = 60
CS = 5e-4  # ~$90M/day traded → top cost tier

# D: opens below T=50.01, trades through it, low stays above S=49.79 → entry at Emax=50.26
D = (49.80, 50.50, 49.80, 50.30)
UP = [(50.3, 51.0, 50.2, 50.8), (50.8, 51.4, 50.6, 51.2), (51.2, 51.8, 51.0, 51.5)]  # days 2-4, day 4 in profit


def bars(after, history_top=49.0):
    """60 rising history bars ending at C_t=history_top (t = index 59), then the given (o, h, l, c) rows."""
    c = np.r_[np.linspace(40.0, history_top, HIST), [r[3] for r in after]]
    o = np.r_[c[:HIST], [r[0] for r in after]]
    h = np.r_[c[:HIST] * 1.01, [r[1] for r in after]]
    l = np.r_[c[:HIST] * 0.99, [r[2] for r in after]]
    idx = pd.bdate_range('2024-01-02', periods=len(c))
    frame = pd.DataFrame({'open': o, 'high': h, 'low': l, 'close': c, 'volume': 2e6,
                          'raw_close': c, 'raw_volume': 2e6}, index=idx)
    frame['sma10'] = frame['close'].rolling(10).mean()
    frame['sma20'] = frame['close'].rolling(20).mean()
    return frame


def setup_for(frame, pivot=50.00, adr20=0.05):
    t = frame.index[HIST - 1]
    return Setup(ticker='X', t=t, b=20, p=frame.index[40], q=frame.index[20], h_p=pivot, l_q=40.0, impulse=0.4,
                 pullback=0.1, contraction=0.5, pivot=pivot, close_t=float(frame['close'].iloc[HIST - 1]),
                 adr20=adr20, rs_max=0.99, score=80.0, setup_id='sid', atr14=1.0, adv20=2e6)


def run(after, **kw):
    frame = bars(after, kw.pop('history_top', 49.0))
    setup = setup_for(frame, kw.pop('pivot', 50.00), kw.pop('adr20', 0.05))
    return simulate_trade(frame, setup, CFG, **kw), frame


def day(frame, n):
    """Holding day n (entry day = 1)."""
    return frame.index[HIST - 1 + n]


class TestCosts(TestCase):
    def test_cost_tiers(self):
        self.assertEqual(cost_per_side(50e6), 5e-4)
        self.assertEqual(cost_per_side(49.9e6), 15e-4)
        self.assertEqual(cost_per_side(10e6), 15e-4)
        self.assertEqual(cost_per_side(2e6), 30e-4)
        self.assertEqual(cost_per_side(1.99e6), 60e-4)
        np.testing.assert_array_equal(cost_per_side(np.array([60e6, 1e6])), [5e-4, 60e-4])


class TestEntry(TestCase):
    def test_open_at_or_above_T_no_trade(self):
        for open_ in (50.01, 50.02):
            trade, _ = run([(open_, 50.6, open_, 50.4)])
            self.assertIsNone(trade, open_)

    def test_high_below_T_no_trade(self):
        self.assertIsNone(run([(49.8, 50.00, 49.8, 49.9)])[0])

    def test_gap_above_adr_no_trade(self):
        # C_t = 49.00, ADR 5% → gap limit 51.45; pivot 53 → T = 53.01
        self.assertIsNone(run([(51.46, 53.5, 51.46, 53.2)], pivot=53.00)[0])
        trade, _ = run([(51.45, 53.5, 51.45, 53.2)], pivot=53.00)
        self.assertIsNotNone(trade)

    def test_fill_at_emax_when_crossing(self):
        trade, frame = run([D])
        self.assertEqual(trade.entry_price, 50.26)
        self.assertEqual(trade.stop0, 49.79)
        self.assertEqual(trade.entry_date, day(frame, 1))
        self.assertEqual(trade.signal_date, frame.index[HIST - 1])
        self.assertEqual((trade.ticker, trade.setup_id, trade.shares_frac), ('X', 'sid', 1.0))

    def test_stop_too_wide_rejected(self):
        # ADR ≥ 2.5% keeps Emax at T×1.005 = 50.26; open 49.00 → S = 48.99
        ratio = (50.26 - 48.99) / 50.26
        d = (49.00, 50.50, 49.00, 50.30)
        self.assertIsNotNone(run([d], adr20=ratio)[0])
        self.assertIsNone(run([d], adr20=ratio - 0.001)[0])

    def test_half_day_no_entry(self):
        frame = bars([D])
        self.assertIsNone(simulate_trade(frame, setup_for(frame), CFG, half_days={day(frame, 1).date()}))

    def test_no_bar_after_signal_no_trade(self):
        frame = bars([])
        self.assertIsNone(simulate_trade(frame, setup_for(frame), CFG))


class TestEntryBoundaries(TestCase):
    def test_high_exactly_T_trades(self):
        self.assertIsNotNone(run([(49.80, 50.01, 49.80, 50.0)])[0])

    def test_missing_entry_day_no_trade(self):
        frame = bars([D, (50.3, 51.0, 50.2, 50.8)])
        frame.iloc[HIST, :4] = np.nan
        self.assertIsNone(simulate_trade(frame, setup_for(frame), CFG))

    def test_stop_must_be_positive(self):
        # huge ADR so only the S > 0 rule can reject; open 0.01 → S = 0.00
        self.assertIsNone(run([(0.01, 0.03, 0.01, 0.02)], history_top=0.01, pivot=0.01, adr20=1.5)[0])
        trade, _ = run([(0.60, 1.20, 0.60, 1.10)], history_top=0.5, pivot=1.00, adr20=1.5)
        self.assertEqual(trade.stop0, 0.59)

    def test_unknown_stop_mode_raises(self):
        frame = bars([D])
        with self.assertRaises(ValueError):
            simulate_trade(frame, setup_for(frame), CFG, stop_mode='close')


class TestCostWindow(TestCase):
    def cost(self, volumes):
        frame = bars([(49.80, 50.50, 49.50, 50.30)])
        frame['raw_volume'] = 1e5  # ~$4.5M/day → 30 bp
        for i, v in volumes.items():
            frame.iloc[i, frame.columns.get_loc('raw_volume')] = v
        return simulate_trade(frame, setup_for(frame), CFG).cost_side

    def test_window_is_the_50_sessions_ending_at_t(self):
        self.assertEqual(self.cost({}), 30e-4)
        self.assertEqual(self.cost({i: 1e8 for i in range(10)}), 30e-4)  # older than 50 sessions: ignored
        self.assertEqual(self.cost({HIST - 1: 1e8}), 5e-4)                # signal day counts
        self.assertEqual(self.cost({HIST: 1e8}), 30e-4)                   # entry day does not


class TestExits(TestCase):
    def test_low_touching_stop_exactly_stops(self):
        trade, frame = run([D, (50.0, 50.5, 49.79, 50.2)])
        self.assertEqual(trade.exits, [(day(frame, 2), 49.79, 1.0, 'stop')])

    def test_open_exactly_at_stop_on_reduce_morning_stops_all(self):
        trade, frame = run([D, *UP, (49.79, 50.5, 49.79, 50.3)])
        self.assertEqual(trade.exits, [(day(frame, 5), 49.79, 1.0, 'stop')])

    def test_day4_close_equal_to_entry_does_not_reduce(self):
        trade, frame = run([D, *UP[:2], (50.5, 50.6, 50.1, 50.26), (50.4, 50.9, 50.3, 50.8)])
        self.assertEqual(trade.exits, [(day(frame, 5), 50.8, 1.0, 'open_at_end')])

    def test_close_equal_to_sma10_is_not_a_trend_exit(self):
        frame = bars([D, (50.3, 51.0, 50.2, 50.8), (50.8, 51.4, 50.6, 51.2)])
        frame.iloc[HIST + 1, frame.columns.get_loc('sma10')] = 50.8
        trade = simulate_trade(frame, setup_for(frame), CFG)
        self.assertEqual(trade.exits, [(day(frame, 3), 51.2, 1.0, 'open_at_end')])

    def test_no_actions_after_full_exit(self):
        # stopped on day 2; day 2 closes below SMA10 and later bars exist: nothing more may happen
        trade, frame = run([D, (50.0, 50.1, 49.0, 45.0), (44.0, 45.0, 43.0, 44.0)])
        self.assertEqual(trade.exits, [(day(frame, 2), 49.79, 1.0, 'stop')])

    def test_same_day_stop_out_in_open_mode(self):
        trade, frame = run([(49.80, 50.50, 49.50, 50.30)])
        self.assertEqual(trade.exits, [(day(frame, 1), 49.79, 1.0, 'stop')])
        self.assertFalse(trade.open_at_end)

    def test_low_mode_no_same_day_stop(self):
        trade, frame = run([(49.80, 50.50, 49.50, 50.30), (50.3, 50.9, 50.1, 50.6)], stop_mode='low')
        self.assertEqual(trade.stop0, 49.49)
        self.assertEqual(trade.exits, [(day(frame, 2), 50.6, 1.0, 'open_at_end')])

    def test_day4_reduce_once_and_breakeven(self):
        after = [D, *UP, (51.6, 52.0, 51.4, 51.8), (51.0, 51.2, 50.20, 50.5)]
        trade, frame = run(after)
        self.assertEqual(trade.exits, [(day(frame, 5), 51.6, 0.4, 'reduce'), (day(frame, 6), 50.26, 0.6, 'stop')])

    def test_day4_not_profitable_never_reduces(self):
        flat4 = UP[:2] + [(50.3, 50.6, 50.0, 50.20)]
        after = [D, *flat4, (50.3, 51.5, 50.2, 51.4), (51.4, 52.5, 51.3, 52.4), (52.4, 53.0, 52.2, 52.9)]
        trade, frame = run(after)
        self.assertEqual(trade.exits, [(day(frame, 7), 52.9, 1.0, 'open_at_end')])

    def test_gap_below_stop_on_reduce_morning_stops_all(self):
        trade, frame = run([D, *UP, (49.50, 50.0, 49.40, 49.9)])
        self.assertEqual(trade.exits, [(day(frame, 5), 49.50, 1.0, 'stop')])

    def test_trend_exit_next_open_overrides_reduce(self):
        # days 2-3 spike to 70 so SMA10 sits above the profitable day-4 close of 51.5
        spike = [(50.3, 70.5, 50.2, 70.0), (70.0, 70.5, 69.5, 70.0), (70.0, 70.0, 51.0, 51.5)]
        trade, frame = run([D, *spike, (51.2, 51.5, 50.9, 51.0)])
        self.assertGreater(frame['sma10'].iloc[HIST + 3], 51.5)
        self.assertEqual(trade.exits, [(day(frame, 5), 51.2, 1.0, 'trend')])

    def test_trend_check_includes_entry_day(self):
        trade, frame = run([(49.80, 50.50, 49.80, 50.30), (50.0, 50.4, 49.9, 50.2)], history_top=52.0, pivot=50.0)
        self.assertGreater(frame['sma10'].iloc[HIST], 50.30)
        self.assertEqual(trade.exits, [(day(frame, 2), 50.0, 1.0, 'trend')])

    def test_stop_gap_fills_at_open(self):
        trade, frame = run([D, (49.00, 49.5, 48.8, 49.2)])
        self.assertEqual(trade.exits, [(day(frame, 2), 49.00, 1.0, 'stop')])

    def test_open_at_end_marked(self):
        trade, frame = run([D, (50.3, 51.0, 50.2, 50.8)])
        self.assertTrue(trade.open_at_end)
        self.assertEqual(trade.exits[-1], (day(frame, 2), 50.8, 1.0, 'open_at_end'))

    def test_marks_are_t_scale_closes_while_held(self):
        trade, frame = run([D, (50.3, 51.0, 50.2, 50.8), (49.0, 49.5, 48.8, 49.2), (49.0, 49.5, 48.8, 49.2)])
        self.assertEqual(list(trade.marks.index), [day(frame, 1), day(frame, 2), day(frame, 3)])  # stopped day 3
        self.assertEqual(list(trade.marks), [50.30, 50.8, 49.2])

    def test_end_bounds_the_simulation(self):
        frame = bars([D, (50.3, 51.0, 50.2, 50.8), (49.0, 49.5, 48.8, 49.2)])
        trade = simulate_trade(frame, setup_for(frame), CFG, end=day(frame, 2))
        self.assertEqual(trade.exits, [(day(frame, 2), 50.8, 1.0, 'open_at_end')])
        self.assertIsNone(simulate_trade(frame, setup_for(frame), CFG, end=frame.index[HIST - 1]))

    def test_missing_session_is_skipped(self):
        frame = bars([D, (50.3, 51.0, 50.2, 50.8), (50.8, 51.4, 50.6, 51.2)])
        frame.iloc[HIST + 1, :4] = np.nan  # day 2 missing
        trade = simulate_trade(frame, setup_for(frame), CFG)
        self.assertEqual(trade.exits, [(day(frame, 3), 51.2, 1.0, 'open_at_end')])


class TestAccounting(TestCase):
    def test_r_accounting_exact(self):
        trade, _ = run([(49.80, 50.50, 49.50, 50.30)])
        r0 = 50.26 - 49.79 + 2 * CS * 50.26
        self.assertEqual(trade.cost_side, CS)
        self.assertAlmostEqual(trade.r_gross, (49.79 - 50.26) / r0)
        self.assertAlmostEqual(trade.r_net, (49.79 - 50.26) / r0 - CS * (50.26 + 49.79) / r0)

    def test_partial_exits_are_weighted(self):
        after = [D, *UP, (51.6, 52.0, 51.4, 51.8), (51.0, 51.2, 50.20, 50.5)]
        trade, _ = run(after)
        r0 = 50.26 - 49.79 + 2 * CS * 50.26
        gross = (0.4 * (51.6 - 50.26) + 0.6 * (50.26 - 50.26)) / r0
        self.assertAlmostEqual(trade.r_gross, gross)
        self.assertAlmostEqual(trade.r_net, gross - CS * (50.26 + 0.4 * 51.6 + 0.6 * 50.26) / r0)

    def test_cost_mult_doubles_costs(self):
        one, _ = run([(49.80, 50.50, 49.50, 50.30)])
        two, _ = run([(49.80, 50.50, 49.50, 50.30)], cost_mult=2.0)
        self.assertEqual(two.cost_side, 2 * CS)
        r0 = 50.26 - 49.79 + 4 * CS * 50.26
        self.assertAlmostEqual(two.r_net, (49.79 - 50.26) / r0 - 2 * CS * (50.26 + 49.79) / r0)
        self.assertAlmostEqual(two.r_gross, (49.79 - 50.26) / r0)
        self.assertEqual(one.exits, two.exits)

    def test_prices_use_signal_day_raw_scale(self):
        frame = bars([D])
        frame[['open', 'high', 'low', 'close', 'sma10']] /= 2  # split-adjusted series half of the traded price
        setup = setup_for(frame, pivot=25.00)
        trade = simulate_trade(frame, setup, CFG)
        self.assertEqual((trade.entry_price, trade.stop0), (50.26, 49.79))


class TestFromEntry(TestCase):
    def test_given_entry_and_stop_use_the_same_exit_engine(self):
        frame = bars([D, (50.3, 51.0, 50.2, 50.8), (49.0, 49.5, 48.8, 49.2)])
        trade = simulate_from_entry(frame, HIST - 1, 49.80, 48.00, CFG, ticker='Y', setup_id='ctl')
        self.assertEqual((trade.ticker, trade.setup_id, trade.entry_price, trade.stop0), ('Y', 'ctl', 49.80, 48.00))
        self.assertEqual(trade.entry_date, day(frame, 1))
        self.assertEqual(trade.exits, [(day(frame, 3), 49.2, 1.0, 'open_at_end')])
        self.assertEqual(trade.cost_side, CS)


class TestMarkAt(TestCase):
    def test_exits_after_the_boundary_are_replaced_by_a_mark(self):
        after = [D, *UP, (51.6, 52.0, 51.4, 51.8), (51.0, 51.2, 50.20, 50.5)]
        trade, frame = run(after)  # reduce on day 5, stop on day 6
        cut = mark_at(trade, day(frame, 5))
        self.assertEqual(cut.exits, [(day(frame, 5), 51.6, 0.4, 'reduce'), (day(frame, 5), 51.8, 0.6, 'open_at_end')])
        self.assertTrue(cut.open_at_end)
        r0 = 50.26 - 49.79 + 2 * CS * 50.26
        gross = 0.4 * (51.6 - 50.26) + 0.6 * (51.8 - 50.26)
        self.assertAlmostEqual(cut.r_net, (gross - CS * (50.26 + 0.4 * 51.6 + 0.6 * 51.8)) / r0)
        self.assertEqual(list(cut.marks.index), [day(frame, n) for n in range(1, 6)])
        self.assertEqual(len(trade.exits), 2)  # original untouched

    def test_boundary_on_the_last_exit_day_is_unchanged(self):
        trade, frame = run([(49.80, 50.50, 49.50, 50.30), (50.3, 51.0, 50.2, 50.8)])
        self.assertIs(mark_at(trade, day(frame, 1)), trade)

    def test_trade_closed_before_the_boundary_is_unchanged(self):
        trade, frame = run([(49.80, 50.50, 49.50, 50.30), (50.3, 51.0, 50.2, 50.8)])
        self.assertIs(mark_at(trade, day(frame, 2)), trade)


class TestAblationSwitches(TestCase):
    def test_trend_exit_uses_configured_sma(self):
        after = [D, (50.0, 50.4, 49.9, 50.2), (50.2, 50.6, 50.0, 50.4)]
        frame = bars(after, history_top=52.0)
        frame['sma20'] = 40.0  # far below every close: an SMA20 exit never fires
        setup = setup_for(frame, 50.0)
        sma10 = simulate_trade(frame, setup, CFG)
        sma20 = simulate_trade(frame, setup, dataclasses.replace(CFG, trend_sma=20))
        self.assertEqual(sma10.exits[0][3], 'trend')
        self.assertEqual(sma20.exits, [(day(frame, 3), 50.4, 1.0, 'open_at_end')])

    def test_trend_ma_is_in_the_signal_day_scale(self):
        after = [D, (50.0, 50.4, 49.9, 50.2), (50.2, 50.6, 50.0, 50.4)]
        frame = bars(after, history_top=52.0)
        frame['raw_close'] = frame['close'] * 2  # a later 2:1 split: traded prices were twice the stored ones
        trade = simulate_trade(frame, setup_for(frame, 50.0), CFG)  # pivot is stored-scale; the sim scales by k
        self.assertEqual(trade.exits[0][3], 'trend')
        self.assertEqual(trade.exits[0][1], 100.0)  # traded at 2 × the stored close

    def test_gap_rule_can_be_switched_off(self):
        gap = [(51.46, 53.5, 51.46, 53.2)]  # above C_t × (1 + ADR20) = 51.45
        self.assertIsNone(run(gap, pivot=53.00)[0])
        frame = bars(gap)
        off = simulate_trade(frame, setup_for(frame, 53.00), dataclasses.replace(CFG, gap_rule=False))
        self.assertIsNotNone(off)

    def test_reduce_day_zero_never_reduces(self):
        after = [D, *UP, (51.6, 52.0, 51.4, 51.8), (51.8, 52.2, 51.6, 52.0)]
        frame = bars(after)
        trade = simulate_trade(frame, setup_for(frame), dataclasses.replace(CFG, reduce_day=0))
        self.assertEqual([e[3] for e in trade.exits], ['open_at_end'])


def minute_bars(frame, rows, scale=1.0):
    """Entry-day (day 1) 1-minute bars from (hh:mm, o, h, l, c) rows, in raw prices × `scale`."""
    d = day(frame, 1).date()
    idx = pd.DatetimeIndex([pd.Timestamp(f'{d} {m}', tz='America/New_York') for m, *_ in rows])
    vals = [[x * scale for x in r[1:]] for r in rows]
    return pd.DataFrame(vals, columns=['open', 'high', 'low', 'close'], index=idx)


DIP_FIRST = [('09:30', 49.80, 49.85, 49.70, 49.75), ('09:35', 49.75, 49.76, 49.60, 49.70),
             ('10:00', 49.90, 50.10, 49.88, 50.05), ('10:01', 50.05, 50.50, 50.00, 50.40),
             ('15:59', 50.30, 50.35, 50.25, 50.30)]  # low 49.60 before the breakout through T = 50.01


class TestMinuteEntryDay(TestCase):
    def daily(self, after=(D,)):
        return bars(list(after) + UP)

    def test_dip_before_breakout_is_not_a_stop(self):
        frame = self.daily([(49.80, 50.50, 49.60, 50.30)])
        assert simulate_trade(frame, setup_for(frame), CFG).exits[0][3] == 'stop'  # daily proxy: stopped
        trade = simulate_trade(frame, setup_for(frame), CFG, stop_mode='minute', minutes=minute_bars(frame, DIP_FIRST))
        self.assertEqual((trade.entry_price, trade.stop0, trade.entry_basis), (50.26, 49.59, 'minute'))
        self.assertNotEqual(trade.exits[0][3], 'stop')

    def test_low_after_entry_stops_at_the_minute_stop(self):
        frame = self.daily([(49.80, 50.50, 49.40, 50.30)])
        rows = [('09:30', 49.80, 49.90, 49.75, 49.85), ('09:31', 49.85, 50.20, 49.84, 50.10),
                ('11:00', 50.00, 50.00, 49.40, 49.50), ('15:59', 50.20, 50.35, 50.10, 50.30)]
        trade = simulate_trade(frame, setup_for(frame), CFG, stop_mode='minute', minutes=minute_bars(frame, rows))
        self.assertEqual(trade.stop0, 49.74)  # min(low 49.75 before entry, entry-minute open 49.85) − tick
        self.assertEqual(trade.exits, [(day(frame, 1), 49.74, 1.0, 'stop')])

    def test_entry_minute_low_counts_against_us(self):
        frame = self.daily([(49.80, 50.50, 49.50, 50.30)])
        rows = [('09:30', 49.95, 50.20, 49.50, 50.10), ('15:59', 50.20, 50.35, 50.10, 50.30)]
        trade = simulate_trade(frame, setup_for(frame), CFG, stop_mode='minute', minutes=minute_bars(frame, rows))
        self.assertEqual((trade.stop0, trade.exits[0][1:]), (49.94, (49.94, 1.0, 'stop')))

    def test_touching_t_exactly_enters(self):
        frame = self.daily([(49.80, 50.50, 49.85, 50.30)])
        rows = [('09:30', 49.95, 50.01, 49.85, 50.00), ('09:31', 50.00, 50.40, 50.00, 50.30)]
        trade = simulate_trade(frame, setup_for(frame), CFG, stop_mode='minute', minutes=minute_bars(frame, rows))
        self.assertEqual((trade.entry_price, trade.stop0), (50.26, 49.94))  # entered in 09:30: S from its open

    def test_minute_that_never_trades_at_or_below_emax_is_skipped(self):
        frame = self.daily([(49.80, 50.60, 49.80, 50.40)])
        rows = [('09:30', 49.80, 49.90, 49.80, 49.85), ('09:31', 50.27, 50.40, 50.27, 50.35),
                ('09:32', 50.30, 50.40, 50.26, 50.30), ('15:59', 50.30, 50.45, 50.30, 50.40)]
        trade = simulate_trade(frame, setup_for(frame), CFG, stop_mode='minute', minutes=minute_bars(frame, rows))
        self.assertEqual(trade.stop0, 49.79)  # filled in 09:32 (low = Emax 50.26): known low 49.80 → S = 49.79

    def test_low_equal_to_the_stop_stops(self):
        frame = self.daily([(49.80, 50.50, 49.79, 50.30)])
        rows = [('09:30', 49.80, 50.20, 49.80, 50.10), ('12:00', 50.00, 50.00, 49.79, 49.90),
                ('15:59', 50.20, 50.35, 50.10, 50.30)]
        trade = simulate_trade(frame, setup_for(frame), CFG, stop_mode='minute', minutes=minute_bars(frame, rows))
        self.assertEqual(trade.exits[0][1:], (49.79, 1.0, 'stop'))

    def test_gap_through_the_stop_fills_at_that_minutes_open(self):
        frame = self.daily([(49.80, 50.50, 49.20, 50.30)])
        rows = [('09:30', 49.80, 50.20, 49.80, 50.10), ('10:00', 50.10, 50.15, 50.00, 50.05),
                ('12:00', 49.50, 49.60, 49.20, 49.30), ('15:00', 50.10, 50.20, 50.00, 50.10),
                ('15:59', 50.20, 50.35, 50.10, 50.30)]
        trade = simulate_trade(frame, setup_for(frame), CFG, stop_mode='minute', minutes=minute_bars(frame, rows))
        self.assertEqual(trade.exits[0][1:], (49.50, 1.0, 'stop'))

    def test_no_minute_through_the_trigger_means_no_entry(self):
        frame = self.daily()
        rows = [('09:30', 49.80, 50.00, 49.80, 49.95), ('15:59', 49.95, 50.00, 49.90, 50.00)]
        self.assertIsNone(simulate_trade(frame, setup_for(frame), CFG, stop_mode='minute',
                                         minutes=minute_bars(frame, rows)))

    def test_minute_stop_too_wide_skips_the_trade(self):
        frame = self.daily([(49.80, 50.50, 47.00, 50.30)])
        rows = [('09:30', 49.80, 49.80, 47.00, 47.50), ('10:00', 49.90, 50.10, 49.90, 50.05)]
        self.assertIsNone(simulate_trade(frame, setup_for(frame), CFG, stop_mode='minute',
                                         minutes=minute_bars(frame, rows)))  # (50.26 − 46.99) / 50.26 > ADR 5%

    def test_without_minutes_falls_back_to_the_daily_proxy(self):
        frame = self.daily()
        trade = simulate_trade(frame, setup_for(frame), CFG, stop_mode='minute', minutes=None)
        daily = simulate_trade(frame, setup_for(frame), CFG)
        self.assertEqual((trade.entry_basis, trade.exits, trade.stop0), ('daily', daily.exits, daily.stop0))

    def test_split_on_the_entry_day_is_rescaled(self):
        frame = self.daily([(49.80, 50.50, 49.60, 50.30)])
        frame.loc[frame.index[HIST:], 'raw_close'] = frame['close'].iloc[HIST:] / 2  # 2:1 split effective day 1
        trade = simulate_trade(frame, setup_for(frame), CFG, stop_mode='minute',
                               minutes=minute_bars(frame, DIP_FIRST, scale=0.5))
        self.assertEqual((trade.entry_price, trade.stop0), (50.26, 49.59))


class TestTriggerFill(TestCase):
    TRIGGER = dataclasses.replace(CFG, fill='trigger')

    def entry(self, rows, cfg):
        frame = bars([(49.80, 50.60, 49.60, 50.40), *UP])
        return simulate_trade(frame, setup_for(frame), cfg, stop_mode='minute', minutes=minute_bars(frame, rows))

    def test_default_fill_is_emax(self):
        self.assertEqual(self.entry(DIP_FIRST, CFG).entry_price, 50.26)

    def test_trigger_fill_at_t_when_the_minute_opens_below_it(self):
        self.assertEqual(self.entry(DIP_FIRST, self.TRIGGER).entry_price, 50.01)

    def test_trigger_fill_at_the_open_when_the_minute_opens_above_t(self):
        rows = [('09:30', 49.80, 49.90, 49.70, 49.85), ('09:31', 50.10, 50.30, 50.05, 50.20)]
        self.assertEqual(self.entry(rows, self.TRIGGER).entry_price, 50.10)

    def test_trigger_fill_never_above_emax(self):
        rows = [('09:30', 49.80, 49.90, 49.70, 49.85), ('09:31', 50.40, 50.50, 50.20, 50.45)]
        self.assertEqual(self.entry(rows, self.TRIGGER).entry_price, 50.26)

    def test_unknown_fill_rejected(self):
        with self.assertRaises(ValueError):
            dataclasses.replace(CFG, fill='mid')


def timed(frame, rows, volume=None, expected=None):
    """minute_bars plus optional volume column and expected cumulative volume (attrs) per row."""
    m = minute_bars(frame, rows)
    if volume is not None:
        m['volume'] = volume
    if expected is not None:
        m.attrs['expected_cum'] = np.asarray(expected, dtype=float)
    return m


OPEN_ABOVE_PIVOT = [('09:30', 50.10, 50.30, 50.00, 50.20), ('09:34', 50.20, 50.40, 50.05, 50.30),
                    ('09:35', 50.30, 50.45, 50.30, 50.40), ('09:36', 50.40, 50.60, 50.35, 50.55)]


class TestOpeningRangeEntry(TestCase):
    ORH5 = dataclasses.replace(CFG, orh_minutes=5, fill='trigger')

    def daily(self, d=(50.10, 50.70, 50.00, 50.50)):
        return bars([d, *UP])

    def test_orh_allows_an_open_above_the_pivot(self):
        frame = self.daily()
        assert simulate_trade(frame, setup_for(frame), CFG) is None  # PRD table: Open_D ≥ T, no cross
        trade = simulate_trade(frame, setup_for(frame), self.ORH5, stop_mode='minute',
                               minutes=timed(frame, OPEN_ABOVE_PIVOT))
        self.assertEqual((trade.entry_price, trade.stop0), (50.41, 49.99))  # T' = ORH 50.40 + tick; S = LOD − tick

    def test_opening_range_is_rescaled_on_a_split_day(self):
        frame = self.daily()
        frame.loc[frame.index[HIST:], 'raw_close'] = frame['close'].iloc[HIST:] / 2  # 2:1 split effective day 1
        half = [(m, *(x / 2 for x in r)) for m, *r in OPEN_ABOVE_PIVOT]
        trade = simulate_trade(frame, setup_for(frame), self.ORH5, stop_mode='minute', minutes=timed(frame, half))
        self.assertEqual((trade.entry_price, trade.stop0), (50.41, 49.99))

    def test_no_entry_inside_the_opening_range(self):
        frame = self.daily()
        rows = OPEN_ABOVE_PIVOT[:2]  # the range's own highs are not a break of it
        self.assertIsNone(simulate_trade(frame, setup_for(frame), self.ORH5, stop_mode='minute',
                                         minutes=timed(frame, rows)))

    def test_pivot_still_binds_when_above_the_range(self):
        frame = self.daily((49.50, 50.70, 49.40, 50.50))
        rows = [('09:30', 49.50, 49.70, 49.40, 49.60), ('09:35', 49.60, 49.90, 49.60, 49.85),
                ('09:40', 49.85, 50.05, 49.80, 50.00)]
        trade = simulate_trade(frame, setup_for(frame), self.ORH5, stop_mode='minute', minutes=timed(frame, rows))
        self.assertEqual(trade.entry_price, 50.01)  # T = 50.01 > ORH 49.70 + tick

    def test_no_opening_range_bars_means_no_entry(self):
        frame = self.daily()
        rows = [('09:40', 50.40, 50.60, 50.35, 50.55)]
        self.assertIsNone(simulate_trade(frame, setup_for(frame), self.ORH5, stop_mode='minute',
                                         minutes=timed(frame, rows)))


class TestEntryCutoffAndRvol(TestCase):
    def test_cutoff_rejects_late_breaks(self):
        frame = bars([(49.80, 50.50, 49.60, 50.30), *UP])
        late = [('09:30', 49.80, 49.90, 49.60, 49.85), ('11:00', 49.90, 50.20, 49.90, 50.10)]
        cfg = dataclasses.replace(CFG, entry_cutoff_min=60)
        self.assertIsNone(simulate_trade(frame, setup_for(frame), cfg, stop_mode='minute', minutes=timed(frame, late)))
        at_cutoff = [('09:30', 49.80, 49.90, 49.60, 49.85), ('10:30', 49.90, 50.20, 49.90, 50.10)]
        self.assertIsNone(simulate_trade(frame, setup_for(frame), cfg, stop_mode='minute',
                                         minutes=timed(frame, at_cutoff)))
        early = [('09:30', 49.80, 49.90, 49.60, 49.85), ('10:29', 49.90, 50.20, 49.90, 50.10)]
        self.assertIsNotNone(simulate_trade(frame, setup_for(frame), cfg, stop_mode='minute',
                                            minutes=timed(frame, early)))

    def test_rvol_waits_for_enough_volume(self):
        frame = bars([(49.80, 50.50, 49.60, 50.30), *UP])
        rows = [('09:30', 49.80, 49.90, 49.70, 49.85), ('09:31', 49.90, 50.20, 49.88, 50.10),
                ('09:32', 50.10, 50.20, 50.05, 50.15), ('09:33', 50.10, 50.20, 50.05, 50.15)]
        cfg = dataclasses.replace(CFG, rvol_min=1.5, fill='trigger')
        m = timed(frame, rows, volume=[100, 100, 400, 10], expected=[100, 200, 300, 400])  # RVOL by end: 1.0, 1.0, 2.0
        trade = simulate_trade(frame, setup_for(frame), cfg, stop_mode='minute', minutes=m)
        self.assertEqual((trade.entry_price, trade.stop0), (50.10, 49.69))  # 09:33 at its open, after 09:32 qualified

    def test_rvol_ignores_the_entry_minutes_own_volume(self):
        frame = bars([(49.80, 50.50, 49.60, 50.30), *UP])
        rows = [('09:30', 49.80, 49.90, 49.70, 49.85), ('09:31', 49.90, 50.20, 49.88, 50.10)]
        cfg = dataclasses.replace(CFG, rvol_min=1.5)
        m = timed(frame, rows, volume=[100, 10_000], expected=[100, 200])  # the spike prints during the fill minute
        self.assertIsNone(simulate_trade(frame, setup_for(frame), cfg, stop_mode='minute', minutes=m))

    def test_rvol_exactly_at_the_threshold_passes(self):
        frame = bars([(49.80, 50.50, 49.60, 50.30), *UP])
        rows = [('09:30', 49.80, 49.90, 49.70, 49.85), ('09:31', 49.90, 50.20, 49.88, 50.10)]
        cfg = dataclasses.replace(CFG, rvol_min=1.5)
        m = timed(frame, rows, volume=[150, 0], expected=[100, 200])
        self.assertIsNotNone(simulate_trade(frame, setup_for(frame), cfg, stop_mode='minute', minutes=m))

    def test_rvol_never_allows_the_first_minute(self):
        frame = bars([(49.80, 50.50, 49.60, 50.30), *UP])
        cfg = dataclasses.replace(CFG, rvol_min=1.5)
        m = timed(frame, [('09:30', 49.80, 50.20, 49.70, 50.10)], volume=[1e9], expected=[1.0])
        self.assertIsNone(simulate_trade(frame, setup_for(frame), cfg, stop_mode='minute', minutes=m))

    def test_rvol_without_a_volume_baseline_means_no_entry(self):
        frame = bars([(49.80, 50.50, 49.60, 50.30), *UP])
        rows = [('09:30', 49.80, 50.20, 49.70, 50.10)]
        cfg = dataclasses.replace(CFG, rvol_min=1.5)
        m = timed(frame, rows, volume=[1e9])
        self.assertIsNone(simulate_trade(frame, setup_for(frame), cfg, stop_mode='minute', minutes=m))


class TestMinuteDailyMatch(TestCase):
    """Minute bars bought under today's ticker may belong to another company (renamed or reused symbols)."""

    def setUp(self):
        self.frame = bars([(49.80, 50.50, 49.60, 50.30), *UP])
        self.setup = setup_for(self.frame)

    def trade(self, scale):
        return simulate_trade(self.frame, self.setup, CFG, stop_mode='minute',
                              minutes=minute_bars(self.frame, DIP_FIRST, scale=scale))

    def test_another_companys_bars_fall_back_to_the_daily_entry(self):
        daily = simulate_trade(self.frame, self.setup, CFG)
        trade = self.trade(3.0)
        self.assertEqual((trade.entry_price, trade.stop0, trade.entry_basis),
                         (daily.entry_price, daily.stop0, 'mismatch'))

    def test_bars_far_below_the_daily_range_mismatch(self):
        self.assertEqual(self.trade(0.5).entry_basis, 'mismatch')

    def test_venue_noise_within_two_percent_is_kept(self):
        for late in (('15:58', 50.30, 51.25, 50.20, 50.30), ('15:58', 50.30, 50.30, 48.87, 50.00)):  # ±1.5%
            rows = [*DIP_FIRST[:-1], late, DIP_FIRST[-1]]
            trade = simulate_trade(self.frame, self.setup, CFG, stop_mode='minute',
                                   minutes=minute_bars(self.frame, rows))
            self.assertEqual(trade.entry_basis, 'minute')

    def test_a_print_beyond_two_percent_mismatches(self):
        rows = [*DIP_FIRST[:-1], ('15:58', 50.30, 51.60, 50.20, 50.30), DIP_FIRST[-1]]  # +2.2% over the daily high
        trade = simulate_trade(self.frame, self.setup, CFG, stop_mode='minute', minutes=minute_bars(self.frame, rows))
        self.assertEqual(trade.entry_basis, 'mismatch')


class TestMinuteDailyMatchEdges(TestCase):
    def test_bounds_are_inclusive_at_two_percent(self):
        frame = bars([(49.80, 50.50, 49.60, 50.30), *UP])
        edge = [*DIP_FIRST[:-1], ('15:58', 50.30, 50.50 * 1.02, 49.60 * 0.98, 50.30), DIP_FIRST[-1]]
        trade = simulate_trade(frame, setup_for(frame), CFG, stop_mode='minute', minutes=minute_bars(frame, edge))
        self.assertEqual(trade.entry_basis, 'minute')

    def test_split_day_bars_are_compared_in_the_daily_scale(self):
        frame = bars([(49.80, 50.50, 49.60, 50.30), *UP])
        frame.loc[frame.index[HIST:], 'raw_close'] = frame['close'].iloc[HIST:] / 2  # 2:1 split effective day 1
        trade = simulate_trade(frame, setup_for(frame), CFG, stop_mode='minute',
                               minutes=minute_bars(frame, DIP_FIRST, scale=0.5))
        self.assertEqual(trade.entry_basis, 'minute')


    def test_split_day_high_beyond_the_bound_mismatches(self):
        frame = bars([(49.80, 50.50, 49.60, 50.30), *UP])
        frame.loc[frame.index[HIST:], 'raw_close'] = frame['close'].iloc[HIST:] / 2  # factor 2 on day 1
        half = [(m, *(x / 2 for x in r)) for m, *r in DIP_FIRST]
        rows = [*half[:-1], ('15:58', 25.15, 26.00, 25.10, 25.15), half[-1]]  # 26.00 × 2 = 52.00 > 50.50 × 1.02
        trade = simulate_trade(frame, setup_for(frame), CFG, stop_mode='minute', minutes=minute_bars(frame, rows))
        self.assertEqual(trade.entry_basis, 'mismatch')


GAP_ROWS = [('09:30', 49.80, 49.90, 49.70, 49.85), ('09:31', 51.00, 51.20, 50.90, 51.10)]  # gaps over T and Emax


class TestStopMarketFill(TestCase):
    """Research program B0: a stop-market buy with no upper limit (spec resolution 2)."""
    STOP_MARKET = dataclasses.replace(CFG, fill='stop_market')

    def entry(self, rows, cfg, adr20=0.05):
        frame = bars([(49.80, 51.30, 49.60, 51.00), *UP])
        setup = setup_for(frame, adr20=adr20)
        return simulate_trade(frame, setup, cfg, stop_mode='minute', minutes=minute_bars(frame, rows))

    def test_uncapped_fill_takes_the_gap(self):
        trade = self.entry(GAP_ROWS, self.STOP_MARKET)
        self.assertEqual((trade.entry_price, trade.stop0, trade.entry_basis), (51.00, 49.69, 'minute'))

    def test_stop_market_fills_at_t_when_the_minute_opens_below_it(self):
        self.assertEqual(self.entry(DIP_FIRST, self.STOP_MARKET).entry_price, 50.01)

    def test_uncapped_risk_is_measured_from_the_fill(self):
        # (51.00 − 49.69)/51.00 = 2.6% > ADR 2%; measured from Emax 50.26 it would be 1.1% and pass
        self.assertIsNone(self.entry(GAP_ROWS, self.STOP_MARKET, adr20=0.02))

    def test_emax_cap_skips_a_fill_above_emax(self):
        self.assertIsNone(self.entry(GAP_ROWS, dataclasses.replace(self.STOP_MARKET, emax_cap=True)))

    def test_emax_cap_keeps_a_fill_within_emax(self):
        self.assertEqual(self.entry(DIP_FIRST, dataclasses.replace(self.STOP_MARKET, emax_cap=True)).entry_price,
                         50.01)

    def test_phase_a_fills_unchanged(self):
        self.assertIsNone(self.entry(GAP_ROWS, dataclasses.replace(CFG, fill='trigger')))  # limit at Emax
        self.assertEqual(self.entry(DIP_FIRST, CFG).entry_price, 50.26)


class TestTrendFilter(TestCase):
    def frame(self, leader):
        f = bars([D, *UP])
        f['sma50'], f['hi252'], f['lo252'] = 1.0, f['close'], 1.0
        f['sma200'] = np.linspace(0.1, 0.5, len(f)) if leader else 0.5
        return f

    def test_trend_filter_skips_a_non_leader(self):
        f = self.frame(leader=False)
        self.assertIsNone(simulate_trade(f, setup_for(f), dataclasses.replace(CFG, trend_filter=True)))

    def test_trend_filter_keeps_a_leader(self):
        f = self.frame(leader=True)
        self.assertIsNotNone(simulate_trade(f, setup_for(f), dataclasses.replace(CFG, trend_filter=True)))


class TestCoverageAndCostMultiple(TestCase):
    def test_minute_matches_follows_the_daily_bar(self):
        from dataminer.momentum._sim import minute_matches
        frame = bars([(49.80, 50.60, 49.60, 50.40), *UP])
        t = HIST - 1
        self.assertTrue(minute_matches(frame, t, minute_bars(frame, DIP_FIRST)))
        self.assertFalse(minute_matches(frame, t, minute_bars(frame, DIP_FIRST, scale=2.0)))  # another company
        self.assertFalse(minute_matches(frame, t, minute_bars(frame, DIP_FIRST).iloc[:0]))  # no bars

    def test_r_net_at_matches_a_rerun_at_that_cost(self):
        from dataminer.momentum._sim import r_net_at
        frame = bars([D, *UP])
        once = simulate_trade(frame, setup_for(frame), CFG)
        twice = simulate_trade(frame, setup_for(frame), CFG, cost_mult=2.0)
        self.assertAlmostEqual(r_net_at(once, 2.0), twice.r_net, places=12)
        self.assertAlmostEqual(r_net_at(once, 1.0), once.r_net, places=12)
