"""MarketDataService against a disposable MongoDB (see _mongo.py; skipped when absent)."""
import threading
import time
from datetime import date, datetime, timezone
from unittest import TestCase, skipUnless
from unittest.mock import patch

import numpy as np
import pandas as pd
from dataminer.market_data import (CoverageUnavailableError, DataNotFoundError, DeadlineExceededError,
                                   MarketDataQuery, MarketDataService, PageRequest, ResourceBusyError,
                                   SourceChangedError, normalize_indicators)
from dataminer.market_data import _service

from ._mongo import TestDatabase, available
from .test_md_pure import SCHEDULE

NOW = datetime(2026, 12, 2, 12, tzinfo=timezone.utc)


def seed_daily(db, ticker='AAPL', sessions=600):
    days = SCHEDULE.frame.index[SCHEDULE.frame.index <= pd.Timestamp('2026-12-01')][-sessions:]
    close = 100 + np.cumsum(np.random.default_rng(1).normal(0, 1, len(days)))
    db.ticker_daily_info.insert_many([
        {'ticker': ticker, 'interval': '1d', 'trade_date': d.strftime('%Y,%m,%d,00,00,00,000000'),
         'open': float(c), 'high': float(c) + 1, 'low': float(c) - 1, 'close': float(c), 'volume': 1e6}
        for d, c in zip(days, close)])
    return days, close


def seed_5m(db, ticker='AAPL', days=('2026-11-30', '2026-12-01')):
    docs = []
    for day in days:
        for i, t in enumerate(pd.date_range(f'{day} 09:30', f'{day} 16:00', freq='5min', inclusive='left',
                                            tz='America/New_York')):
            docs.append({'ticker': ticker, 'interval': '5m', 'timestamp': int(t.timestamp()),
                         'open': 10.0 + i, 'high': 11.0 + i, 'low': 9.0 + i, 'close': 10.5 + i, 'volume': 100.0})
    db.bar.insert_many(docs)


