"""YouTube collector: channel RSS feeds -> videos -> transcripts -> one item per video.

A round (``run_youtube_round``) polls every enabled ``youtube`` source's RSS feed and records
new videos as ``YoutubeVideo`` (pending), then works on a few pending videos: transcript via
youtube-transcript-api, yt-dlp auto-subtitles as fallback when the first finds none. A video still
without subtitles after ``speech.wait_hours`` is handed to speech recognition (``to_listen``,
``intel.ingest.listening``). A video gets its ``yt:<video_id>`` item only once its state is final
(transcribed / no_transcript), because items are append-only and could never receive a later transcript.
"""
from __future__ import annotations

import json
import logging
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from functools import partial
from typing import Any

import feedparser
import requests
from celery.exceptions import SoftTimeLimitExceeded
from pymongo.database import Database
from youtube_transcript_api import (CouldNotRetrieveTranscript, NoTranscriptFound, RequestBlocked,
                                    TranscriptsDisabled, VideoUnplayable, YouTubeRequestFailed,
                                    YouTubeTranscriptApi)

from intel.config.defaults import IntelSettings, SpeechCfg, YoutubeCfg
from intel.contracts import (Item, ItemKind, RoundResult, Source, SourceKind, YoutubeStatus,
                             YoutubeVideo, utcnow)
from intel.ingest._tally import SourceTally
from intel.sources import channel_id_of
from intel.store import find, insert_new, save_items, set_fields

log = logging.getLogger(__name__)

CHANNEL_FAILED_NOTE = 'youtube: a channel feed failed (others work); see the log'
TRANSCRIPTS_BLOCKED_NOTE = 'youtube: transcripts blocked or YouTube unavailable; backing off'
TRANSCRIPT_FAILED_NOTE = 'youtube: a video could not be transcribed or stored; see the log'


def _note_once(result: RoundResult, note: str) -> None:
    if note not in result.skipped:
        result.skip(note)


@dataclass(frozen=True)
class Transcript:
    text: str
    lang: str
    generated: bool


def parse_channel_feed(xml: bytes | str, channel_id: str, now: datetime) -> list[YoutubeVideo]:
    """Videos of one channel's Atom feed, linked to their source by ``channel_id``. ``ValueError`` if
    the feed is unreadable. feedparser keeps media:description in ``summary``."""
    feed = feedparser.parse(xml)
    if feed.bozo and not feed.entries:
        raise ValueError(f'unreadable channel feed: {feed.get("bozo_exception")!r}')
    videos = []
    for entry in feed.entries:
        video_id = entry.get('yt_videoid')
        if not video_id:
            continue
        parsed = entry.get('published_parsed') or entry.get('updated_parsed')
        videos.append(YoutubeVideo(
            video_id=video_id,
            channel_id=channel_id,
            title=entry.get('title', ''),
            description=entry.get('summary', ''),
            url=entry.get('link', ''),
            published_at=datetime(*parsed[:6]) if parsed else now,
        ))
    return videos


def resolve_languages(source_langs: list[str], cfg: YoutubeCfg) -> list[str]:
    """A source's languages -> ordered, de-duplicated transcript language codes."""
    out: list[str] = []
    for entry in source_langs or [cfg.default_language_set]:
        for code in cfg.language_sets.get(entry, [entry]):
            if code not in out:
                out.append(code)
    return out


def _json3_url(formats: list[dict]) -> str | None:
    return next((f['url'] for f in formats if f.get('ext') == 'json3' and f.get('url')), None)


def pick_subtitle_track(info: dict, languages: list[str]) -> tuple[str, str, bool] | None:
    """(json3 url, language, generated) from a yt-dlp info dict, or None.

    Preference: manual subtitles, then original-language ASR (``<lang>-orig``), then
    machine-translated ASR, each in language order.
    """
    manual = info.get('subtitles') or {}
    auto = info.get('automatic_captions') or {}
    candidates = ([(manual, lang, lang, False) for lang in languages]
                  + [(auto, f'{lang}-orig', lang, True) for lang in languages]
                  + [(auto, lang, lang, True) for lang in languages])
    for tracks, key, lang, generated in candidates:
        url = _json3_url(tracks.get(key) or [])
        if url:
            return url, lang, generated
    return None


