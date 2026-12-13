import os
import unittest
from datetime import datetime
from unittest.mock import patch
from urllib.parse import urlparse

from mongoengine import disconnect
from mongoengine.connection import get_db

from dataminer.models import MarketPe
from test.market_data._mongo import TestDatabase, available, test_mongo_uri

NOV = (datetime(2026, 11, 1), datetime(2026, 11, 30))


@unittest.skipUnless(available(), 'test MongoDB not running (see test/market_data/_mongo.py)')
class MarketPeSeriesTest(unittest.TestCase):
    def setUp(self):
        self.ctx = TestDatabase()
        self.db = self.ctx.__enter__()
        uri = urlparse(test_mongo_uri())
        self.env = patch.dict(os.environ, {'RUNTIME_ENV': 'TEST', 'MONGO_HOST': uri.hostname,
                                           'MONGO_PORT': str(uri.port), 'MONGO_DB': self.db.name})
        self.env.start()
        disconnect()
        from detonator import make_db_connection
        make_db_connection()
        db = get_db()
        self.assertEqual((db.name, db.client.address[1]), (self.db.name, uri.port))
        MarketPe(idx='hsi', trade_date=datetime(2026, 11, 1), pe=12.0, source='gurufocus', in_series=False).save()
        MarketPe(idx='hsi', trade_date=datetime(2026, 11, 2), pe=12.24, source='derived').save()
        # a document written before the new fields existed
        self.db.market_pe.insert_one({'idx': 'hsi', 'trade_date': '2026,11,03,00,00,00,000000', 'pe': 12.1})
        MarketPe(idx='hsi', trade_date=datetime(2026, 10, 30), pe=11.9).save()
        MarketPe(idx='spx', trade_date=datetime(2026, 11, 2), pe=25.0).save()

    def tearDown(self):
        disconnect()
        self.env.stop()
        self.ctx.__exit__(None, None, None)

    def test_series_excludes_out_of_series_anchor(self):
        self.assertEqual([d.trade_date for d in MarketPe.series('hsi', *NOV)],
                         [datetime(2026, 11, 2), datetime(2026, 11, 3)])

    def test_series_is_scoped_to_index_and_dates(self):
        self.assertEqual([d.idx for d in MarketPe.series('hsi', *NOV)], ['hsi', 'hsi'])


if __name__ == '__main__':
    unittest.main()
