"""WP1.3 YouTube collector: feed polling, transcripts, yt-dlp fallback, items."""
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

import io

import requests
from pymongo.errors import DocumentTooLarge
from youtube_transcript_api import (FetchedTranscript, FetchedTranscriptSnippet, IpBlocked,
                                    NoTranscriptFound, RequestBlocked, TranscriptsDisabled,
                                    VideoUnplayable, YouTubeRequestFailed)
from yt_dlp.networking.common import Response
from yt_dlp.networking.exceptions import HTTPError as YdlHTTPError
from yt_dlp.networking.exceptions import TransportError
from yt_dlp.utils import DownloadError, ExtractorError

from _intel_testdb import IntelDbTestCase
from intel.config import DEFAULTS, load_settings, save_overrides
from intel.contracts import Item, Source, YoutubeStatus, YoutubeVideo
from intel.ingest import youtube
from intel.ingest.youtube import (SubtitlesBlocked, SubtitlesNotFound, Transcript,
                                  YoutubeUnavailable,
                                  parse_channel_feed, parse_json3, pick_subtitle_track,
                                  poll_channels, resolve_languages, run_youtube_round,
                                  short_error, transcribe_pending, transcript_client,
                                  ytdlp_subtitles)
from intel.store import find, get, insert_new, save_items, upsert

FIXTURES = Path(__file__).resolve().parent / 'fixtures' / 'wp1.3'
CHANNEL = 'UCsynthChannel0000000001'
NOW = datetime(2026, 12, 13, 17, 0)
CFG = DEFAULTS.youtube
ZH = CFG.language_sets['zh']
EN = CFG.language_sets['en']
NOT_LISTENING = CFG.model_copy(update={'speech': CFG.speech.model_copy(update={'enabled': False})})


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

        with self.assertLogs(youtube.log, level='WARNING') as logs:
            result = poll_channels(self.db, CFG, [broken, good], fetch, NOW)
        self.assertEqual((result.ok, result.errors, result.skipped),
                         (True, [], [youtube.CHANNEL_FAILED_NOTE]))
        self.assertIn(broken.key, '\n'.join(logs.output))
        self.assertEqual(len(find(self.db, YoutubeVideo, {})), 2)

    def test_poll_every_channel_failing_fails(self):
        broken = make_source(self.db, 'UCsynthChannel0000000009')

        def fetch(url):
            raise ConnectionError('feed down')

        with self.assertLogs(youtube.log, level='WARNING'):
            result = poll_channels(self.db, CFG, [broken], fetch, NOW)
        self.assertFalse(result.ok)
        self.assertIn(broken.key, result.errors[0])



class FakeApi:
    """Stands in for YouTubeTranscriptApi: ``list(id).find_transcript(langs).fetch()``.

    ``outcome(video_id)`` returns (text, language_code, is_generated) or raises.
    """

    def __init__(self, outcome=None):
        self.outcome = outcome or (lambda vid: (f'{vid} line1\n{vid} line2', 'zh-Hans', False))
        self.calls: list[tuple[str, list[str]]] = []

    def list(self, video_id):
        api = self

        class _List:
            def find_transcript(self, languages):
                api.calls.append((video_id, list(languages)))
                text, code, generated = api.outcome(video_id)

                class _Transcript:
                    def fetch(self):
                        return FetchedTranscript(
                            snippets=[FetchedTranscriptSnippet(text=t, start=0.0, duration=1.0)
                                      for t in text.split('\n')],
                            video_id=video_id, language=code, language_code=code,
                            is_generated=generated)
                return _Transcript()
        return _List()

    @property
    def video_ids(self):
        return [vid for vid, _ in self.calls]


class FakeYtdlp:
    def __init__(self, outcome=None):
        self.outcome = outcome or (lambda vid: Transcript(f'{vid} auto', 'en', True))
        self.calls: list[tuple[str, list[str]]] = []

    def __call__(self, video_id, languages):
        self.calls.append((video_id, list(languages)))
        return self.outcome(video_id)


def raise_(exc):
    def outcome(_vid):
        raise exc
    return outcome


