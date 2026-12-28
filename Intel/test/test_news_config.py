import unittest

from intel.config import DEFAULTS, save_overrides

from _intel_testdb import IntelDbTestCase


class NewsDefaultsTest(unittest.TestCase):
    def test_defaults_hold_verified_feeds(self):
        feeds = DEFAULTS.news.default_feeds
        self.assertEqual(len(feeds), 21)
        self.assertNotIn('marketwatch_pulse', feeds)
        self.assertEqual(feeds['bloomberg_markets'].url,
                         'https://www.bloomberg.com/feeds/markets/news.rss')
        for slug, feed in feeds.items():
            self.assertTrue(feed.name and feed.url.startswith('https://'), slug)
            self.assertFalse(feed.flash, slug)


class NewsOverridesTest(IntelDbTestCase):
    def test_bad_pattern_rejected(self):
        with self.assertRaises(ValueError):
            save_overrides(self.db, {'news': {'exclude_title_patterns': ['(']}})

    def test_bad_feed_rejected(self):
        good = {'name': 'n', 'url': 'https://example.com/rss'}
        save_overrides(self.db, {'news': {'default_feeds': {'ok': good}}})
        for feeds in ({'Bad Slug': good},
                      {'ok': good | {'url': 'ftp://example.com/rss'}},
                      {'ok': {'name': 'n'}},
                      {'ok': good | {'fetch_minutes': 0}},
                      {'ok': good | {'fetch_minutes': 1441}},
                      {'ok': good | {'stale_hours': 0}}):
            with self.subTest(feeds=feeds), self.assertRaises(ValueError):
                save_overrides(self.db, {'news': {'default_feeds': feeds}})


if __name__ == '__main__':
    unittest.main()
