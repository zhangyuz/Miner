"""US index P/E rows follow what Gurufocus publishes now, including later revisions (disposable MongoDB)."""
import os
import unittest
import uuid
from datetime import datetime
from unittest.mock import Mock, patch
from urllib.parse import urlparse

from browserscraper import MarketValuationScraper, setup_periodic_tasks, tasks
from dataminer.models import MarketPe
from detonator import make_db_connection
from mongoengine import disconnect
from mongoengine.connection import get_db
from pandas import DataFrame
from pymongo import MongoClient
from pymongo.errors import PyMongoError

TEST_URI = os.environ.get('DATAMINER_TEST_MONGO_URI', 'mongodb://127.0.0.1:27028')


def _mongo_available() -> bool:
    if (urlparse(TEST_URI).port or 27017) == 27017:
        return False
    client = MongoClient(TEST_URI, serverSelectionTimeoutMS=1000)
    try:
        client.admin.command('ping')
        return True
    except PyMongoError:
        return False
    finally:
        client.close()


def page(*rows):
    return DataFrame(rows, columns=['Date', 'Value', 'YOY (%)'])


@unittest.skipUnless(_mongo_available(), 'test MongoDB not running on DATAMINER_TEST_MONGO_URI')
class UsPeStoreTest(unittest.TestCase):
    def setUp(self):
        disconnect()
        self.db_name = f'minertest_{uuid.uuid4().hex}'
        uri = urlparse(TEST_URI)
        # the code under test reconnects by itself: without these it would pick localhost:27017
        self.env = patch.dict(os.environ, {'RUNTIME_ENV': 'TEST', 'MONGO_HOST': uri.hostname,
                                           'MONGO_PORT': str(uri.port), 'MONGO_DB': self.db_name})
        self.env.start()
        make_db_connection()
        MarketPe.ensure_indexes()
        self.scraper = object.__new__(MarketValuationScraper)
        self.scraper._tcs = Mock(**{'trade_dates_since.return_value': ['20261218'],
                                    'last_closed_trade_date.return_value': '20261218'})

    def tearDown(self):
        client = MongoClient(TEST_URI)
        client.drop_database(self.db_name)
        client.close()
        disconnect()
        self.env.stop()

    def update(self, *pages):
        self.pages_read = 0

        def read(_idx):
            for p in pages:
                self.pages_read += 1
                yield p
        with patch.object(self.scraper, '_iter_pe_pages', side_effect=read):
            result = self.scraper.update_idx_pe_to_latest('spx')
        self.assertEqual((get_db().name, get_db().client.address[1]), (self.db_name, urlparse(TEST_URI).port))
        return result

    def stored(self):
        return [(d.trade_date.strftime('%m%d'), d.pe, d.yoy_change) for d in MarketPe.objects(idx='spx')]

    def test_a_fall_over_the_year_is_stored_as_negative(self):
        self.assertTrue(self.update(page(('2026-12-18', '24.707', '-14.07%'), ('2026-12-17', '24.352', '3.1%'),
                                         ('1980-01-02', '7.0', '-'))))
        self.assertEqual(self.stored(), [('0102', 7.0, 0.0), ('1217', 24.352, 3.1), ('1218', 24.707, -14.07)])

    def test_recent_preliminary_values_are_replaced_by_the_published_ones(self):
        MarketPe(idx='spx', trade_date=datetime(2026, 12, 16), pe=23.414, yoy_change=18.87).save()
        MarketPe(idx='spx', trade_date=datetime(2026, 12, 17), pe=24.145, yoy_change=15.35).save()
        self.assertTrue(self.update(page(('2026-12-18', '24.707', '-14.07%'), ('2026-12-17', '24.352', '-14.63%'),
                                         ('2026-12-16', '23.599', '-18.23%'))))
        self.assertEqual(self.stored(), [('1216', 23.599, -18.23), ('1217', 24.352, -14.63), ('1218', 24.707, -14.07)])

    def test_old_rows_and_older_pages_are_not_touched(self):
        MarketPe(idx='spx', trade_date=datetime(2026, 11, 2), pe=25.0, yoy_change=1.0).save()
        MarketPe(idx='spx', trade_date=datetime(2026, 12, 17), pe=24.145, yoy_change=15.35).save()
        self.update(page(('2026-12-18', '24.707', '-14.07%'), ('2026-11-02', '26.0', '-1.0%')),
                    page(('2026-11-01', '26.0', '-1.0%')))
        self.assertEqual(self.stored(), [('1102', 25.0, 1.0), ('1217', 24.145, 15.35), ('1218', 24.707, -14.07)])
        self.assertEqual(self.pages_read, 1)

    def test_the_date_range_includes_both_ends_and_rows_are_shown(self):
        rows = page(*((f'2026-12-{d}', '24.0', '1.0%') for d in (18, 17, 16, 15)))
        with patch.object(self.scraper, '_iter_pe_pages', return_value=iter([rows])):
            self.scraper.update_idx_pe_to_db('spx', start_date='2026,12,16,00,00,00,000000',
                                             end_date='2026,12,17,00,00,00,000000')
        shown = MarketPe.series('spx', datetime(2026, 1, 1), datetime(2026, 12, 31))
        self.assertEqual([d.trade_date.day for d in shown], [16, 17])

    def test_other_indexes_keep_their_rows(self):
        MarketPe(idx='ndx', trade_date=datetime(2026, 12, 18), pe=26.43, yoy_change=-22.0).save()
        self.update(page(('2026-12-18', '24.707', '-14.07%')))
        self.assertEqual(MarketPe.objects(idx='ndx').first().pe, 26.43)


    def resync(self, *pages, idxs=('spx',), min_pages=1):
        self.pages_read = 0

        def read(_idx):
            for p in pages:
                self.pages_read += 1
                if isinstance(p, Exception):
                    raise p
                yield p
        with patch.object(self.scraper, '_iter_pe_pages', side_effect=read), \
                patch.object(MarketValuationScraper, 'RESYNC_MIN_PAGES', min_pages):
            return self.scraper.resync_us_pe(*idxs)

    def test_resync_corrects_old_rows_whatever_their_age(self):
        MarketPe(idx='spx', trade_date=datetime(2025, 5, 1), pe=25.0, yoy_change=1.0).save()
        self.assertTrue(self.resync(page(('2026-12-18', '24.707', '-14.07%')), page(('2025-05-01', '26.0', '-1.0%'))))
        self.assertEqual(self.stored(), [('0501', 26.0, -1.0), ('1218', 24.707, -14.07)])

    def test_resync_stops_after_enough_unchanged_pages_but_not_before_the_minimum(self):
        pages = [page((f'2026-{m:02d}-01', '24.0', '1.0%')) for m in range(12, 2, -1)]
        self.assertTrue(self.resync(*pages))
        self.assertEqual(self.pages_read, 10)
        self.assertTrue(self.resync(*pages))
        self.assertEqual(self.pages_read, MarketValuationScraper.RESYNC_QUIET_PAGES)
        self.assertTrue(self.resync(*pages, min_pages=8))
        self.assertEqual(self.pages_read, 8)

    def test_a_changed_page_restarts_the_count_of_unchanged_pages(self):
        pages = [page((f'2026-{m:02d}-01', '24.0', '1.0%')) for m in range(12, 0, -1)]
        self.resync(*pages)
        MarketPe.objects(trade_date=datetime(2026, 8, 1)).update(pe=20.0)
        self.resync(*pages)
        self.assertEqual(self.pages_read, 5 + MarketValuationScraper.RESYNC_QUIET_PAGES)

    def test_resync_writes_nothing_when_a_page_fails(self):
        MarketPe(idx='spx', trade_date=datetime(2026, 12, 18), pe=20.0, yoy_change=1.0).save()
        self.assertFalse(self.resync(page(('2026-12-18', '24.707', '-14.07%')), RuntimeError('browser died')))
        self.assertEqual(self.stored(), [('1218', 20.0, 1.0)])

    def test_resync_writes_the_oldest_day_first(self):
        with patch.object(MarketValuationScraper, '_store_pe') as store:
            self.resync(page(('2026-12-18', '24.7', '1%'), ('2026-12-17', '24.3', '1%')), page(('2026-12-16', '23.0', '1%')))
        self.assertEqual([c.args[1].day for c in store.call_args_list], [16, 17, 18])

    def test_one_reading_serves_both_nasdaq_names(self):
        MarketPe(idx='qqq', trade_date=datetime(2026, 12, 18), pe=26.43, yoy_change=-23.5).save()
        self.assertTrue(self.resync(page(('2026-12-18', '26.43', '-23.5%')), idxs=('qqq', 'ndx')))
        self.assertEqual({d.idx: d.pe for d in MarketPe.objects}, {'qqq': 26.43, 'ndx': 26.43})

    def test_an_incomplete_reading_fails_and_writes_nothing(self):
        months = [page((f'2026-{m:02d}-01', '24.0', '1.0%')) for m in (12, 11, 10)]
        MarketPe(idx='spx', trade_date=datetime(2026, 9, 1), pe=20.0, yoy_change=1.0).save()
        for name, pages in {'ends before the oldest stored day': months,
                            'shows a page twice': [*months, months[-1], page(('2026-09-01', '21.0', '1.0%'))],
                            'shows a page that overlaps the last one': [
                                *months, page(('2026-10-01', '24.0', '1.0%'), ('2026-09-01', '21.0', '1.0%'))],
                            'shows a page without rows': [*months, page(), page(('2026-09-01', '21.0', '1.0%'))]}.items():
            with self.subTest(name):
                self.assertFalse(self.resync(*pages))
                self.assertEqual(self.stored(), [('0901', 20.0, 1.0)])

    def test_a_yearly_change_that_is_not_shown_keeps_the_stored_one(self):
        MarketPe(idx='spx', trade_date=datetime(2026, 12, 18), pe=24.0, yoy_change=-14.07).save()
        self.resync(page(('2026-12-18', '24.707', '-')))
        self.assertEqual(self.stored(), [('1218', 24.707, -14.07)])

    def test_a_published_yearly_change_of_zero_replaces_the_stored_one(self):
        MarketPe(idx='spx', trade_date=datetime(2026, 12, 18), pe=24.707, yoy_change=8.09).save()
        self.resync(page(('2026-12-18', '24.707', '0%')))
        self.assertEqual(self.stored(), [('1218', 24.707, 0.0)])

    def test_the_minimum_covers_about_two_years(self):
        self.assertGreaterEqual(MarketValuationScraper.RESYNC_MIN_PAGES * 14, 500)

    def test_resync_fails_when_nothing_was_read(self):
        self.assertFalse(self.resync())