def no_transcript(vid):
    raise NoTranscriptFound(vid, ['zh-Hans'], 'none')


def request_failed(status: int) -> YouTubeRequestFailed:
    """What youtube-transcript-api raises for an HTTP error status (``raise_for_status``)."""
    reason = {403: 'Forbidden', 503: 'Service Unavailable'}[status]
    kind = 'Server' if status >= 500 else 'Client'
    return YouTubeRequestFailed('x', requests.exceptions.HTTPError(
        f'{status} {kind} Error: {reason} for url: https://www.youtube.com/watch?v=x'))


def ydl_http_error(status: int) -> YdlHTTPError:
    return YdlHTTPError(Response(io.BytesIO(b''), 'https://www.youtube.com/x', {}, status=status))


def seed_video(db, video_id: str, published_at: datetime, channel_id: str = CHANNEL,
               **fields) -> None:
    insert_new(db, [YoutubeVideo(video_id=video_id, channel_id=channel_id,
                                 title=f'title {video_id}', description=f'about {video_id}',
                                 url=f'https://www.youtube.com/watch?v={video_id}',
                                 published_at=published_at, **fields)])


class TranscribeTest(IntelDbTestCase):
    def setUp(self):
        super().setUp()
        self.source = make_source(self.db)

    def video(self, video_id: str) -> YoutubeVideo:
        return get(self.db, YoutubeVideo, video_id=video_id)

    def items(self) -> list[Item]:
        return find(self.db, Item, {}, sort=[('item_id', 1)])

    def run_round(self, api, ytdlp=None, now=NOW, cfg=CFG):
        return transcribe_pending(self.db, cfg, [self.source], api, ytdlp or FakeYtdlp(), now)

    def test_transcript_success_marks_transcribed_and_writes_item(self):
        """The item's fetched_at is its save time, not the round start: a poller already past
        the round start (items_fetched_since holds back 120 s) would never see it."""
        seed_video(self.db, 'vidA', NOW - timedelta(hours=1))
        api = FakeApi()
        saved_at = NOW + timedelta(minutes=3)
        with mock.patch('intel.ingest.youtube.utcnow', return_value=saved_at):
            result = self.run_round(api)
        self.assertTrue(result.ok, result.errors)
        self.assertEqual(result.saved, 1)
        video = self.video('vidA')
        self.assertEqual(video.status, YoutubeStatus.TRANSCRIBED)
        self.assertEqual(video.transcript, 'vidA line1\nvidA line2')
        self.assertEqual((video.transcript_lang, video.transcript_generated), ('zh-Hans', False))
        self.assertEqual((video.attempts, video.last_attempt_at, video.summary_zh), (1, NOW, ''))
        [item] = self.items()
        self.assertEqual((item.item_id, item.kind, item.source_key, item.author),
                         ('yt:vidA', 'video', self.source.key, self.source.name))
        self.assertEqual((item.title, item.text, item.lang), ('title vidA', video.transcript, 'zh'))
        self.assertEqual((item.url, item.published_at, item.fetched_at),
                         (video.url, NOW - timedelta(hours=1), saved_at))
        again = self.run_round(api, now=NOW + timedelta(minutes=30))
        self.assertEqual((again.ok, again.saved, len(api.calls)), (True, 0, 1))
        self.assertEqual(len(self.items()), 1)

    def test_crash_between_item_and_status_is_repaired_without_rewriting_item(self):
        seed_video(self.db, 'vidA', NOW - timedelta(hours=1))
        self.run_round(FakeApi())
        first_text = self.items()[0].text
        self.db.intel_youtube.update_one({'video_id': 'vidA'},     # status write "lost"
                                         {'$set': {'status': 'pending'}})
        result = self.run_round(FakeApi(lambda vid: ('other words', 'en', True)),
                                now=NOW + timedelta(minutes=30))
        self.assertEqual((result.ok, result.saved), (True, 0))
        self.assertEqual(self.video('vidA').status, YoutubeStatus.TRANSCRIBED)
        [item] = self.items()
        self.assertEqual(item.text, first_text)

    def test_no_transcript_falls_back_to_ytdlp(self):
        for exc in (NoTranscriptFound('vidA', ['zh'], 'none'), TranscriptsDisabled('vidA')):
            with self.subTest(exc=type(exc).__name__):
                self.db.intel_youtube.delete_many({})
                self.db.intel_item.delete_many({})
                seed_video(self.db, 'vidA', NOW - timedelta(hours=1))
                ytdlp = FakeYtdlp()
                result = self.run_round(FakeApi(raise_(exc)), ytdlp)
                self.assertTrue(result.ok, result.errors)
                self.assertEqual(ytdlp.calls, [('vidA', ZH)])
                video = self.video('vidA')
                self.assertEqual(video.status, YoutubeStatus.TRANSCRIBED)
                self.assertEqual((video.transcript, video.transcript_lang,
                                  video.transcript_generated), ('vidA auto', 'en', True))
                self.assertEqual(self.items()[0].text, 'vidA auto')

    def test_blank_transcript_is_missing_not_transcribed(self):
        seed_video(self.db, 'vidA', NOW - timedelta(hours=1))
        ytdlp = FakeYtdlp(raise_(SubtitlesNotFound('none')))
        result = self.run_round(FakeApi(lambda vid: ('  \n \n', 'en', True)), ytdlp)
        self.assertTrue(result.ok, result.errors)
        self.assertEqual(ytdlp.calls, [('vidA', ZH)])          # same path as "not found"
        video = self.video('vidA')
        self.assertEqual((video.status, video.attempts), (YoutubeStatus.PENDING, 1))
        self.assertIn('TranscriptEmpty', video.last_error)
        self.assertEqual(self.items(), [])

    def test_store_failure_records_attempt_and_round_continues(self):
        seed_video(self.db, 'vidA', NOW - timedelta(hours=1))   # newest: tried first
        seed_video(self.db, 'vidB', NOW - timedelta(hours=2))

        def save(db, items):
            if items[0].item_id == 'yt:vidA':
                raise DocumentTooLarge('BSON document too large')
            return save_items(db, items)

        with mock.patch('intel.ingest.youtube.save_items', save), \
                self.assertLogs(youtube.log, level='WARNING') as logs:
            result = self.run_round(FakeApi())
        self.assertEqual((result.ok, result.skipped), (True, [youtube.TRANSCRIPT_FAILED_NOTE]))
        self.assertIn('vidA', '\n'.join(logs.output))
        video = self.video('vidA')
        self.assertEqual((video.status, video.attempts, video.last_attempt_at),
                         (YoutubeStatus.PENDING, 1, NOW))
        self.assertTrue(video.last_error.startswith('DocumentTooLarge'), video.last_error)
        self.assertEqual(self.video('vidB').status, YoutubeStatus.TRANSCRIBED)
        self.assertEqual([i.item_id for i in self.items()], ['yt:vidB'])

    def test_transcript_cut_to_max_chars(self):
        seed_video(self.db, 'vidA', NOW - timedelta(hours=1))
        cfg = CFG.model_copy(update={'transcript_max_chars': 10})
        self.run_round(FakeApi(lambda vid: ('0123456789abcdef', 'en', False)), cfg=cfg)
        self.assertEqual(self.video('vidA').transcript, '0123456789')
        self.assertEqual(self.items()[0].text, '0123456789')
        self.assertEqual(CFG.transcript_max_chars, 2_000_000)

    def test_fallback_can_be_switched_off(self):
        seed_video(self.db, 'vidA', NOW - timedelta(hours=1))
        ytdlp = FakeYtdlp()
        cfg = CFG.model_copy(update={'ytdlp_fallback': False})
        self.run_round(FakeApi(no_transcript), ytdlp, cfg=cfg)
        self.assertEqual(ytdlp.calls, [])
        self.assertEqual(self.video('vidA').attempts, 1)

    def test_missing_everywhere_stays_pending_then_gives_up(self):
        t0 = NOW
        seed_video(self.db, 'vidNew', t0)
        seed_video(self.db, 'vidOld', t0 - timedelta(hours=29))
        api = FakeApi(no_transcript)
        ytdlp = FakeYtdlp(raise_(SubtitlesNotFound('no subtitles')))
        first = self.run_round(api, ytdlp, now=t0 + timedelta(hours=1), cfg=NOT_LISTENING)
        self.assertTrue(first.ok, first.errors)
        old = self.video('vidOld')                    # 30 h old but only 1 attempt: keep trying
        self.assertEqual((old.status, old.attempts), (YoutubeStatus.PENDING, 1))
        self.run_round(api, ytdlp, now=t0 + timedelta(hours=2), cfg=NOT_LISTENING)
        new = self.video('vidNew')
        self.assertEqual((new.status, new.attempts), (YoutubeStatus.PENDING, 2))
        self.assertEqual(new.last_attempt_at, t0 + timedelta(hours=2))
        self.assertTrue(new.last_error.startswith('NoTranscriptFound: '), new.last_error)
        self.assertIn('SubtitlesNotFound', new.last_error)
        self.assertLessEqual(len(new.last_error), CFG.error_max_chars)
        self.assertEqual(self.items(), [])
        result = self.run_round(api, ytdlp, now=t0 + timedelta(hours=CFG.give_up_hours), cfg=NOT_LISTENING)
        self.assertEqual(result.saved, 2)
        new = self.video('vidNew')
        self.assertEqual((new.status, new.attempts), (YoutubeStatus.NO_TRANSCRIPT, 3))
        items = {i.item_id: i for i in self.items()}
        self.assertEqual(items['yt:vidNew'].text, 'about vidNew')
        self.assertEqual(items['yt:vidNew'].lang, '')
        self.run_round(api, ytdlp, now=t0 + timedelta(hours=26), cfg=NOT_LISTENING)
        self.assertEqual(len(api.calls), 6)           # given-up videos are not retried

    def test_text_falls_back_to_title_without_description(self):
        seed_video(self.db, 'vidA', NOW - timedelta(days=3), attempts=2,
                   last_attempt_at=NOW - timedelta(hours=1))
        self.db.intel_youtube.update_one({'video_id': 'vidA'}, {'$set': {'description': ''}})
        self.run_round(FakeApi(no_transcript), FakeYtdlp(raise_(SubtitlesNotFound('none'))), cfg=NOT_LISTENING)
        self.assertEqual(self.items()[0].text, 'title vidA')

    def test_blocked_stops_round_without_counting(self):
        cases = {
            'api IpBlocked': (FakeApi(raise_(IpBlocked('x'))), FakeYtdlp()),
            'api RequestBlocked': (FakeApi(raise_(RequestBlocked('x'))), FakeYtdlp()),
            'ytdlp blocked': (FakeApi(no_transcript),
                              FakeYtdlp(raise_(SubtitlesBlocked('not a bot')))),
            'network down': (FakeApi(raise_(requests.exceptions.ConnectionError('down'))),
                             FakeYtdlp()),
            'network timeout': (FakeApi(raise_(requests.exceptions.ReadTimeout('slow'))),
                                FakeYtdlp()),
            'api HTTP 503': (FakeApi(raise_(request_failed(503))), FakeYtdlp()),
            'ytdlp unavailable': (FakeApi(no_transcript),
                                  FakeYtdlp(raise_(YoutubeUnavailable('HTTP Error 503')))),
        }
        for name, (api, ytdlp) in cases.items():
            with self.subTest(name):
                self.db.intel_youtube.delete_many({})
                seed_video(self.db, 'vidA', NOW - timedelta(hours=30))
                seed_video(self.db, 'vidB', NOW - timedelta(hours=31))
                with self.assertLogs(youtube.log, level='WARNING'):
                    result = self.run_round(api, ytdlp)
                self.assertEqual((result.ok, result.skipped),
                                 (True, [youtube.TRANSCRIPTS_BLOCKED_NOTE]))
                self.assertEqual(len(api.calls), 1)
                for vid in ('vidA', 'vidB'):
                    video = self.video(vid)
                    self.assertEqual((video.status, video.attempts, video.last_attempt_at),
                                     (YoutubeStatus.PENDING, 0, None))
                self.assertEqual(self.items(), [])

    def test_client_http_error_counts_attempt(self):
        seed_video(self.db, 'vidA', NOW - timedelta(hours=1))
        result = self.run_round(FakeApi(raise_(request_failed(403))))
        self.assertTrue(result.ok, result.errors)
        self.assertEqual(self.video('vidA').attempts, 1)
        self.assertIn('403', self.video('vidA').last_error)

    def test_unplayable_records_error_without_attempt_or_fallback(self):
        # A scheduled livestream/premiere is unplayable until it airs: not a failed attempt.
        seed_video(self.db, 'vidA', NOW - timedelta(hours=30), attempts=3,
                   last_attempt_at=NOW - timedelta(hours=2))
        ytdlp = FakeYtdlp()
        unplayable = FakeApi(raise_(VideoUnplayable('vidA', 'Premieres in 3 days', [])))
        result = self.run_round(unplayable, ytdlp)
        self.assertTrue(result.ok, result.errors)
        self.assertEqual(ytdlp.calls, [])
        video = self.video('vidA')
        self.assertEqual((video.status, video.attempts, video.last_attempt_at),
                         (YoutubeStatus.PENDING, 3, NOW))
        self.assertTrue(video.last_error.startswith('VideoUnplayable: '))
        self.assertEqual(self.items(), [])

    def test_unplayable_gives_up_after_days(self):
        # Private / members-only videos stay unplayable: they finish after unplayable_give_up_days.
        days = CFG.unplayable_give_up_days
        seed_video(self.db, 'vidA', NOW - timedelta(days=days + 1))
        seed_video(self.db, 'vidB', NOW - timedelta(days=days - 1))
        result = self.run_round(FakeApi(raise_(VideoUnplayable('x', 'Private video', []))))
        self.assertEqual(result.saved, 1)
        self.assertEqual(self.video('vidA').status, YoutubeStatus.NO_TRANSCRIPT)
        self.assertEqual(self.video('vidA').attempts, 0)
        self.assertEqual(self.video('vidB').status, YoutubeStatus.PENDING)
        self.assertEqual([i.item_id for i in self.items()], ['yt:vidA'])

    def test_unexpected_error_counts_attempt_fails_round_and_continues(self):
        seed_video(self.db, 'vidA', NOW - timedelta(hours=1))
        seed_video(self.db, 'vidB', NOW - timedelta(hours=2))

        def outcome(vid):
            if vid == 'vidA':
                raise RuntimeError('parser bug')
            return 'ok', 'en', False

        with self.assertLogs(youtube.log, level='WARNING') as logs:
            result = self.run_round(FakeApi(outcome))
        self.assertEqual((result.ok, result.skipped), (True, [youtube.TRANSCRIPT_FAILED_NOTE]))
        self.assertIn('vidA', '\n'.join(logs.output))
        self.assertEqual(self.video('vidA').attempts, 1)
        self.assertEqual(self.video('vidB').status, YoutubeStatus.TRANSCRIBED)

    def test_uses_channel_languages_limit_and_order(self):
        upsert(self.db, self.source.model_copy(update={'languages': ['en']}))
        self.source = get(self.db, Source, key=self.source.key)
        for i in range(7):                             # vid0 newest
            seed_video(self.db, f'vid{i}', NOW - timedelta(hours=i))
        for vid in ('vid0', 'vid1'):                   # tried before: go after the untried ones
            self.db.intel_youtube.update_one(
                {'video_id': vid}, {'$set': {'attempts': 1,
                                             'last_attempt_at': NOW - timedelta(hours=1)}})
        other = 'UCsynthChannel0000000002'             # not an enabled source: left alone
        seed_video(self.db, 'vidOther', NOW, channel_id=other)
        api = FakeApi()
        result = self.run_round(api)
        self.assertEqual(result.saved, CFG.transcripts_per_round)
        self.assertEqual(api.video_ids, ['vid2', 'vid3', 'vid4', 'vid5', 'vid6'])
        self.assertTrue(all(langs == EN for _, langs in api.calls))
        self.run_round(api)
        self.assertEqual(api.video_ids[5:], ['vid0', 'vid1'])
        self.assertEqual(self.video('vidOther').status, YoutubeStatus.PENDING)


