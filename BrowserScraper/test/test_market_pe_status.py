import unittest
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import Mock, patch

from browserscraper import MarketValuationScraper


class MarketPeStatusTestCase(unittest.TestCase):
    def test_update_reports_failure_when_source_has_not_published_closed_day(self):
        scraper = object.__new__(MarketValuationScraper)   # __init__ would connect to Mongo
        scraper._tcs = None
        latest = SimpleNamespace(trade_date=datetime(2026, 11, 10))
        query = Mock()
        query.order_by.return_value.limit.return_value.first.return_value = latest
        calendar = Mock()
        calendar.trade_dates_since.return_value = ['20261111']
        calendar.last_closed_trade_date.return_value = '20261111'

        with patch.object(scraper, '_tcs', calendar), \
                patch.object(scraper, 'update_idx_pe_to_db', return_value=False), \
                patch('browserscraper._market_valuation_scraper.MarketPe.objects',
                      return_value=query):
            result = scraper.update_idx_pe_to_latest.__wrapped__(scraper, 'qqq')

        self.assertFalse(result)


if __name__ == '__main__':
    unittest.main()
