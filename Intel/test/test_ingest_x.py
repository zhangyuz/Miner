"""X list collector (WP1.1). No network: twscrape is faked, its account pool is a temp SQLite file.

All ids, handles and cookies below are synthetic.
"""
import unittest

from pydantic import ValidationError

from intel.config import DEFAULTS
from intel.config.defaults import XCfg


class XCfgTest(unittest.TestCase):
    def test_defaults_and_bad_ranges(self):
        self.assertEqual(DEFAULTS.x.page_limit, 400)
        self.assertEqual(DEFAULTS.x.start_jitter_s, (0.0, 20.0))
        self.assertEqual(DEFAULTS.x.list_jitter_s, (2.0, 6.0))
        for bad in ({'list_jitter_s': (5, 1)}, {'start_jitter_s': (-1, 2)}):
            with self.subTest(bad=bad), self.assertRaises(ValidationError):
                XCfg(**bad)


if __name__ == '__main__':
    unittest.main()