class RunRoundTest(IntelDbTestCase):
    def test_run_round_polls_then_transcribes(self):
        make_source(self.db)
        make_source(self.db, 'UCsynthChannel0000000003', enabled=False)
        fetched = []

        def feed_fetch(url):
            fetched.append(url)
            return fixture('channel_feed.xml')

        result = run_youtube_round(self.db, load_settings(self.db), feed_fetch=feed_fetch,
                                   transcript_api=FakeApi(), ytdlp=FakeYtdlp(), now=NOW)
        self.assertTrue(result.ok, result.errors)
        self.assertEqual(result.saved, 2)
        self.assertEqual(len(fetched), 1)
        self.assertEqual(sorted(i.item_id for i in find(self.db, Item, {})),
                         ['yt:vidAAAA0001', 'yt:vidAAAA0002'])

    def test_soft_time_limit_ends_the_round(self):
        from celery.exceptions import SoftTimeLimitExceeded
        make_source(self.db)
        seed_video(self.db, 'vidA', NOW - timedelta(hours=1))
        for name, feed, api in (
                ('feed', raise_(SoftTimeLimitExceeded()), FakeApi()),
                ('transcript', lambda _url: fixture('channel_feed.xml'),
                 FakeApi(raise_(SoftTimeLimitExceeded())))):
            with self.subTest(name), self.assertRaises(SoftTimeLimitExceeded):
                run_youtube_round(self.db, DEFAULTS, feed_fetch=feed, transcript_api=api,
                                  ytdlp=FakeYtdlp(), now=NOW)

    def test_feed_failure_still_transcribes_and_fails_round(self):
        make_source(self.db)
        seed_video(self.db, 'vidA', NOW - timedelta(hours=1))

        def feed_fetch(_url):
            raise requests.exceptions.HTTPError('500 Server Error')

        with self.assertLogs(youtube.log, level='WARNING'):
            result = run_youtube_round(self.db, load_settings(self.db), feed_fetch=feed_fetch,
                                       transcript_api=FakeApi(), ytdlp=FakeYtdlp(), now=NOW)
        self.assertFalse(result.ok)
        self.assertEqual(result.saved, 1)

    def test_round_keeps_the_notes_of_both_steps(self):
        make_source(self.db)
        make_source(self.db, 'UCsynthChannel0000000009')
        seed_video(self.db, 'vidA', NOW - timedelta(hours=1))

        def feed_fetch(url):
            if url.endswith('0009'):
                raise requests.exceptions.HTTPError('500 Server Error')
            return fixture('channel_feed.xml')

        with self.assertLogs(youtube.log, level='WARNING'):
            result = run_youtube_round(self.db, DEFAULTS, feed_fetch=feed_fetch,
                                       transcript_api=FakeApi(raise_(IpBlocked('x'))),
                                       ytdlp=FakeYtdlp(), now=NOW)
        self.assertTrue(result.ok, result.errors)
        self.assertEqual(result.skipped, [youtube.CHANNEL_FAILED_NOTE,
                                          youtube.TRANSCRIPTS_BLOCKED_NOTE])


