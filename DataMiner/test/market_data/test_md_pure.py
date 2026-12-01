"""Pure (no MongoDB) tests: contracts, sessions, bar materialization, indicators."""
from datetime import date, datetime, timezone
from unittest import TestCase

import numpy as np
import pandas as pd
from dataminer.market_data import (IndicatorKind, IndicatorSpec, InvalidArgumentError, Interval,
                                   MarketDataQuery, NativeInterval, PageRequest, normalize_indicators)
from dataminer.market_data._bars import canonical_native, materialize, source_digest
from dataminer.market_data._indicators import atr, compute_indicators, ema, rsi
from dataminer.market_data._sessions import XnysSchedule

NOW = datetime(2026, 12, 2, 12, tzinfo=timezone.utc)
SCHEDULE = XnysSchedule(now_utc=NOW)


def raw_5m(days, close='16:00', base=100.0):
    """Stored-style 5m rows (key = bar start epoch seconds) for NY regular sessions."""
    keys = []
    for day in days:
        local = pd.date_range(f'{day} 09:30', f'{day} {close}', freq='5min', inclusive='left', tz='America/New_York')
        keys.extend(int(t.timestamp()) for t in local)
    n = len(keys)
    close_px = base + np.arange(n) * 0.1
    return pd.DataFrame({'key': pd.array(keys, dtype='Int64'), 'open': close_px - 0.05, 'high': close_px + 0.2,
                         'low': close_px - 0.2, 'close': close_px, 'volume': np.full(n, 10.0)})


def raw_daily(start, periods):
    days = SCHEDULE.frame.index[SCHEDULE.frame.index >= pd.Timestamp(start)][:periods]
    close_px = 50 + np.arange(len(days)) * 1.0
    return pd.DataFrame({'key': days, 'open': close_px, 'high': close_px + 1, 'low': close_px - 1,
                         'close': close_px, 'volume': np.full(len(days), 1000.0)})


def ny(ts):
    return ts.tz_convert('America/New_York').strftime('%m-%d %H:%M')


class ContractsTest(TestCase):
    def test_indicator_groups_expand_dedupe_and_keep_order(self):
        specs = normalize_indicators([{'name': 'ema', 'periods': [20, 10, 20]},
                                      {'name': 'macd', 'configs': [{'fast': 12, 'slow': 26, 'signal': 9}]},
                                      {'name': 'ema', 'periods': [10]}])
        self.assertEqual([c for s in specs for c in s.columns],
                         ['ema:20', 'ema:10', 'macd:12/26/9.line', 'macd:12/26/9.signal', 'macd:12/26/9.histogram'])

    def test_indicator_validation(self):
        bad = [
            [{'name': 'ema', 'periods': [1]}],
            [{'name': 'ema', 'periods': [2001]}],
            [{'name': 'ema', 'periods': [True]}],
            [{'name': 'ema', 'periods': []}],
            [{'name': 'ema', 'periods': [5], 'extra': 1}],
            [{'name': 'bogus', 'periods': [5]}],
            [{'name': 'macd', 'configs': [{'fast': 26, 'slow': 12, 'signal': 9}]}],
            [{'name': 'sma', 'periods': list(range(2, 53))}],
            [{'name': 'sma', 'periods': [2]}] * 51,
        ]
        for groups in bad:
            with self.subTest(groups=str(groups)[:60]), self.assertRaises(InvalidArgumentError):
                normalize_indicators(groups)

    def test_query_normalizes_and_validates(self):
        q = MarketDataQuery(' brk-b ', date(2026, 1, 1), date(2026, 2, 1), '65m')
        self.assertEqual(q.ticker, 'BRK.B')
        self.assertIs(q.interval, Interval.M65)
        self.assertIs(q.interval.native, NativeInterval.FIVE_MINUTES)
        self.assertIs(Interval.MO1.native, NativeInterval.DAILY)
        for kwargs in ({'start': date(2026, 3, 1)}, {'interval': '2h'}, {'start': datetime(2026, 1, 1)}):
            args = {'ticker': 'AAPL', 'start': date(2026, 1, 1), 'end': date(2026, 2, 1), 'interval': '1d', **kwargs}
            with self.subTest(kwargs=kwargs), self.assertRaises(InvalidArgumentError):
                MarketDataQuery(**args)
        with self.assertRaises(InvalidArgumentError):
            PageRequest(limit=2001)


