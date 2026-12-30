"""A video gets its item only in its final state: items are append-only and could not receive a later transcript."""
from __future__ import annotations

import json
import logging
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

import feedparser
import requests
from celery.exceptions import SoftTimeLimitExceeded
from pymongo.database import Database
from youtube_transcript_api import (CouldNotRetrieveTranscript, NoTranscriptFound, RequestBlocked,
                                    TranscriptsDisabled, VideoUnplayable, YouTubeRequestFailed,
                                    YouTubeTranscriptApi)

from intel.config import IntelSettings
from intel.contracts import (Item, ItemKind, RoundResult, Source, SourceKind, YoutubeStatus,
                             YoutubeVideo, utcnow)
from intel.fetch import fetch
from intel.ingest._archive import archive
from intel.ingest._refusals import SUBTITLES, Refusals
from intel.ingest._tally import SourceTally
from intel.ingest.entries import entry_original, entry_time
from intel.originals import Original, OriginalPart, Reading
from intel.sources import channel_id_of, enabled_sources
from intel.store import count, find, insert_new, record_reading, save_items, save_originals, set_fields

log = logging.getLogger(__name__)

ASK_EVERY = timedelta(minutes=50)
LISTEN_AFTER = timedelta(hours=2.5)
MAX_LISTEN_ATTEMPTS = 3
MAX_EPISODE_ATTEMPTS = 2
LISTEN_MAX_AGE_DAYS = 7
MAX_LISTEN_MINUTES = 120
FEED_URL = 'https://www.youtube.com/feeds/videos.xml?channel_id={channel_id}'
WATCH_URL = 'https://www.youtube.com/watch?v={video_id}'
HTTP_TIMEOUT_S = 20.0
TRANSCRIPTS_PER_ROUND = 5
GIVE_UP_HOURS = 24
MIN_ATTEMPTS = 3
GIVE_UP_REFUSED_DAYS = 7
LANGUAGE_SETS = {
    'zh': ['zh-Hans', 'zh-CN', 'zh', 'zh-Hant', 'zh-TW', 'en'],
    'en': ['en', 'en-US', 'en-GB'],
}
DEFAULT_LANGUAGE_SET = 'zh'
BLOCK_MARKERS = ["not a bot", 'HTTP Error 429', 'Too Many Requests']
ERROR_CHARS = 300
TRANSCRIPT_CHARS = 2_000_000

UNREAD_TOO_LONG = timedelta(hours=12)
CHANNEL_UNREAD_NOTE = 'youtube: the list of a channel has never been read or not for 12 hours; see the log'
TRANSCRIPTS_BLOCKED_NOTE = 'youtube: transcripts blocked or YouTube unavailable for hours; they wait'
TRANSCRIPT_FAILED_NOTE = 'youtube: a video could not be transcribed or stored; see the log'


@dataclass(frozen=True)
class Transcript:
    text: str
    lang: str
    generated: bool


def channel_entries(xml: bytes | str) -> list[Any]:
    feed = feedparser.parse(xml)
    if feed.bozo and not feed.entries:
        raise ValueError(f'unreadable channel feed: {feed.get("bozo_exception")!r}')
    return [entry for entry in feed.entries if entry.get('yt_videoid')]


def new_video(entry: Any, channel_id: str, now: datetime) -> YoutubeVideo:
    return YoutubeVideo(video_id=entry.yt_videoid, channel_id=channel_id, title=entry.get('title', ''),
                        description=entry.get('summary', ''), url=entry.get('link', ''),
                        published_at=entry_time(entry) or now)


def resolve_languages(source_langs: list[str]) -> list[str]:
    out: list[str] = []
    for entry in source_langs or [DEFAULT_LANGUAGE_SET]:
        for code in LANGUAGE_SETS.get(entry, [entry]):
            if code not in out:
                out.append(code)
    return out


def _json3_url(formats: list[dict]) -> str | None:
    return next((f['url'] for f in formats if f.get('ext') == 'json3' and f.get('url')), None)


