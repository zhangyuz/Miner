"""A split in newly fetched daily bars re-adjusts the stored history (disposable test MongoDB, never port 27017)."""
import os
import unittest
from datetime import datetime, timedelta
from unittest.mock import Mock, patch
from urllib.parse import urlparse

import pandas as pd
from mongoengine import disconnect
from mongoengine.connection import get_db

from dataminer import MarketDataShovel
from dataminer._market_data_shovel import unadjusted_splits
from dataminer.models import TickerDailyInfo
from test.market_data._mongo import TestDatabase, available, test_mongo_uri


def bars(rows):
    days, o, c, split = zip(*rows)
    return pd.DataFrame({'Open': o, 'High': [max(a, b) for a, b in zip(o, c)], 'Low': [min(a, b) for a, b in zip(o, c)],
                         'Close': c, 'Volume': [1000.0] * len(c), 'Dividends': [0.0] * len(c),
                         'Stock Splits': split}, index=pd.DatetimeIndex(days))


OLD = bars([('2025-11-13', 1158.5, 1154.2, 0.0), ('2025-11-14', 1142.2, 1112.2, 0.0)])
NEW = bars([('2025-11-17', 110.78, 110.29, 10.0)])
FULL = bars([('2025-11-13', 115.85, 115.42, 0.0), ('2025-11-14', 114.22, 111.22, 0.0),
             ('2025-11-17', 110.78, 110.29, 10.0)])


