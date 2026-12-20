import unittest

from pandas import DataFrame

from browserscraper._hsi_pe import derive_daily_pe, parse_pe_table

ANCHORS = {'20261101': 12.0, '20261201': 13.0}           # 11-01 is a Sunday
CLOSES = {'20261030': 25000.0, '20261102': 25500.0, '20261103': 25250.0,
          '20261201': 26000.0, '20261202': 26520.0}
DAYS = ['20261030', '20261102', '20261103', '20261104', '20261201', '20261202']


class HsiPeDeriveTest(unittest.TestCase):
    def test_weekend_anchor_uses_previous_trading_close(self):
        # no later anchor yet: price-only, 12 * 25500 / 25000
        self.assertEqual(derive_daily_pe({'20261101': 12.0}, CLOSES, DAYS)['20261102'], 12.24)

    def test_between_anchors_earnings_are_interpolated(self):
        # E(11-01) = 25000 / 12, E(12-01) = 26000 / 13, linear in calendar days; PE = close / E
        derived = derive_daily_pe(ANCHORS, CLOSES, DAYS)
        self.assertEqual((derived['20261102'], derived['20261103']), (12.26, 12.15))

    def test_anchor_day_itself_is_not_derived(self):
        self.assertNotIn('20261201', derive_daily_pe(ANCHORS, CLOSES, DAYS))

    def test_new_anchor_takes_over(self):
        self.assertEqual(derive_daily_pe(ANCHORS, CLOSES, DAYS)['20261202'], 13.26)   # 13 * 26520 / 26000

    def test_day_without_close_is_skipped(self):
        self.assertNotIn('20261104', derive_daily_pe(ANCHORS, CLOSES, DAYS))

    def test_no_value_before_first_anchor(self):
        self.assertNotIn('20261030', derive_daily_pe(ANCHORS, CLOSES, DAYS))

    def test_parse_pe_table(self):
        raw = DataFrame({'Date': ['2026-12-01', '2026-11-01', '2026-10-01'], 'Value': ['13.0', '12.0', '11.5'],
                         'YOY (%)': ['5.2%', '-', '-3.1%']})
        self.assertEqual(parse_pe_table(raw).to_dict('records'),
                         [{'day': '20261001', 'pe': 11.5, 'yoy_change': -3.1, 'yoy_shown': True},
                          {'day': '20261101', 'pe': 12.0, 'yoy_change': 0.0, 'yoy_shown': False},
                          {'day': '20261201', 'pe': 13.0, 'yoy_change': 5.2, 'yoy_shown': True}])

    def test_calendar_failure_stops_the_anchor_store(self):
        # the shovel returns None when its query fails; treating that as "no trading days" would
        # mark every trading-day anchor out of the series
        from unittest.mock import Mock, patch
        from browserscraper._hsi_pe import store_hsi_anchors
        broken = Mock(**{'hk_trade_dates_since.return_value': None})
        with patch('browserscraper._hsi_pe._tcs', return_value=broken):
            with self.assertRaises(RuntimeError):
                store_hsi_anchors(DataFrame([{'day': '20261201', 'pe': 13.0, 'yoy_change': 0.0}]))


if __name__ == '__main__':
    unittest.main()


import os  # noqa: E402
import uuid  # noqa: E402
from datetime import datetime  # noqa: E402
from unittest.mock import patch  # noqa: E402
from urllib.parse import urlparse  # noqa: E402

from mongoengine import connect, disconnect  # noqa: E402
from pymongo import MongoClient  # noqa: E402
from pymongo.errors import PyMongoError  # noqa: E402

from browserscraper._hsi_pe import recompute_hsi_derived, store_hsi_anchors  # noqa: E402
from dataminer.models import MarketPe  # noqa: E402

TEST_URI = os.environ.get('DATAMINER_TEST_MONGO_URI', 'mongodb://127.0.0.1:27028')
LAST_CLOSED = '20261202'


def _mongo_available() -> bool:
    if urlparse(TEST_URI).port == 27017:
        return False                      # never the production database
    client = MongoClient(TEST_URI, serverSelectionTimeoutMS=1000)
    try:
        client.admin.command('ping')
        return True
    except PyMongoError:
        return False
    finally:
        client.close()


class FakeCalendar:
    def hk_trade_dates_since(self, start_date, end_date=''):
        end_date = end_date or LAST_CLOSED
        return sorted((d for d in DAYS if start_date < d <= end_date), reverse=True)

    def last_closed_hk_trade_date(self):
        return LAST_CLOSED


class FakeShovel:
    def get_ticker_daily_info(self, ticker, start_date, end_date, interval='1d'):
        assert ticker == '^HSI'
        lo, hi = (d if isinstance(d, str) else d.strftime('%Y%m%d') for d in (start_date, end_date))
        days = [d for d in sorted(CLOSES) if lo <= d <= hi]
        return DataFrame({'trade_date': [datetime.strptime(d, '%Y%m%d').strftime('%Y,%m,%d,%H,%M,%S,%f') for d in days],
                          'close': [CLOSES[d] for d in days]})


