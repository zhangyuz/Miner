import tempfile
import unittest
import wave
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import numpy as np
from celery.exceptions import SoftTimeLimitExceeded
from yt_dlp.networking.exceptions import TransportError
from yt_dlp.utils import DownloadError

from intel import sources
from intel.config import DEFAULTS
from intel.contracts import Item, YoutubeStatus, YoutubeVideo
from intel.ingest import listening, youtube
from intel.ingest.listening import (AudioRefused, NotRecordedYet, UnfitAudio, download_audio, hear,
                                    run_listening_round, whisper)
from intel.ingest.youtube import SubtitlesNotFound, Transcript, YoutubeUnavailable, transcribe_pending
from intel.store import find, get

from _intel_testdb import IntelDbTestCase
from test_youtube import CHANNEL, NOW, FakeApi, FakeYtdlp, no_transcript, raise_, seed_video

CFG = DEFAULTS.youtube.speech
WAITING = YoutubeStatus.TO_LISTEN


def with_speech(**changes):
    cfg = DEFAULTS.youtube
    return DEFAULTS.model_copy(update={
        'youtube': cfg.model_copy(update={'speech': cfg.speech.model_copy(update=changes)})})


class ListeningCase(IntelDbTestCase):
    def setUp(self):
        super().setUp()
        self.source = sources.add_source(self.db, 'youtube', CHANNEL, name='美股频道')
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.folder = Path(work.name) / 'not there yet' / 'audio'
        self.settings = with_speech(audio_dir=str(self.folder))
        self.downloaded, self.heard, self.loads = [], [], 0

    def add(self, video_id, *, hours=4, **fields):
        seed_video(self.db, video_id, NOW - timedelta(hours=hours), **({'status': WAITING} | fields))

    def video(self, video_id) -> YoutubeVideo:
        return get(self.db, YoutubeVideo, video_id=video_id)

    def items(self) -> dict[str, Item]:
        return {item.item_id: item for item in find(self.db, Item, {})}

    def fetch(self, outcome=None):
        def fetch(video_id, folder):
            self.downloaded.append(video_id)
            audio = folder / 'audio.m4a'
            audio.write_bytes(b'sound')
            if outcome:
                raise outcome
            return audio
        return fetch

    def recognizer(self, outcome=None, text='核电是新的 AI 交易'):
        def load(_cfg):
            self.loads += 1

            def recognize(audio, languages):
                self.heard.append((audio.read_bytes(), languages))
                if outcome:
                    raise outcome
                return Transcript(text, 'zh', True)
            return recognize
        return load

    def listen(self, *, download=None, recognize=None, text='核电是新的 AI 交易', now=NOW, settings=None):
        return run_listening_round(self.db, settings or self.settings, fetch_audio=self.fetch(download),
                                   load_recognizer=self.recognizer(recognize, text), now=now)


class HandOverTest(ListeningCase):
    def look_for_subtitles(self, now=NOW, settings=DEFAULTS):
        return transcribe_pending(self.db, settings.youtube, [self.source], FakeApi(no_transcript),
                                  FakeYtdlp(raise_(SubtitlesNotFound('none'))), now)

    def test_a_video_without_subtitles_or_sound_is_given_up_once_after_a_day(self):
        self.add('long', hours=0, status=YoutubeStatus.PENDING)
        saved = []
        for hour in range(1, 30):
            now = NOW + timedelta(hours=hour)
            saved += [hour] * self.look_for_subtitles(now).saved
            self.listen(download=UnfitAudio('180 minutes long'), now=now)
        self.assertEqual((saved, self.downloaded), ([DEFAULTS.youtube.give_up_hours], ['long']))
        self.assertEqual((self.video('long').status, len(self.items())), (YoutubeStatus.NO_TRANSCRIPT, 1))

    def test_an_error_while_looking_is_no_proof_that_there_are_no_subtitles(self):
        self.add('one', status=YoutubeStatus.PENDING)
        for attempt in range(1, DEFAULTS.youtube.min_attempts + 1):
            self.assertEqual(self.video('one').status, YoutubeStatus.PENDING, attempt)
            with self.assertLogs(youtube.log, level='ERROR'):
                transcribe_pending(self.db, DEFAULTS.youtube, [self.source], FakeApi(raise_(ValueError('parse'))),
                                   FakeYtdlp(), NOW + timedelta(minutes=30 * attempt))
        self.assertEqual(self.video('one').status, YoutubeStatus.TO_LISTEN)


