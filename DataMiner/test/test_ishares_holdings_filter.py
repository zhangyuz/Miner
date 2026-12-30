"""IsharesScraper keeps common stock only, from a holdings CSV in iShares' format. No network."""
import tempfile
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

from dataminer import IsharesScraper

HEADER = ('Ticker,Name,Sector,Asset Class,Market Value,Weight (%),Notional Value,Quantity,Price,Location,'
          'Exchange,Currency,FX Rate,Market Currency,Accrual Date')


def row(ticker: str, name: str, exchange: str = 'NASDAQ') -> str:
    return (f'"{ticker}","{name}","Industrials","Equity","1.00","0.01","1.00","1.00","1.00","United States",'
            f'"{exchange}","USD","1.00","USD","-"')


def holdings_csv(rows: list[str]) -> str:
    return '\n'.join(['iShares Russell 2000 ETF', 'Fund Holdings as of,"Dec 03, 2026"', '', HEADER, *rows])


class HoldingsFilterTest(TestCase):
    def tickers(self, rows: list[str]) -> list[str]:
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / 'holdings.csv'
            path.write_text(holdings_csv(rows))
            with patch.object(IsharesScraper, '_get_ishares_holdings_link', return_value=('csv', str(path))):
                return IsharesScraper.get_instance().fetch_tickers_by_idx('iwm')['ticker'].tolist()

    def test_warrants_rights_and_cvrs_are_not_constituents(self):
        """iShares marks a distributed warrant 'Equity' on NASDAQ (ENVXW since 2025-07); it is not a stock."""
        got = self.tickers([row('ENVX', 'ENOVIX'),
                            row('ENVXW', 'ENOVIX CORPORATION EQUITY WARRANTS'),
                            row('ABCW', 'ABC CORP WARRANT'),
                            row('XYZR', 'XYZ INC RIGHTS'),
                            row('QRS', 'QRS PHARMA CVR'),
                            row('GTXI', 'GTXI INC - CVR'),
                            row('SKYD', 'SKYDANCE EQUITY WARRANTS EXP TH OC'),  # iShares' own form
                            row('LONGW', 'XYZ HOLDINGS CORPORATION EQUITY WA'),  # names are cut at 34 chars
                            row('LNGW', 'ABCDEFGHIJ HOLDINGS CORP WARRAN')])
        self.assertEqual(got, ['ENVX'])

    def test_names_containing_the_words_inside_other_words_are_kept(self):
        got = self.tickers([row('BTSG', 'BRIGHTSPRING HEALTH SERVICES INC'),
                            row('HZN', 'BRIGHT HORIZON ENERGY CORP', 'NYSE'),
                            row('WRB', 'W R BERKLEY CORP', 'New York Stock Exchange Inc.'),
                            row('RIGL', 'RIGEL PHARMACEUTICALS INC'),
                            row('CVI', 'CVR ENERGY INC', 'NYSE'),
                            row('CW', 'CURTISS WRIGHT CORP', 'NYSE'),
                            row('WRN', 'WARREN EQUITY WORLD'),
                            row('WTY', 'WARRANTY GROUP INC')])
        self.assertEqual(got, ['BTSG', 'CVI', 'CW', 'HZN', 'RIGL', 'WRB', 'WRN', 'WTY'])
