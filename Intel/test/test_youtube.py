"""WP1.3 YouTube collector: feed polling, transcripts, yt-dlp fallback, items."""
import unittest
from datetime import datetime
from pathlib import Path

from youtube_transcript_api import IpBlocked

from _intel_testdb import IntelDbTestCase
from intel.config import DEFAULTS, save_overrides
from intel.contracts import Item, Source, YoutubeStatus, YoutubeVideo
from intel.ingest.youtube import (parse_channel_feed, parse_json3, pick_subtitle_track,
                                  poll_channels, resolve_languages, short_error)
from intel.store import find, upsert

FIXTURES = Path(__file__).resolve().parent / 'fixtures' / 'wp1.3'
CHANNEL = 'UCsynthChannel0000000001'
NOW = datetime(2026, 12, 13, 17, 0)
CFG = DEFAULTS.youtube
ZH = CFG.language_sets['zh']
EN = CFG.language_sets['en']


def fixture(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


def track(lang: str) -> list[dict]:
    return [{'ext': ext, 'url': f'https://subs.example/{lang}/{ext}', 'name': lang}
            for ext in ('srv1', 'json3', 'vtt')]


class YoutubeConfigTest(IntelDbTestCase):
    def test_config_defaults_and_bad_default_set(self):
        cfg = DEFAULTS.youtube
        self.assertEqual(cfg.transcripts_per_round, 5)
        self.assertIn('{channel_id}', cfg.feed_url)
        self.assertIn('{video_id}', cfg.watch_url)
        self.assertIn(cfg.default_language_set, cfg.language_sets)
        with self.assertRaises(ValueError):
            save_overrides(self.db, {'youtube': {'default_language_set': 'xx'}})


class HelpersTest(unittest.TestCase):
    def test_parse_channel_feed_fields(self):
        videos = parse_channel_feed(fixture('channel_feed.xml'), CHANNEL, NOW)
        self.assertEqual([v.video_id for v in videos], ['vidAAAA0001', 'vidAAAA0002'])
        first, second = videos
        self.assertEqual(first.channel_id, CHANNEL)
        self.assertEqual(first.title, 'Chip stocks rally on export news')
        self.assertEqual(first.description, 'Semiconductor names moved higher.\n00:00 Intro')
        self.assertEqual(first.url, 'https://www.youtube.com/watch?v=vidAAAA0001')
        self.assertEqual(first.published_at, datetime(2026, 12, 13, 16, 30, 58))
        self.assertEqual(first.status, YoutubeStatus.PENDING)
        self.assertEqual(second.published_at, datetime(2026, 12, 12, 13, 0))   # -05:00 -> UTC
        self.assertEqual(second.description, '')

    def test_parse_garbage_raises(self):
        with self.assertRaises(ValueError):
            parse_channel_feed(b'<html>nope', CHANNEL, NOW)

    def test_resolve_languages(self):
        self.assertEqual(resolve_languages([], CFG), ZH)
        self.assertEqual(resolve_languages(['en'], CFG), EN)
        self.assertEqual(resolve_languages(['ja', 'en', 'en-US'], CFG), ['ja', *EN])

    def test_pick_track_order(self):
        info = {'subtitles': {'zh-TW': track('zh-TW')},
                'automatic_captions': {'zh-Hans-orig': track('zh-Hans-orig'),
                                       'zh-Hans': track('zh-Hans'), 'en': track('en')}}
        self.assertEqual(pick_subtitle_track(info, ZH),
                         ('https://subs.example/zh-TW/json3', 'zh-TW', False))
        info['subtitles'] = {}
        self.assertEqual(pick_subtitle_track(info, ZH),
                         ('https://subs.example/zh-Hans-orig/json3', 'zh-Hans', True))
        del info['automatic_captions']['zh-Hans-orig']
        self.assertEqual(pick_subtitle_track(info, ZH),
                         ('https://subs.example/zh-Hans/json3', 'zh-Hans', True))
        self.assertIsNone(pick_subtitle_track(info, ['ja']))
        self.assertIsNone(pick_subtitle_track({}, ZH))
        no_json3 = {'automatic_captions': {'ja': [{'ext': 'vtt', 'url': 'u'}]}}
        self.assertIsNone(pick_subtitle_track(no_json3, ['ja']))

    def test_parse_json3(self):
        self.assertEqual(parse_json3(fixture('subs.json3')),
                         'Chip stocks rallied\non export news')

    def test_short_error(self):
        msg = short_error(IpBlocked('vidAAAA0001'), 120)
        self.assertTrue(msg.startswith('IpBlocked: '), msg)
        self.assertLessEqual(len(msg), 120)
        self.assertNotIn('\n', msg)



def make_source(db, channel_id: str = CHANNEL, *, enabled: bool = True,
                languages: list[str] | None = None) -> Source:
    source = Source(key=f'yt:{channel_id}', kind='youtube', name=f'Channel {channel_id[-4:]}',
                    enabled=enabled, languages=languages or [], added_at=NOW)
    upsert(db, source)
    return source


class PollTest(IntelDbTestCase):
    def test_poll_records_each_video_once(self):
        source = make_source(self.db)
        urls = []

        def fetch(url):
            urls.append(url)
            return fixture('channel_feed.xml')

        for _ in range(2):
            result = poll_channels(self.db, CFG, [source], fetch, NOW)
            self.assertTrue(result.ok, result.errors)
        self.assertEqual(urls, [CFG.feed_url.format(channel_id=CHANNEL)] * 2)
        videos = find(self.db, YoutubeVideo, {})
        self.assertEqual(sorted(v.video_id for v in videos), ['vidAAAA0001', 'vidAAAA0002'])
        self.assertTrue(all(v.status == YoutubeStatus.PENDING for v in videos))
        self.assertEqual(find(self.db, Item, {}), [])

    def test_poll_failing_channel_does_not_stop_others(self):
        broken = make_source(self.db, 'UCsynthChannel0000000009')
        good = make_source(self.db)

        def fetch(url):
            if broken.key[3:] in url:
                raise ConnectionError('feed down')
            return fixture('channel_feed.xml')

        result = poll_channels(self.db, CFG, [broken, good], fetch, NOW)
        self.assertFalse(result.ok)
        self.assertEqual(len(result.errors), 1)
        self.assertIn(broken.key, result.errors[0])
        self.assertEqual(len(find(self.db, YoutubeVideo, {})), 2)


if __name__ == '__main__':
    unittest.main()