class ListenTest(ListeningCase):
    def test_what_was_heard_becomes_the_transcript_and_the_item(self):
        self.add('one')
        result = self.listen()
        self.assertEqual((result.ok, result.saved, result.skipped), (True, 1, []))
        got = self.video('one')
        self.assertEqual((got.status, got.transcript, got.transcript_lang, got.transcript_generated),
                         (YoutubeStatus.TRANSCRIBED, '核电是新的 AI 交易', 'zh', True))
        self.assertEqual((got.listen_attempts, got.last_attempt_at, got.last_error), (1, NOW, ''))
        item = self.items()['yt:one']
        self.assertEqual((item.text, item.lang, item.author), ('核电是新的 AI 交易', 'zh', '美股频道'))
        self.assertEqual(self.heard, [(b'sound', DEFAULTS.youtube.language_sets['zh'])])

    def test_the_audio_is_deleted_whatever_happens(self):
        for outcome in ({}, {'recognize': RuntimeError('model failed')}, {'download': AudioRefused('403')},
                        {'recognize': SoftTimeLimitExceeded()}):
            self.add(f'v{len(self.downloaded)}')
            try:
                self.listen(now=NOW + timedelta(days=len(self.downloaded)), **outcome)
            except SoftTimeLimitExceeded:
                pass
            self.assertFalse(self.folder.exists(), outcome)
        self.assertEqual(len(self.downloaded), 4)

    def test_one_video_a_round_the_one_that_waits_longest_first(self):
        self.add('tried', last_attempt_at=NOW - timedelta(hours=1))
        self.add('older', hours=30, last_attempt_at=NOW - timedelta(hours=2))
        self.add('newer', hours=5, last_attempt_at=NOW - timedelta(hours=2))
        for minute in range(4):
            self.listen(now=NOW + timedelta(minutes=minute))
        self.assertEqual(self.downloaded, ['newer', 'older', 'tried'])

    def test_a_model_that_does_not_load_fails_the_round_and_the_videos_go_back_to_their_subtitles(self):
        self.add('one')
        self.add('two')

        def broken(_cfg):
            raise OSError('model files missing')
        with self.assertRaises(OSError):
            run_listening_round(self.db, self.settings, self.fetch(), broken, NOW)
        for video in map(self.video, ('one', 'two')):
            self.assertEqual((video.status, video.listen_attempts), (YoutubeStatus.PENDING, 0))
        self.assertEqual(self.downloaded, [])

    def test_a_video_that_cannot_be_listened_to_uses_up_its_attempts_at_once(self):
        for video_id, outcome in (('long', {'download': UnfitAudio('3 hours')}), ('music', {'text': ' \n'})):
            with self.subTest(video_id):
                self.downloaded.clear()
                self.add(video_id)
                self.assertEqual(self.listen(**outcome).saved, 0)
                got = self.video(video_id)
                self.assertEqual((got.status, got.listen_attempts, self.downloaded),
                                 (YoutubeStatus.PENDING, CFG.max_attempts, [video_id]))
                self.assertIn('UnfitAudio', got.last_error)

    def test_a_refusal_stops_all_downloads_for_a_while_and_costs_no_attempt(self):
        self.add('one', last_attempt_at=NOW - timedelta(hours=1))
        self.add('two')
        refused = self.listen(download=AudioRefused('HTTP Error 403'))
        self.assertEqual((refused.ok, refused.skipped), (True, [listening.AUDIO_REFUSED_NOTE]))
        self.assertEqual((self.video('two').listen_attempts, self.video('two').last_error),
                         (0, 'AudioRefused: HTTP Error 403'))
        pause = timedelta(hours=CFG.refused_pause_hours)
        waits = self.listen(now=NOW + pause - timedelta(seconds=1))
        self.assertEqual((waits.skipped, self.downloaded), ([listening.AUDIO_REFUSED_NOTE], ['two']))
        self.assertEqual(self.loads, 1)
        self.assertEqual({self.video(vid).status for vid in ('one', 'two')}, {YoutubeStatus.PENDING})
        self.add('three')
        self.assertEqual(self.listen(now=NOW + pause).saved, 1)
        self.assertEqual(self.downloaded, ['two', 'three'])

    def test_a_network_failure_or_a_running_stream_costs_no_attempt(self):
        for outcome, notes in ((YoutubeUnavailable('timed out'), [listening.AUDIO_UNAVAILABLE_NOTE]),
                               (NotRecordedYet('is_live'), [])):
            self.add(str(outcome))
            result = self.listen(download=outcome)
            got = self.video(str(outcome))
            self.assertEqual((result.ok, result.skipped, got.listen_attempts, got.status),
                             (True, notes, 0, YoutubeStatus.PENDING))


class FakeModel:
    def __init__(self):
        self.guesses, self.asked, self.skips_silence = 0, [], None

    def detect_language(self, audio, vad_filter, language_detection_segments):
        self.guesses += 1
        self.skips_silence = vad_filter
        english = 0.1 if audio.any() else 0.5
        return 'ja', 0.6, [('ja', 0.6 - english), ('en', english), ('zh', 0.3)]

    def transcribe(self, audio, **options):
        self.asked.append((len(audio), options))
        if not audio.any():
            return iter([]), None
        return iter([SimpleNamespace(text=f' chunk {len(self.asked)} '), SimpleNamespace(text=' ')]), None


