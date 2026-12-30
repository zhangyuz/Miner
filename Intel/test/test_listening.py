from __future__ import annotations

import tempfile
import unittest
import wave
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import numpy as np
from celery.exceptions import SoftTimeLimitExceeded
from youtube_transcript_api import IpBlocked
from yt_dlp.networking.exceptions import TransportError
from yt_dlp.utils import DownloadError

from intel import sources
from intel.config import DEFAULTS
from intel.contracts import YoutubeStatus, YoutubeVideo
from intel.ingest import listening
from intel.ingest.listening import (AUDIO_BLOCKED_NOTE, LISTEN_FAILED_NOTE, SAMPLE_RATE, AudioRefused, NotRecordedYet,
                                    UnfitAudio, download_audio, hear, run_listening_round, whisper)
from intel.ingest.podcasts import MAX_EPISODE_ATTEMPTS
from intel.ingest.youtube import (GIVE_UP_HOURS, MAX_LISTEN_ATTEMPTS, MAX_LISTEN_MINUTES, MIN_ATTEMPTS, Transcript,
                                  YoutubeUnavailable)
from intel.store import set_fields

from test_youtube import CHANNEL, NOTHING_FOUND, NOW, WITHOUT_SPEECH, ZH, YoutubeTestCase, add_video

PENDING, TO_LISTEN = YoutubeStatus.PENDING, YoutubeStatus.TO_LISTEN