def parse_json3(data: bytes | str) -> str:
    """YouTube json3 subtitles -> one line per caption event, blank lines dropped."""
    lines = []
    for event in json.loads(data).get('events') or []:
        line = ''.join(seg.get('utf8', '') for seg in event.get('segs') or []).strip()
        if line:
            lines.append(line)
    return '\n'.join(lines)


def short_error(exc: BaseException, limit: int) -> str:
    """Class name + first line of the cause; library messages carry long advice text."""
    cause = getattr(exc, 'cause', None)
    text = cause if isinstance(cause, str) and cause.strip() else str(exc)
    first = next((ln.strip() for ln in text.splitlines() if ln.strip()), '')
    return f'{type(exc).__name__}: {first}'[:limit]


FeedFetch = Callable[[str], bytes]


def poll_channels(db: Database, cfg: YoutubeCfg, sources: list[Source], feed_fetch: FeedFetch,
                  now: datetime) -> RoundResult:
    """Record each enabled channel's new videos as pending. One channel failing skips only it
    (``CHANNEL_FAILED_NOTE`` while any channel works; every channel failing fails)."""
    result = RoundResult()
    tally = SourceTally(CHANNEL_FAILED_NOTE, log)
    for source in sources:
        channel_id = channel_id_of(source)
        try:
            videos = parse_channel_feed(feed_fetch(cfg.feed_url.format(channel_id=channel_id)),
                                        channel_id, now)
            added = insert_new(db, videos)
        except SoftTimeLimitExceeded:
            raise
        except Exception as exc:  # pylint: disable=broad-exception-caught
            tally.failure(f'{source.key}: {short_error(exc, cfg.error_max_chars)}')
            continue
        tally.success()
        if added:
            log.info('youtube %s: %d new videos', source.key, added)
    tally.settle(result)
    return result


class SubtitlesNotFound(Exception):
    """yt-dlp found no usable subtitles (counts as a failed attempt)."""


class SubtitlesBlocked(Exception):
    """yt-dlp was refused by YouTube (bot check, 429): back off, count no attempt."""


class TranscriptEmpty(SubtitlesNotFound):
    """youtube-transcript-api returned only blank snippets: missing, try the fallback."""


class YoutubeUnavailable(Exception):
    """Transient: network failure or HTTP 5xx. Back off the round, count no attempt, so a
    503 window cannot finalise a backlog."""


class _BothMissing(SubtitlesNotFound):
    """Neither library found a transcript; the message already names both causes."""


YtdlpFetch = Callable[[str, list[str]], Transcript]

_IP_BLOCKED_OR_NETWORK_DOWN = (RequestBlocked, SubtitlesBlocked, YoutubeUnavailable,
            requests.exceptions.ConnectionError, requests.exceptions.Timeout)
_YTDLP_CAN_FIX = (NoTranscriptFound, TranscriptsDisabled, TranscriptEmpty)
_MISSING = (CouldNotRetrieveTranscript, SubtitlesNotFound)


_HTTP_STATUS = re.compile(r'(\d{3}) ')


def fetch_transcript(api: Any, video_id: str, languages: list[str]) -> Transcript:
    """Language order first, manual before generated (the library's ``find_transcript``).

    ``YouTubeRequestFailed`` keeps only the text of requests' HTTPError, which starts with the
    status ("503 Server Error: ..."); 5xx becomes ``YoutubeUnavailable``, 4xx stays as is.
    """
    try:
        fetched = api.list(video_id).find_transcript(languages).fetch()
    except YouTubeRequestFailed as exc:
        status = _HTTP_STATUS.match(exc.reason or '')
        if status and int(status.group(1)) >= 500:
            raise YoutubeUnavailable(f'YouTubeRequestFailed: {exc.reason}') from exc
        raise
    text = '\n'.join(t for t in (s.text.strip() for s in fetched.snippets) if t)
    if not text:
        raise TranscriptEmpty(f'blank {fetched.language_code} transcript')
    return Transcript(text, fetched.language_code, fetched.is_generated)


