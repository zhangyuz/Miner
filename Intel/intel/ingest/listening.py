"""Speech recognition of YouTube videos that have no subtitles.

``intel.ingest.youtube`` hands a video over (``to_listen``) that is still without subtitles ``speech.wait_hours`` after
its publication; until it is handed back only this round writes it. A round listens to one video: it downloads the
audio track, writes down what is said with a local Whisper model and deletes the audio. A video that gets no transcript
goes back to ``pending``: its subtitles may still come, and only ``intel.ingest.youtube`` gives a video up.
"""
from __future__ import annotations

import logging
import shutil
from collections import Counter
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta
from functools import partial
from pathlib import Path
from typing import Any

from celery.exceptions import SoftTimeLimitExceeded
from pymongo.database import Database

from intel.config.defaults import IntelSettings, SpeechCfg, YoutubeCfg
from intel.contracts import RoundResult, Source, SourceKind, YoutubeStatus, YoutubeVideo, utcnow
from intel.ingest.youtube import (Transcript, YoutubeUnavailable, finish_video, resolve_languages, short_error,
                                  worth_listening, ytdlp_transient)
from intel.sources import channel_id_of, enabled_sources
from intel.store import find, set_fields

log = logging.getLogger(__name__)

SAMPLE_RATE = 16_000
LANGUAGE_GUESS_SEGMENTS = 4

AUDIO_REFUSED_NOTE = 'youtube: YouTube refuses audio downloads; speech recognition waits'
AUDIO_UNAVAILABLE_NOTE = 'youtube: YouTube cannot be reached for audio; speech recognition waits'
LISTEN_FAILED_NOTE = 'youtube: speech recognition of a video failed; see the log'


class AudioRefused(Exception):
    """YouTube refuses the download: asking again soon makes it worse."""


class NotRecordedYet(Exception):
    """A stream that still runs or is still being processed."""


class UnfitAudio(Exception):
    """Too long, or nobody speaks: another attempt would find the same."""


AudioFetch = Callable[[str, Path], Path]
Recognize = Callable[[Path, list[str]], Transcript]


def download_audio(video_id: str, folder: Path, cfg: YoutubeCfg) -> Path:
    """The smallest audio track, never the picture; whole or not at all."""
    import yt_dlp  # pylint: disable=import-outside-toplevel

    speech = cfg.speech
    opts = {'format': speech.audio_formats, 'outtmpl': str(folder / 'audio.%(ext)s'),
            'max_filesize': speech.max_audio_mb * 10**6, 'retries': 1, 'fragment_retries': 1,
            'skip_unavailable_fragments': False, 'socket_timeout': cfg.http_timeout_s,
            'match_filter': partial(_check_fit, speech), 'cachedir': False,
            'noprogress': True, 'logger': logging.getLogger(f'{__name__}.ytdlp')}
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            ydl.extract_info(cfg.watch_url.format(video_id=video_id))
    except (NotRecordedYet, UnfitAudio, SoftTimeLimitExceeded):
        raise
    except Exception as exc:
        if any(marker in str(exc) for marker in speech.refusal_markers):
            raise AudioRefused(short_error(exc, cfg.error_max_chars)) from exc
        if ytdlp_transient(exc):
            raise YoutubeUnavailable(short_error(exc, cfg.error_max_chars)) from exc
        raise
    audio = next(folder.iterdir(), None)
    if audio is None:
        raise FileNotFoundError(f'no audio track below {speech.max_audio_mb} MB was saved')
    return audio


def _check_fit(speech: SpeechCfg, info: dict, *, incomplete: Any) -> None:  # pylint: disable=unused-argument
    """yt-dlp's ``match_filter``: called before the download, and None lets it go on."""
    seconds = info.get('duration')
    if seconds is None or info.get('live_status') in ('is_live', 'post_live'):
        raise NotRecordedYet(f'live status {info.get("live_status")}, duration {seconds}')
    if seconds > speech.max_minutes * 60:
        raise UnfitAudio(f'{seconds / 60:.0f} minutes long, the limit is {speech.max_minutes}')


def whisper(cfg: SpeechCfg) -> Recognize:
    """The local model, downloaded on first use into the Hugging Face cache (``HF_HOME``)."""
    from faster_whisper import WhisperModel, decode_audio  # pylint: disable=import-outside-toplevel
    model = WhisperModel(cfg.model, revision=cfg.revision, device='cpu', compute_type='int8', cpu_threads=cfg.threads)
    return lambda audio, languages: hear(model, decode_audio(str(audio), sampling_rate=SAMPLE_RATE), languages, cfg)


def hear(model: Any, samples: Any, languages: list[str], cfg: SpeechCfg) -> Transcript:
    """What is said in ``samples``. The model's memory grows with the length of what it gets at once, so it gets
    ``chunk_minutes`` at a time. The language is guessed for each chunk: silence and music look like English."""
    size = cfg.chunk_minutes * 60 * SAMPLE_RATE
    lines, spoken = [], Counter()
    for start in range(0, len(samples), size):
        chunk = samples[start:start + size]
        language = _spoken_language(model, chunk, languages)
        segments, _ = model.transcribe(chunk, language=language, beam_size=cfg.beam_size, vad_filter=True)
        heard = [line for segment in segments if (line := segment.text.strip())]
        lines += heard
        spoken[language] += sum(map(len, heard))
    return Transcript('\n'.join(lines), spoken.most_common(1)[0][0] if lines else '', True)


