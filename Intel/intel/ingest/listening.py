from __future__ import annotations

import logging
import shutil
from collections import Counter
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from celery.exceptions import SoftTimeLimitExceeded
from pymongo.database import Database

from intel.config import IntelSettings
from intel.contracts import RoundResult, Source, SourceKind, YoutubeStatus, YoutubeVideo, utcnow
from intel.ingest._refusals import AUDIO, SUBTITLES, Refusals
from intel.ingest.podcasts import MAX_EPISODE_ATTEMPTS, episode_audio
from intel.ingest.youtube import (HTTP_TIMEOUT_S, MAX_LISTEN_ATTEMPTS, MAX_LISTEN_MINUTES, TRANSCRIPT_CHARS, WATCH_URL,
                                  Transcript, YoutubeUnavailable, finish_video, resolve_languages, short_error,
                                  worth_listening, ytdlp_transient)
from intel.sources import channel_id_of, enabled_sources
from intel.store import find, set_fields

log = logging.getLogger(__name__)

MODEL = 'Systran/faster-whisper-small'
REVISION = '536b0662742c02347bc0e980a01041f333bce120'
THREADS = 4
BEAM_SIZE = 5
CHUNK_MINUTES = 5
AUDIO_FORMATS = '233/139/249/worstaudio[language_preference>=10]/worstaudio[language_preference>=5]/worstaudio'
MAX_AUDIO_MB = 100
REFUSAL_MARKERS = ['HTTP Error 403', 'HTTP Error 429', 'Too Many Requests', 'not a bot']
AUDIO_DIR = '~/.cache/miner-intel/audio'

SAMPLE_RATE = 16_000
LANGUAGE_GUESS_SEGMENTS = 4

AUDIO_BLOCKED_NOTE = 'youtube: audio blocked or YouTube unavailable for hours; speech recognition waits'
LISTEN_FAILED_NOTE = 'youtube: speech recognition of a video failed; see the log'


class AudioRefused(Exception):
    pass


class NotRecordedYet(Exception):
    pass


class UnfitAudio(Exception):
    pass


AudioFetch = Callable[[str, Path], Path]
EpisodeFetch = Callable[[Database, YoutubeVideo, Source, Path], Path | None]
Recognize = Callable[[Path, list[str]], Transcript]


def download_audio(video_id: str, folder: Path) -> Path:
    import yt_dlp  # pylint: disable=import-outside-toplevel

    opts = {'format': AUDIO_FORMATS, 'outtmpl': str(folder / 'audio.%(ext)s'),
            'max_filesize': MAX_AUDIO_MB * 10**6, 'retries': 1, 'fragment_retries': 1,
            'skip_unavailable_fragments': False, 'socket_timeout': HTTP_TIMEOUT_S,
            'match_filter': _check_fit, 'cachedir': False,
            'noprogress': True, 'logger': logging.getLogger(f'{__name__}.ytdlp')}
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            ydl.extract_info(WATCH_URL.format(video_id=video_id))
    except (NotRecordedYet, UnfitAudio, SoftTimeLimitExceeded):
        raise
    except Exception as exc:
        if any(marker in str(exc) for marker in REFUSAL_MARKERS):
            raise AudioRefused(short_error(exc)) from exc
        if ytdlp_transient(exc):
            raise YoutubeUnavailable(short_error(exc)) from exc
        raise
    audio = next(folder.iterdir(), None)
    if audio is None:
        raise FileNotFoundError(f'no audio track below {MAX_AUDIO_MB} MB was saved')
    return audio


def _check_fit(info: dict, *, incomplete: Any) -> None:  # pylint: disable=unused-argument
    seconds = info.get('duration')
    if seconds is None or info.get('live_status') in ('is_live', 'post_live'):
        raise NotRecordedYet(f'live status {info.get("live_status")}, duration {seconds}')
    if seconds > MAX_LISTEN_MINUTES * 60:
        raise UnfitAudio(f'{seconds / 60:.0f} minutes long, the limit is {MAX_LISTEN_MINUTES}')


def whisper() -> Recognize:
    from faster_whisper import WhisperModel, decode_audio  # pylint: disable=import-outside-toplevel
    model = WhisperModel(MODEL, revision=REVISION, device='cpu', compute_type='int8', cpu_threads=THREADS)
    return lambda audio, languages: hear(model, decode_audio(str(audio), sampling_rate=SAMPLE_RATE), languages)


def hear(model: Any, samples: Any, languages: list[str]) -> Transcript:
    size = CHUNK_MINUTES * 60 * SAMPLE_RATE
    lines, spoken = [], Counter()
    for start in range(0, len(samples), size):
        chunk = samples[start:start + size]
        language = _spoken_language(model, chunk, languages)
        segments, _ = model.transcribe(chunk, language=language, beam_size=BEAM_SIZE, vad_filter=True)
        heard = [line for segment in segments if (line := segment.text.strip())]
        lines += heard
        spoken[language] += sum(map(len, heard))
    return Transcript('\n'.join(lines), spoken.most_common(1)[0][0] if lines else '', True)


def _spoken_language(model: Any, chunk: Any, languages: list[str]) -> str:
    """Only the channel's languages are compared: a guess among all of the model's is now and then wrong."""
    expected = list(dict.fromkeys(code.split('-')[0].lower() for code in languages))
    if len(expected) == 1:
        return expected[0]
    _, _, guesses = model.detect_language(chunk, vad_filter=True, language_detection_segments=LANGUAGE_GUESS_SEGMENTS)
    likely = dict(guesses)
    return max(expected, key=lambda language: likely.get(language, 0))


