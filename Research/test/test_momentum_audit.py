"""Momentum breakout: data audit, raw-price restoration and snapshot (spec §6.2).

Pure functions use synthetic frames; the Mongo reader uses the disposable test DB (never 27017).
"""
import sys
import tempfile
from datetime import date
from pathlib import Path
from unittest import TestCase, skipUnless

import numpy as np
import pandas as pd
from bson import ObjectId
from research.momentum import (audit_frame, read_raw_docs, read_snapshot, restore_prices, valid_window,
                                write_snapshot)

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'DataMiner' / 'test'))
from market_data._mongo import TestDatabase, available  # noqa: E402

CAL = pd.bdate_range('2024-01-01', periods=40)


def raw_rows(closes, ticker='X', fetched=None, splits=None, dividends=None, start=0):
    """Rows as stored: OHLC all equal to close, volume 1000, fetched_at per row (default: day 39)."""
    n = len(closes)
    fetched = [CAL[39]] * n if fetched is None else fetched
    return pd.DataFrame({
        'ticker': ticker, 'date': CAL[start:start + n], 'open': closes, 'high': closes, 'low': closes,
        'close': closes, 'volume': 1000.0, 'dividends': dividends if dividends is not None else 0.0,
        'stock_splits': splits if splits is not None else 0.0, 'fetched_at': fetched})


class TestAudit(TestCase):
    def test_clean_rows_pass_untouched(self):
        clean, issues = audit_frame(raw_rows([10.0] * 10), CAL[:10])
        self.assertEqual(len(clean), 10)
        self.assertTrue(issues.empty)

    def test_ohlc_invalid_isolated(self):
        rows = raw_rows([10.0] * 10)
        rows.loc[3, 'high'] = 9.0  # high below close
        rows.loc[5, 'volume'] = -1.0
        clean, issues = audit_frame(rows, CAL[:10])
        self.assertEqual(len(clean), 8)
        self.assertEqual(sorted(issues.loc[issues.code == 'ohlc_invalid', 'date']), [CAL[3], CAL[5]])

    def test_duplicate_rows_flagged_latest_kept(self):
        rows = raw_rows([10.0] * 5)
        dup = rows.iloc[[2]].copy()
        dup['close'] = dup['high'] = dup['low'] = dup['open'] = 11.0
        dup['fetched_at'] = CAL[39] + pd.Timedelta(days=1)
        clean, issues = audit_frame(pd.concat([rows, dup]), CAL[:5])
        self.assertEqual(len(clean), 5)
        self.assertEqual(clean.loc[clean.date == CAL[2], 'close'].item(), 11.0)
        self.assertEqual(issues.loc[issues.code == 'duplicate', 'date'].tolist(), [CAL[2]])

    def test_bad_tick_without_split_isolated(self):
        closes = [10.0] * 15
        closes[7] = 1000.0
        clean, issues = audit_frame(raw_rows(closes), CAL[:15])
        self.assertNotIn(CAL[7], set(clean.date))
        self.assertEqual(issues.loc[issues.code == 'bad_tick', 'date'].tolist(), [CAL[7]])

    def test_jump_on_split_day_is_not_bad_tick(self):
        closes = [10.0] * 15
        closes[7] = 1000.0  # same spike as the bad-tick case, but a split is recorded on that day
        splits = [0.0] * 15
        splits[7] = 0.01
        clean, issues = audit_frame(raw_rows(closes, splits=splits), CAL[:15])
        self.assertEqual(len(clean), 15)
        self.assertNotIn('bad_tick', set(issues.code))

    def test_zero_volume_is_valid_zero_price_is_not(self):
        rows = raw_rows([10.0] * 6)
        rows.loc[1, 'volume'] = 0.0
        rows.loc[2, 'volume'] = 0.5
        rows.loc[3, ['open', 'high', 'low', 'close']] = 0.0
        rows.loc[4, 'open'] = np.nan
        clean, issues = audit_frame(rows, CAL[:6])
        self.assertEqual(sorted(issues.loc[issues.code == 'ohlc_invalid', 'date']), [CAL[3], CAL[4]])
        self.assertEqual(len(clean), 4)
        self.assertNotIn('index', clean.columns)

    def spike_flagged(self, closes, splits=None):
        _, issues = audit_frame(raw_rows(closes, splits=splits), CAL[:len(closes)])
        return issues.loc[issues.code == 'bad_tick', 'date'].tolist()

    def test_bad_tick_ratio_boundaries(self):
        up, down, small = [10.0] * 15, [10.0] * 15, [10.0] * 15
        up[7], down[7], small[7] = 50.0, 2.0, 49.9
        self.assertEqual(self.spike_flagged(up), [CAL[7]])     # exactly 5x
        self.assertEqual(self.spike_flagged(down), [CAL[7]])   # exactly 1/5
        self.assertEqual(self.spike_flagged(small), [])

    def test_two_adjacent_spikes_both_flagged(self):
        closes = [10.0] * 15
        closes[7] = closes[8] = 1000.0
        self.assertEqual(self.spike_flagged(closes), [CAL[7], CAL[8]])

    def test_spike_on_first_bar_uses_following_closes(self):
        closes = [10.0] * 12
        closes[0] = 1000.0
        self.assertEqual(self.spike_flagged(closes), [CAL[0]])

    def test_spike_on_last_bar_uses_preceding_closes(self):
        closes = [10.0] * 12
        closes[-1] = 1000.0
        self.assertEqual(self.spike_flagged(closes), [CAL[11]])

    def test_sub_dollar_prices_are_valid(self):
        clean, issues = audit_frame(raw_rows([0.5] * 6), CAL[:6])
        self.assertEqual(len(clean), 6)
        self.assertTrue(issues.empty)

    def test_split_exempts_only_adjacent_sessions(self):
        for offset, expected in ((-1, []), (1, []), (2, [CAL[7]])):
            closes, splits = [10.0] * 15, [0.0] * 15
            closes[7], splits[7 + offset] = 1000.0, 2.0
            self.assertEqual(self.spike_flagged(closes, splits), expected, offset)

    def test_sessions_outside_a_tickers_life_are_not_missing(self):
        rows = raw_rows([10.0] * 5, start=3)
        _, issues = audit_frame(rows, CAL[:12])
        self.assertTrue(issues.empty)

    def test_missing_session_reported(self):
        rows = raw_rows([10.0] * 10).drop(index=4)
        _, issues = audit_frame(rows, CAL[:10])
        self.assertEqual(issues.loc[issues.code == 'missing_session', 'date'].tolist(), [CAL[4]])


