"""Vegas/wedge signal rules and closed-bar handling. Pure: no database or network."""
from datetime import datetime, timedelta, timezone
from unittest import TestCase
from unittest.mock import MagicMock, patch

import numpy as np
import pandas as pd
from dataminer import MarketDataShovel, VegasTunnel
from dataminer._bar_closure import drop_incomplete_source_bars, drop_unclosed_bars

WARM = VegasTunnel.WARMUP_BARS


def tunnel_frame(n: int = WARM + 200, trend: int = 1) -> pd.DataFrame:
    """Flat-ish tunnel at 99..100 with a gently rising/falling EMA144 and a set trend."""
    i = np.arange(n, dtype=float)
    drift = 0.001 * i * (1 if trend >= 0 else -1)
    ema144 = 100 + drift
    df = pd.DataFrame({
        'ema144': ema144,
        'ema169': ema144 - 1,
        'ema576': 100 + trend,
        'ema676': 100.0,
        'ema12': 99.5 + drift,  # inside the tunnel
        'ema10': 99.5 + drift,
        'ema20': 99.5 + drift,
    }, index=pd.date_range('2026-01-02 14:30', periods=n, freq='30min'))
    df['close'] = df['ema12']
    df['open'] = df['close']
    df['high'] = df['close'] + 0.1
    df['low'] = df['close'] - 0.1
    return df


def break_out(df: pd.DataFrame, at: int, up: bool = True, length: int = 3) -> None:
    """EMA12 and close leave the tunnel on bar ``at`` and stay out for ``length`` bars."""
    rows = df.index[at:at + length]
    level = df['ema144'].iloc[at] + 1 if up else df['ema169'].iloc[at] - 1
    df.loc[rows, ['ema12', 'close']] = level


class CooldownTest(TestCase):
    def test_same_direction_suppressed_within_window(self):
        sig = np.zeros(60, dtype=int)
        sig[[0, 10, 30]] = 1
        out = VegasTunnel._cooldown(sig, 26)
        self.assertEqual(list(np.flatnonzero(out)), [0, 30])

    def test_opposite_signal_resets(self):
        sig = np.zeros(20, dtype=int)
        sig[[0, 5, 8]] = [1, -1, 1]
        self.assertEqual(list(VegasTunnel._cooldown(sig, 26)[[0, 5, 8]]), [1, -1, 1])


class VegasSignalTest(TestCase):
    def setUp(self):
        self.vt = VegasTunnel.get_instance()

    def signals(self, df):
        return self.vt._vegas_double_tunnel_signals(df)['vegas_signal']

    def test_buy_on_trend_aligned_breakout(self):
        df = tunnel_frame()
        break_out(df, WARM + 50)
        sig = self.signals(df)
        self.assertEqual(sig.iloc[WARM + 50], 2)
        self.assertEqual(int((sig != 0).sum()), 1)

    def test_sell_on_downtrend_breakdown(self):
        df = tunnel_frame(trend=-1)
        break_out(df, WARM + 50, up=False)
        self.assertEqual(self.signals(df).iloc[WARM + 50], -2)

    def test_counter_trend_breakout_ignored(self):
        df = tunnel_frame(trend=-1)
        break_out(df, WARM + 50, up=True)
        self.assertFalse(self.signals(df).any())

    def test_no_signal_before_warm_up(self):
        df = tunnel_frame()
        break_out(df, WARM - 10)
        self.assertFalse(self.signals(df).any())

    def test_close_back_inside_tunnel_ignored(self):
        df = tunnel_frame()
        break_out(df, WARM + 50)
        df.iloc[WARM + 50, df.columns.get_loc('close')] = 99.5
        self.assertFalse(self.signals(df).any())

    def test_flat_or_falling_ema144_ignored(self):
        df = tunnel_frame()
        df['ema144'] = 100.0
        df['ema169'] = 99.0
        break_out(df, WARM + 50)
        self.assertFalse(self.signals(df).any())

    def test_repeat_cross_within_cooldown_suppressed(self):
        df = tunnel_frame()
        break_out(df, WARM + 50)
        break_out(df, WARM + 60)  # back inside at +53, out again at +60
        break_out(df, WARM + 100)
        sig = self.signals(df)
        self.assertEqual(list(np.flatnonzero(sig.to_numpy())), [WARM + 50, WARM + 100])

    def test_missing_columns_raise(self):
        with self.assertRaises(ValueError):
            self.vt._vegas_double_tunnel_signals(tunnel_frame().drop(columns=['ema676']))


