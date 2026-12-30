from __future__ import annotations

import io
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import numpy as np
import requests
from celery.exceptions import SoftTimeLimitExceeded
from pymongo.errors import DocumentTooLarge
from youtube_transcript_api import (IpBlocked, NoTranscriptFound, RequestBlocked, TranscriptsDisabled, VideoUnplayable,
                                    YouTubeRequestFailed)
from yt_dlp.networking.common import Response
from yt_dlp.networking.exceptions import HTTPError, TransportError
from yt_dlp.utils import DownloadError, ExtractorError

from intel import sources
from intel.config import DEFAULTS
from intel.contracts import Item, YoutubeStatus, YoutubeVideo
from intel.ingest import youtube
from intel.ingest.youtube import (CHANNEL_UNREAD_NOTE, GIVE_UP_HOURS, GIVE_UP_REFUSED_DAYS, LANGUAGE_SETS,
                                  MAX_EPISODE_ATTEMPTS, MAX_LISTEN_ATTEMPTS, TRANSCRIPT_FAILED_NOTE,
                                  TRANSCRIPTS_BLOCKED_NOTE, TRANSCRIPTS_PER_ROUND, SubtitlesBlocked, SubtitlesNotFound,
                                  Transcript, YoutubeUnavailable, pick_subtitle_track, resolve_languages,
                                  run_youtube_round, ytdlp_subtitles)
from intel.originals import Original, Reading
from intel.store import find, get, insert_new

from _intel_testdb import IntelDbTestCase

FIXTURES = Path(__file__).resolve().parent / 'fixtures' / 'wp1.3'
CHANNEL = 'UCsynthChannel0000000001'
NOW = datetime(2026, 12, 13, 17, 0)
ZH = LANGUAGE_SETS['zh']
WITHOUT_SPEECH = DEFAULTS.model_copy(update={'speech': DEFAULTS.speech.model_copy(update={'enabled': False})})
NOTHING_FOUND = NoTranscriptFound('vid', ['zh'], 'none')


