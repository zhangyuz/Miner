"""Speech recognition of YouTube videos that have no subtitles.

``intel.ingest.youtube`` hands a video over (``to_listen``) once it is still without subtitles ``speech.wait_hours``
after its publication; from then on only this round writes it. A round listens to one video: it downloads the audio
track, writes down what is said with a local Whisper model, deletes the audio and finishes the video.
"""
from __future__ import annotations

import logging
import shutil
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
                                  ytdlp_transient)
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
    ``chunk_minutes`` at a time."""
    size = cfg.chunk_minutes * 60 * SAMPLE_RATE
    chunks = [samples[start:start + size] for start in range(0, len(samples), size)]
    if not chunks:
        return Transcript('', '', True)
    language = _spoken_language(model, chunks[0], languages)
    lines = []
    for chunk in chunks:
        segments, _ = model.transcribe(chunk, language=language, beam_size=cfg.beam_size, vad_filter=True)
        lines += [line for segment in segments if (line := segment.text.strip())]
    return Transcript('\n'.join(lines), language, True)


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


def _hopeless(video: YoutubeVideo, cfg: SpeechCfg, now: datetime) -> bool:
    return (not cfg.enabled or video.listen_attempts >= cfg.max_attempts
            or now - video.published_at > timedelta(days=cfg.max_age_days))


def _refused_lately(db: Database, cfg: SpeechCfg, now: datetime) -> bool:
    pause_start = now - timedelta(hours=cfg.refused_pause_hours)
    return bool(find(db, YoutubeVideo, {'listen_refused_at': {'$gt': pause_start}}, limit=1))


def run_listening_round(db: Database, settings: IntelSettings, fetch_audio: AudioFetch | None = None,
                        load_recognizer: Callable[[SpeechCfg], Recognize] | None = None,
                        now: datetime | None = None) -> RoundResult:
    """Give up the hopeless videos, then listen to the one that waits longest. ``saved``: finished videos. A model that
    does not load fails the round; what goes wrong with one video is a note."""
    cfg, now, result = settings.youtube, now or utcnow(), RoundResult()
    channels = {channel_id_of(source): source for source in enabled_sources(db, SourceKind.YOUTUBE)}
    waiting = find(db, YoutubeVideo, {'status': YoutubeStatus.TO_LISTEN.value, 'channel_id': {'$in': list(channels)}},
                   sort=[('last_attempt_at', 1), ('published_at', -1)])
    for video in waiting:
        if _hopeless(video, cfg.speech, now):
            result.saved += finish_video(db, video, channels[video.channel_id], status=YoutubeStatus.NO_TRANSCRIPT)
    video = next((video for video in waiting if not _hopeless(video, cfg.speech, now)), None)
    if video is None:
        return result
    if _refused_lately(db, cfg.speech, now):
        result.skip(AUDIO_REFUSED_NOTE)
        return result
    recognize = (load_recognizer or whisper)(cfg.speech)
    fetch = fetch_audio or (lambda video_id, folder: download_audio(video_id, folder, cfg))
    _listen(db, cfg, video, channels[video.channel_id], fetch, recognize, now, result)
    return result


def _listen(db: Database, cfg: YoutubeCfg, video: YoutubeVideo, source: Source, fetch: AudioFetch,
            recognize: Recognize, now: datetime, result: RoundResult) -> None:
    """One attempt. It counts before it starts, so that a video that kills the process is given up too."""
    def note(exc: Exception, **fields) -> None:
        set_fields(db, YoutubeVideo, {'video_id': video.video_id},
                   last_error=short_error(exc, cfg.error_max_chars), **fields)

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
        note(exc, listen_attempts=video.listen_attempts, listen_refused_at=now)
    except YoutubeUnavailable as exc:
        log.warning('youtube audio of %s unavailable: %s', video.video_id, exc)
        result.skip(AUDIO_UNAVAILABLE_NOTE)
        note(exc, listen_attempts=video.listen_attempts)
    except NotRecordedYet as exc:
        note(exc, listen_attempts=video.listen_attempts)
    except UnfitAudio as exc:
        note(exc, listen_attempts=cfg.speech.max_attempts)
    except Exception as exc:  # pylint: disable=broad-exception-caught
        log.exception('listening to youtube video %s failed', video.video_id)
        result.skip(LISTEN_FAILED_NOTE)
        note(exc)