def _causes(exc: BaseException):
    """``exc`` and what it wraps: DownloadError.exc_info, ExtractorError/RequestError.cause,
    ``__cause__``/``__context__``."""
    seen: set[int] = set()
    todo: list[Any] = [exc]
    while todo:
        cur = todo.pop()
        if not isinstance(cur, BaseException) or id(cur) in seen:
            continue
        seen.add(id(cur))
        yield cur
        info = getattr(cur, 'exc_info', None)
        todo += [info[1] if isinstance(info, tuple) and len(info) > 1 else None,
                 getattr(cur, 'cause', None), cur.__cause__, cur.__context__]


def ytdlp_transient(exc: BaseException) -> bool:
    """A yt-dlp network failure or HTTP 5xx anywhere in the error chain."""
    # pylint: disable-next=import-outside-toplevel
    from yt_dlp.networking.exceptions import HTTPError, TransportError
    return any(isinstance(e, TransportError) or (isinstance(e, HTTPError) and e.status >= 500)
               for e in _causes(exc))


def ytdlp_subtitles(video_id: str, languages: list[str], cfg: YoutubeCfg) -> Transcript:
    """Subtitles through yt-dlp (info extraction + one subtitle request; never media). yt_dlp is
    imported here: it is heavy and only this fallback needs it."""
    import yt_dlp  # pylint: disable=import-outside-toplevel

    opts = {'skip_download': True, 'quiet': True, 'no_warnings': True, 'noprogress': True,
            'noplaylist': True, 'cachedir': False, 'socket_timeout': cfg.http_timeout_s,
            'logger': logging.getLogger(f'{__name__}.ytdlp')}
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(cfg.watch_url.format(video_id=video_id), download=False,
                                    process=False)
            picked = pick_subtitle_track(info or {}, languages)
            if picked is None:
                raise SubtitlesNotFound(f'no subtitles in {languages}')
            url, lang, generated = picked
            text = parse_json3(ydl.urlopen(url).read())
    except SubtitlesNotFound:
        raise
    except SoftTimeLimitExceeded:
        raise
    except Exception as exc:  # pylint: disable=broad-exception-caught
        msg = short_error(exc, cfg.error_max_chars)
        if any(marker in str(exc) for marker in cfg.ytdlp_block_markers):
            raise SubtitlesBlocked(msg) from exc
        if ytdlp_transient(exc):
            raise YoutubeUnavailable(msg) from exc
        raise SubtitlesNotFound(msg) from exc
    if not text:
        raise SubtitlesNotFound(f'empty {lang} subtitles')
    return Transcript(text, lang, generated)


def _transcript(api: Any, ytdlp: YtdlpFetch, cfg: YoutubeCfg, video_id: str,
                languages: list[str]) -> Transcript:
    try:
        return fetch_transcript(api, video_id, languages)
    except _YTDLP_CAN_FIX as exc:
        if not cfg.ytdlp_fallback:
            raise
        try:
            return ytdlp(video_id, languages)
        except SubtitlesNotFound as fallback_exc:
            raise _BothMissing(f'{short_error(exc, cfg.error_max_chars)}; yt-dlp: '
                               f'{short_error(fallback_exc, cfg.error_max_chars)}') from exc


def video_item(video: YoutubeVideo, source: Source, fetched_at: datetime) -> Item:
    """The append-only item of a video whose transcript state is final."""
    return Item(item_id=f'yt:{video.video_id}', kind=ItemKind.VIDEO, source_key=source.key,
                author=source.name, published_at=video.published_at, fetched_at=fetched_at,
                title=video.title, text=video.transcript or video.description or video.title,
                url=video.url,
                lang=video.transcript_lang.split('-')[0].lower() if video.transcript else '')