class HearTest(unittest.TestCase):
    cfg = CFG.model_copy(update={'chunk_minutes': 1})

    def test_long_audio_is_heard_in_chunks(self):
        minute = 60 * listening.SAMPLE_RATE
        model = FakeModel()
        got = hear(model, np.ones(2 * minute + 5, dtype=np.float32), ['zh-Hans', 'zh', 'en'], self.cfg)
        self.assertEqual(got, Transcript('chunk 1\nchunk 2\nchunk 3', 'zh', True))
        self.assertEqual([length for length, _ in model.asked], [minute, minute, 5])
        self.assertEqual(model.asked[2][1], {'language': 'zh', 'beam_size': CFG.beam_size, 'vad_filter': True})

    def test_whisper_decodes_a_file_for_the_pinned_model(self):
        with tempfile.TemporaryDirectory() as folder, mock.patch('faster_whisper.WhisperModel') as load:
            audio = Path(folder) / 'audio.wav'
            with wave.open(str(audio), 'wb') as out:
                out.setnchannels(2)
                out.setsampwidth(2)
                out.setframerate(44_100)
                out.writeframes(bytes(4 * 44_100 * 3))
            load.return_value = model = FakeModel()
            whisper(CFG)(audio, ['zh'])
        self.assertAlmostEqual(model.asked[0][0] / listening.SAMPLE_RATE, 3, places=1)
        load.assert_called_once_with(CFG.model, revision=CFG.revision, device='cpu', compute_type='int8',
                                     cpu_threads=CFG.threads)


class FakeDownloader:
    info: dict = {}
    failure: Exception | None = None
    writes = True
    used: list['FakeDownloader'] = []

    def __init__(self, opts):
        self.opts, self.saved = opts, False
        FakeDownloader.used.append(self)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def extract_info(self, url):
        assert url == 'https://www.youtube.com/watch?v=vidA'
        self.opts['match_filter'](self.info, incomplete={'format_id'})
        self.saved = True
        if self.failure:
            raise self.failure
        if self.writes:
            Path(self.opts['outtmpl'] % {'ext': 'm4a'}).write_bytes(b'sound')
        self.opts['match_filter'](self.info, incomplete=False)
        return self.info


class DownloadTest(unittest.TestCase):
    def download(self, failure=None, writes=True, **info):
        FakeDownloader.info = {'duration': 1200, 'live_status': 'not_live'} | info
        FakeDownloader.failure, FakeDownloader.writes, FakeDownloader.used = failure, writes, []
        with tempfile.TemporaryDirectory() as folder, mock.patch('yt_dlp.YoutubeDL', FakeDownloader):
            return download_audio('vidA', Path(folder), DEFAULTS.youtube).name

    def test_only_a_small_audio_track_is_downloaded(self):
        self.assertEqual(self.download(), 'audio.m4a')
        [ydl] = FakeDownloader.used
        self.assertEqual((ydl.opts['format'], ydl.opts['max_filesize']), (CFG.audio_formats, CFG.max_audio_mb * 10**6))
        self.assertEqual([ydl.opts[name] for name in ('cachedir', 'noprogress', 'retries', 'fragment_retries',
                                                      'socket_timeout')],
                         [False, True, 1, 1, DEFAULTS.youtube.http_timeout_s])

    def test_too_long_or_unfinished_videos_are_not_downloaded(self):
        limit = CFG.max_minutes * 60
        self.assertEqual(self.download(duration=limit), 'audio.m4a')
        for error, info in ((UnfitAudio, {'duration': limit + 1}), (NotRecordedYet, {'live_status': 'is_live'}),
                            (NotRecordedYet, {'live_status': 'post_live'}), (NotRecordedYet, {'duration': None})):
            with self.subTest(info), self.assertRaises(error):
                self.download(**info)
            self.assertFalse(FakeDownloader.used[0].saved)
        with self.assertRaisesRegex(UnfitAudio, '^200 minutes long, the limit is 120$'):
            self.download(duration=200 * 60)

    def test_refusals_and_network_failures_are_told_apart(self):
        network = DownloadError('ERROR: timed out', (TransportError, TransportError('timed out'), None))
        for error, failure in ((AudioRefused, DownloadError('unable to download: HTTP Error 403: Forbidden')),
                               (AudioRefused, DownloadError('Sign in to confirm you’re not a bot')),
                               (AudioRefused, DownloadError('Got error: HTTP Error 403: Forbidden')),
                               (YoutubeUnavailable, network), (DownloadError, DownloadError('Private video')),
                               (SoftTimeLimitExceeded, SoftTimeLimitExceeded())):
            with self.subTest(failure), self.assertRaises(error):
                self.download(failure)

    def test_a_download_without_a_file_fails(self):
        with self.assertRaises(FileNotFoundError):
            self.download(writes=False)


if __name__ == '__main__':
    unittest.main()
