"""NewsCfg: the verified default feeds and validated overrides."""
import unittest

from intel.config import DEFAULTS, load_settings, save_overrides

from _intel_testdb import IntelDbTestCase


class NewsDefaultsTest(unittest.TestCase):
    def test_defaults_hold_nine_verified_feeds(self):
        feeds = DEFAULTS.news.default_feeds
        self.assertEqual(len(feeds), 9)
        self.assertNotIn('marketwatch_pulse', feeds)
        self.assertEqual(feeds['bloomberg_markets'][1],
                         'https://www.bloomberg.com/feeds/markets/news.rss')
        for slug, (name, url) in feeds.items():
            self.assertTrue(name and url.startswith('https://'), slug)


class NewsOverridesTest(IntelDbTestCase):
    def test_override_applies(self):
        save_overrides(self.db, {'news': {'timeout_s': 5}})
        self.assertEqual(load_settings(self.db).news.timeout_s, 5)

    def test_bad_pattern_rejected(self):
        with self.assertRaises(ValueError):
            save_overrides(self.db, {'news': {'exclude_title_patterns': ['(']}})

    def test_bad_feed_rejected(self):
        for feeds in ({'Bad Slug': ['n', 'https://example.com/rss']},
                      {'ok': ['n', 'ftp://example.com/rss']}):
            with self.subTest(feeds=feeds), self.assertRaises(ValueError):
                save_overrides(self.db, {'news': {'default_feeds': feeds}})


if __name__ == '__main__':
    unittest.main()
