"""Package code gets the current time only from intel.contracts.utcnow (naive UTC)."""
import re
import unittest
from pathlib import Path

PKG = Path(__file__).resolve().parents[1] / 'intel'
FORBIDDEN = re.compile(r'datetime\.(now\(\s*\)|utcnow\(|today\()|date\.today\(')


class NoNaiveNowTest(unittest.TestCase):
    def test_no_local_or_deprecated_now(self):
        hits = [f'{p.relative_to(PKG)}:{n}' for p in PKG.rglob('*.py')
                for n, line in enumerate(p.read_text().splitlines(), 1) if FORBIDDEN.search(line)]
        self.assertEqual(hits, [])


if __name__ == '__main__':
    unittest.main()