@unittest.skipUnless(available(), 'test MongoDB not running (see test/market_data/_mongo.py)')
class SplitRefreshTest(unittest.TestCase):
    def setUp(self):
        self.ctx = TestDatabase()
        self.db = self.ctx.__enter__()
        uri = urlparse(test_mongo_uri())
        # every make_db_connection() in the code under test resolves to the disposable server and database
        self.env = patch.dict(os.environ, {'RUNTIME_ENV': 'TEST', 'MONGO_HOST': uri.hostname,
                                           'MONGO_PORT': str(uri.port), 'MONGO_DB': self.db.name})
        self.env.start()
        disconnect()
        self.shovel = MarketDataShovel.get_instance()
        self.store(OLD)

    def tearDown(self):
        disconnect()
        self.env.stop()
        self.ctx.__exit__(None, None, None)

    def assert_test_db(self):
        db = get_db()
        self.assertEqual((db.name, db.client.address[1]), (self.db.name, urlparse(test_mongo_uri()).port))

    def store(self, frame):
        self.shovel._last_yahoo_fetch_time = datetime.now() - timedelta(minutes=1)
        y = self.yticker(frame, frame)
        from detonator import make_db_connection
        make_db_connection()
        self.assert_test_db()
        self.assertTrue(self.shovel.fetch_ticker_daily_info_to_db(y, start_date='20251113', end_date='20251115'))

    @staticmethod
    def yticker(incremental, full):
        y = Mock(ticker='NFLX', info={'symbol': 'NFLX', 'marketCap': 1})
        y.history.side_effect = lambda **kw: (incremental if kw.get('start') else full).copy()
        return y

    def closes(self):
        self.assert_test_db()
        return [round(d.close, 2) for d in TickerDailyInfo.objects(ticker='NFLX').order_by('trade_date')]

    def fetch(self, y):
        self.assert_test_db()
        self.shovel._last_yahoo_fetch_time = datetime.now() - timedelta(minutes=1)
        return self.shovel.fetch_ticker_daily_info_to_db(y, start_date='20251117', end_date='20251118')

    def test_split_in_new_bars_refreshes_the_whole_history(self):
        self.assertTrue(self.fetch(self.yticker(NEW, FULL)))
        self.assertEqual(self.closes(), [115.42, 111.22, 110.29])

    def test_refresh_is_idempotent(self):
        y = self.yticker(NEW, FULL)
        self.assertTrue(self.fetch(y))
        self.assertTrue(self.shovel.refresh_daily_history(y))
        self.assertEqual(self.closes(), [115.42, 111.22, 110.29])

    def test_no_split_leaves_history_alone(self):
        plain = bars([('2025-11-17', 1110.0, 1102.9, 0.0)])
        self.assertTrue(self.fetch(self.yticker(plain, FULL)))
        self.assertEqual(self.closes(), [1154.2, 1112.2, 1102.9])

    def test_stored_bar_returned_before_the_requested_start_is_skipped(self):
        # Yahoo answers a 11-17 request with the already-stored 11-14 bar as well (seen for OGN on 2026-12-11)
        stale = bars([('2025-11-14', 1142.2, 1112.2, 0.0), ('2025-11-17', 1110.0, 1102.9, 0.0)])
        self.assertTrue(self.fetch(self.yticker(stale, FULL)))
        self.assertEqual(self.closes(), [1154.2, 1112.2, 1102.9])

    def test_only_bars_before_the_requested_start_means_no_new_bar(self):
        stale = bars([('2025-11-14', 1142.2, 1112.2, 0.0)])
        with self.assertLogs('MarketDataShovel', 'WARNING') as logs:
            self.assertFalse(self.fetch(self.yticker(stale, FULL)))
        # reported as a missing bar (retried next run), not as a failed insert
        self.assertEqual([r.levelname for r in logs.records], ['WARNING'])
        self.assertIn('No new bar for NFLX', logs.output[0])
        self.assertEqual(self.closes(), [1154.2, 1112.2])

    def test_incomplete_last_bar_keeps_the_history_and_asks_for_a_retry(self):
        # seen 2026-12-14..18 after 20:00 ET: new index members never got any history
        listing = bars([('2025-11-17', 10.0, 10.5, 0.0), ('2025-11-18', 10.5, 11.0, 0.0),
                        ('2025-11-19', float('nan'), float('nan'), 0.0)])
        self.assertFalse(self.fetch(self.yticker(listing, FULL)))
        self.assertEqual(self.closes(), [1154.2, 1112.2, 10.5, 11.0])

    def test_history_with_a_hole_is_refused(self):
        holed = bars([('2025-11-17', 10.0, 10.5, 0.0), ('2025-11-18', 10.5, float('nan'), 0.0),
                      ('2025-11-19', 11.0, 11.2, 0.0)])
        with self.assertLogs('MarketDataShovel', 'ERROR') as logs:
            self.assertFalse(self.fetch(self.yticker(holed, FULL)))
        self.assertIn('2025-11-18', logs.output[0])
        self.assertEqual(self.closes(), [1154.2, 1112.2])

    def test_only_an_incomplete_bar_stores_nothing(self):
        self.assertFalse(self.fetch(self.yticker(bars([('2025-11-17', float('nan'), float('nan'), 0.0)]), FULL)))
        self.assertEqual(self.closes(), [1154.2, 1112.2])

    def test_refresh_refuses_dates_that_do_not_match_stored_keys(self):
        shifted = FULL.copy()
        shifted.index = shifted.index + pd.Timedelta(hours=5)       # same days, different stored key
        self.assertFalse(self.shovel.refresh_daily_history(self.yticker(NEW, shifted)))
        self.assertEqual(self.closes(), [1154.2, 1112.2])

    def test_failed_full_fetch_stores_nothing_so_the_next_run_retries(self):
        self.assertFalse(self.fetch(self.yticker(NEW, pd.DataFrame())))
        self.assertEqual(self.closes(), [1154.2, 1112.2])
        self.assertTrue(self.fetch(self.yticker(NEW, FULL)))
        self.assertEqual(self.closes(), [115.42, 111.22, 110.29])

    def test_truncated_full_history_is_refused(self):
        self.assertFalse(self.shovel.refresh_daily_history(self.yticker(NEW, FULL.iloc[1:])))
        self.assertEqual(self.closes(), [1154.2, 1112.2])

    def test_refresh_that_misses_the_latest_stored_bar_is_refused(self):
        pending = FULL.iloc[:2].copy()
        pending.loc[pending.index[-1], ['Open', 'High', 'Low', 'Close']] = float('nan')
        with self.assertLogs('MarketDataShovel', 'ERROR') as logs:
            self.assertFalse(self.shovel.refresh_daily_history(self.yticker(NEW, pending)))
        self.assertIn('ends before the stored one', logs.output[-1])
        self.assertEqual(self.closes(), [1154.2, 1112.2])

    def test_refresh_stores_only_bars_before_the_given_day(self):
        self.assertTrue(self.shovel.refresh_daily_history(self.yticker(NEW, FULL), before='20251117'))
        self.assertEqual(self.closes(), [115.42, 111.22])

    def test_refresh_clears_indicators_and_records_its_time(self):
        self.assert_test_db()
        TickerDailyInfo.objects(ticker='NFLX').update(set__sma20=1150.0, set__ema20=1150.0)
        start = datetime.utcnow().replace(microsecond=0)
        self.assertTrue(self.shovel.refresh_daily_history(self.yticker(NEW, FULL), before='20251117'))
        docs = list(get_db()['ticker_daily_info'].find({'ticker': 'NFLX'}))
        self.assertEqual([('sma20' in d, 'ema20' in d) for d in docs], [(False, False)] * 2)
        from dataminer.momentum._audit import read_raw_docs
        raw = read_raw_docs(get_db(), ['NFLX'], datetime(2025, 11, 1).date(), datetime(2025, 11, 30).date())
        self.assertTrue((raw['fetched_at'] >= start).all())   # audit sees the refreshed bars as fetched now


class UnadjustedSplitsTest(unittest.TestCase):
    def frame(self, closes, splits):
        return pd.DataFrame({'close': closes, 'stock_splits': splits},
                            index=pd.date_range('2025-06-02', periods=len(closes), freq='B'))

    def test_forward_and_reverse_splits_left_unadjusted(self):
        f = self.frame([1000, 1010, 101, 103, 1.0, 15.2], [0, 0, 10, 0, 0, 1 / 15])
        self.assertEqual([(d.strftime('%Y-%m-%d'), k) for d, k in unadjusted_splits(f)],
                         [('2025-06-04', 10.0), ('2025-06-09', 1 / 15)])

    def test_adjusted_split_and_spinoff_flag_are_fine(self):
        f = self.frame([100, 101, 102, 99, 98], [0, 0, 10, 0, 1.08])
        self.assertEqual(unadjusted_splits(f), [])


if __name__ == '__main__':
    unittest.main()