class WedgeSignalTest(TestCase):
    def setUp(self):
        self.vt = VegasTunnel.get_instance()

    @staticmethod
    def pop_frame(at: int, trend: int = 1, side: float = 5.0) -> pd.DataFrame:
        """EMA10/20 sit ``side`` above the tunnel; close dips under them, then pops above."""
        df = tunnel_frame(trend=trend)
        base = df['ema144'] + side
        df['ema20'] = base
        # spread rising around ``at`` (positive slope) but bounded, so price stays on its side
        df['ema10'] = base + np.clip(0.01 * (np.arange(len(df)) - at), -0.3, 0.3)
        df['close'] = df['ema10'] + 0.5
        df.iloc[at - 1, df.columns.get_loc('close')] = df['ema20'].iloc[at - 1] - 0.5
        return df

    def test_pop_above_tunnel_in_uptrend(self):
        df = self.pop_frame(WARM + 50)
        sig = self.vt._update_wedge_signals(df)['wedge_signal']
        self.assertEqual(list(np.flatnonzero(sig.to_numpy())), [WARM + 50])
        self.assertEqual(sig.iloc[WARM + 50], 1)

    def test_pop_inside_or_below_tunnel_ignored(self):
        df = self.pop_frame(WARM + 50, side=-2.0)  # close stays inside the tunnel
        self.assertFalse(self.vt._update_wedge_signals(df)['wedge_signal'].any())

    def test_pop_against_trend_ignored(self):
        df = self.pop_frame(WARM + 50, trend=-1, side=5.0)
        self.assertFalse(self.vt._update_wedge_signals(df)['wedge_signal'].any())

    def test_repeat_pop_within_cooldown_suppressed(self):
        df = self.pop_frame(WARM + 50)
        df.iloc[WARM + 55, df.columns.get_loc('close')] = df['ema20'].iloc[WARM + 55] - 0.5
        sig = self.vt._update_wedge_signals(df)['wedge_signal']
        self.assertEqual(list(np.flatnonzero(sig.to_numpy())), [WARM + 50])


def utc(text: str) -> datetime:
    return datetime.fromisoformat(text).replace(tzinfo=timezone.utc)


class BarClosureTest(TestCase):
    def test_in_progress_source_bar_dropped(self):
        idx = pd.date_range('2026-11-30 14:30', periods=4, freq='5min')  # 09:30..09:45 ET
        bars = pd.DataFrame({'close': range(4)}, index=idx)
        kept = drop_incomplete_source_bars(bars, utc('2026-11-30 14:49:59'))
        self.assertEqual(list(kept.index), list(idx[:3]))

    def test_open_bar_dropped(self):
        # 30m bars 09:30, 10:00, 10:30 ET; at 10:31 the 10:30 bar is still forming.
        idx = pd.date_range('2026-11-30 14:30', periods=3, freq='30min')
        bars = pd.DataFrame({'close': [1, 2, 3]}, index=idx)
        kept = drop_unclosed_bars(bars, timedelta(minutes=30), utc('2026-11-30 15:31'))
        self.assertEqual(list(kept.index), list(idx[:2]))

    def test_bar_missing_last_source_bar_dropped(self):
        idx = pd.date_range('2026-11-30 14:30', periods=2, freq='30min')
        bars = pd.DataFrame({'close': [1, 2]}, index=idx)
        # Provider has only published up to 10:25 ET, so the 10:00 bar lacks its 10:25 piece.
        kept = drop_unclosed_bars(bars, timedelta(minutes=30), utc('2026-11-30 15:31'),
                                  source_end=utc('2026-11-30 15:25'))
        self.assertEqual(list(kept.index), list(idx[:1]))

    def test_half_day_last_bar_ends_at_early_close(self):
        # 2026-11-27 closes at 13:00 ET; the 65m bar from 12:45 ET ends at 13:00, not 13:50.
        bars = pd.DataFrame({'close': [1]}, index=pd.DatetimeIndex(['2026-11-27 17:45']))
        kept = drop_unclosed_bars(bars, timedelta(minutes=65), utc('2026-11-27 18:01'))
        self.assertEqual(len(kept), 1)


class IntradayBarsTest(TestCase):
    """get_intraday_bars merges stored and live 5m bars and trims to closed bars."""

    @staticmethod
    def five_min(start: str, periods: int, close: float) -> pd.DataFrame:
        ts = pd.date_range(start, periods=periods, freq='5min')
        return pd.DataFrame({'timestamp': (ts.astype('int64') // 10**9).astype(int), 'ticker': 'AAPL',
                             'open': close, 'high': close, 'low': close, 'close': close, 'volume': 100.0})

    def run_bars(self, stored, live, now):
        shovel = MagicMock()
        shovel.fetch_bars.return_value = live
        with patch('dataminer._market_data_shovel.Bar'), \
                patch('dataminer._market_data_shovel.mongo_2_df', return_value=stored), \
                patch('dataminer._market_data_shovel.TradeCalendarShovel'):
            return MarketDataShovel.get_intraday_bars(shovel, 'AAPL', '30m', live=True,
                                                      closed_only=True, now_utc=now)['30m']['AAPL']

    def test_live_overrides_stored_and_open_bars_dropped(self):
        stored = self.five_min('2026-11-30 14:30', 6, close=1.0)   # 09:30..09:55 ET, stale
        live = self.five_min('2026-11-30 14:30', 9, close=2.0)     # 09:30..10:10 ET, last forming
        bars = self.run_bars(stored, live, utc('2026-11-30 15:11'))
        self.assertEqual(list(bars.index), [pd.Timestamp('2026-11-30 14:30')])
        row = bars.iloc[0]
        self.assertEqual((row['close'], row['volume']), (2.0, 600.0))  # no double counting
