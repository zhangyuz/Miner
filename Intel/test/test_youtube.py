"""WP1.3 YouTube collector: feed polling, transcripts, yt-dlp fallback, items."""
import unittest

from _intel_testdb import IntelDbTestCase
from intel.config import DEFAULTS, save_overrides


class YoutubeConfigTest(IntelDbTestCase):
    def test_config_defaults_and_bad_default_set(self):
        cfg = DEFAULTS.youtube
        self.assertEqual(cfg.transcripts_per_round, 5)
        self.assertIn('{channel_id}', cfg.feed_url)
        self.assertIn('{video_id}', cfg.watch_url)
        self.assertIn(cfg.default_language_set, cfg.language_sets)
        with self.assertRaises(ValueError):
            save_overrides(self.db, {'youtube': {'default_language_set': 'xx'}})


if __name__ == '__main__':
    unittest.main()
