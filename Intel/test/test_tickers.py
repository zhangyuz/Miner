"""WP2.2 ticker linker: name cleaning, matching rules, item linking, precision/recall."""
import json
import unittest
from pathlib import Path

from intel.config import DEFAULTS, load_settings, save_overrides
from intel.process.tickers import name_forms

from _intel_testdb import IntelDbTestCase

FIXTURES = Path(__file__).resolve().parent / 'fixtures' / 'wp2.2'
CFG = DEFAULTS.tickers


def universe_rows() -> list[dict]:
    return json.loads((FIXTURES / 'universe.json').read_text())['rows']


class ConfigTest(IntelDbTestCase):
    def test_defaults_section(self):
        self.assertEqual(CFG.universe_collection, 'ticker')
        self.assertEqual(list(type(DEFAULTS).model_fields)[-1], 'tickers')
        save_overrides(self.db, {'tickers': {'min_alias_len': 4}})
        self.assertEqual(load_settings(self.db).tickers.min_alias_len, 4)


class NameFormsTest(unittest.TestCase):
    def test_name_forms(self):
        cases = {
            'Apple Inc.': (('Apple Inc.', 'Apple'), ()),
            'Goldman Sachs Group, Inc. (The)': (('Goldman Sachs Group', 'Goldman Sachs'), ()),
            'Knight-Swift Transportation Hol': (('Knight-Swift Transportation',), ('Knight-Swift',)),
            'Liberty Media Corporation - Ser': (('Liberty Media Corporation', 'Liberty Media'),
                                                ('Liberty',)),
            'Apartment Investment and': (('Apartment Investment',), ()),
            'Palantir Technologies Inc.': (('Palantir Technologies Inc.', 'Palantir Technologies'),
                                           ('Palantir',)),
            'Trump Media & Technology Group ': (
                ('Trump Media & Technology Group', 'Trump Media & Technology'),
                ('Trump Media', 'Trump')),
            'ASML Holding N.V. - New York Re': (('ASML Holding N.V.', 'ASML Holding', 'ASML'), ()),
            'Booking Holdings Inc. Common St': (
                ('Booking Holdings Inc. Common', 'Booking Holdings Inc.', 'Booking Holdings',
                 'Booking'), ()),
            'Duke Energy Corporation (Holdin': (('Duke Energy Corporation', 'Duke Energy'), ()),
            'The Bank of New York Mellon Cor': (('Bank of New York Mellon',), ()),
            'Berkshire Hathaway Inc. New': (('Berkshire Hathaway Inc. New', 'Berkshire Hathaway Inc.',
                                             'Berkshire Hathaway'), ()),
            'lululemon athletica inc.': (('lululemon athletica inc.', 'lululemon athletica'), ()),
            'N/A': ((), ()),
            None: ((), ()),
            '12747': ((), ()),
        }
        for raw, expected in cases.items():
            with self.subTest(raw=raw):
                self.assertEqual(name_forms(raw, CFG), expected)


if __name__ == '__main__':
    unittest.main()