def fixture(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


def track(language: str) -> list[dict]:
    return [{'ext': ext, 'url': f'https://subs.example/{language}/{ext}'} for ext in ('srv1', 'json3', 'vtt')]


def answering(answer):
    return mock.Mock(side_effect=answer if isinstance(answer, BaseException) else None, return_value=answer)


def transcript_api(answer):
    """An answer of ``(text, language, generated)`` or an exception."""
    api = mock.Mock()
    if isinstance(answer, BaseException):
        api.list.side_effect = answer
    else:
        text, language, generated = answer
        api.list.return_value.find_transcript.return_value.fetch.return_value = SimpleNamespace(
            snippets=[SimpleNamespace(text=line) for line in text.split('\n')], language_code=language,
            is_generated=generated)
    return api


def request_failed(status: int) -> YouTubeRequestFailed:
    return YouTubeRequestFailed('x', requests.HTTPError(f'{status} Error: for url: https://www.youtube.com/watch?v=x'))


def add_video(db, video_id: str, hours: float = 1, **fields) -> None:
    insert_new(db, [YoutubeVideo(**{
        'video_id': video_id, 'channel_id': CHANNEL, 'title': f'title {video_id}', 'description': f'about {video_id}',
        'url': f'https://www.youtube.com/watch?v={video_id}', 'published_at': NOW - timedelta(hours=hours), **fields})])


BROKEN = b'<html>nope'


class YoutubeTestCase(IntelDbTestCase):
    def setUp(self):
        super().setUp()
        sources.add_source(self.db, 'youtube', CHANNEL, name='美股频道')

    def video(self, video_id: str) -> YoutubeVideo:
        return get(self.db, YoutubeVideo, video_id=video_id)

    def items(self) -> dict[str, Item]:
        return {i.item_id: i for i in find(self.db, Item, {})}

    def round(self, answer=('字幕', 'zh-Hans', False), fallback=SubtitlesNotFound('none'), hours=0.0,
              feed=fixture('empty_feed.xml'), settings=DEFAULTS):
        self.api, self.ytdlp, self.feed = transcript_api(answer), answering(fallback), answering(feed)
        return run_youtube_round(self.db, settings, self.feed, self.api, self.ytdlp,
                                 lambda: NOW + timedelta(hours=hours))


class ChannelTest(YoutubeTestCase):
    def poll(self, hours, *bodies):
        for n in range(1, len(bodies)):
            sources.add_source(self.db, 'youtube', f'UCsynthChannel000000001{n}')
        result = run_youtube_round(self.db, DEFAULTS, mock.Mock(side_effect=bodies), transcript_api(NOTHING_FOUND),
                                   answering(SubtitlesNotFound('none')), lambda: NOW + timedelta(hours=hours))
        return result.ok, len(result.errors), result.skipped

    def test_each_video_of_a_channel_is_recorded_once(self):
        for _ in range(2):
            self.assertTrue(self.round(NOTHING_FOUND, feed=fixture('channel_feed.xml')).ok)
        self.feed.assert_called_once_with(f'https://www.youtube.com/feeds/videos.xml?channel_id={CHANNEL}')
        self.assertEqual({v.video_id for v in find(self.db, YoutubeVideo, {})}, {'vidAAAA0001', 'vidAAAA0002'})
        video, (kept, _) = self.video('vidAAAA0001'), find(self.db, Original, {}, sort=[('item_id', 1)])
        self.assertEqual((kept.item_id, kept.part, kept.title, kept.url, kept.published_at, kept.fetched_at),
                         ('yt:vidAAAA0001', 'entry', video.title, video.url, video.published_at, NOW))
        self.assertEqual([r.source_key for r in find(self.db, Reading, {})], [f'yt:{CHANNEL}'])

    def test_a_channel_that_fails_does_not_stop_the_others(self):
        self.assertEqual(self.poll(0, BROKEN, fixture('channel_feed.xml')), (True, 0, [CHANNEL_UNREAD_NOTE]))
        self.assertEqual(len(find(self.db, YoutubeVideo, {})), 2)
        self.assertEqual(self.poll(0, BROKEN, BROKEN), (False, 2, []))

    def test_a_channel_is_told_once_its_list_was_unreadable_for_twelve_hours(self):
        good = fixture('channel_feed.xml')
        self.assertEqual(self.poll(0, good, good), (True, 0, []))
        self.assertEqual(self.poll(11.9, BROKEN, good), (True, 0, []))
        self.assertEqual(self.poll(12, BROKEN, good), (True, 0, [CHANNEL_UNREAD_NOTE]))

    def test_a_short_failure_after_days_of_readings_is_not_told(self):
        good = fixture('channel_feed.xml')
        for half_hours in range(27):
            self.poll(half_hours / 2, good, good)
        self.assertEqual(self.poll(13.5, BROKEN, good), (True, 0, []))

    def test_a_short_failure_does_not_hide_a_long_one(self):
        good = fixture('channel_feed.xml')
        self.poll(0, good, BROKEN, good)
        self.assertEqual(self.poll(1, good, BROKEN, BROKEN)[2], [CHANNEL_UNREAD_NOTE])
        self.assertEqual(self.poll(2, BROKEN, good, BROKEN)[2], [])


class TranscriptTest(YoutubeTestCase):
    def test_a_transcript_is_stored_and_becomes_the_item(self):
        add_video(self.db, 'vidA')
        self.assertEqual([self.round(('一\n \n二', 'zh-Hans', False)).saved, self.round().saved], [1, 0])
        got, item = self.video('vidA'), self.items()['yt:vidA']
        self.assertEqual((got.status, got.transcript, got.transcript_lang, got.transcript_generated, got.attempts),
                         (YoutubeStatus.TRANSCRIBED, '一\n二', 'zh-Hans', False, 1))
        self.assertEqual((item.kind, item.source_key, item.author, item.title, item.text, item.lang, item.published_at),
                         ('video', f'yt:{CHANNEL}', '美股频道', 'title vidA', '一\n二', 'zh', got.published_at))
        kept, = find(self.db, Original, {})
        self.assertEqual((kept.item_id, kept.part, kept.source_key, kept.text, kept.lang, kept.fetched_at, kept.raw),
                         ('yt:vidA', 'transcript', f'yt:{CHANNEL}', '一\n二', 'zh-Hans', item.fetched_at,
                          {'generated': False}))

    def test_ytdlp_is_asked_where_the_api_has_nothing(self):
        for n, answer in enumerate((NOTHING_FOUND, TranscriptsDisabled('x'), ('  \n ', 'en', True))):
            add_video(self.db, f'v{n}')
            self.assertEqual(self.round(answer, Transcript('auto', 'en', True)).saved, 1)
            self.ytdlp.assert_called_once_with(f'v{n}', ZH)
            self.assertEqual((self.video(f'v{n}').transcript, self.video(f'v{n}').transcript_generated), ('auto', True))

    def test_a_video_without_subtitles_is_given_up_after_a_day(self):
        add_video(self.db, 'new', 0)
        add_video(self.db, 'old', 29)
        saved = [self.round(NOTHING_FOUND, hours=h, settings=WITHOUT_SPEECH).saved for h in (1, 2, GIVE_UP_HOURS, 26)]
        self.assertEqual(saved, [0, 0, 2, 0])
        got = self.video('new')
        self.assertEqual((got.status, got.attempts), (YoutubeStatus.NO_TRANSCRIPT, 3))
        self.assertRegex(got.last_error, '^SubtitlesNotFound: NoTranscriptFound: .*yt-dlp: SubtitlesNotFound')
        self.assertEqual((self.items()['yt:new'].text, self.items()['yt:new'].lang), ('about new', ''))

    def asked(self, answer, hours, **given) -> list[float]:
        def asks(hour: float) -> bool:
            self.round(answer, hours=hour, **given)
            return self.api.list.called
        return [hour for hour in hours if asks(hour)]

    def test_a_video_is_asked_for_three_times_before_it_is_heard(self):
        for minutes in range(0, 30, 5):
            with self.subTest(minutes):
                self.db.intel_youtube.delete_many({})
                add_video(self.db, 'new', -minutes / 60)
                asked = self.asked(NOTHING_FOUND, np.arange(0, 6, 0.5))
                self.assertEqual((len(asked), self.video('new').status), (3, YoutubeStatus.TO_LISTEN))
                self.assertLessEqual(asked[-1] - minutes / 60, 3.5)

    def test_a_block_or_an_outage_stops_the_round_and_costs_no_attempt(self):
        for refused, answer, fallback in (
                (True, IpBlocked('x'), None), (True, RequestBlocked('x'), None),
                (True, NOTHING_FOUND, SubtitlesBlocked('not a bot')), (False, request_failed(503), None),
                (False, requests.ConnectionError('down'), None), (False, requests.Timeout('slow'), None),
                (False, NOTHING_FOUND, YoutubeUnavailable('503'))):
            with self.subTest(answer=answer, fallback=fallback):
                self.db.intel_state.delete_many({})
                self.db.intel_youtube.delete_many({})
                add_video(self.db, 'a', 30)
                add_video(self.db, 'b', 31)
                asked = self.asked(answer, (0, 0.5, 1.5, 2), fallback=fallback)
                self.assertEqual(asked, [0, 2] if refused else [0, 0.5, 1.5, 2])
                self.api.list.assert_called_once()
                self.assertEqual([self.video(v).attempts for v in 'ab'], [0, 0])

    def test_a_video_that_is_always_refused_lets_the_others_pass(self):
        for number in range(3):
            add_video(self.db, f'video {number}', 30 + number)
        for hour in range(0, 6, 2):
            self.round(IpBlocked('x'), hours=hour)
            self.api.list.assert_called_once_with(f'video {hour // 2}')

    def test_a_video_refused_for_a_week_is_given_up(self):
        week = 24 * GIVE_UP_REFUSED_DAYS
        add_video(self.db, 'a', 5 * week)
        self.assertEqual([self.round(IpBlocked('x'), hours=hour).saved for hour in (0, week - 3, week)], [0, 0, 1])
        video = self.video('a')
        self.assertEqual((video.status, video.attempts, video.last_error[:9]),
                         (YoutubeStatus.NO_TRANSCRIPT, 0, 'IpBlocked'))

    def test_a_video_answered_in_between_was_not_refused_for_a_week(self):
        week = 24 * GIVE_UP_REFUSED_DAYS
        add_video(self.db, 'a', 1)
        for hour, answer in ((0, IpBlocked('x')), (4, NOTHING_FOUND), (week, IpBlocked('x'))):
            self.round(answer, hours=hour, settings=WITHOUT_SPEECH)
        self.assertEqual(self.video('a').status, YoutubeStatus.PENDING)

    def test_a_round_asks_for_a_few_videos_only(self):
        for n in range(TRANSCRIPTS_PER_ROUND + 2):
            add_video(self.db, f'v{n}', 30)
        self.assertEqual(self.round().saved, TRANSCRIPTS_PER_ROUND)

    def test_a_failure_is_told_once_it_has_lasted_for_three_hours(self):
        def told(answers: dict) -> list[float]:
            self.db.intel_state.delete_many({})
            self.db.intel_youtube.delete_many({})
            add_video(self.db, 'a', 30)
            add_video(self.db, 'b', 30, last_attempt_at=NOW)
            return [hour for hour, answer in answers.items()
                    if self.round(answer, hours=hour, settings=WITHOUT_SPEECH).skipped == [TRANSCRIPTS_BLOCKED_NOTE]]
        blocked, down = IpBlocked('x'), requests.ConnectionError('down')
        self.assertEqual(told({hour: blocked for hour in np.arange(0, 7, 0.5)}), [4, 6])
        self.assertEqual(told({hour: down for hour in np.arange(0, 4, 0.5)}), [3, 3.5])
        for answer in (NOTHING_FOUND, ValueError('parse')):
            self.assertEqual(told({0: blocked, 2: answer, 4: blocked, 6: blocked, 8: blocked}), [8])
        self.assertEqual(told({0: blocked, 20: blocked, 22: blocked, 24: blocked}), [24])
        self.assertEqual(told({0: blocked, 3.4: blocked}), [3.4])
        self.assertEqual(told({0: blocked, 4: blocked, 6.5: blocked}), [])

    def test_an_answer_in_the_same_round_ends_the_row_too(self):
        for video_id in 'ab':
            add_video(self.db, video_id, 30)
        blocked, answered = IpBlocked('x'), transcript_api(('字幕', 'zh-Hans', False)).list.return_value
        for hour, answers in ((0, [blocked]), (3, [answered, blocked]), (6, [blocked])):
            api = mock.Mock(**{'list.side_effect': answers})
            result = run_youtube_round(self.db, DEFAULTS, answering(fixture('empty_feed.xml')), api, None,
                                       lambda: NOW + timedelta(hours=hour))  # pylint: disable=cell-var-from-loop
            self.assertEqual((api.list.call_count, result.skipped),
                             (len(answers), [TRANSCRIPTS_BLOCKED_NOTE] if hour == 6 else []))

    def test_a_video_with_a_podcast_is_heard_while_youtube_refuses(self):
        add_video(self.db, 'early', 1)
        add_video(self.db, 'late', 3)
        self.round(IpBlocked('x'))
        self.round(hours=0.5)
        self.assertEqual(self.video('late').status, YoutubeStatus.PENDING)
        sources.add_source(self.db, 'youtube', CHANNEL, podcast_url='https://pod.example/rss')
        for number in range(TRANSCRIPTS_PER_ROUND):
            add_video(self.db, f'elsewhere {number}', 5, channel_id='UCsynthChannel0000000002')
        sources.add_source(self.db, 'youtube', 'UCsynthChannel0000000002')
        self.round(hours=0.5, settings=WITHOUT_SPEECH)
        self.assertEqual(self.video('late').status, YoutubeStatus.PENDING)
        self.round(hours=0.5)
        self.assertEqual({v.video_id for v in find(self.db, YoutubeVideo, {'status': 'to_listen'})}, {'late'})
        for number in range(TRANSCRIPTS_PER_ROUND):
            add_video(self.db, f'heard in vain {number}', 4, listen_attempts=MAX_LISTEN_ATTEMPTS)
        add_video(self.db, 'later', 5)
        add_video(self.db, 'not in the podcast', 5, episode_attempts=MAX_EPISODE_ATTEMPTS)
        self.round(hours=1)
        self.assertEqual({v.video_id for v in find(self.db, YoutubeVideo, {'status': 'to_listen'})}, {'late', 'later'})

    def test_a_refused_request_costs_an_attempt_and_an_unplayable_video_waits_for_days(self):
        add_video(self.db, 'refused')
        self.round(request_failed(403))
        self.assertEqual(self.video('refused').attempts, 1)
        self.db.intel_youtube.delete_many({})
        add_video(self.db, 'old', 24 * GIVE_UP_REFUSED_DAYS)
        add_video(self.db, 'new', 24 * GIVE_UP_REFUSED_DAYS - 1)
        self.assertEqual(self.round(VideoUnplayable('x', 'Private video', [])).saved, 1)
        self.assertEqual([self.video(v).status for v in ('old', 'new')],
                         [YoutubeStatus.NO_TRANSCRIPT, YoutubeStatus.PENDING])

    def test_a_video_that_cannot_be_stored_does_not_stop_the_round(self):
        add_video(self.db, 'a', 1)
        add_video(self.db, 'b', 2)
        with mock.patch.object(youtube, 'save_items', side_effect=[DocumentTooLarge('too large'), 1]):
            self.assertEqual(self.round().skipped, [TRANSCRIPT_FAILED_NOTE])
        self.assertIn('DocumentTooLarge', self.video('a').last_error)
        self.assertEqual([self.video(v).status for v in 'ab'], [YoutubeStatus.PENDING, YoutubeStatus.TRANSCRIBED])

    def test_the_time_limit_ends_the_round(self):
        add_video(self.db, 'a')
        for given in ({'feed': SoftTimeLimitExceeded()}, {'answer': SoftTimeLimitExceeded()}):
            with self.assertRaises(SoftTimeLimitExceeded):
                self.round(**given)


class SubtitleTest(unittest.TestCase):
    def ytdlp(self, info, body=b'') -> Transcript:
        with mock.patch('yt_dlp.YoutubeDL') as youtube_dl:
            self.options, self.ydl = youtube_dl, youtube_dl.return_value.__enter__.return_value
            youtube_dl.return_value.__exit__.return_value = False
            self.ydl.extract_info = answering(info)
            self.ydl.urlopen = answering(body) if isinstance(body, BaseException) else answering(io.BytesIO(body))
            return ytdlp_subtitles('vidA', ZH)

    def test_only_the_subtitles_are_downloaded(self):
        got = self.ytdlp({'automatic_captions': {'zh-Hans-orig': track('zh-Hans-orig')}}, fixture('subs.json3'))
        self.assertEqual(got, Transcript('Chip stocks rallied\non export news', 'zh-Hans', True))
        self.assertTrue(self.options.call_args.args[0]['skip_download'])
        self.ydl.extract_info.assert_called_once_with('https://www.youtube.com/watch?v=vidA', download=False,
                                                      process=False)
        self.ydl.urlopen.assert_called_once_with('https://subs.example/zh-Hans-orig/json3')

    def test_which_track_is_picked(self):
        manual, auto = {'zh-TW': track('zh-TW')}, {name: track(name) for name in ('zh-Hans-orig', 'zh-Hans', 'en')}
        for info, languages, picked in (
                ({'subtitles': manual, 'automatic_captions': auto}, ZH, ('zh-TW', 'zh-TW', False)),
                ({'automatic_captions': auto}, ZH, ('zh-Hans-orig', 'zh-Hans', True)),
                ({'automatic_captions': {'zh-Hans': track('zh-Hans')}}, ZH, ('zh-Hans', 'zh-Hans', True)),
                ({'automatic_captions': auto}, ['ja'], None), ({}, ZH, None),
                ({'subtitles': {'ja': [{'ext': 'vtt', 'url': 'u'}]}}, ['ja'], None)):
            self.assertEqual(pick_subtitle_track(info, languages),
                             picked and (f'https://subs.example/{picked[0]}/json3', *picked[1:]))
        for given, languages in (([], ZH), (['en'], LANGUAGE_SETS['en']),
                                 (['ja', 'en', 'en-US'], ['ja', *LANGUAGE_SETS['en']])):
            self.assertEqual(resolve_languages(given), languages)

    def test_what_a_failure_means(self):
        def http(status: int) -> HTTPError:
            return HTTPError(Response(io.BytesIO(b''), 'https://www.youtube.com/x', {}, status=status))

        def wrapped(cause: Exception) -> DownloadError:
            inner = ExtractorError('Unable to download webpage', cause=cause)
            return DownloadError(f'ERROR: {inner}', (type(inner), inner, None))

        found = {'automatic_captions': {'zh': track('zh')}}
        for info, body, error in (
                ({}, b'', SubtitlesNotFound), (found, b'{"events": []}', SubtitlesNotFound),
                (DownloadError('Video unavailable'), b'', SubtitlesNotFound),
                (wrapped(http(403)), b'', SubtitlesNotFound),
                (DownloadError('Sign in to confirm you’re not a bot'), b'', SubtitlesBlocked),
                (found, DownloadError('HTTP Error 429: Too Many Requests'), SubtitlesBlocked),
                (TransportError('timed out'), b'', YoutubeUnavailable), (wrapped(http(500)), b'', YoutubeUnavailable),
                (wrapped(TransportError('timed out')), b'', YoutubeUnavailable),
                (found, http(503), YoutubeUnavailable)):
            with self.subTest(info=info, body=body), self.assertRaises(error):
                self.ytdlp(info, body)

    def test_every_request_has_a_timeout(self):
        session = youtube._TimeoutSession(20)
        with mock.patch.object(requests.Session, 'request') as request:
            session.get('https://www.youtube.com/watch?v=vidA')
            session.post('https://www.youtube.com/x', json={}, timeout=3)
        self.assertEqual([call.kwargs['timeout'] for call in request.call_args_list], [20, 3])


if __name__ == '__main__':
    unittest.main()