class ListenTest(YoutubeTestCase):
    def setUp(self):
        super().setUp()
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.folder = Path(work.name) / 'not there yet' / 'audio'
        self.enterContext(mock.patch.object(listening, 'AUDIO_DIR', str(self.folder)))
        self.downloaded, self.heard = [], []

    def add(self, video_id, hours=4, **fields):
        add_video(self.db, video_id, hours, **{'status': TO_LISTEN, **fields})

    def listen(self, download=None, recognize=None, text='核电是新的 AI 交易', hours=0.0, episode=None,
               settings=DEFAULTS):
        def fetch_episode(db, video, source, folder):
            if episode and source.podcast_url:
                set_fields(db, YoutubeVideo, {'video_id': video.video_id}, episode_attempts=video.episode_attempts + 1)
                (folder / 'episode').write_bytes(episode)
                return folder / 'episode'
            return None

        def fetch(video_id, folder):
            self.assertEqual(list(folder.iterdir()), [])
            self.downloaded.append(video_id)
            (folder / 'audio.m4a').write_bytes(b'sound')
            if download:
                raise download
            return folder / 'audio.m4a'

        def hear_it(audio, languages):
            self.heard.append((audio.read_bytes(), languages))
            if self.heard[-1][0] == b'<html>':
                raise ValueError('no audio')
            if self.heard[-1][0] == b'music':
                return Transcript(' ', '', True)
            if recognize:
                raise recognize
            return Transcript(text, 'zh', True)
        return run_listening_round(self.db, settings, fetch, lambda: hear_it, NOW + timedelta(hours=hours),
                                   fetch_episode)

    def test_what_was_heard_becomes_the_transcript_and_the_item(self):
        self.add('one')
        self.assertEqual((self.listen().saved, self.heard), (1, [(b'sound', ZH)]))
        got, item = self.video('one'), self.items()['yt:one']
        self.assertEqual((got.status, got.transcript, got.transcript_lang, got.transcript_generated,
                          got.listen_attempts),
                         (YoutubeStatus.TRANSCRIBED, '核电是新的 AI 交易', 'zh', True, 1))
        self.assertEqual((item.text, item.lang, item.author), ('核电是新的 AI 交易', 'zh', '美股频道'))

    def test_a_video_is_heard_once_its_subtitles_were_sought_in_vain(self):
        self.add('missing', 0, status=PENDING)
        saved = []
        for hour in range(1, 30):
            saved += [hour] * self.round(NOTHING_FOUND, hours=hour).saved
            self.listen(download=UnfitAudio('180 minutes long'), hours=hour)
        self.assertEqual((saved, self.downloaded), ([GIVE_UP_HOURS], ['missing']))
        self.add('error', status=PENDING)
        for attempt in range(1, MIN_ATTEMPTS + 1):
            self.assertEqual(self.video('error').status, PENDING, attempt)
            self.round(ValueError('parse'), hours=attempt)
        self.assertEqual(self.video('error').status, TO_LISTEN)
        self.add('late', 0, status=PENDING, attempts=MIN_ATTEMPTS)
        self.round(NOTHING_FOUND, hours=GIVE_UP_HOURS)
        self.assertEqual(self.video('late').status, TO_LISTEN)

    def test_a_failure_hands_the_video_back_and_deletes_the_audio(self):
        for name, outcome, attempts, notes in (
                ('refused', {'download': AudioRefused('403')}, 0, []),
                ('offline', {'download': YoutubeUnavailable('timed out')}, 0, []),
                ('live', {'download': NotRecordedYet('is_live')}, 0, []),
                ('too long', {'download': UnfitAudio('3 hours')}, MAX_LISTEN_ATTEMPTS, []),
                ('silent', {'text': ' \n'}, MAX_LISTEN_ATTEMPTS, []),
                ('broken', {'recognize': RuntimeError('model failed')}, 1, [LISTEN_FAILED_NOTE])):
            with self.subTest(name):
                self.db.intel_youtube.delete_many({})
                self.db.intel_state.delete_many({})
                self.add(name)
                self.assertEqual(self.listen(**outcome).skipped, notes)
                self.assertEqual((self.video(name).status, self.video(name).listen_attempts), (PENDING, attempts))
                self.assertFalse(self.folder.exists())
        self.add('slow')
        with self.assertRaises(SoftTimeLimitExceeded):
            self.listen(recognize=SoftTimeLimitExceeded())
        self.assertEqual((self.video('slow').listen_attempts, self.folder.exists()), (1, False))

    def test_the_video_that_waits_longest_goes_first(self):
        self.add('tried', last_attempt_at=NOW - timedelta(hours=1))
        self.add('older', 30, last_attempt_at=NOW - timedelta(hours=2))
        self.add('newer', 5, last_attempt_at=NOW - timedelta(hours=2))
        for minute in range(4):
            self.listen(hours=minute / 60)
        self.assertEqual(self.downloaded, ['newer', 'older', 'tried'])

    def test_a_refusal_stops_the_downloads_for_two_hours(self):
        self.add('one', last_attempt_at=NOW)
        self.add('two')
        self.listen(download=AudioRefused('HTTP Error 403'))
        self.listen(hours=1.99)
        self.assertEqual((self.downloaded, self.video('one').status), (['two'], PENDING))
        self.add('three')
        self.assertEqual(self.listen(hours=2).saved, 1)

    def test_an_outage_stops_no_later_download(self):
        self.add('one')
        self.add('two')
        self.listen(download=YoutubeUnavailable('timed out'))
        self.listen(hours=0.5)
        self.assertEqual(len(self.downloaded), 2)

    def test_while_youtube_refuses_subtitles_the_videos_to_be_heard_wait(self):
        self.add('one', status=PENDING)
        self.round(NOTHING_FOUND)
        self.add('refused', status=PENDING)
        self.round(IpBlocked('x'))
        self.listen(hours=1.99)
        self.assertEqual((self.downloaded, self.video('one').status), ([], TO_LISTEN))
        self.listen(hours=2)
        self.assertEqual((self.downloaded, self.video('one').status), (['one'], YoutubeStatus.TRANSCRIBED))

    def test_while_only_the_audio_is_refused_subtitles_are_asked_for(self):
        self.add('one')
        self.listen(download=AudioRefused('HTTP Error 403'))
        self.assertEqual(self.round(hours=1).saved, 1)

    def test_a_video_not_worth_listening_goes_back(self):
        self.add('tried', listen_attempts=MAX_LISTEN_ATTEMPTS)
        self.listen()
        self.add('switched off')
        self.listen(settings=WITHOUT_SPEECH)
        self.assertEqual((self.downloaded, [self.video(v).status for v in ('tried', 'switched off')]),
                         ([], [PENDING, PENDING]))

    def test_a_failure_is_told_once_it_has_lasted_for_three_hours(self):
        def told(failures: dict) -> list[float]:
            self.db.intel_state.delete_many({})
            hours = []
            for hour, failure in failures.items():
                self.db.intel_youtube.delete_many({})
                self.add('one', 10)
                hours += [hour] * (AUDIO_BLOCKED_NOTE in self.listen(download=failure, hours=hour).skipped)
            return hours
        refused, down = AudioRefused('403'), YoutubeUnavailable('timed out')
        self.assertEqual(told({0: refused, 2: refused, 4: refused}), [4])
        self.assertEqual(told({0: down, 1: down, 2.5: down, 3: down}), [3])
        self.assertEqual(told({0: refused, 2: None, 4: refused}), [])

    def test_a_podcast_is_heard_in_place_of_youtube_also_while_that_refuses(self):
        sources.add_source(self.db, 'youtube', CHANNEL, podcast_url='https://pod.example/rss')
        sources.add_source(self.db, 'youtube', 'UCsynthChannel0000000002')
        self.add('open')
        self.assertEqual(self.listen(episode=b'episode').saved, 1)
        self.add('refused', channel_id='UCsynthChannel0000000002')
        self.listen(download=AudioRefused('HTTP Error 403'), episode=b'episode')
        self.add('while refused')
        self.assertEqual(self.listen(episode=b'episode', hours=1).saved, 1)
        self.assertEqual((self.downloaded, [audio for audio, _ in self.heard]), (['refused'], [b'episode'] * 2))
        self.add('no episode')
        self.assertEqual(self.listen(hours=1.5).skipped, [])
        waiting = self.video('no episode')
        self.assertEqual((self.downloaded, waiting.status, waiting.listen_attempts), (['refused'], PENDING, 0))
        self.add('no episode either')
        self.assertEqual((self.listen(hours=2).saved, self.downloaded[1:]), (1, ['no episode either']))

    def test_where_the_episode_says_nothing_youtube_is_heard(self):
        sources.add_source(self.db, 'youtube', CHANNEL, podcast_url='https://pod.example/rss')
        for episode in (b'<html>', b'music'):
            with self.subTest(episode):
                self.db.intel_youtube.delete_many({})
                self.db.intel_state.delete_many({})
                self.add('one')
                self.add('blocked', status=PENDING)
                self.round(IpBlocked('x'))
                self.heard.clear()
                for hour in range(MAX_EPISODE_ATTEMPTS + 2):
                    set_fields(self.db, YoutubeVideo, {'video_id': 'one'}, status=TO_LISTEN)
                    self.assertEqual(self.listen(episode=episode, hours=hour / 10).skipped, [])
                self.assertEqual(len(self.heard), MAX_EPISODE_ATTEMPTS)
                self.assertEqual(self.video('one').listen_attempts, 0)
                self.add('two')
                self.listen(episode=episode, hours=2)
                self.assertEqual((self.video('two').status, [audio for audio, _ in self.heard[-2:]]),
                                 (YoutubeStatus.TRANSCRIBED, [episode, b'sound']))

    def test_a_model_that_does_not_load_fails_the_round(self):
        self.add('one')
        with self.assertRaises(OSError):
            run_listening_round(self.db, DEFAULTS, load_recognizer=mock.Mock(side_effect=OSError('missing')), now=NOW)
        self.assertEqual((self.video('one').status, self.video('one').listen_attempts), (PENDING, 0))


