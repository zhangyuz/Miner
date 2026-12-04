"""Trend-leader predicate (research program step 3 filter). No database."""
from unittest import TestCase

import numpy as np
import pandas as pd
from dataminer.momentum import MomentumConfig
from dataminer.momentum._features import add_features
from dataminer.momentum._trend import is_trend_leader

N = 30


def rows(**last):
    """N sessions: close 100 > SMA50 90 > rising SMA200 70→80, 252-high 110, 252-low 60; `last` overrides t = N−1."""
    f = pd.DataFrame({'close': 100.0, 'sma50': 90.0, 'sma200': np.linspace(70, 80, N), 'hi252': 110.0,
                      'lo252': 60.0}, index=pd.bdate_range('2024-01-02', periods=N))
    for col, value in last.items():
        f.iloc[-1, f.columns.get_loc(col)] = value
    return f


def daily(n, gap_at=None):
    close = np.linspace(50.0, 150.0, n)
    f = pd.DataFrame({'open': close, 'high': close * 1.01, 'low': close * 0.99, 'close': close, 'volume': 1e6,
                      'raw_close': close, 'raw_volume': 1e6}, index=pd.bdate_range('2020-01-02', periods=n))
    if gap_at is not None:
        f.iloc[gap_at, [1, 2]] = np.nan
    return add_features(f, MomentumConfig())


class TestTrendLeader(TestCase):
    def test_steady_uptrend_is_a_leader(self):
        self.assertTrue(is_trend_leader(rows(), N - 1))
        self.assertTrue(is_trend_leader(daily(300), 299))

    def test_each_condition_alone_rejects(self):
        for name, change in {'close below sma50': {'close': 89.0, 'hi252': 100.0, 'lo252': 60.0},
                             'sma50 below sma200': {'sma50': 79.0},
                             'far below the high': {'hi252': 134.0},
                             'too close to the low': {'lo252': 77.0}}.items():
            with self.subTest(name):
                self.assertFalse(is_trend_leader(rows(**change), N - 1))

    def test_sma200_equal_to_21_sessions_ago_is_not_rising(self):
        f = rows()
        f.iloc[-1, f.columns.get_loc('sma200')] = f['sma200'].iloc[N - 1 - 21]
        self.assertFalse(is_trend_leader(f, N - 1))
        f.iloc[-1, f.columns.get_loc('sma200')] = f['sma200'].iloc[N - 1 - 20]  # the lag is 21, not 20
        self.assertTrue(is_trend_leader(f, N - 1))

    def test_bounds_are_inclusive_for_high_and_low(self):
        self.assertTrue(is_trend_leader(rows(close=78.0, sma50=77.0, sma200=76.0, hi252=104.0, lo252=60.0), N - 1))

    def test_short_history_is_not_a_leader(self):
        f = daily(251)
        self.assertTrue(np.isnan(f['hi252'].iloc[-1]))
        self.assertFalse(is_trend_leader(f, 250))
        self.assertFalse(is_trend_leader(rows(), 20))  # no SMA200 21 sessions back

    def test_missing_session_in_window_is_not_a_leader(self):
        self.assertFalse(is_trend_leader(daily(300, gap_at=200), 299))


class TestTrendLeaderBoundaries(TestCase):
    def test_first_session_with_a_lagged_sma200(self):
        self.assertTrue(is_trend_leader(rows(), 21))  # SMA200 21 sessions back is row 0

    def test_equalities_are_not_a_leader(self):
        self.assertFalse(is_trend_leader(rows(close=90.0, hi252=110.0, lo252=60.0), N - 1))  # close = SMA50
        self.assertFalse(is_trend_leader(rows(sma50=80.0), N - 1))  # SMA50 = SMA200
