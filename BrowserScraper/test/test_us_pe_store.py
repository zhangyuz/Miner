"""US index P/E rows follow what Gurufocus publishes now, including later revisions (disposable MongoDB)."""
import os
import unittest
import uuid
from datetime import datetime
from unittest.mock import Mock, patch
from urllib.parse import urlparse

from browserscraper import MarketValuationScraper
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


if __name__ == '__main__':
    unittest.main()