def rows(*items):
    return DataFrame([{'day': d, 'pe': pe, 'yoy_change': 0.0} for d, pe in items])


@unittest.skipUnless(_mongo_available(), 'test MongoDB not running on DATAMINER_TEST_MONGO_URI')
class HsiPeStoreTest(unittest.TestCase):
    def setUp(self):
        disconnect()
        self.db_name = f'minertest_{uuid.uuid4().hex}'
        connect(db=self.db_name, host=TEST_URI)
        MarketPe.ensure_indexes()
        self.patches = [patch('browserscraper._hsi_pe._tcs', return_value=FakeCalendar()),
                        patch('browserscraper._hsi_pe._mds', return_value=FakeShovel())]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        client = MongoClient(TEST_URI)
        client.drop_database(self.db_name)
        client.close()
        disconnect()

    def doc(self, day):
        return MarketPe.objects(idx='hsi', trade_date=datetime.strptime(day, '%Y%m%d'))

    def snapshot(self):
        return sorted((d.idx, d.trade_date, d.source, d.pe, d.in_series) for d in MarketPe.objects())

    def test_late_anchor_on_trading_day_replaces_derived_in_place(self):
        MarketPe(idx='hsi', trade_date=datetime(2026, 12, 1), pe=12.48, source='derived', yoy_change=0).save()
        self.assertEqual(store_hsi_anchors(rows(('20261201', 13.0))), ['20261201'])
        self.assertEqual([(d.source, d.pe, d.in_series) for d in self.doc('20261201')], [('gurufocus', 13.0, True)])

    def test_non_trading_anchor_stored_out_of_series(self):
        store_hsi_anchors(rows(('20261101', 12.0)))
        self.assertFalse(self.doc('20261101').first().in_series)

    def test_unchanged_source_is_not_rewritten(self):
        store_hsi_anchors(rows(('20261101', 12.0)))
        self.assertEqual(store_hsi_anchors(rows(('20261101', 12.0))), [])

    def test_revised_source_value_replaces_the_stored_one(self):
        store_hsi_anchors(rows(('20261101', 12.0)))
        self.assertEqual(store_hsi_anchors(rows(('20261101', 11.5))), ['20261101'])
        self.assertEqual([(d.source, d.pe, d.in_series) for d in self.doc('20261101')], [('gurufocus', 11.5, False)])

    def test_recompute_fills_trading_days_from_anchors(self):
        store_hsi_anchors(rows(('20261101', 12.0), ('20261201', 13.0)))
        recompute_hsi_derived()
        self.assertEqual({d.trade_date.strftime('%Y%m%d'): d.pe for d in MarketPe.objects(idx='hsi', source='derived')},
                         {'20261102': 12.26, '20261103': 12.15, '20261202': 13.26})

    def test_new_anchor_recomputes_the_month_before_it_too(self):
        store_hsi_anchors(rows(('20261101', 12.0)))
        recompute_hsi_derived()
        self.assertEqual(self.doc('20261202').first().pe, 12.73)        # 12 * 26520 / 25000, before the 12-01 anchor
        store_hsi_anchors(rows(('20261201', 13.0)))
        recompute_hsi_derived('20261201')
        self.assertEqual([self.doc(d).first().pe for d in ('20261102', '20261201', '20261202')], [12.26, 13.0, 13.26])

    def test_recompute_is_idempotent_and_leaves_sources_and_other_indexes(self):
        MarketPe(idx='spx', trade_date=datetime(2026, 11, 2), pe=25.0).save()
        store_hsi_anchors(rows(('20261101', 12.0), ('20261201', 13.0)))
        recompute_hsi_derived()
        first = self.snapshot()
        recompute_hsi_derived()
        self.assertEqual(self.snapshot(), first)
        self.assertIn(('spx', datetime(2026, 11, 2), 'gurufocus', 25.0, True), first)
        self.assertEqual(len(first), 6)          # spx + 2 anchors + 3 derived, one per (idx, day)


from unittest.mock import Mock  # noqa: E402

from browserscraper import MarketValuationScraper  # noqa: E402

SCRAPER = 'browserscraper._market_valuation_scraper'


def page(*days):
    return DataFrame({'Date': [f'{d[:4]}-{d[4:6]}-{d[6:]}' for d in days], 'Value': ['12.0'] * len(days),
                      'YOY (%)': ['-'] * len(days)})