class PageReadingTest(unittest.TestCase):
    def test_an_error_while_turning_the_page_is_not_the_end_of_the_table(self):
        driver = Mock(**{'find_elements.return_value': [], 'execute_script.side_effect': RuntimeError('tab crashed')})
        waiting = Mock(**{'return_value.until.return_value.find_elements.return_value': []})
        with patch.multiple('browserscraper._market_valuation_scraper', ChromeDriverManager=Mock(), ChromeService=Mock(),
                            WebDriverWait=waiting), \
                patch('browserscraper._market_valuation_scraper.webdriver.Chrome', return_value=driver):
            pages = object.__new__(MarketValuationScraper)._iter_pe_pages('spx')
            next(pages)
            with self.assertRaisesRegex(RuntimeError, 'tab crashed'):
                next(pages)
        driver.quit.assert_called_once_with()


class ScheduleTest(unittest.TestCase):
    def test_the_weekly_check_runs_on_sunday_morning_over_every_us_index(self):
        sender = Mock()
        with patch('browserscraper.is_prod', return_value=True):
            setup_periodic_tasks(sender)
        when = {c.kwargs['name']: c.args[0] for c in sender.add_periodic_task.call_args_list}
        sunday = when['resync-us-market-pe-sunday-0620']
        self.assertEqual((sunday.day_of_week, sunday.hour, sunday.minute), ({0}, {6}, {20}))
        with patch.object(MarketValuationScraper, 'get_instance') as scraper:
            scraper.return_value.resync_us_pe.side_effect = [False, True]
            self.assertFalse(tasks.resync_us_market_pe_task())
        self.assertEqual([c.args for c in scraper.return_value.resync_us_pe.call_args_list], [('spx',), ('qqq', 'ndx')])


if __name__ == '__main__':
    unittest.main()
