"""Entry gates of program v2: breakout health and QQQ 10/20 (spec 2026-12-04-momentum-breakout-health). No database."""
from dataclasses import replace
from unittest import TestCase

import numpy as np
import pandas as pd
from dataminer.momentum._gates import HEALTH_WINDOW, breakout_health, qqq_fast_ok
from dataminer.momentum._research import regime_filter
from dataminer.momentum._sim import Trade, _r

from momentum_fixtures import path_minutes
from test_momentum_runner import fake_universe, sim, TWO_EXITS

SESSIONS = pd.bdate_range('2024-01-01', periods=40)


def trade(entry_i: int, closes: list[float], exit_i: int | None = None, exit_px: float | None = None) -> Trade:
    """Entry 10, stop 9 (1R = 1.0, no costs); marks = closes from the entry day on; a full exit at exit_i."""
    days = SESSIONS[entry_i:entry_i + len(closes)]
    exits = [(SESSIONS[exit_i], exit_px, 1.0, 'stop')] if exit_i is not None else \
        [(days[-1], closes[-1], 1.0, 'open_at_end')]
    t = Trade('X', f'X{entry_i}', SESSIONS[entry_i - 1], SESSIONS[entry_i], 10.0, 9.0, 1.0, exits=exits,
              marks=pd.Series(closes, index=days))
    _r(t)  # as simulate_trade does
    return t


class TestBreakoutHealth(TestCase):
    def test_mean_of_marks_at_each_close(self):
        a, b = trade(5, [11.0, 12.0, 13.0]), trade(6, [9.5, 9.0, 8.0])
        health = breakout_health([(None, a), (None, b)], SESSIONS)
        self.assertEqual(health[SESSIONS[5]], 1.0)  # a alone, marked at 11
        self.assertEqual(health[SESSIONS[6]], (2.0 - 0.5) / 2)

    def test_a_later_collapse_is_invisible(self):
        rich = trade(5, [11.0, 12.0, 4.0])
        poor = trade(5, [11.0, 12.0, 14.0])
        day = SESSIONS[6]
        self.assertEqual(breakout_health([(None, rich)], SESSIONS)[day], breakout_health([(None, poor)], SESSIONS)[day])

    def test_closed_trades_count_at_realised_r(self):
        stopped = trade(5, [9.5, 8.0], exit_i=6, exit_px=8.5)
        health = breakout_health([(None, stopped)], SESSIONS)
        self.assertEqual(health[SESSIONS[10]], -1.5)

    def test_window_drops_old_entries(self):
        t = trade(5, [11.0] * 30)
        health = breakout_health([(None, t)], SESSIONS)
        self.assertEqual(health[SESSIONS[5 + HEALTH_WINDOW - 1]], 1.0)
        self.assertTrue(np.isnan(health[SESSIONS[5 + HEALTH_WINDOW]]))
        self.assertTrue(np.isnan(health[SESSIONS[4]]))


def closes(values) -> pd.DataFrame:
    return pd.DataFrame({'close': values}, index=pd.bdate_range('2024-01-01', periods=len(values)))


