"""YouTube collector: channel RSS feeds -> videos -> transcripts -> one item per video.

A round (``run_youtube_round``) polls every enabled ``youtube`` source's RSS feed and records
new videos as ``YoutubeVideo`` (pending), then works on a few pending videos: transcript via
youtube-transcript-api, yt-dlp auto-subtitles as fallback when the first finds none. A video
gets its ``yt:<video_id>`` item only once its state is final (transcribed / no_transcript),
because items are append-only and could never receive a later transcript.
"""
from __future__ import annotations

import json
import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime

import feedparser
from pymongo.database import Database

from intel.config.defaults import YoutubeCfg
from intel.contracts import RoundResult, Source, YoutubeVideo
from intel.store import insert_new

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Transcript:
    text: str
    lang: str
    generated: bool


# ---------------------------------------------------------------- pure helpers

def parse_channel_feed(xml: bytes | str, channel_id: str, now: datetime) -> list[YoutubeVideo]:
    """Videos of one channel's Atom feed. ``ValueError`` if the feed is unreadable."""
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
            channel_id=entry.get('yt_channelid') or channel_id,
            title=entry.get('title', ''),
            description=entry.get('summary', ''),          # feedparser's home for media:description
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


# ---------------------------------------------------------------- feed polling

FeedFetch = Callable[[str], bytes]
_KEY_PREFIX = 'yt:'


def channel_id_of(source: Source) -> str:
    return source.key.removeprefix(_KEY_PREFIX)


def poll_channels(db: Database, cfg: YoutubeCfg, sources: list[Source], feed_fetch: FeedFetch,
                  now: datetime) -> RoundResult:
    """Record each enabled channel's new videos as pending. One channel failing skips only it."""
    result = RoundResult()
    for source in sources:
        channel_id = channel_id_of(source)
        try:
            videos = parse_channel_feed(feed_fetch(cfg.feed_url.format(channel_id=channel_id)),
                                        channel_id, now)
            added = insert_new(db, videos)
        except Exception as exc:  # pylint: disable=broad-exception-caught
            log.warning('youtube feed %s failed: %r', source.key, exc)
            result.fail(f'{source.key}: {short_error(exc, cfg.error_max_chars)}')
            continue
        if added:
            log.info('youtube %s: %d new videos', source.key, added)
    return result
