"""WP1.4 GDELT DOC 2.0 client: query builder, limiter, disk cache, fetch/retry/parse, chunking. No network."""
import unittest

from intel.config import DEFAULTS


class ConfigTest(unittest.TestCase):
    def test_client_section_defaults(self):
        cfg = DEFAULTS.gdelt_client
        self.assertEqual(cfg.max_attempts, 4)
        self.assertEqual(DEFAULTS.gdelt.min_interval_s, 6.0)
        self.assertEqual(set(cfg.chunk_hours), {'day', 'hour', '15min'})
        self.assertTrue(cfg.base_url.startswith('https://api.gdeltproject.org/'))


if __name__ == '__main__':
    unittest.main()