@contextmanager
def _empty_folder(path: str) -> Iterator[Path]:
    folder = Path(path).expanduser()
    shutil.rmtree(folder, ignore_errors=True)
    folder.mkdir(parents=True)
    try:
        yield folder
    finally:
        shutil.rmtree(folder, ignore_errors=True)


@dataclass
class _Audio:
    """The podcast of the channel first, then YouTube unless it refuses us."""
    db: Database
    fetch_episode: EpisodeFetch
    fetch_audio: AudioFetch
    refusals: Refusals
    paused: bool

    def may_exist(self, video: YoutubeVideo, source: Source) -> bool:
        return not self.paused or self._may_be_in_podcast(video, source)

    @staticmethod
    def _may_be_in_podcast(video: YoutubeVideo, source: Source) -> bool:
        return bool(source.podcast_url) and video.episode_attempts < MAX_EPISODE_ATTEMPTS

    def hear(self, video: YoutubeVideo, source: Source, folder: Path, recognize: Recognize) -> Transcript:
        languages = resolve_languages(source.languages)
        episode = self._may_be_in_podcast(video, source) and self.fetch_episode(self.db, video, source, folder)
        heard = episode and _hear_episode(episode, languages, recognize)
        if heard:
            return heard
        if self.paused:
            raise NotRecordedYet('nothing in the podcast, and YouTube refuses')
        audio = self.fetch_audio(video.video_id, folder)
        self.refusals.answered()
        return recognize(audio, languages)


def _hear_episode(episode: Path, languages: list[str], recognize: Recognize) -> Transcript | None:
    try:
        heard = recognize(episode, languages)
    except SoftTimeLimitExceeded:
        raise
    except Exception:  # pylint: disable=broad-exception-caught
        log.exception('the episode of a podcast could not be heard')
        return None
    finally:
        episode.unlink()
    return heard if heard.text.strip() else None


def run_listening_round(db: Database, settings: IntelSettings, fetch_audio: AudioFetch = download_audio,
                        load_recognizer: Callable[[], Recognize] = whisper, now: datetime | None = None,
                        fetch_episode: EpisodeFetch = episode_audio) -> RoundResult:
    now, result = now or utcnow(), RoundResult()
    refusals = Refusals(db, AUDIO, now)
    audio = _Audio(db, fetch_episode, fetch_audio, refusals, refusals.paused or Refusals(db, SUBTITLES, now).paused)
    channels = {channel_id_of(source): source for source in enabled_sources(db, SourceKind.YOUTUBE)}
    waiting = find(db, YoutubeVideo, {'status': YoutubeStatus.TO_LISTEN.value, 'channel_id': {'$in': list(channels)}},
                   sort=[('last_attempt_at', 1), ('published_at', -1)])
    worth = [video for video in waiting if worth_listening(settings, video, now)]
    ready = [video for video in worth if audio.may_exist(video, channels[video.channel_id])]
    for video in waiting:
        if video not in (ready if refusals.paused else worth):
            _hand_back(db, video)
    if ready:
        try:
            recognize = load_recognizer()
        except Exception:
            for video in ready:
                _hand_back(db, video)
            raise
        _listen(db, ready[0], channels[ready[0].channel_id], audio, recognize, now, result)
    return result


def _hand_back(db: Database, video: YoutubeVideo, **fields) -> None:
    set_fields(db, YoutubeVideo, {'video_id': video.video_id}, status=YoutubeStatus.PENDING, **fields)


def _listen(db: Database, video: YoutubeVideo, source: Source, audio: _Audio,
            recognize: Recognize, now: datetime, result: RoundResult) -> None:
    """The attempt is counted before it starts, so that a video that kills the process uses its attempts up too."""
    def hand_back(exc: Exception, **fields) -> None:
        _hand_back(db, video, last_error=short_error(exc), **fields)

    set_fields(db, YoutubeVideo, {'video_id': video.video_id}, listen_attempts=video.listen_attempts + 1,
               last_attempt_at=now)
    try:
        with _empty_folder(AUDIO_DIR) as folder:
            heard = audio.hear(video, source, folder, recognize)
        if not heard.text.strip():
            raise UnfitAudio('nobody speaks')
        result.saved += finish_video(db, video, source, status=YoutubeStatus.TRANSCRIBED, last_error='',
                                     transcript=heard.text[:TRANSCRIPT_CHARS], transcript_lang=heard.lang,
                                     transcript_generated=heard.generated)
    except SoftTimeLimitExceeded:
        raise
    except (AudioRefused, YoutubeUnavailable) as exc:
        log.warning('youtube audio of %s backs off: %r', video.video_id, exc)
        if audio.refusals.failed(refused=isinstance(exc, AudioRefused)):
            result.skip(AUDIO_BLOCKED_NOTE)
        hand_back(exc, listen_attempts=video.listen_attempts)
    except NotRecordedYet as exc:
        hand_back(exc, listen_attempts=video.listen_attempts)
    except UnfitAudio as exc:
        hand_back(exc, listen_attempts=MAX_LISTEN_ATTEMPTS)
    except Exception as exc:  # pylint: disable=broad-exception-caught
        log.exception('listening to youtube video %s failed', video.video_id)
        result.skip(LISTEN_FAILED_NOTE)
        hand_back(exc)
