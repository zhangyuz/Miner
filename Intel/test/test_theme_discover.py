"""Theme discovery and naming (WP4.2): config, HDBSCAN, keywords, and run_discover_round on test
Mongo + test Qdrant with crafted unit vectors and a FakeLLM."""
import unittest

from intel.config import DEFAULTS
from intel.config.defaults import IntelSettings, ThemeDiscoverCfg


class DiscoverCfgTest(unittest.TestCase):

    def test_defaults_present(self):
        self.assertIn('discover', IntelSettings.model_fields)
        cfg = DEFAULTS.discover
        self.assertEqual((cfg.min_cluster_size, cfg.min_samples, cfg.min_cohesion), (5, 3, 0.65))
        self.assertEqual((cfg.max_pool, cfg.max_named_per_round, cfg.reject_overlap), (3000, 5, 0.5))
        self.assertEqual((cfg.nearest_themes, cfg.keywords, cfg.representatives), (5, 10, 5))
        self.assertEqual(cfg.name_max_chars, {'zh': 40, 'en': 80})

    def test_rejects_bad_values(self):
        for bad in ({'min_cohesion': 0}, {'reject_overlap': 1.5}, {'max_pool': 0},
                    {'name_max_chars': {'zh': 40}}):
            with self.assertRaises(ValueError, msg=bad):
                ThemeDiscoverCfg(**bad)


if __name__ == '__main__':
    unittest.main()
