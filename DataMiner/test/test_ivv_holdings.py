import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, call, create_autospec, patch

from dataminer import IsharesScraper, MarketDataShovel
from pandas import DataFrame


class IVVHoldingsTestCase(unittest.TestCase):
    def test_current_holdings_link_is_found(self):
        response = Mock()
        response.content = (
            b'<a aria-label="Download latest fund holdings CSV data" '
            b'href="/us/products/239726/ishares-core-s-p-500-etf/latest-holdings.csv">'
            b'<span>Download</span></a>'
        )
        with patch('dataminer._ishares_scraper.requests.get', return_value=response):
            _, href = IsharesScraper.get_instance()._get_ishares_holdings_link(
                'https://www.ishares.com/us/products/239726/ishares-core-sp-500-etf')

        self.assertEqual(
            href,
            'https://www.ishares.com/us/products/239726/ishares-core-s-p-500-etf/latest-holdings.csv',
        )

    def test_the_ishares_funds_are_asked_for_by_their_code(self):
        scraper = create_autospec(IsharesScraper, instance=True)
        with patch.object(MarketDataShovel, '__init__', return_value=None):
            shovel = MarketDataShovel()
        shovel._ishares_shovel = scraper
        for code in ('spx', 'iwd', 'iwf', 'iwm'):
            self.assertIs(shovel._fetch_tickers_by_idx(code), scraper.fetch_tickers_by_idx.return_value)
        self.assertEqual(scraper.fetch_tickers_by_idx.mock_calls, [call(c) for c in ('spx', 'iwd', 'iwf', 'iwm')])

    def test_ivv_csv_keeps_listed_equities_and_its_date(self):
        csv = '''iShares Core S&P 500 ETF
Fund Holdings as of,"Oct 01, 2026"
Inception Date,"May 15, 2000"
Shares Outstanding,"1,000"
Stock,"-"
Bond,"-"
Cash,"-"
Other,"-"
Ticker,Name,Sector,Asset Class,Market Value,Weight (%),Notional Value,Quantity,Price,Location,Exchange,Currency,FX Rate,Market Currency,Accrual Date
AAPL,APPLE,Technology,Equity,1,1,1,1,1,United States,NASDAQ,USD,1,USD,-
JPM,JPMORGAN,Financials,Equity,1,1,1,1,1,United States,NYSE,USD,1,USD,-
CBOE,CBOE GLOBAL MARKETS,Financials,Equity,1,1,1,1,1,United States,Cboe BZX,USD,1,USD,-
BRK B,BERKSHIRE HATHAWAY,Financials,Equity,1,1,1,1,1,United States,NYSE,USD,1,USD,-
BF B,BROWN FORMAN,Consumer Staples,Equity,1,1,1,1,1,United States,NYSE,USD,1,USD,-
HOLX,HOLOGIC,Health Care,Equity,1,1,1,1,1,United States,NO MARKET (E.G. UNLISTED),USD,1,USD,-
OTC,OTC COMPANY,Technology,Equity,1,1,1,1,1,United States,Non-Nms Quotation Service (Nnqs),USD,1,USD,-
USD,US DOLLAR,Cash,Cash,1,1,1,1,1,United States,-,USD,1,USD,-
'''
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'holdings.csv'
            path.write_text(csv)
            with patch.object(IsharesScraper, '_get_ishares_holdings_link', return_value=('Download Holdings CSV', str(path))):
                result = IsharesScraper.get_instance().fetch_tickers_by_idx('spx')

        self.assertEqual(result['ticker'].tolist(), ['AAPL', 'BF-B', 'BRK-B', 'CBOE', 'JPM'])
        self.assertEqual(result.attrs['as_of_date'], '20261001')

    def test_current_17_column_csv_keeps_only_listed_equities(self):
        csv = '''iShares Core S&P 500 ETF
Fund Holdings as of,"Nov 10, 2026"
Inception Date,"May 15, 2000"
Shares Outstanding,"1,000"
Stock,"-"
Bond,"-"
Cash,"-"
Other,"-"
Ticker,Name,Type,Sector,Asset Class,Market Value,Notional Value,Quantity,Price,Location,Exchange,Currency,FX Rate,Market Currency,Accrual Date,Market Weight,Notional Weight
"AAPL","APPLE","EQUITY","Information Technology","Equity","1","1","1","1","United States","NASDAQ","USD","1","USD","-","1","1"
"JPM","JPMORGAN","EQUITY","Financials","Equity","1","1","1","1","United States","NYSE","USD","1","USD","-","1","1"
"BRK B","BERKSHIRE HATHAWAY","EQUITY","Financials","Equity","1","1","1","1","United States","NYSE","USD","1","USD","-","1","1"
"HOLX","HOLOGIC","EQUITY","Health Care","Equity","1","1","1","1","United States","NO MARKET (E.G. UNLISTED)","USD","1","USD","-","-","-"
"SKYD WS","SKYDANCE WARRANTS","WARRANT","Communication","Equity","1","1","1","1","United States","NYSE","USD","1","USD","-","-","-"
'''
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'holdings.csv'
            path.write_text(csv)
            with patch.object(IsharesScraper, '_get_ishares_holdings_link', return_value=('Download latest fund holdings CSV data', str(path))):
                result = IsharesScraper.get_instance().fetch_tickers_by_idx('spx')

        self.assertEqual(result['ticker'].tolist(), ['AAPL', 'BRK-B', 'JPM'])
        self.assertEqual(result.attrs['as_of_date'], '20261110')

    def test_html_response_is_not_accepted_as_holdings(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'holdings.csv'
            path.write_text('<html><body>Temporarily unavailable</body></html>')
            with patch.object(IsharesScraper, '_get_ishares_holdings_link', return_value=('Download', str(path))):
                with self.assertRaises(ValueError):
                    IsharesScraper.get_instance().fetch_tickers_by_idx('spx')

    def test_spx_snapshot_uses_holdings_date(self):
        holdings = DataFrame({'ticker': ['AAPL'], 'name': ['APPLE']})
        holdings.attrs['as_of_date'] = '20261001'
        saved = []

        class Snapshot:
            def __init__(self, **fields):
                self.fields = fields

            def save(self):
                saved.append(self.fields)

        shovel = MarketDataShovel.get_instance()
        with patch('dataminer._market_data_shovel.make_db_connection'), \
                patch('dataminer._market_data_shovel.IndexTickers', Snapshot), \
                patch.object(shovel, '_is_index_tickers_latest', return_value=False), \
                patch.object(shovel, '_fetch_tickers_by_idx', return_value=holdings), \
                patch.object(shovel, 'get_latest_index_tickers', return_value=None), \
                patch.object(shovel._ticker_regulator, 'validate_ticker', side_effect=lambda ticker: ticker), \
                patch.object(shovel._tcs, 'last_closed_us_trade_date', return_value='20261002'):
            self.assertTrue(shovel.update_tickers_by_idx('spx'))

        self.assertEqual(saved[0]['as_of_date'], '20261001')
        self.assertEqual(saved[0]['tickers'], ['AAPL'])

    def test_unchanged_spx_holdings_keep_previous_dated_snapshot(self):
        holdings = DataFrame({'ticker': ['AAPL'], 'name': ['APPLE']})
        holdings.attrs['as_of_date'] = '20261002'
        saved = []

        class ExistingSnapshot:
            as_of_date = '20261001'
            tickers = ['AAPL']

            def update(self, **fields):
                self.as_of_date = fields['as_of_date']

            def save(self):
                pass

        class NewSnapshot:
            def __init__(self, **fields):
                self.fields = fields

            def save(self):
                saved.append(self.fields)

        previous = ExistingSnapshot()
        shovel = MarketDataShovel.get_instance()
        with patch('dataminer._market_data_shovel.make_db_connection'), \
                patch('dataminer._market_data_shovel.IndexTickers', NewSnapshot), \
                patch.object(shovel, '_is_index_tickers_latest', return_value=False), \
                patch.object(shovel, '_fetch_tickers_by_idx', return_value=holdings), \
                patch.object(shovel, 'get_latest_index_tickers', return_value=previous), \
                patch.object(shovel._ticker_regulator, 'validate_ticker', side_effect=lambda ticker: ticker), \
                patch.object(shovel._tcs, 'last_closed_us_trade_date', return_value='20261002'):
            self.assertTrue(shovel.update_tickers_by_idx('spx'))

        self.assertEqual(previous.as_of_date, '20261001')
        self.assertEqual([snapshot['as_of_date'] for snapshot in saved], ['20261002'])

    def test_spx_does_not_duplicate_or_regress_a_stored_date(self):
        shovel = MarketDataShovel.get_instance()
        for stored_date, expected_result in [('20261002', True), ('20261003', False)]:
            with self.subTest(stored_date=stored_date):
                holdings = DataFrame({'ticker': ['AAPL'], 'name': ['APPLE']})
                holdings.attrs['as_of_date'] = '20261002'
                saved = []
                previous = Mock(as_of_date=stored_date, tickers=['AAPL'])

                class NewSnapshot:
                    def __init__(self, **fields):
                        self.fields = fields

                    def save(self):
                        saved.append(self.fields)

                with patch('dataminer._market_data_shovel.make_db_connection'), \
                        patch('dataminer._market_data_shovel.IndexTickers', NewSnapshot), \
                        patch.object(shovel, '_is_index_tickers_latest', return_value=False), \
                        patch.object(shovel, '_fetch_tickers_by_idx', return_value=holdings), \
                        patch.object(shovel, 'get_latest_index_tickers', return_value=previous), \
                        patch.object(shovel._ticker_regulator, 'validate_ticker', side_effect=lambda ticker: ticker), \
                        patch.object(shovel._tcs, 'last_closed_us_trade_date', return_value='20261003'):
                    result = shovel.update_tickers_by_idx('spx')

                self.assertEqual(result, expected_result)
                self.assertEqual(saved, [])


if __name__ == '__main__':
    unittest.main()