class FakeModel:
    def __init__(self):
        self.asked = []

    def detect_language(self, _audio, **_options):
        return 'ja', 0.5, [('ja', 0.5), ('zh', 0.3), ('en', 0.1)]

    def transcribe(self, audio, **options):
        self.asked.append((len(audio), options['language'], options['vad_filter']))
        return iter([SimpleNamespace(text=f' chunk {len(self.asked)} '), SimpleNamespace(text=' ')]), None


class HearTest(unittest.TestCase):
    def test_long_audio_is_heard_in_chunks_in_a_language_of_the_channel(self):
        model, minute = FakeModel(), 60 * SAMPLE_RATE
        with mock.patch.object(listening, 'CHUNK_MINUTES', 1):
            got = hear(model, np.ones(2 * minute + 5, dtype=np.float32), ['zh-Hans', 'zh', 'en'])
        self.assertEqual(got, Transcript('chunk 1\nchunk 2\nchunk 3', 'zh', True))
        self.assertEqual(model.asked, [(minute, 'zh', True), (minute, 'zh', True), (5, 'zh', True)])

    def test_whisper_decodes_a_file(self):
        with tempfile.TemporaryDirectory() as folder, mock.patch('faster_whisper.WhisperModel') as load:
            audio = Path(folder) / 'audio.wav'
            with wave.open(str(audio), 'wb') as out:
                out.setparams((2, 2, 44_100, 0, 'NONE', None))
                out.writeframes(bytes(4 * 44_100 * 3))
            load.return_value = model = FakeModel()
            whisper()(audio, ['zh'])
        self.assertAlmostEqual(model.asked[0][0] / SAMPLE_RATE, 3, places=1)
        self.assertEqual(load.call_args.kwargs['revision'], listening.REVISION)