def pick_subtitle_track(info: dict, languages: list[str]) -> tuple[str, str, bool] | None:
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
    lines = []
    for event in json.loads(data).get('events') or []:
        line = ''.join(seg.get('utf8', '') for seg in event.get('segs') or []).strip()
        if line:
            lines.append(line)
    return '\n'.join(lines)


def short_error(exc: BaseException) -> str:
    cause = getattr(exc, 'cause', None)
    text = cause if isinstance(cause, str) and cause.strip() else str(exc)
    first = next((ln.strip() for ln in text.splitlines() if ln.strip()), '')
    return f'{type(exc).__name__}: {first}'[:ERROR_CHARS]


FeedFetch = Callable[[str], bytes]


def _archive_listing(db: Database, entries: list[Any], source: Source, now: datetime, result: RoundResult) -> None:
    archive(db, entries, lambda entry: [entry_original(entry, source, now, f'yt:{entry.yt_videoid}')], result)


def _unread_too_long(db: Database, source: Source, now: datetime) -> bool:
    return not count(db, Reading, {'source_key': source.key, 'until': {'$gt': now - UNREAD_TOO_LONG}})


def poll_channels(db: Database, sources: list[Source], feed_fetch: FeedFetch,
                  clock: Callable[[], datetime]) -> RoundResult:
    result = RoundResult()
    tally = SourceTally(CHANNEL_UNREAD_NOTE, log)
    for source in sources:
        channel_id = channel_id_of(source)
        try:
            entries = channel_entries(feed_fetch(FEED_URL.format(channel_id=channel_id)))
            now = clock()
            _archive_listing(db, entries, source, now, result)
            added = insert_new(db, [new_video(e, channel_id, now) for e in entries])
            record_reading(db, source, now)
        except SoftTimeLimitExceeded:
            raise
        except Exception as exc:  # pylint: disable=broad-exception-caught
            tally.failure(f'{source.key}: {short_error(exc)}', _unread_too_long(db, source, clock()))
            continue
        tally.success()
        if added:
            log.info('youtube %s: %d new videos', source.key, added)
    tally.settle(result)
    return result


class SubtitlesNotFound(Exception):
    pass


class SubtitlesBlocked(Exception):
    pass


class TranscriptEmpty(SubtitlesNotFound):
    pass


class YoutubeUnavailable(Exception):
    """Counts no attempt, so that an outage of YouTube cannot give up a whole backlog."""


YtdlpFetch = Callable[[str, list[str]], Transcript]

_REFUSED = (RequestBlocked, SubtitlesBlocked)
_UNREACHABLE = (YoutubeUnavailable, requests.exceptions.ConnectionError, requests.exceptions.Timeout)
_YTDLP_CAN_FIX = (NoTranscriptFound, TranscriptsDisabled, TranscriptEmpty)
_MISSING = (CouldNotRetrieveTranscript, SubtitlesNotFound)


_HTTP_STATUS = re.compile(r'(\d{3}) ')


def fetch_transcript(api: Any, video_id: str, languages: list[str]) -> Transcript:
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
    # pylint: disable-next=import-outside-toplevel
    from yt_dlp.networking.exceptions import HTTPError, TransportError
    return any(isinstance(e, TransportError) or (isinstance(e, HTTPError) and e.status >= 500)
               for e in _causes(exc))


def ytdlp_subtitles(video_id: str, languages: list[str]) -> Transcript:
    import yt_dlp  # pylint: disable=import-outside-toplevel

    opts = {'skip_download': True, 'quiet': True, 'no_warnings': True, 'noprogress': True,
            'noplaylist': True, 'cachedir': False, 'socket_timeout': HTTP_TIMEOUT_S,
            'logger': logging.getLogger(f'{__name__}.ytdlp')}
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(WATCH_URL.format(video_id=video_id), download=False,
                                    process=False)
            picked = pick_subtitle_track(info or {}, languages)
            if picked is None:
                raise SubtitlesNotFound(f'no subtitles in {languages}')
            url, lang, generated = picked
            text = parse_json3(ydl.urlopen(url).read())
    except (SubtitlesNotFound, SoftTimeLimitExceeded):
        raise
    except Exception as exc:  # pylint: disable=broad-exception-caught
        msg = short_error(exc)
        if any(marker in str(exc) for marker in BLOCK_MARKERS):
            raise SubtitlesBlocked(msg) from exc
        if ytdlp_transient(exc):
            raise YoutubeUnavailable(msg) from exc
        raise SubtitlesNotFound(msg) from exc
    if not text:
        raise SubtitlesNotFound(f'empty {lang} subtitles')
    return Transcript(text, lang, generated)