class MaterializeTest(TestCase):
    def frame(self, raw, interval, native=NativeInterval.FIVE_MINUTES, now=NOW):
        bars = canonical_native(raw, native, SCHEDULE, now)
        return materialize(bars, Interval(interval), SCHEDULE, now)

    def test_5m_timestamps_are_period_end_and_regular_session_only(self):
        raw = raw_5m(['2026-12-01'])
        pre = pd.DataFrame({'key': pd.array([int(pd.Timestamp('2026-12-01 08:00', tz='America/New_York').timestamp())],
                                            dtype='Int64'), 'open': 1.0, 'high': 1.0, 'low': 1.0, 'close': 1.0, 'volume': 1.0})
        out = self.frame(pd.concat([pre, raw], ignore_index=True), '5m')
        self.assertEqual(len(out), 78)
        self.assertEqual(ny(out['timestamp'].iloc[0]), '12-01 09:35')
        self.assertEqual(ny(out['timestamp'].iloc[-1]), '12-01 16:00')

    def test_65m_in_winter_and_half_day(self):
        out = self.frame(raw_5m(['2026-12-01']), '65m')
        self.assertEqual([ny(t)[-5:] for t in out['timestamp']], ['10:35', '11:40', '12:45', '13:50', '14:55', '16:00'])
        self.assertEqual(out['volume'].tolist(), [130.0] * 6)
        half = self.frame(raw_5m(['2026-11-27'], close='13:00'), '98m')
        self.assertEqual([ny(t)[-5:] for t in half['timestamp']], ['11:08', '12:46', '13:00'])
        self.assertTrue(half['period_closed'].all())

    def test_ohlc_aggregation(self):
        raw = raw_5m(['2026-12-01'])
        out = self.frame(raw, '30m').iloc[0]
        first6 = raw.iloc[:6]
        self.assertEqual((out['open'], out['high'], out['low'], out['close'], out['volume']),
                         (first6['open'].iloc[0], first6['high'].max(), first6['low'].min(),
                          first6['close'].iloc[-1], 60.0))
        self.assertAlmostEqual(out['amount_estimate'],
                               float(((first6.high + first6.low + first6.close) / 3 * first6.volume).sum()))

    def test_partial_period_flag(self):
        during = datetime(2026, 12, 1, 16, 2, tzinfo=timezone.utc)  # 11:02 ET
        out = self.frame(raw_5m(['2026-12-01']), '65m', now=during)
        self.assertEqual(out['period_closed'].tolist(), [True, False, False, False, False, False])

    def test_weekly_and_monthly(self):
        raw = raw_daily('2026-10-26', 25)  # through 2026-11-30 (Thanksgiving week)
        weeks = self.frame(raw, '1w', native=NativeInterval.DAILY)
        self.assertEqual(weeks['session_date'].dt.strftime('%m-%d').tolist(),
                         ['10-30', '11-06', '11-13', '11-20', '11-27', '11-30'])
        self.assertEqual(ny(weeks['timestamp'].iloc[4]), '11-27 13:00')  # half-day Friday close
        self.assertEqual(weeks['period_closed'].tolist(), [True] * 5 + [False])
        self.assertEqual(ny(weeks['timestamp'].iloc[5]), '12-04 16:00')  # open week: scheduled end
        months = self.frame(raw, '1mo', native=NativeInterval.DAILY)
        self.assertEqual(months['session_date'].dt.strftime('%m-%d').tolist(), ['10-30', '11-30'])
        self.assertEqual(months['volume'].tolist(), [5000.0, 20000.0])
        self.assertTrue(months['period_closed'].all())

    def test_daily_timestamp_is_session_close(self):
        out = self.frame(raw_daily('2026-11-25', 3), '1d', native=NativeInterval.DAILY)
        self.assertEqual([ny(t) for t in out['timestamp']], ['11-25 16:00', '11-27 13:00', '11-30 16:00'])

    def test_digest_changes_only_for_rows_before_watermark(self):
        raw = raw_5m(['2026-12-01'])
        mark = raw['key'].iloc[40]
        base = source_digest(raw, mark)
        later = raw.copy()
        later.loc[70, 'close'] += 1
        self.assertEqual(source_digest(later, mark), base)
        earlier = raw.copy()
        earlier.loc[10, 'close'] += 1
        self.assertNotEqual(source_digest(earlier, mark), base)


