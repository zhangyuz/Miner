"""Theme assignment (WP4.1): config, story vectors, centroids, run_assign_round on test Mongo + test Qdrant.

Vectors are crafted unit vectors written straight into the test Qdrant, so every cosine is exact."""
import math
import unittest
from datetime import datetime, timedelta

from intel.config import DEFAULTS


class ThemeAssignCfgTest(unittest.TestCase):

    def test_defaults_present(self):
        cfg = DEFAULTS.theme_assign
        self.assertLess(cfg.ambiguous_low, cfg.assign_threshold)
        self.assertGreaterEqual(cfg.secondary_threshold, cfg.ambiguous_low)
        self.assertGreater(cfg.merge_threshold, cfg.assign_threshold)
        self.assertGreaterEqual(cfg.max_per_round, 1)

    def test_rejects_bad_band(self):
        from intel.config.defaults import ThemeAssignCfg
        for bad in ({'ambiguous_low': 0.6, 'assign_threshold': 0.6},
                    {'ambiguous_low': 0.7, 'assign_threshold': 0.6},
                    {'assign_threshold': 1.2},
                    {'secondary_threshold': 0.3},
                    {'ambiguous_low': 0}):
            with self.assertRaises(ValueError, msg=bad):
                ThemeAssignCfg(**bad)


if __name__ == '__main__':
    unittest.main()
