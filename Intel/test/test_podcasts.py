from __future__ import annotations

import tempfile
import unittest
from datetime import datetime, timedelta
from email.utils import format_datetime
from pathlib import Path
from unittest import mock
from xml.sax.saxutils import escape

import requests
from celery.exceptions import SoftTimeLimitExceeded
from urllib3.exceptions import HTTPError

from intel.contracts import Source, YoutubeVideo
from intel.ingest import _public_web as web
from intel.ingest import podcasts
from intel.ingest._downloads import Refused
from intel.ingest.podcasts import episode_audio, episode_url
from intel.ingest.youtube import MAX_LISTEN_MINUTES
from intel.store import find, insert_new

from _intel_testdb import IntelDbTestCase
from test_pages import Site, SiteTestCase

NOW = datetime(2026, 12, 29, 0, 35)
TITLE = '美股 华尔街神秘资金押注1月22日前有黑天鹅事件，127倍暴利引爆金融危机？#spy'
OTHER = '5万个AI瞒着人类干活！马斯克发出警告，华尔街却疯狂买入！2万亿Anthropic到底值不值'
FEED = 'https://pod.example/rss'


def video(title=TITLE) -> YoutubeVideo:
    return YoutubeVideo(video_id='vid', channel_id='UC', title=title, url='https://x.example', published_at=NOW)


def episode(title=TITLE, hours=0.3, length='00:20:38', url='https://pod.example/a.mp3') -> str:
    return (f'<item><title>{escape(title)}</title><pubDate>{format_datetime(NOW + timedelta(hours=hours))}</pubDate>'
            f'<itunes:duration>{length}</itunes:duration>'
            + (f'<enclosure url="{escape(url)}" type="audio/mpeg" length="1"/>' if url else '') + '</item>')


def feed(*episodes: str) -> bytes:
    return ('<rss version="2.0" xmlns:itunes="http://www.itunes.com/dtds/podcast-1.0.dtd"><channel><title>p</title>'
            + ''.join(episodes) + '</channel></rss>').encode()


class EpisodeTest(unittest.TestCase):
    def found(self, *episodes, title=TITLE, others=()) -> str | None:
        return episode_url(video(title), list(others), feed(*episodes))

    def test_the_episode_with_a_like_title_is_found(self):
        self.assertEqual(self.found(episode(OTHER, url='https://pod.example/b.mp3'), episode()),
                         'https://pod.example/a.mp3')
        for of_video, of_episode in (
                ('美股今天为何暴跌？一场市场融资暴雷！#spy #qqq #spx', '今天美股为何暴跌？只因一级市场融资暴雷！'),
                ('美股暴力反弹！315亿美元潜在买盘，标普发出二次见底信号，2027年大反转要来了？#spy',
                 '美股暴力反弹！高盛模型揭示315亿美元潜在买盘，StockWe发出二次探底信号，2027年大反转要来了？'),
                ('E265｜AI十倍速的一周', 'e265 | AI 十倍速的一周')):
            with self.subTest(of_video):
                self.assertIsNotNone(self.found(episode(of_episode), title=of_video))

    def test_an_unusual_length_does_not_lose_the_feed(self):
        for length in ('20:38.5', '20 min', '', '1238'):
            with self.subTest(length):
                self.assertIsNotNone(self.found(episode(OTHER, length='?'), episode(length=length)))

    def test_an_episode_belongs_to_the_video_most_like_it(self):
        for first, second in (('英伟达危机深度分析（上）', '英伟达危机深度分析（下）'),
                              ('AI 泡沫（一）', 'AI 泡沫（二）'), ('美股收盘复盘 12月28日', '美股收盘复盘 12月29日')):
            one, two = episode(first, url='https://pod.example/1'), episode(second, 24, url='https://pod.example/2')
            with self.subTest(first):
                self.assertEqual(self.found(two, one, title=first, others=[second]), 'https://pod.example/1')
                self.assertEqual(self.found(two, one, title=second, others=[first]), 'https://pod.example/2')
                self.assertIsNone(self.found(one, title=second, others=[first, OTHER]))
        self.assertIsNone(self.found(episode('每日复盘'), title='每日复盘', others=['每日复盘 #spy']))

    def test_what_is_no_episode_of_a_video(self):
        for name, given in (('another title', episode(OTHER)), ('nothing published', ''),
                            ('the part of the day before', episode(hours=-23)), ('weeks later', episode(hours=49)),
                            ('no audio', episode(url='')), ('too long', episode(length='2:00:01')),
                            ('too long in seconds', episode(length=str(MAX_LISTEN_MINUTES * 60 + 1)))):
            with self.subTest(name):
                self.assertIsNone(self.found(given))
        for name, given in (('an hour before', episode(hours=-1)), ('a day later', episode(hours=25)),
                            ('two hours', episode(length='2:00:00')), ('minutes', episode(length='55:38')),
                            ('no length', episode(length=''))):
            with self.subTest(name):
                self.assertIsNotNone(self.found(given))
        self.assertIsNone(self.found(episode('#qqq'), title='#spy'))


