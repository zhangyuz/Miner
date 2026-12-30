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

from intel.contracts import Source, YoutubeVideo
from intel.fetch import fetch
from intel.ingest._public_web import save_public
from intel.ingest.entries import entry_time
from intel.ingest.youtube import MAX_LISTEN_MINUTES

log = logging.getLogger(__name__)

SAME_TITLE = 0.6
EARLIER, LATER = timedelta(hours=6), timedelta(hours=48)
MAX_FEED_BYTES = 20_000_000
MAX_EPISODE_BYTES = 200_000_000
EPISODE_DEADLINE_S = 900.0

_HASHTAG = re.compile(r'#\w+')
_NO_LETTER = re.compile(r'\W+')


def _plain(title: str) -> str:
    return _NO_LETTER.sub('', _HASHTAG.sub('', title)).lower()


def _seconds(length: str) -> int:
    return sum(int(part or 0) * 60 ** place for place, part in enumerate(reversed(length.split(':'))))


def _address(entry: Any) -> str:
    return next((enclosure['href'] for enclosure in entry.get('enclosures', []) if enclosure.get('href')), '')


def _may_be(entry: Any, video: YoutubeVideo) -> bool:
    published = entry_time(entry)
    return bool(published and -EARLIER <= published - video.published_at <= LATER and _address(entry)
                and _seconds(entry.get('itunes_duration', '')) <= MAX_LISTEN_MINUTES * 60)


def episode_url(video: YoutubeVideo, feed: bytes) -> str | None:
    title = _plain(video.title)
    alike = [(SequenceMatcher(None, title, _plain(entry.get('title', '')), autojunk=False).ratio(), _address(entry))
             for entry in feedparser.parse(feed).entries if title and _may_be(entry, video)]
    likeness, url = max(alike, default=(0.0, ''))
    return url if likeness >= SAME_TITLE else None


def episode_audio(video: YoutubeVideo, source: Source, folder: Path,
                  read_feed: Callable[[str, int], bytes] = fetch) -> Path | None:
    if not source.podcast_url:
        return None
    audio = folder / 'episode'
    try:
        url = episode_url(video, read_feed(source.podcast_url, MAX_FEED_BYTES))
        if url is None:
            return None
        save_public(url, audio, MAX_EPISODE_BYTES, EPISODE_DEADLINE_S)
    except SoftTimeLimitExceeded:
        raise
    except Exception:  # pylint: disable=broad-exception-caught
        log.exception('the podcast of %s has no audio for %s', source.name, video.video_id)
        audio.unlink(missing_ok=True)
        return None
    log.info('youtube %s: heard from its podcast', video.video_id)
    return audio
