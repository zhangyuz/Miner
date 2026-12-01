import unittest
from unittest.mock import patch

from pandas import DataFrame

from dataminer import MarketDataShovel


class ISharesDatesTestCase(unittest.TestCase):
    def test_unchanged_iwd_holdings_use_csv_date_and_preserve_old_snapshot(self):
        holdings = DataFrame({'ticker': ['AAPL'], 'name': ['APPLE']})
        holdings.attrs['as_of_date'] = '20261110'
        saved = []

        class Snapshot:
            as_of_date = '20261007'
            tickers = ['AAPL']

            def __init__(self, **fields):
                self.fields = fields

            def update(self, **fields):
                self.as_of_date = fields['as_of_date']

            def save(self):
                if hasattr(self, 'fields'):
                    saved.append(self.fields)

        previous = Snapshot()
        shovel = MarketDataShovel.get_instance()
        with patch('dataminer._market_data_shovel.make_db_connection'), \
                patch('dataminer._market_data_shovel.IndexTickers', Snapshot), \
                patch.object(shovel, '_is_index_tickers_latest', return_value=False), \
                patch.object(shovel, '_fetch_tickers_by_idx', return_value=holdings), \
                patch.object(shovel, 'get_latest_index_tickers', return_value=previous), \
                patch.object(shovel._ticker_regulator, 'validate_ticker', side_effect=lambda ticker: ticker), \
                patch.object(shovel._tcs, 'last_closed_us_trade_date', return_value='20261111'):
            self.assertTrue(shovel.update_tickers_by_idx('iwd'))

        self.assertEqual(previous.as_of_date, '20261007')
        self.assertEqual(saved[0]['as_of_date'], '20261110')

    def test_unchanged_ndx_holdings_preserve_old_snapshot(self):
        holdings = DataFrame({'ticker': ['AAPL'], 'name': ['APPLE']})
        saved = []

        class Snapshot:
            as_of_date = '20260401'
            tickers = ['AAPL']

            def __init__(self, **fields):
                self.fields = fields

            def update(self, **fields):
                self.as_of_date = fields['as_of_date']

            def save(self):
                if hasattr(self, 'fields'):
                    saved.append(self.fields)

        previous = Snapshot()
        shovel = MarketDataShovel.get_instance()
        with patch('dataminer._market_data_shovel.make_db_connection'), \
                patch('dataminer._market_data_shovel.IndexTickers', Snapshot), \
                patch.object(shovel, '_is_index_tickers_latest', return_value=False), \
                patch.object(shovel, '_fetch_tickers_by_idx', return_value=holdings), \
                patch.object(shovel, 'get_latest_index_tickers', return_value=previous), \
                patch.object(shovel._ticker_regulator, 'validate_ticker', side_effect=lambda ticker: ticker), \
                patch.object(shovel._tcs, 'last_closed_us_trade_date', return_value='20261111'):
            self.assertTrue(shovel.update_tickers_by_idx('ndx'))

        self.assertEqual(previous.as_of_date, '20260401')
        self.assertEqual(saved[0]['as_of_date'], '20261111')


if __name__ == '__main__':
    unittest.main()
