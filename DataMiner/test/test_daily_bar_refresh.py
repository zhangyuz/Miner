"""Daily bars: re-fetch of the last stored sessions, upsert, and the settle snapshot. No database, no network."""
import unittest
from datetime import datetime
from unittest.mock import MagicMock, patch

import pandas as pd

from dataminer import MarketDataShovel


class DailyBarRefreshTestCase(unittest.TestCase):
    def test_refresh_start_reaches_back_over_stored_sessions(self):
        docs = [MagicMock(trade_date=datetime(2026, 12, 1)), MagicMock(trade_date=datetime(2026, 11, 28)),
                MagicMock(trade_date=datetime(2026, 11, 27))]
        query = MagicMock()
        query.order_by.return_value.only.return_value.limit.return_value = docs
        with patch('dataminer._market_data_shovel.TickerDailyInfo') as model:
            model.objects.return_value = query
            start = MarketDataShovel.get_instance()._refresh_start('AAPL', '20261202')
        self.assertEqual(start, '20261127')
        model.objects.assert_called_once_with(ticker='AAPL', interval='1d')
        query.order_by.return_value.only.return_value.limit.assert_called_once_with(
            MarketDataShovel.DAILY_REFRESH_SESSIONS)

    def test_refresh_start_without_stored_bars_is_the_gap(self):
        query = MagicMock()
        query.order_by.return_value.only.return_value.limit.return_value = []
        with patch('dataminer._market_data_shovel.TickerDailyInfo') as model:
            model.objects.return_value = query
            self.assertEqual(MarketDataShovel.get_instance()._refresh_start('NEW', '20261202'), '20261202')

    def test_upsert_overwrites_by_ticker_session_and_interval(self):
        his = pd.DataFrame({'open': [1.0, 2.0], 'close': [1.5, 2.5], 'volume': [100, 200],
                            'trade_date': ['2026,12,01,00,00,00,000000', '2026,12,02,00,00,00,000000'],
                            'ticker': ['AAPL', 'AAPL'], 'interval': ['1d', '1d']})
        with patch('dataminer._market_data_shovel.TickerDailyInfo') as model:
            MarketDataShovel._upsert_daily_bars(his)
        ops = model._get_collection.return_value.bulk_write.call_args.args[0]
        self.assertEqual(len(ops), 2)
        self.assertEqual(ops[1]._filter, {'ticker': 'AAPL', 'trade_date': '2026,12,02,00,00,00,000000',
                                          'interval': '1d'})
        self.assertEqual(ops[1]._doc['$set']['volume'], 200)
        self.assertTrue(ops[1]._upsert)

    def test_snapshot_keeps_complete_bars_of_the_session_only(self):
        idx = pd.DatetimeIndex(['2026-12-02'])
        cols = pd.MultiIndex.from_product([['AAPL', 'MSFT', 'NVDA'], ['Close', 'Volume']])
        frame = pd.DataFrame([[200.0, 5e7, 400.0, float('nan'), 150.0, 0.0]], index=idx, columns=cols)
        with patch('dataminer._market_data_shovel.yf_download', return_value=frame) as download:
            snap = MarketDataShovel.daily_bar_snapshot(['AAPL', 'MSFT', 'NVDA', 'GONE'], '20261202')
        self.assertEqual(snap, {'AAPL': [200.0, 5e7]})   # MSFT: no volume yet; NVDA: zero; GONE: no data
        self.assertEqual(download.call_args.kwargs['start'], '2026-12-02')
        self.assertEqual(download.call_args.kwargs['end'], '2026-12-03')


if __name__ == '__main__':
    unittest.main()