class DownloadTest(unittest.TestCase):
    def download(self, failure=None, writes=True, **info) -> str:
        def extract_info(_url):
            self.options['match_filter']({'duration': 1200, 'live_status': 'not_live', **info}, incomplete=False)
            if failure:
                raise failure
            if writes:
                Path(self.options['outtmpl'] % {'ext': 'm4a'}).write_bytes(b'sound')
        with tempfile.TemporaryDirectory() as folder, mock.patch('yt_dlp.YoutubeDL') as youtube_dl:
            youtube_dl.side_effect = lambda options: setattr(self, 'options', options) or mock.DEFAULT
            youtube_dl.return_value.__enter__.return_value.extract_info = extract_info
            youtube_dl.return_value.__exit__.return_value = False
            return download_audio('vidA', Path(folder)).name

    def test_only_a_small_and_whole_audio_track_is_downloaded(self):
        self.assertEqual(self.download(duration=MAX_LISTEN_MINUTES * 60), 'audio.m4a')
        self.assertIn('worstaudio', self.options['format'])
        self.assertEqual(self.options['max_filesize'], listening.MAX_AUDIO_MB * 10**6)
        self.assertEqual((self.options['skip_unavailable_fragments'], self.options['cachedir']), (False, False))

    def test_what_a_failure_means(self):
        network = DownloadError('ERROR: timed out', (TransportError, TransportError('timed out'), None))
        for error, given in ((UnfitAudio, {'duration': MAX_LISTEN_MINUTES * 60 + 1}),
                             (NotRecordedYet, {'live_status': 'is_live'}),
                             (NotRecordedYet, {'live_status': 'post_live'}), (NotRecordedYet, {'duration': None}),
                             (AudioRefused, {'failure': DownloadError('HTTP Error 403: Forbidden')}),
                             (AudioRefused, {'failure': DownloadError('Sign in to confirm you’re not a bot')}),
                             (YoutubeUnavailable, {'failure': network}),
                             (DownloadError, {'failure': DownloadError('Private video')}),
                             (SoftTimeLimitExceeded, {'failure': SoftTimeLimitExceeded()}),
                             (FileNotFoundError, {'writes': False})):
            with self.subTest(given), self.assertRaises(error):
                self.download(**given)


if __name__ == '__main__':
    unittest.main()