@skipUnless(available(), 'test MongoDB not running (see market_data/_mongo.py)')
class ServiceIntegrationTest(TestCase):
    def setUp(self):
        self._ctx = TestDatabase()
        self.db = self._ctx.__enter__()
        self.svc = MarketDataService(lambda: self.db, schedule_provider=lambda _now: SCHEDULE)

    def tearDown(self):
        self._ctx.__exit__(None, None, None)

    def query(self, **kw):
        args = {'ticker': 'AAPL', 'start': date(2024, 1, 1), 'end': date(2026, 12, 1), 'interval': '1d',
                'indicators': normalize_indicators([{'name': 'ema', 'periods': [10, 676]}]), **kw}
        return MarketDataQuery(**args)

    def all_pages(self, query, limit):
        rows, page = [], self.svc.get_market_data(query, PageRequest(limit=limit), NOW)
        rows.extend(page.rows)
        while page.has_more:
            page = self.svc.get_market_data(query, PageRequest(limit=limit, after=page.next_after,
                                                               watermark=page.watermark,
                                                               source_digest=page.source_digest), NOW)
            self.assertFalse(page.first_page)
            rows.extend(page.rows)
        return rows

    def test_pages_concatenate_to_single_result_and_emas_use_full_history(self):
        days, close = seed_daily(self.db)
        single = self.svc.get_market_data(self.query(), PageRequest(limit=2000), NOW)
        self.assertFalse(single.has_more)
        self.assertEqual(self.all_pages(self.query(), 37), list(single.rows))
        # range starts mid-history; EMA676 still comes from the full stored series
        full = pd.Series(close).ewm(span=676, adjust=False).mean().to_numpy()
        self.assertAlmostEqual(single.rows[-1][single.columns.index('ema:676')], full[-1])
        self.assertEqual(single.rows[-1][:2], ('2026-12-01T21:00:00Z', '2026-12-01'))

    def test_changed_history_makes_cursor_stale_but_appends_do_not(self):
        seed_daily(self.db)
        first = self.svc.get_market_data(self.query(), PageRequest(limit=10), NOW)
        cursor = dict(after=first.next_after, watermark=first.watermark, source_digest=first.source_digest)
        self.db.ticker_daily_info.insert_one({'ticker': 'AAPL', 'interval': '1d',
                                              'trade_date': '2026,12,02,00,00,00,000000', 'open': 1.0,
                                              'high': 1.0, 'low': 1.0, 'close': 1.0, 'volume': 1.0})
        self.svc.get_market_data(self.query(), PageRequest(limit=10, **cursor), NOW)  # append: fine
        self.db.ticker_daily_info.update_one({'trade_date': '2025,06,02,00,00,00,000000'}, {'$mul': {'close': 0.5}})
        with self.assertRaises(SourceChangedError):  # e.g. split re-adjustment
            self.svc.get_market_data(self.query(), PageRequest(limit=10, **cursor), NOW)

    def test_intraday_derived_from_5m(self):
        seed_5m(self.db)
        page = self.svc.get_market_data(self.query(interval='65m', start=date(2026, 12, 1), indicators=()),
                                        PageRequest(limit=50), NOW)
        self.assertEqual([r[0][11:16] for r in page.rows], ['15:35', '16:40', '17:45', '18:50', '19:55', '21:00'])
        self.assertEqual(page.rows[0][2:7], (10.0, 23.0, 9.0, 22.5, 1300.0))

    def test_partial_periods(self):
        seed_5m(self.db)
        during = datetime(2026, 12, 1, 16, 2, tzinfo=timezone.utc)
        q = self.query(interval='65m', start=date(2026, 12, 1), indicators=())
        self.assertEqual(len(self.svc.get_market_data(q, PageRequest(), during).rows), 1)
        q = self.query(interval='65m', start=date(2026, 12, 1), indicators=(), include_partial=True)
        page = self.svc.get_market_data(q, PageRequest(), during)
        self.assertEqual(len(page.rows), 6)
        self.assertTrue(page.partial_periods_included)

    def test_not_found_cases(self):
        with self.assertRaises(DataNotFoundError):
            self.svc.get_market_data(self.query(), PageRequest(), NOW)
        seed_daily(self.db)
        with self.assertRaises(DataNotFoundError):
            self.svc.get_market_data(self.query(start=date(2030, 1, 1), end=date(2030, 2, 1)), PageRequest(), NOW)

    def test_cell_budget_limits_rows(self):
        seed_daily(self.db, sessions=1200)
        specs = normalize_indicators([{'name': 'macd', 'configs': [{'fast': f, 'slow': 40, 'signal': 9}
                                                                    for f in range(2, 34)]}])
        page = self.svc.get_market_data(self.query(indicators=specs), PageRequest(limit=2000), NOW)
        self.assertEqual(len(page.columns), 8 + 96)
        self.assertEqual(len(page.rows), 50_000 // 104)
        self.assertTrue(page.has_more)

    def test_third_concurrent_call_is_busy(self):
        seed_daily(self.db)
        gate, release = threading.Event(), threading.Event()
        original = _service.load_native

        def slow_load(*args):
            gate.set()
            release.wait(5)
            return original(*args)

        with patch.object(_service, 'load_native', slow_load):
            threads = [threading.Thread(target=self.svc.get_market_data, args=(self.query(), PageRequest(), NOW))
                       for _ in range(2)]
            for t in threads:
                t.start()
            gate.wait(5)
            time.sleep(0.05)
            with self.assertRaises(ResourceBusyError):
                self.svc.get_market_data(self.query(), PageRequest(), NOW)
            release.set()
            for t in threads:
                t.join()
        self.svc.get_market_data(self.query(), PageRequest(), NOW)  # slots are released

    def test_deadline(self):
        seed_daily(self.db)
        with self.assertRaises(DeadlineExceededError):
            self.svc.get_market_data(self.query(), PageRequest(), NOW, deadline=time.monotonic() - 1)

    def test_index_constituents_and_coverage(self):
        self.db.index_tickers.insert_many([
            {'index_name': 'ndx', 'as_of_date': '20260129', 'tickers': ['AAPL', 'brk-b', 'BRK.B']},
            {'index_name': 'ndx', 'as_of_date': '20260401', 'tickers': ['MSFT', 'AAPL']},
        ])
        latest = self.svc.get_index_constituents('ndx', None, NOW)
        self.assertEqual(latest.tickers, ('MSFT', 'AAPL'))
        self.assertFalse(latest.stale)
        mid = self.svc.get_index_constituents('ndx', date(2026, 2, 1), NOW)
        self.assertEqual((mid.resolved_boundary_date, mid.tickers), (date(2026, 4, 1), ('MSFT', 'AAPL')))
        early = self.svc.get_index_constituents('ndx', date(2026, 1, 29), NOW)
        self.assertEqual(early.tickers, ('AAPL', 'BRK.B'))
        self.assertTrue(self.svc.get_index_constituents('ndx', date(2026, 11, 1), NOW).stale)
        with self.assertRaises(CoverageUnavailableError):
            self.svc.get_index_constituents('ndx', date(2025, 1, 1), NOW)
        with self.assertRaises(DataNotFoundError):
            self.svc.get_index_constituents('spx', None, NOW)
        (coverage,) = self.svc.index_coverage()
        self.assertEqual((coverage.index.value, coverage.boundaries), ('ndx', 2))
        self.assertTrue(self.svc.check_readiness())
