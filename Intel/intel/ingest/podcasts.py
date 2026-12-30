from __future__ import annotations

import logging
import re
from collections.abc import Callable
from datetime import timedelta
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any

import feedparser
from celery.exceptions import SoftTimeLimitExceeded
from pymongo.database import Database

from intel.contracts import Source, YoutubeVideo
from intel.fetch import fetch
from intel.ingest._public_web import save_public
from intel.ingest.entries import entry_time
from intel.ingest.youtube import MAX_LISTEN_MINUTES
from intel.store import find, set_fields

log = logging.getLogger(__name__)

SAME_TITLE = 0.6
EARLIER, LATER = timedelta(hours=6), timedelta(hours=48)
MAX_FEED_BYTES = 20_000_000
MAX_EPISODE_BYTES = 200_000_000
EPISODE_DEADLINE_S = 900.0
MAX_EPISODE_ATTEMPTS = 2

_HASHTAG = re.compile(r'#\w+')
_NO_LETTER = re.compile(r'\W+')


def _plain(title: str) -> str:
    return _NO_LETTER.sub('', _HASHTAG.sub('', title)).lower()


def _seconds(length: str) -> float:
    try:
        return sum(float(part or 0) * 60 ** place for place, part in enumerate(reversed(length.split(':'))))
    except ValueError:
        return 0


def _address(entry: Any) -> str:
    return next((enclosure['href'] for enclosure in entry.get('enclosures', []) if enclosure.get('href')), '')


def _may_be(entry: Any, video: YoutubeVideo) -> bool:
    published = entry_time(entry)
    return bool(published and -EARLIER <= published - video.published_at <= LATER and _address(entry)
                and _seconds(entry.get('itunes_duration', '')) <= MAX_LISTEN_MINUTES * 60)


def _likeness(title: str, of_episode: str) -> float:
    title = _plain(title)
    return SequenceMatcher(None, title, _plain(of_episode), autojunk=False).ratio() if title else 0.0


def episode_url(video: YoutubeVideo, other_titles: list[str], feed: bytes) -> str | None:
    """An episode belongs to the video most like it: the first part is out while the second is still missing."""
    alike = [(_likeness(video.title, title), title, _address(entry)) for entry in feedparser.parse(feed).entries
             if _may_be(entry, video) and (title := entry.get('title', ''))]
    likeness, title, url = max(alike, default=(0.0, '', ''))
    if likeness < SAME_TITLE or any(_likeness(other, title) >= likeness for other in other_titles):
        return None
    return url


def _titles_near(db: Database, video: YoutubeVideo) -> list[str]:
    near = EARLIER + LATER
    return [other.title for other in find(db, YoutubeVideo, {
        'channel_id': video.channel_id, 'video_id': {'$ne': video.video_id},
        'published_at': {'$gte': video.published_at - near, '$lte': video.published_at + near}}, omit=('transcript',))]


def episode_audio(db: Database, video: YoutubeVideo, source: Source, folder: Path,
                  read_feed: Callable[[str, int], bytes] = fetch) -> Path | None:
    if not source.podcast_url:
        return None
    audio = folder / 'episode'
    try:
        url = episode_url(video, _titles_near(db, video), read_feed(source.podcast_url, MAX_FEED_BYTES))
        if url is None:
            return None
        set_fields(db, YoutubeVideo, {'video_id': video.video_id}, episode_attempts=video.episode_attempts + 1)
        save_public(url, audio, MAX_EPISODE_BYTES, EPISODE_DEADLINE_S)
    except SoftTimeLimitExceeded:
        raise
    except Exception:  # pylint: disable=broad-exception-caught
        log.exception('the podcast of %s has no audio for %s', source.name, video.video_id)
        audio.unlink(missing_ok=True)
        return None
    log.info('youtube %s: its podcast has the audio', video.video_id)
    return audio
