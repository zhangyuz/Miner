import unittest
from datetime import datetime, timedelta
from unittest.mock import Mock, patch

import pandas as pd

from dataminer import MarketDataShovel


class DailyInfoScopingTestCase(unittest.TestCase):
    def test_missing_ohlc_rejects_the_batch_before_database_insert(self):
        history = pd.DataFrame(
            {'Open': [1, 2], 'High': [2, 3], 'Low': [1, 2],
             'Close': [2, float('nan')], 'Volume': [100, 200]},
            index=pd.DatetimeIndex(['2026-11-09', '2026-11-10']),
        )
        yticker = Mock(ticker='MSGS')
        yticker.history.return_value = history
        inserted = []
        shovel = MarketDataShovel.get_instance()
        shovel._last_yahoo_fetch_time = datetime.now() - timedelta(minutes=1)
        with patch('dataminer._market_data_shovel.make_db_connection'), \
                patch('dataminer._market_data_shovel.df_2_mongo',
                      side_effect=lambda *args: inserted.append(args)):
            result = shovel.fetch_ticker_daily_info_to_db(yticker)

        self.assertFalse(result)
        self.assertEqual(inserted, [])

    def test_fetched_info_updates_the_requested_ticker_only(self):
        class DailyInfo:
            def __init__(self, ticker):
                self.ticker = ticker
                self.marketCap = None

            def update(self, **fields):
                self.marketCap = fields['marketCap']

            def save(self):
                pass

        class Query:
            def __init__(self, record):
                self.record = record

            def order_by(self, _field):
                return self

            def limit(self, _count):
                return self

            def first(self):
                return self.record

        target = DailyInfo('MSGS')
        other = DailyInfo('AAPL')

        def objects(**filters):
            if filters == {'ticker': 'MSGS', 'interval': '1d'}:
                return Query(target)
            return Query(other)

        history = pd.DataFrame(
            {'Open': [1], 'High': [2], 'Low': [1], 'Close': [2], 'Volume': [100]},
            index=pd.DatetimeIndex(['2026-11-10']),
        )
        yticker = Mock(ticker='MSGS', info={'symbol': 'MSGS', 'marketCap': 123,
                                            '52WeekChange': 0.1})
        yticker.history.return_value = history
        shovel = MarketDataShovel.get_instance()
        shovel._last_yahoo_fetch_time = datetime.now() - timedelta(minutes=1)
        with patch('dataminer._market_data_shovel.make_db_connection'), \
                patch('dataminer._market_data_shovel.df_2_mongo'), \
                patch('dataminer._market_data_shovel.TickerDailyInfo') as model:
            model.objects.side_effect = objects
            self.assertTrue(shovel.fetch_ticker_daily_info_to_db(yticker))

        self.assertEqual(target.marketCap, 123)
        self.assertIsNone(other.marketCap)


if __name__ == '__main__':
    unittest.main()