class HsiPeFlowTest(unittest.TestCase):
    def setUp(self):
        self.scraper = object.__new__(MarketValuationScraper)   # __init__ would connect to Mongo
        self.scraper._tcs = None
        self.consumed = 0

    def pages(self, *pages):
        def gen(idx):
            for p in pages:
                self.consumed += 1
                yield p
        return gen

    def test_hsi_update_recomputes_from_earliest_new_anchor(self):
        calendar = Mock()
        calendar.last_closed_trade_date.return_value = '20261202'
        latest = Mock(trade_date=datetime(2026, 12, 2))
        with patch.object(self.scraper, '_iter_pe_pages', self.pages(page('20261201', '20261101'), page('20261001'))), \
                patch.object(self.scraper, '_tcs', calendar), \
                patch(f'{SCRAPER}.store_hsi_anchors', side_effect=[['20261201', '20261101'], []]), \
                patch(f'{SCRAPER}.recompute_hsi_derived') as recompute, \
                patch(f'{SCRAPER}.MarketPe.series') as series:
            series.return_value.order_by.return_value.first.return_value = latest
            self.assertTrue(self.scraper.update_idx_pe_to_latest.__wrapped__(self.scraper, 'hsi'))
        recompute.assert_called_once_with('20261101')

    def test_hsi_update_reports_failure_when_series_is_behind(self):
        calendar = Mock()
        calendar.last_closed_trade_date.return_value = '20261203'
        latest = Mock(trade_date=datetime(2026, 12, 2))
        with patch.object(self.scraper, '_iter_pe_pages', self.pages(page('20261201'))), \
                patch.object(self.scraper, '_tcs', calendar), \
                patch(f'{SCRAPER}.store_hsi_anchors', return_value=[]), \
                patch(f'{SCRAPER}.recompute_hsi_derived'), \
                patch(f'{SCRAPER}.MarketPe.objects', self.stored_anchor('20261201')), \
                patch(f'{SCRAPER}.MarketPe.series') as series:
            series.return_value.order_by.return_value.first.return_value = latest
            self.assertFalse(self.scraper.update_idx_pe_to_latest.__wrapped__(self.scraper, 'hsi'))

    @staticmethod
    def stored_anchor(day):
        objects = Mock()
        objects.return_value.order_by.return_value.first.return_value = Mock(trade_date=datetime.strptime(day, '%Y%m%d'))
        return objects

    def test_scrape_failure_rederives_every_day(self):
        # a timeout on page 2 loses which anchors page 1 revised: re-derive the whole series
        def pages(idx):
            yield page('20200101')
            raise TimeoutError('page 2')
        calendar = Mock(**{'last_closed_trade_date.return_value': '20261202'})
        with patch.object(self.scraper, '_iter_pe_pages', pages), \
                patch.object(self.scraper, '_tcs', calendar), \
                patch(f'{SCRAPER}.store_hsi_anchors', return_value=['20200101']), \
                patch(f'{SCRAPER}.recompute_hsi_derived') as recompute, \
                patch(f'{SCRAPER}.MarketPe.objects', self.stored_anchor('20261201')), \
                patch(f'{SCRAPER}.MarketPe.series') as series:
            series.return_value.order_by.return_value.first.return_value = Mock(trade_date=datetime(2026, 12, 2))
            self.scraper.update_idx_pe_to_latest.__wrapped__(self.scraper, 'hsi')
        recompute.assert_called_once_with(None)

    def test_hourly_refresh_rederives_without_opening_a_browser(self):
        def no_browser(idx):
            raise AssertionError('the hourly refresh must not read Gurufocus')
            yield
        calendar = Mock(**{'last_closed_trade_date.return_value': '20261202'})
        with patch.object(self.scraper, '_iter_pe_pages', no_browser), \
                patch.object(self.scraper, '_tcs', calendar), \
                patch(f'{SCRAPER}.recompute_hsi_derived') as recompute, \
                patch(f'{SCRAPER}.MarketPe.objects', self.stored_anchor('20261201')), \
                patch(f'{SCRAPER}.MarketPe.series') as series:
            series.return_value.order_by.return_value.first.return_value = Mock(trade_date=datetime(2026, 12, 2))
            self.assertTrue(self.scraper.refresh_hsi_pe.__wrapped__(self.scraper))
        recompute.assert_called_once_with('20261201')

    def test_hourly_task_reads_gurufocus_for_us_indexes_only(self):
        from browserscraper.tasks import update_market_pe_task
        scraper = Mock(**{'update_idx_pe_to_latest.return_value': True, 'refresh_hsi_pe.return_value': True})
        with patch('browserscraper.tasks.MarketValuationScraper.get_instance', return_value=scraper):
            self.assertTrue(update_market_pe_task())
        self.assertEqual([c.args[0] for c in scraper.update_idx_pe_to_latest.call_args_list], ['spx', 'qqq', 'ndx'])
        scraper.refresh_hsi_pe.assert_called_once_with()

    def test_hsi_scrape_reads_every_page_to_catch_revisions(self):
        # page 2 holds only known values, page 3 a revised old one
        with patch.object(self.scraper, '_iter_pe_pages', self.pages(page('20261201'), page('20261101'), page('20200101'))), \
                patch(f'{SCRAPER}.store_hsi_anchors', side_effect=[['20261201'], [], ['20200101']]):
            self.assertEqual(self.scraper.scrape_hsi_anchors(), ['20261201', '20200101'])
        self.assertEqual(self.consumed, 3)
