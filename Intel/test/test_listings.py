from __future__ import annotations

import io
import unittest
from unittest import mock

from intel.config import DEFAULTS
from intel.contracts import Listing
from intel.ingest.listings import run_listings_round
from intel.process.tickers import build_dictionary
from intel.store import find

from _intel_testdb import IntelDbTestCase

NASDAQ = """\
Symbol|Security Name|Market Category|Test Issue|Financial Status|Round Lot Size|ETF|NextShares
QQQ|Invesco QQQ Trust, Series 1|G|N|N|40|Y|N
BIDU|Baidu, Inc. - American Depositary Shares, each representing 8 shares|Q|N|N|100|N|N
ZXZZT|NASDAQ TEST STOCK|G|Y|N|100|N|N
File Creation Time: 1230202615:41|||||||
"""
OTHERS = """\
ACT Symbol|Security Name|Exchange|CQS Symbol|ETF|Round Lot Size|Test Issue|NASDAQ Symbol
TSM|{name}|N|TSM|N|100|N|TSM
ABR$D|Arbor Realty Trust Preferred Stock|N|ABRpD|N|100|N|ABR-D
ACHR.W|Archer Aviation Inc. Warrants|N|ACHR.WS|N|100|N|ACHR+
File Creation Time: 1230202615:41||||||
"""


class ListingsTest(IntelDbTestCase):
    def collect(self, name='Taiwan Semiconductor', nasdaq=NASDAQ):
        files = {'nasdaqlisted.txt': nasdaq, 'otherlisted.txt': OTHERS.format(name=name)}
        with mock.patch('intel.ingest.listings.urlopen', side_effect=lambda url, timeout: io.BytesIO(
                files[url.removeprefix('ftp://ftp.nasdaqtrader.com/symboldirectory/')].encode())):
            return run_listings_round(self.db, DEFAULTS)

    def test_shares_and_funds_are_kept_with_their_latest_name(self):
        self.collect(name='Old name')
        self.assertEqual(self.collect().saved, 3)
        self.assertEqual(find(self.db, Listing, {}, sort=[('symbol', 1)]), [
            Listing(symbol='BIDU', name='Baidu, Inc.', etf=False),
            Listing(symbol='QQQ', name='Invesco QQQ Trust, Series 1', etf=True),
            Listing(symbol='TSM', name='Taiwan Semiconductor', etf=False)])
        self.assertEqual(build_dictionary(self.db).canonical('$tsm'), 'TSM')

    def test_an_answer_that_is_not_the_whole_table_changes_nothing(self):
        for answer in ('<html>\n<body>down</body>', NASDAQ[:NASDAQ.index('ZXZZT')]):
            with self.subTest(answer), self.assertRaises(ValueError):
                self.collect(nasdaq=answer)
        self.assertEqual(find(self.db, Listing, {}), [])


if __name__ == '__main__':
    unittest.main()