def _spoken_language(model: Any, chunk: Any, languages: list[str]) -> str:
    """The likeliest of the channel's languages: a guess among all of the model's would now and then be a wrong one."""
    expected = list(dict.fromkeys(code.split('-')[0].lower() for code in languages))
    if len(expected) == 1:
        return expected[0]
    _, _, guesses = model.detect_language(chunk, vad_filter=True, language_detection_segments=LANGUAGE_GUESS_SEGMENTS)
    likely = dict(guesses)
    return max(expected, key=lambda language: likely.get(language, 0))


@contextmanager
def _empty_folder(path: str) -> Iterator[Path]:
    """A folder of its own for one download, emptied first: a killed round could not delete its audio."""
    folder = Path(path).expanduser()
    shutil.rmtree(folder, ignore_errors=True)
    folder.mkdir(parents=True)
    try:
        yield folder
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def _refused_lately(db: Database, cfg: SpeechCfg, now: datetime) -> bool:
    pause_start = now - timedelta(hours=cfg.refused_pause_hours)
    return bool(find(db, YoutubeVideo, {'listen_refused_at': {'$gt': pause_start}}, limit=1))


def run_listening_round(db: Database, settings: IntelSettings, fetch_audio: AudioFetch | None = None,
                        load_recognizer: Callable[[SpeechCfg], Recognize] | None = None,
                        now: datetime | None = None) -> RoundResult:
    """Listen to the video that waits longest; those that cannot be listened to now are handed back. ``saved``:
    transcribed videos. A model that does not load fails the round; what goes wrong with one video is a note."""
    cfg, now, result = settings.youtube, now or utcnow(), RoundResult()
    channels = {channel_id_of(source): source for source in enabled_sources(db, SourceKind.YOUTUBE)}
    waiting = find(db, YoutubeVideo, {'status': YoutubeStatus.TO_LISTEN.value, 'channel_id': {'$in': list(channels)}},
                   sort=[('last_attempt_at', 1), ('published_at', -1)])
    ready = [video for video in waiting if worth_listening(cfg.speech, video, now)]
    if ready and _refused_lately(db, cfg.speech, now):
        result.skip(AUDIO_REFUSED_NOTE)
        ready = []
    for video in waiting:
        if video not in ready:
            _hand_back(db, video)
    if ready:
        try:
            recognize = (load_recognizer or whisper)(cfg.speech)
        except Exception:
            for video in ready:
                _hand_back(db, video)
            raise
        fetch = fetch_audio or (lambda video_id, folder: download_audio(video_id, folder, cfg))
        _listen(db, cfg, ready[0], channels[ready[0].channel_id], fetch, recognize, now, result)
    return result


def _hand_back(db: Database, video: YoutubeVideo, **fields) -> None:
    set_fields(db, YoutubeVideo, {'video_id': video.video_id}, status=YoutubeStatus.PENDING, **fields)


def _listen(db: Database, cfg: YoutubeCfg, video: YoutubeVideo, source: Source, fetch: AudioFetch,
            recognize: Recognize, now: datetime, result: RoundResult) -> None:
    """One attempt. It counts before it starts, so that a video that kills the process uses its attempts up too."""
    def hand_back(exc: Exception, **fields) -> None:
        _hand_back(db, video, last_error=short_error(exc, cfg.error_max_chars), **fields)

    set_fields(db, YoutubeVideo, {'video_id': video.video_id}, listen_attempts=video.listen_attempts + 1,
               last_attempt_at=now)
    try:
        with _empty_folder(cfg.speech.audio_dir) as folder:
            heard = recognize(fetch(video.video_id, folder), resolve_languages(source.languages, cfg))
        if not heard.text.strip():
            raise UnfitAudio('nobody speaks')
        result.saved += finish_video(db, video, source, status=YoutubeStatus.TRANSCRIBED, last_error='',
                                     transcript=heard.text[:cfg.transcript_max_chars], transcript_lang=heard.lang,
                                     transcript_generated=heard.generated)
    except SoftTimeLimitExceeded:
        raise
    except AudioRefused as exc:
        log.warning('youtube audio of %s refused: %s', video.video_id, exc)
        result.skip(AUDIO_REFUSED_NOTE)
        hand_back(exc, listen_attempts=video.listen_attempts, listen_refused_at=now)
    except YoutubeUnavailable as exc:
        log.warning('youtube audio of %s unavailable: %s', video.video_id, exc)
        result.skip(AUDIO_UNAVAILABLE_NOTE)
        hand_back(exc, listen_attempts=video.listen_attempts)
    except NotRecordedYet as exc:
        hand_back(exc, listen_attempts=video.listen_attempts)
    except UnfitAudio as exc:
        hand_back(exc, listen_attempts=cfg.speech.max_attempts)
    except Exception as exc:  # pylint: disable=broad-exception-caught
        log.exception('listening to youtube video %s failed', video.video_id)
        result.skip(LISTEN_FAILED_NOTE)
        hand_back(exc)