class TestQqqFast(TestCase):
    def test_rising_trend_opens(self):
        q = closes(np.linspace(100, 130, 40))
        self.assertTrue(qqq_fast_ok(q, q.index[-1]))

    def test_too_little_history_closes(self):
        q = closes(np.linspace(100, 130, 24))  # SMA20 five sessions back needs 25 closes
        self.assertFalse(qqq_fast_ok(q, q.index[-1]))
        q = closes(np.linspace(100, 130, 25))
        self.assertTrue(qqq_fast_ok(q, q.index[-1]))

    def test_fast_average_below_its_value_five_sessions_ago_closes(self):
        q = closes([102.2, 102.1, 101.3, 102.2, 104.0, 105.8, 110.5, 111.4, 110.6, 110.7, 111.0, 111.7, 112.1, 112.9,
                    109.6, 111.9, 111.1, 108.9, 110.8, 114.2, 115.8, 116.6, 114.9, 122.2, 124.9, 122.6, 121.2, 121.8,
                    118.6, 119.5, 118.9, 122.3, 125.2, 119.0, 119.6, 116.3, 119.4, 120.2, 122.0, 120.0])
        sma10, sma20 = (q['close'].rolling(n).mean() for n in (10, 20))
        self.assertTrue(sma10.iloc[-1] > sma20.iloc[-1] and sma20.iloc[-1] > sma20.iloc[-6])
        self.assertTrue(sma10.iloc[-1] > sma10.iloc[-5] and sma10.iloc[-1] > sma10.iloc[-4])  # rising over 3-4
        self.assertLessEqual(sma10.iloc[-1], sma10.iloc[-6])  # but not over 5 sessions
        self.assertFalse(qqq_fast_ok(q, q.index[-1]))

    def test_the_signal_days_close_counts(self):
        q = closes([*np.linspace(100, 130, 39), 50.0])  # a crash on the last close
        self.assertTrue(qqq_fast_ok(q, q.index[-2]))
        self.assertFalse(qqq_fast_ok(q, q.index[-1]))

    def test_falling_trend_closes(self):
        q = closes(np.linspace(130, 100, 40))
        self.assertFalse(qqq_fast_ok(q, q.index[-1]))

    def test_sma10_above_but_sma20_falling_closes(self):
        q = closes([*np.linspace(150, 100, 30), *np.linspace(100, 125, 10)])  # sharp V: SMA10 > SMA20, SMA20 falls
        day = q.index[-1]
        sma10, sma20 = (q['close'].rolling(n).mean() for n in (10, 20))
        self.assertGreater(sma10[day], sma20[day])
        self.assertLess(sma20[day], sma20.iloc[-6])
        self.assertFalse(qqq_fast_ok(q, day))


class TestGateModes(TestCase):
    def test_health_gate_reads_the_universe_series(self):
        frame = sim.bars(TWO_EXITS)
        days = frame.index
        u = replace(fake_universe(frame), health=pd.Series([0.5, -0.1, np.nan, 0.0], index=days[:4]))
        gate = regime_filter(u, 'health')
        self.assertEqual([gate(d) for d in days[:4]], [True, False, False, False])  # 0 is not > 0
        self.assertFalse(gate(days[-1]))  # no value → closed

    def test_health_gate_without_series_refuses(self):
        with self.assertRaises(ValueError):
            regime_filter(fake_universe(sim.bars(TWO_EXITS)), 'health')

    def test_qqq_fast_mode(self):
        u = fake_universe(sim.bars(TWO_EXITS))
        up, down = closes(np.linspace(100, 130, 40)), closes(np.linspace(130, 100, 40))
        self.assertTrue(regime_filter(replace(u, qqq=up), 'qqq_fast')(up.index[-1]))
        self.assertFalse(regime_filter(replace(u, qqq=down), 'qqq_fast')(down.index[-1]))


class TestWithHealth(TestCase):
    def test_only_trades_entered_on_minute_bars_count(self):
        """The daily-bar proxy stops most entries on day one (stop just under the open): it would read every
        market as unhealthy, so without minute bars there is no health at all."""
        from dataminer.momentum._program_run import scan_config
        from dataminer.momentum._research import build_universe, with_health
        from test_momentum_runner import synthetic_snapshot
        from test_momentum_walkforward import PROGRAM
        u = build_universe(synthetic_snapshot(), scan_config(PROGRAM))
        cfg, lo, hi = PROGRAM.b0.config(PROGRAM.base), u.sessions[0], u.sessions[-1]  # synthetic setups are early
        self.assertTrue(with_health(u, cfg, lo, hi, minutes=None).health.isna().all())
        health = with_health(u, cfg, lo, hi, minutes=path_minutes(synthetic_snapshot())).health
        self.assertTrue(health.notna().any())
