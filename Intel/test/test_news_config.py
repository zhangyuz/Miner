"""NewsCfg: the verified default feeds and validated overrides."""
import unittest

from intel.config import DEFAULTS, load_settings, save_overrides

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
            self.assertFalse(feed.flash, slug)          # the user marks 快讯源 (spec J7)

    def test_official_feeds_have_a_longer_stale_limit_than_the_press(self):
        feeds, usual = DEFAULTS.news.default_feeds, DEFAULTS.news.stale_feed_hours
        official = {'fed_press', 'fed_speeches', 'bea', 'whitehouse_actions', 'ustr', 'sec_press', 'fda_press',
                    'nasdaq_halts'}
        self.assertEqual({slug for slug, feed in feeds.items() if (feed.stale_hours or usual) > usual}, official)

    def test_google_news_is_asked_less_often(self):
        google = [f for f in DEFAULTS.news.default_feeds.values() if 'news.google.com' in f.url]
        self.assertEqual([f.fetch_minutes for f in google], [15, 15])

    def test_reuters_markets_query_excludes_quote_pages(self):
        url = DEFAULTS.news.default_feeds['reuters_markets'].url
        self.assertIn('-%22Stock+Price%22+-%22Stock+Analysis%22', url)
        self.assertIn('when:3d', url)
        self.assertFalse(DEFAULTS.news.rss_flash_default)


class NewsOverridesTest(IntelDbTestCase):
    def test_override_applies(self):
        save_overrides(self.db, {'news': {'timeout_s': 5}})
        self.assertEqual(load_settings(self.db).news.timeout_s, 5)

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