class TestRestore(TestCase):
    def test_split_inside_window_is_continuous(self):
        # true raw: 1000 for days 0-4, 10:1 split on day 5 then 101; backfilled on day 9 (Yahoo adjusted)
        stored = [100.0] * 5 + [101.0] * 5
        splits = [0.0] * 5 + [10.0] + [0.0] * 4
        out = restore_prices(raw_rows(stored, splits=splits, fetched=[CAL[9]] * 10))
        self.assertAlmostEqual(out['raw_close'].iloc[4], 1000.0)
        self.assertAlmostEqual(out['raw_close'].iloc[5], 101.0)
        self.assertAlmostEqual(out['close'].iloc[4], 100.0)
        self.assertAlmostEqual(out['close'].iloc[5] / out['close'].iloc[4] - 1, 0.01)
        self.assertAlmostEqual(out['raw_volume'].iloc[4], 100.0)  # stored 1000 = raw 100 x 10
        self.assertAlmostEqual(out['volume'].iloc[4], 1000.0)

    def test_bar_fetched_before_split_not_double_adjusted(self):
        # day 0-4 stored on their own day (unadjusted 1000), split on day 5, later bars stored after it
        stored = [1000.0] * 5 + [101.0] * 5
        splits = [0.0] * 5 + [10.0] + [0.0] * 4
        out = restore_prices(raw_rows(stored, splits=splits, fetched=list(CAL[:10])))
        self.assertAlmostEqual(out['raw_close'].iloc[3], 1000.0)
        self.assertAlmostEqual(out['close'].iloc[3], 100.0)  # still split-adjusted to sample end
        self.assertAlmostEqual(out['close'].iloc[6], 101.0)

    def test_dividend_factor_restores_raw(self):
        # raw 100 before a $1 dividend ex day 5 → Yahoo multiplies earlier bars by 1 - 1/100 = 0.99
        stored = [99.0] * 5 + [100.0] * 5
        divs = [0.0] * 5 + [1.0] + [0.0] * 4
        out = restore_prices(raw_rows(stored, dividends=divs, fetched=[CAL[9]] * 10))
        self.assertAlmostEqual(out['raw_close'].iloc[4], 100.0, places=9)
        self.assertAlmostEqual(out['close'].iloc[4], out['raw_close'].iloc[4])  # no dividend re-adjustment

    def test_two_dividends_use_raw_prior_closes(self):
        # raw 100 → $1 div ex day 3 → raw 100 → $2 div ex day 6 → raw 100; fetched after both.
        # Yahoo: m6 = 1 - 2/100 = 0.98, m3 = 1 - 1/100 = 0.99 (raw prior close, not the adjusted 98)
        stored = [100 * 0.99 * 0.98] * 3 + [100 * 0.98] * 3 + [100.0] * 4
        divs = [0.0] * 10
        divs[3], divs[6] = 1.0, 2.0
        out = restore_prices(raw_rows(stored, dividends=divs, fetched=[CAL[9]] * 10))
        self.assertTrue(np.allclose(out['raw_close'], 100.0, rtol=0, atol=1e-9), out['raw_close'].tolist())

    def test_dividend_on_second_bar_restores_first(self):
        stored = [99.0] + [100.0] * 4
        divs = [0.0, 1.0, 0.0, 0.0, 0.0]
        out = restore_prices(raw_rows(stored, dividends=divs, fetched=[CAL[4]] * 5))
        self.assertAlmostEqual(out['raw_close'].iloc[0], 100.0, places=9)

    def test_dividend_on_first_bar_is_ignored(self):
        divs = [1.0, 0.0, 0.0]
        out = restore_prices(raw_rows([100.0] * 3, dividends=divs, fetched=[CAL[2]] * 3))
        self.assertTrue(np.allclose(out['raw_close'], 100.0))

    def test_dividend_after_fetch_is_not_undone(self):
        stored = [100.0] * 10
        divs = [0.0] * 5 + [1.0] + [0.0] * 4
        out = restore_prices(raw_rows(stored, dividends=divs, fetched=list(CAL[:10])))  # each bar stored same day
        self.assertTrue(np.allclose(out['raw_close'], 100.0))