def finish_video(db: Database, video: YoutubeVideo, source: Source, **fields) -> int:
    """Item first, then the state: a crash in between only repeats an idempotent item write.
    The item's ``fetched_at`` is the save time, not the round start (pollers)."""
    final = video.model_copy(update=fields)
    saved = save_items(db, [video_item(final, source, utcnow())])
    set_fields(db, YoutubeVideo, {'video_id': video.video_id}, **fields)
    return saved


def worth_listening(cfg: SpeechCfg, video: YoutubeVideo, now: datetime) -> bool:
    age = now - video.published_at
    return (cfg.enabled and video.listen_attempts < cfg.max_attempts
            and timedelta(hours=cfg.wait_hours) <= age <= timedelta(days=cfg.max_age_days))


def _missed(db: Database, cfg: YoutubeCfg, video: YoutubeVideo, source: Source, now: datetime,
            error: str, *, none_there: bool) -> int:
    """``none_there``: YouTube said so; after another error only ``min_attempts`` make it likely."""
    attempts = video.attempts + 1
    fields = {'attempts': attempts, 'last_attempt_at': now, 'last_error': error}
    if worth_listening(cfg.speech, video, now) and (none_there or attempts >= cfg.min_attempts):
        fields['status'] = YoutubeStatus.TO_LISTEN
    elif attempts >= cfg.min_attempts and now - video.published_at >= timedelta(
            hours=cfg.give_up_hours):
        return finish_video(db, video, source, status=YoutubeStatus.NO_TRANSCRIPT, **fields)
    set_fields(db, YoutubeVideo, {'video_id': video.video_id}, **fields)
    return 0


def _unplayable(db: Database, cfg: YoutubeCfg, video: YoutubeVideo, source: Source,
                now: datetime, error: str) -> int:
    """Not yet airing (or private): note it, count no attempt; give up after days."""
    fields = {'last_attempt_at': now, 'last_error': error}
    if now - video.published_at >= timedelta(days=cfg.unplayable_give_up_days):
        return finish_video(db, video, source, status=YoutubeStatus.NO_TRANSCRIPT, **fields)
    set_fields(db, YoutubeVideo, {'video_id': video.video_id}, **fields)
    return 0