class EpisodeAudioTest(SiteTestCase, IntelDbTestCase):
    def setUp(self):
        super().setUp()
        self.start_site()
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.folder = Path(work.name)

    def audio(self, podcast_url=FEED, answer=None, path='/a.mp3') -> bytes | None:
        source = Source(key='yt:UC', kind='youtube', name='频道', podcast_url=podcast_url, added_at=NOW)
        answer = feed(episode(url=self.site + path)) if answer is None else answer
        self.fetch = mock.Mock(side_effect=[answer])
        got = episode_audio(self.db, video(), source, self.folder, self.fetch)
        return got and got.read_bytes()

    def test_the_episode_is_written_to_the_folder(self):
        self.serve('/a.mp3', status=302, Location='/moved.mp3')
        self.serve('/moved.mp3', b'sound' * 50_000)
        insert_new(self.db, [video()])
        self.assertEqual(self.audio(), b'sound' * 50_000)
        self.assertEqual(self.fetch.call_args.args[0], FEED)
        self.assertEqual(find(self.db, YoutubeVideo, {})[0].episode_attempts, 1)

    def test_a_channel_without_a_podcast_or_an_episode_has_no_audio(self):
        self.assertIsNone(self.audio(podcast_url=''))
        self.fetch.assert_not_called()
        insert_new(self.db, [video()])
        self.assertIsNone(self.audio(answer=feed(episode(OTHER))))
        self.assertEqual((self.paths(), find(self.db, YoutubeVideo, {})[0].episode_attempts), ([], 0))

    def test_other_videos_of_the_channel_near_it_are_compared(self):
        self.serve('/a.mp3', b'sound')
        for hours, channel, heard in ((-53, 'UC', False), (53, 'UC', False), (-55, 'UC', True), (0, 'UC2', True)):
            with self.subTest(hours, channel=channel):
                self.db.intel_youtube.delete_many({})
                insert_new(self.db, [video(), video().model_copy(update={
                    'video_id': 'twin', 'channel_id': channel, 'published_at': NOW + timedelta(hours=hours)})])
                self.assertEqual(self.audio() is not None, heard)

    def test_a_podcast_that_fails_leaves_nothing_behind(self):
        self.serve('/large', b'x' * 2000)
        self.serve('/cut', b'x' * 2000, **{'Content-Length': '3000'})
        with mock.patch.object(podcasts, 'MAX_EPISODE_BYTES', 1999):
            self.assertIsNone(self.audio(path='/large'))
        self.assertIsNone(self.audio(path='/cut'))
        self.assertIsNone(self.audio(path='/missing'))
        self.assertIsNone(self.audio(answer=requests.ConnectionError('down')))
        self.assertEqual(list(self.folder.iterdir()), [])
        with self.assertRaises(SoftTimeLimitExceeded):
            self.audio(answer=SoftTimeLimitExceeded())


class SavePublicTest(SiteTestCase, unittest.TestCase):
    def setUp(self):
        self.start_site()
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.path = Path(work.name) / 'audio'

    def test_only_the_public_web_is_asked(self):
        self.public_address.side_effect = Refused('not a public address')
        with self.assertRaisesRegex(Refused, 'public'):
            web.save_public(f'{self.site}/a', self.path, 10, 5)
        with self.assertRaisesRegex(Refused, 'not a web address'):
            web.save_public('file:///etc/hosts', self.path, 10, 5)
        self.assertEqual(self.paths(), [])

    def test_an_answer_that_is_cut_off_or_late_is_an_error(self):
        self.serve('/a', b'x' * 2000, **{'Content-Length': '3000'})
        with self.assertRaises(HTTPError):
            web.save_public(f'{self.site}/a', self.path, 5000, 5)
        with self.assertRaises((requests.Timeout, TimeoutError)):
            web.save_public(f'{self.site}/chunk', self.path, 5000, 0.3)
        self.assertEqual(Site.waited_out, [])


if __name__ == '__main__':
    unittest.main()
