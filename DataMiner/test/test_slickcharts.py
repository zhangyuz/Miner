import unittest
from unittest.mock import Mock, patch

from dataminer import MarketDataShovel


class SlickChartsTestCase(unittest.TestCase):
    def test_ndx_html_table_yields_component_tickers(self):
        response = Mock()
        response.text = '''<html><table><thead><tr>
            <th>Company</th><th>Symbol</th>
            </tr></thead><tbody>
            <tr><td>Alphabet</td><td>GOOGL</td></tr>
            <tr><td>Apple</td><td>AAPL</td></tr>
            </tbody></table></html>'''

        with patch('dataminer._market_data_shovel.requests.get', return_value=response):
            tickers = MarketDataShovel.get_instance()._fetch_idx_tickers_from_slickcharts('ndx')

        self.assertEqual(tickers.to_dict('records'), [
            {'name': 'Apple', 'ticker': 'AAPL'},
            {'name': 'Alphabet', 'ticker': 'GOOGL'},
        ])


if __name__ == '__main__':
    unittest.main()