def transcribe_pending(db: Database, cfg: YoutubeCfg, sources: list[Source], transcript_api: Any,
                       ytdlp: YtdlpFetch, now: datetime) -> RoundResult:
    """Try a few pending videos of enabled channels: never-tried first (newest first), then
    least recently tried. A block (the IP is blocked or the network is down: not the video's fault)
    stops the step without counting an attempt. A write that fails counts an attempt, so one that
    always fails (e.g. DocumentTooLarge) cannot wedge every round: the video drops in priority and can
    still be given up. Never fails the round (the channel feeds decide that): blocks and per-video
    failures are fixed notes."""
    result = RoundResult()
    by_channel = {channel_id_of(s): s for s in sources}
    pending = find(db, YoutubeVideo,
                   {'status': YoutubeStatus.PENDING.value, 'channel_id': {'$in': list(by_channel)}},
                   sort=[('last_attempt_at', 1), ('published_at', -1)],
                   limit=cfg.transcripts_per_round)
    for video in pending:
        source = by_channel[video.channel_id]
        key = {'video_id': video.video_id}
        try:
            got = _transcript(transcript_api, ytdlp, cfg, video.video_id,
                              resolve_languages(source.languages, cfg))
        except _IP_BLOCKED_OR_NETWORK_DOWN as exc:
            log.warning('youtube transcripts back off at %s: %r', video.video_id, exc)
            result.skip(TRANSCRIPTS_BLOCKED_NOTE)
            break
        except VideoUnplayable as exc:
            error = short_error(exc, cfg.error_max_chars)
            write = partial(_unplayable, db, cfg, video, source, now, error)
        except _MISSING as exc:
            error = (str(exc)[:cfg.error_max_chars] if isinstance(exc, _BothMissing)
                     else short_error(exc, cfg.error_max_chars))
            write = partial(_missed, db, cfg, video, source, now, error, none_there=True)
        except SoftTimeLimitExceeded:
            raise
        except Exception as exc:  # pylint: disable=broad-exception-caught
            log.exception('youtube transcript %s failed', video.video_id)
            error = short_error(exc, cfg.error_max_chars)
            _note_once(result, TRANSCRIPT_FAILED_NOTE)
            write = partial(_missed, db, cfg, video, source, now, error, none_there=False)
        else:
            write = partial(finish_video, db, video, source, status=YoutubeStatus.TRANSCRIBED,
                            transcript=got.text[:cfg.transcript_max_chars],
                            transcript_lang=got.lang, transcript_generated=got.generated,
                            attempts=video.attempts + 1, last_attempt_at=now, last_error='')
        try:
            result.saved += write()
        except SoftTimeLimitExceeded:
            raise
        except Exception as exc:  # pylint: disable=broad-exception-caught
            log.exception('youtube store %s failed', video.video_id)
            error = short_error(exc, cfg.error_max_chars)
            _note_once(result, TRANSCRIPT_FAILED_NOTE)
            set_fields(db, YoutubeVideo, key, attempts=video.attempts + 1, last_attempt_at=now,
                       last_error=error)
    return result


class _TimeoutSession(requests.Session):
    """youtube-transcript-api calls get/post without a timeout; a half-open connection would
    block the worker forever. Requests without one get ``timeout``."""

    def __init__(self, timeout: float):
        super().__init__()
        self._timeout = timeout

    def request(self, method, url, *args, **kwargs):  # pylint: disable=arguments-differ
        if kwargs.get('timeout') is None:
            kwargs['timeout'] = self._timeout
        return super().request(method, url, *args, **kwargs)


def transcript_client(cfg: YoutubeCfg) -> YouTubeTranscriptApi:
    """The default transcript client: every request has ``cfg.http_timeout_s``."""
    return YouTubeTranscriptApi(http_client=_TimeoutSession(cfg.http_timeout_s))


def _http_fetch(cfg: YoutubeCfg) -> FeedFetch:
    def fetch(url: str) -> bytes:
        resp = requests.get(url, headers={'User-Agent': cfg.user_agent},
                            timeout=cfg.http_timeout_s)
        resp.raise_for_status()
        return resp.content
    return fetch


def run_youtube_round(db: Database, settings: IntelSettings, feed_fetch: FeedFetch | None = None,
                      transcript_api: Any = None, ytdlp: YtdlpFetch | None = None,
                      now: datetime | None = None) -> RoundResult:
    """Poll every enabled channel, then transcribe a few pending videos. Clients injectable.

    ``now`` (tests only) must be naive UTC like every stored datetime; it defaults to
    ``utcnow()``. An aware value would break the age arithmetic against ``published_at``.
    """
    cfg = settings.youtube
    now = now or utcnow()
    sources = find(db, Source, {'kind': SourceKind.YOUTUBE.value, 'enabled': True},
                   sort=[('added_at', 1)])
    polled = poll_channels(db, cfg, sources, feed_fetch or _http_fetch(cfg), now)
    transcribed = transcribe_pending(
        db, cfg, sources, transcript_api if transcript_api is not None else transcript_client(cfg),
        ytdlp or (lambda video_id, languages: ytdlp_subtitles(video_id, languages, cfg)), now)
    return RoundResult(ok=polled.ok and transcribed.ok, saved=polled.saved + transcribed.saved,
                       errors=polled.errors + transcribed.errors,
                       skipped=polled.skipped + transcribed.skipped)