class IndicatorsTest(TestCase):
    def setUp(self):
        rng = np.random.default_rng(7)
        close = pd.Series(100 + np.cumsum(rng.normal(0, 1, 400)))
        self.frame = pd.DataFrame({'close': close, 'high': close + rng.uniform(0, 1, 400),
                                   'low': close - rng.uniform(0, 1, 400)})

    def test_ema_matches_pandas_adjust_false(self):
        np.testing.assert_allclose(ema(self.frame['close'], 20),
                                   self.frame['close'].ewm(span=20, adjust=False).mean(), atol=1e-12)

    def test_rsi_matches_reference_loop(self):
        n, close = 14, self.frame['close'].to_numpy()
        change = np.diff(close)
        gain, loss = np.clip(change, 0, None), np.clip(-change, 0, None)
        ag, al = gain[:n].mean(), loss[:n].mean()
        expected = [100 - 100 / (1 + ag / al)]
        for g, l in zip(gain[n:], loss[n:]):
            ag, al = ag + (g - ag) / n, al + (l - al) / n
            expected.append(100 - 100 / (1 + ag / al))
        got = rsi(self.frame['close'], n)
        self.assertTrue(got.iloc[:n].isna().all())
        np.testing.assert_allclose(got.iloc[n:].to_numpy(), expected, atol=1e-9)

    def test_atr_matches_reference_loop(self):
        n, f = 14, self.frame
        prev = f['close'].shift(1).to_numpy()
        tr = np.maximum.reduce([f['high'] - f['low'], np.abs(f['high'] - prev), np.abs(f['low'] - prev)])
        tr[0] = f['high'].iloc[0] - f['low'].iloc[0]
        value = tr[:n].mean()
        expected = [value]
        for t in tr[n:]:
            value += (t - value) / n
            expected.append(value)
        got = atr(f, n)
        self.assertTrue(got.iloc[:n - 1].isna().all())
        np.testing.assert_allclose(got.iloc[n - 1:].to_numpy(), expected, atol=1e-9)

    def test_null_rows_do_not_advance_state(self):
        close = self.frame['close'].copy()
        close.iloc[100] = np.nan
        out = compute_indicators(pd.DataFrame({'close': close, 'high': close, 'low': close}),
                                 (IndicatorSpec(IndicatorKind.EMA, period=10), IndicatorSpec(IndicatorKind.SMA, period=5)))
        self.assertTrue(np.isnan(out['ema:10'].iloc[100]))
        self.assertTrue(out['sma:5'].iloc[100:105].isna().all())
        self.assertFalse(np.isnan(out['sma:5'].iloc[105]))
        expected = close.dropna().ewm(span=10, adjust=False).mean()
        self.assertAlmostEqual(out['ema:10'].iloc[101], expected.loc[101])

    def test_macd_columns(self):
        out = compute_indicators(self.frame, (IndicatorSpec(IndicatorKind.MACD, fast=12, slow=26, signal=9),))
        line = ema(self.frame['close'], 12) - ema(self.frame['close'], 26)
        np.testing.assert_allclose(out['macd:12/26/9.line'], line)
        np.testing.assert_allclose(out['macd:12/26/9.histogram'], line - ema(line, 9))