class TestRestoreMore(TestCase):
    def test_reverse_split_restores_raw(self):
        # 1:10 reverse split on day 5 (ratio 0.1): raw 1.0 before, 10.1 after; stored after backfill
        stored = [10.0] * 5 + [10.1] * 5
        splits = [0.0] * 5 + [0.1] + [0.0] * 4
        out = restore_prices(raw_rows(stored, splits=splits, fetched=[CAL[9]] * 10))
        self.assertAlmostEqual(out['raw_close'].iloc[4], 1.0)
        self.assertAlmostEqual(out['raw_volume'].iloc[4], 10_000.0)
        self.assertNotIn('index', out.columns)

    def test_two_tickers_restored_independently(self):
        a = raw_rows([100.0] * 5 + [101.0] * 5, ticker='A', splits=[0.0] * 5 + [10.0] + [0.0] * 4)
        b = raw_rows([7.0] * 10, ticker='B')
        out = restore_prices(pd.concat([a, b], ignore_index=True))
        self.assertEqual(out.loc[out.ticker == 'B', 'raw_close'].tolist(), [7.0] * 10)
        self.assertAlmostEqual(out.loc[out.ticker == 'A', 'raw_close'].iloc[0], 1000.0)


class TestValidWindow(TestCase):
    def test_window_ending_on_last_session(self):
        self.assertTrue(valid_window(CAL[:21], CAL, CAL[20], 21))


    def test_missing_session_invalidates_window(self):
        dates = CAL.delete(10)
        self.assertFalse(valid_window(dates, CAL, CAL[20], 21))
        self.assertTrue(valid_window(dates, CAL, CAL[29], 15))

    def test_window_longer_than_history_is_invalid(self):
        self.assertFalse(valid_window(CAL[:5], CAL, CAL[4], 6))


class TestSnapshot(TestCase):
    def test_roundtrip_and_stable_hash(self):
        frame = restore_prices(raw_rows([10.0] * 5))
        issues = pd.DataFrame({'ticker': ['X'], 'date': [CAL[0]], 'code': ['duplicate']})
        with tempfile.TemporaryDirectory() as d:
            h1 = write_snapshot(frame, issues, Path(d) / 'nested' / 'deeper' / 'a.parquet')
            h1b = write_snapshot(frame, issues, Path(d) / 'nested' / 'deeper' / 'a.parquet')
            self.assertTrue((Path(d) / 'nested' / 'deeper' / 'a.issues.parquet').exists())
            h2 = write_snapshot(frame, issues, Path(d) / 'b.parquet')
            back = read_snapshot(Path(d) / 'nested' / 'deeper' / 'a.parquet')
        self.assertEqual(h1, h2)
        self.assertEqual(h1, h1b)
        self.assertEqual(list(back.columns), list(frame.columns))
        self.assertEqual(len(h1), 64)
        pd.testing.assert_frame_equal(back.reset_index(drop=True), frame.reset_index(drop=True),
                                      check_dtype=False)