class FakeYDL:
    """Patched in for ``yt_dlp.YoutubeDL``."""
    instances: list['FakeYDL'] = []
    info: dict | Exception = {}
    body: bytes | Exception = b''

    def __init__(self, opts):
        self.opts = opts
        self.extracted: list[tuple] = []
        self.opened: list[str] = []
        FakeYDL.instances.append(self)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def extract_info(self, url, download=True, process=True):
        self.extracted.append((url, download, process))
        if isinstance(self.info, Exception):
            raise self.info
        return self.info

    def urlopen(self, url):
        self.opened.append(url)
        if isinstance(self.body, Exception):
            raise self.body
        body = self.body

        class _Resp:
            def read(self):
                return body
        return _Resp()


class LibraryAdaptersTest(unittest.TestCase):
    def ytdlp(self, info, body=b''):
        FakeYDL.instances, FakeYDL.info, FakeYDL.body = [], info, body
        with mock.patch('yt_dlp.YoutubeDL', FakeYDL):
            return ytdlp_subtitles('vidA', ZH, CFG)

    def test_ytdlp_subtitles_reads_json3_without_download(self):
        info = {'automatic_captions': {'zh-Hans-orig': track('zh-Hans-orig')}}
        got = self.ytdlp(info, fixture('subs.json3'))
        self.assertEqual(got, Transcript('Chip stocks rallied\non export news', 'zh-Hans', True))
        [ydl] = FakeYDL.instances
        self.assertTrue(ydl.opts['skip_download'])
        self.assertIs(ydl.opts.get('cachedir'), False)          # writes no cache files
        self.assertEqual(ydl.extracted, [(CFG.watch_url.format(video_id='vidA'), False, False)])
        self.assertEqual(ydl.opened, ['https://subs.example/zh-Hans-orig/json3'])

    def test_transcript_client_session_applies_default_timeout(self):
        api = transcript_client(CFG)
        session = api._fetcher._http_client           # pylint: disable=protected-access
        seen = []

        def fake_request(_self, method, url, **kwargs):
            seen.append((method, url, kwargs.get('timeout')))
            return mock.Mock(status_code=200)

        with mock.patch.object(requests.Session, 'request', fake_request):
            session.get('https://www.youtube.com/watch?v=vidA')        # library passes none
            session.post('https://www.youtube.com/x', json={}, timeout=3)
        self.assertEqual(seen, [('GET', 'https://www.youtube.com/watch?v=vidA',
                                 CFG.http_timeout_s),
                                ('POST', 'https://www.youtube.com/x', 3)])

    def test_ytdlp_subtitles_errors(self):
        with self.assertRaises(SubtitlesNotFound):
            self.ytdlp({'automatic_captions': {}})
        with self.assertRaises(SubtitlesNotFound):
            self.ytdlp({'automatic_captions': {'zh': track('zh')}}, b'{"events": []}')
        with self.assertRaises(SubtitlesBlocked):
            self.ytdlp(DownloadError('ERROR: [youtube] vidA: '
                                     'Sign in to confirm you\u2019re not a bot'))
        with self.assertRaises(SubtitlesBlocked):
            self.ytdlp({'automatic_captions': {'zh': track('zh')}},
                       DownloadError('HTTP Error 429: Too Many Requests'))
        with self.assertRaises(SubtitlesNotFound):
            self.ytdlp(DownloadError('ERROR: [youtube] vidA: Video unavailable'))

    def test_ytdlp_transient_errors_mean_unavailable(self):
        def wrapped(cause):                    # how YoutubeDL reports an extractor failure
            try:
                raise ExtractorError('Unable to download webpage', cause=cause)
            except ExtractorError as exc:
                return DownloadError(f'ERROR: {exc}', (type(exc), exc, None))

        transient = {
            'transport': TransportError('timed out'),
            'download wrapping transport': DownloadError(
                'ERROR: timed out', (TransportError, TransportError('timed out'), None)),
            'extractor 503': wrapped(ydl_http_error(503)),
            'extractor 500': wrapped(ydl_http_error(500)),
        }
        for name, exc in transient.items():
            with self.subTest(name), self.assertRaises(YoutubeUnavailable):
                self.ytdlp(exc)
        with self.subTest('subtitle 503'), self.assertRaises(YoutubeUnavailable):
            self.ytdlp({'automatic_captions': {'zh': track('zh')}}, ydl_http_error(503))
        with self.subTest('403 counts'), self.assertRaises(SubtitlesNotFound):
            self.ytdlp(wrapped(ydl_http_error(403)))


if __name__ == '__main__':
    unittest.main()
