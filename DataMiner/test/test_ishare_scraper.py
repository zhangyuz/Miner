import unittest

from dataminer import IsharesScraper
from detonator import get_logger, make_db_connection

_logger = get_logger('IsharesScraperTestCase')


class IsharesScraperTestCase(unittest.TestCase):

    def setUp(self):
        make_db_connection()

    def test_ishare_shovel(self):
        ishare: IsharesScraper = IsharesScraper.get_instance()
        for index in ('iwm', 'iwd', 'iwf'):
            self.assertFalse(ishare.fetch_tickers_by_idx(index).empty, f'Failed to fetch {index} tickers')


if __name__ == '__main__':
    unittest.main()