@skipUnless(available(), 'test MongoDB not running (see market_data/_mongo.py)')
class TestReadRawDocs(TestCase):
    def test_reads_rows_fetch_time_and_latest_attributes(self):
        with TestDatabase() as db:
            oid = ObjectId.from_datetime(pd.Timestamp('2024-03-01', tz='UTC').to_pydatetime())
            docs = [{'_id': oid, 'ticker': 'X', 'interval': '1d', 'trade_date': '2024,01,02,00,00,00,000000',
                     'open': 1, 'high': 2, 'low': 0.5, 'close': 1.5, 'volume': 10, 'dividends': 0.0,
                     'stock_splits': 0.0},
                    {'ticker': 'X', 'interval': '1d', 'trade_date': '2024,01,03,00,00,00,000000',
                     'open': 1, 'high': 2, 'low': 0.5, 'close': 1.6, 'volume': 11, 'dividends': 0.0,
                     'stock_splits': 0.0, 'quoteType': 'EQUITY'},
                    {'ticker': 'X', 'interval': '1h', 'trade_date': '2024,01,03,00,00,00,000000', 'close': 9}]
            db['ticker_daily_info'].insert_many(docs)
            db['ticker'].insert_one({'ticker': 'X', 'sector': 'Technology'})
            rows = read_raw_docs(db, ['X'], date(2024, 1, 1), date(2024, 1, 31))
        self.assertEqual(list(rows['close']), [1.5, 1.6])
        self.assertEqual(rows['fetched_at'].iloc[0], pd.Timestamp('2024-03-01'))
        self.assertEqual(set(rows['quote_type']), {'EQUITY'})
        self.assertEqual(set(rows['sector']), {'Technology'})


from research.momentum._audit import restore_failures  # noqa: E402


def restored(ticker, closes, splits=None, volume=1000.0):
    n = len(closes)
    return pd.DataFrame({'ticker': ticker, 'date': pd.bdate_range('2020-01-01', periods=n),
                         'raw_close': np.asarray(closes, float), 'raw_volume': volume,
                         'stock_splits': np.zeros(n) if splits is None else np.asarray(splits, float)})


class TestRestoreFailures(TestCase):
    def test_split_with_a_continuous_raw_price_is_a_failed_restoration(self):
        frame = restored('PHNT', [10.0] * 5, [0, 0, 2.0, 0, 0])  # recorded 2:1, raw never halved
        kept, issues, _ = restore_failures(frame, span=3)
        self.assertEqual(list(kept['date']), list(frame['date'].drop(2)))
        self.assertEqual(issues.to_dict('records'), [{'ticker': 'PHNT', 'date': frame['date'][2],
                                                      'code': 'restore_failed'}])

    def test_genuine_splits_and_small_ratios_are_kept(self):
        frame = pd.concat([restored('REAL', [10, 10, 5, 5], [0, 0, 2.0, 0]),
                           restored('REV', [1, 1, 10, 10], [0, 0, 0.1, 0]),
                           restored('STK', [10, 10, 10, 10], [0, 0, 1.05, 0])], ignore_index=True)
        kept, issues, share = restore_failures(frame, span=3)
        self.assertEqual((len(kept), len(issues), share), (len(frame), 0, 0.0))

    def test_excluded_share_is_the_dollar_volume_of_the_failed_interval(self):
        frame = pd.concat([restored('PHNT', [10.0] * 6, [0, 0, 2.0, 0, 0, 0]),
                           restored('OK', [10.0] * 6)], ignore_index=True)
        _, _, share = restore_failures(frame, span=3)  # PHNT rows 2..4 = 3 of 12 equal-dollar rows
        self.assertAlmostEqual(share, 0.25)

    def test_a_split_on_the_first_bar_cannot_be_judged(self):
        kept, issues, _ = restore_failures(restored('NEW', [10.0] * 3, [2.0, 0, 0]), span=3)
        self.assertEqual((len(kept), len(issues)), (3, 0))


class TestRestoreFailureBoundaries(TestCase):
    def flagged(self, closes, splits):
        return len(restore_failures(restored('X', closes, splits), span=3)[1])

    def test_ratio_exactly_one_and_a_half_is_judged(self):
        self.assertEqual(self.flagged([10, 10, 10], [0, 1.5, 0]), 1)
        self.assertEqual(self.flagged([10, 10, 10], [0, 1 / 1.5, 0]), 1)

    def test_reverse_split_phantom_is_flagged(self):
        self.assertEqual(self.flagged([1, 1, 1], [0, 0.1, 0]), 1)

    def test_a_jump_of_exactly_half_the_ratio_is_accepted(self):
        self.assertEqual(self.flagged([10, 10, 5], [0, 0, 4.0]), 0)  # |log 0.5 + log 4| == ½ log 4

    def test_share_weights_by_price_times_volume(self):
        frame = restored('PHNT', [10.0, 10.0, 10.0, 10.0], [0, 0, 2.0, 0])
        frame['raw_volume'] = [1.0, 1.0, 3.0, 5.0]
        frame.loc[3, 'raw_close'] = 20.0  # dollars 10, 10, 30, 100; failed interval = rows 2..3
        self.assertAlmostEqual(restore_failures(frame, span=2)[2], 130 / 150)
