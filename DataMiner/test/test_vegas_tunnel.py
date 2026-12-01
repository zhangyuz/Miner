from typing import Dict
from unittest import TestCase

from dataminer import MarketDataShovel, VegasTunnel
from detonator import make_db_connection
from mongoengine import disconnect_all
from pandas import DataFrame


class VegasTunnelTestCase(TestCase):
    def setUp(self):
        make_db_connection()

    def test_update_signals(self):
        vt = VegasTunnel.get_instance()
        mds: MarketDataShovel = MarketDataShovel.get_instance()

        tickers = mds.get_latest_index_tickers('ndx').tickers

        full_bars: Dict[str, Dict[str, DataFrame]] = vt.update_signals(
            tickers=tickers, intervals=['30m', '65m'])

        expected = {'open', 'high', 'low', 'close', 'vegas_signal', 'wedge_signal',
                    *(f'ema{span}' for span in VegasTunnel.EMA_SPANS)}
        self.assertEqual(set(full_bars), {'30m', '65m'})
        for interval, ticker_bars in full_bars.items():
            self.assertTrue(ticker_bars, f'no bars for {interval}')
            for ticker, bars in ticker_bars.items():
                with self.subTest(interval=interval, ticker=ticker):
                    self.assertFalse(bars.empty)
                    self.assertTrue(expected <= set(bars.columns),
                                    expected - set(bars.columns))

    def tearDown(self):
        disconnect_all()


if __name__ == '__main__':
    # Run the test manually
    test_case = VegasTunnelTestCase()
    test_case.setUp()
    try:
        test_case.test_update_signals()
    finally:
        test_case.tearDown()