def _transcript(api: Any, ytdlp: YtdlpFetch, video_id: str, languages: list[str]) -> Transcript:
    try:
        return fetch_transcript(api, video_id, languages)
    except _YTDLP_CAN_FIX as exc:
        try:
            return ytdlp(video_id, languages)
        except SubtitlesNotFound as fallback_exc:
            raise SubtitlesNotFound(f'{short_error(exc)}; yt-dlp: {short_error(fallback_exc)}') from exc


def video_item(video: YoutubeVideo, source: Source, fetched_at: datetime) -> Item:
    return Item(item_id=f'yt:{video.video_id}', kind=ItemKind.VIDEO, source_key=source.key,
                author=source.name, published_at=video.published_at, fetched_at=fetched_at,
                title=video.title, text=video.transcript or video.description or video.title,
                url=video.url,
                lang=video.transcript_lang.split('-')[0].lower() if video.transcript else '')


def finish_video(db: Database, video: YoutubeVideo, source: Source, **fields) -> int:
    final, now = video.model_copy(update=fields), utcnow()
    if final.transcript:
        save_originals(db, [Original(
            item_id=f'yt:{final.video_id}', part=OriginalPart.TRANSCRIPT, source_key=source.key, fetched_at=now,
            published_at=final.published_at, author=source.name, author_name=source.name, title=final.title,
            text=final.transcript, url=final.url, lang=final.transcript_lang,
            raw={'generated': final.transcript_generated})])
    saved = save_items(db, [video_item(final, source, now)])
    set_fields(db, YoutubeVideo, {'video_id': video.video_id}, **fields)
    return saved


def worth_listening(settings: IntelSettings, video: YoutubeVideo, now: datetime) -> bool:
    age = now - video.published_at
    return (settings.speech.enabled and video.listen_attempts < MAX_LISTEN_ATTEMPTS
            and LISTEN_AFTER <= age <= timedelta(days=LISTEN_MAX_AGE_DAYS))


def may_be_in_podcast(video: YoutubeVideo, source: Source) -> bool:
    return bool(source.podcast_url) and video.episode_attempts < MAX_EPISODE_ATTEMPTS


def _missed(db: Database, settings: IntelSettings, video: YoutubeVideo, source: Source, now: datetime,
            error: BaseException) -> int:
    key, age = {'video_id': video.video_id}, now - video.published_at
    refused_since = (video.refused_since or now) if isinstance(error, _REFUSED) else None
    if refused_since or isinstance(error, VideoUnplayable):
        attempts = video.attempts
        give_up = now - (refused_since or video.published_at) >= timedelta(days=GIVE_UP_REFUSED_DAYS)
    else:
        attempts = video.attempts + 1
        give_up = attempts >= MIN_ATTEMPTS and age >= timedelta(hours=GIVE_UP_HOURS)
        if worth_listening(settings, video, now) and (isinstance(error, _MISSING) or attempts >= MIN_ATTEMPTS):
            set_fields(db, YoutubeVideo, key, status=YoutubeStatus.TO_LISTEN)
            give_up = False
    set_fields(db, YoutubeVideo, key, attempts=attempts, last_attempt_at=now, last_error=short_error(error),
               refused_since=refused_since)
    return finish_video(db, video, source, status=YoutubeStatus.NO_TRANSCRIPT) if give_up else 0


