"""Story clustering (WP3.1): config, stats helpers, cluster_pending on test Mongo + test Qdrant."""
import unittest

from intel.config import DEFAULTS
from intel.config.defaults import StoryClusterCfg


class StoryClusterCfgTest(unittest.TestCase):

    def test_defaults_present(self):
        cfg = DEFAULTS.stories
        self.assertEqual((cfg.max_per_round, cfg.search_limit, cfg.centroid_min), (300, 20, 0.55))
        self.assertLess(cfg.centroid_min, DEFAULTS.embed.same_story_threshold)

    def test_rejects_bad_centroid_min(self):
        for bad in (0, 1.5, -0.1):
            with self.assertRaises(ValueError):
                StoryClusterCfg(centroid_min=bad)


if __name__ == '__main__':
    unittest.main()