def _due(db: Database, sources: list[Source], now: datetime, limit: int = 0) -> list[YoutubeVideo]:
    rested = {'$lte': now - ASK_EVERY}
    return find(db, YoutubeVideo,
                {'status': YoutubeStatus.PENDING.value, 'channel_id': {'$in': [channel_id_of(s) for s in sources]},
                 '$or': [{'last_attempt_at': rested}, {'last_attempt_at': None, 'published_at': rested}]},
                sort=[('last_attempt_at', 1), ('published_at', -1)], limit=limit)


def _hear_podcasts(db: Database, settings: IntelSettings, by_channel: dict[str, Source], now: datetime) -> None:
    for video in _due(db, list(by_channel.values()), now):
        if worth_listening(settings, video, now) and may_be_in_podcast(video, by_channel[video.channel_id]):
            set_fields(db, YoutubeVideo, {'video_id': video.video_id}, status=YoutubeStatus.TO_LISTEN)


def transcribe_pending(db: Database, settings: IntelSettings, sources: list[Source], transcript_api: Any,
                       ytdlp: YtdlpFetch, now: datetime) -> RoundResult:
    result, by_channel, refusals = RoundResult(), {channel_id_of(s): s for s in sources}, Refusals(db, SUBTITLES, now)
    if refusals.paused:
        _hear_podcasts(db, settings, by_channel, now)
        return result
    for video in _due(db, sources, now, TRANSCRIPTS_PER_ROUND):
        source = by_channel[video.channel_id]
        try:
            got = _transcript(transcript_api, ytdlp, video.video_id, resolve_languages(source.languages))
            result.saved += finish_video(
                db, video, source, status=YoutubeStatus.TRANSCRIBED, transcript=got.text[:TRANSCRIPT_CHARS],
                transcript_lang=got.lang, transcript_generated=got.generated, attempts=video.attempts + 1,
                last_attempt_at=now, last_error='')
        except _REFUSED + _UNREACHABLE as exc:
            log.warning('youtube transcripts back off at %s: %r', video.video_id, exc)
            refused = isinstance(exc, _REFUSED)
            if refusals.failed(refused):
                result.skip(TRANSCRIPTS_BLOCKED_NOTE)
            if refused:
                result.saved += _missed(db, settings, video, source, now, exc)
            break
        except SoftTimeLimitExceeded:
            raise
        except Exception as exc:  # pylint: disable=broad-exception-caught
            if not isinstance(exc, _MISSING):
                log.exception('youtube transcript %s failed', video.video_id)
                result.skip(TRANSCRIPT_FAILED_NOTE)
            result.saved += _missed(db, settings, video, source, now, exc)
        refusals.answered()
    return result


class _TimeoutSession(requests.Session):
    """Without a timeout a half-open connection blocks the worker for good."""

    def __init__(self, timeout: float):
        super().__init__()
        self._timeout = timeout

    def request(self, method, url, *args, **kwargs):  # pylint: disable=arguments-differ
        if kwargs.get('timeout') is None:
            kwargs['timeout'] = self._timeout
        return super().request(method, url, *args, **kwargs)


def run_youtube_round(db: Database, settings: IntelSettings, feed_fetch: FeedFetch = fetch, transcript_api: Any = None,
                      ytdlp: YtdlpFetch | None = None, clock: Callable[[], datetime] | None = None) -> RoundResult:
    clock = clock or utcnow
    now, sources = clock(), enabled_sources(db, SourceKind.YOUTUBE)
    polled = poll_channels(db, sources, feed_fetch, clock)
    api = transcript_api or YouTubeTranscriptApi(http_client=_TimeoutSession(HTTP_TIMEOUT_S))
    transcribed = transcribe_pending(db, settings, sources, api, ytdlp or ytdlp_subtitles, now)
    return RoundResult(ok=polled.ok and transcribed.ok, saved=polled.saved + transcribed.saved,
                       errors=polled.errors + transcribed.errors, skipped=polled.skipped + transcribed.skipped)
