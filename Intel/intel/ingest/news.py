from __future__ import annotations

import hashlib
import io
import logging
import re
from collections.abc import Callable
from datetime import datetime, timedelta
from html.parser import HTMLParser
from urllib.parse import urlparse

import feedparser
from celery.exceptions import SoftTimeLimitExceeded
from pydantic import ValidationError
from pymongo.database import Database

from intel.config import IntelSettings
from intel.contracts import Item, ItemKind, RoundResult, Source, SourceKind, StageState, utcnow
from intel.fetch import fetch
from intel.ingest.halts import halt_item, is_halt
from intel.redact import redact_urls
from intel.sources import enabled_sources
from intel.store import get, save_items, upsert

MAX_ENTRIES_PER_FEED = 100
MAX_TITLE_CHARS = 500
MAX_TEXT_CHARS = 2000
STALE_FEED_HOURS = 96
MAX_ENTRY_AGE_DAYS = 14
FAILING_NOTE_HOURS = 6
FUTURE_TOLERANCE_MINUTES = 10
NO_NEWS_TITLE = re.compile(
    r'Stock Price & Latest News|Stock Analysis: Prediction|\| Breaking Stock Market News|^[!-~]+$')

FEEDS_STATE = 'feed_times'
_SPACE = re.compile(r'\s+')

_log = logging.getLogger(__name__)


def parse_feed(body: bytes, url: str = '') -> feedparser.FeedParserDict:
    headers = {'content-location': url} if url else None
    parsed = feedparser.parse(io.BytesIO(body), response_headers=headers)
    broken = parsed.bozo and not isinstance(parsed.get('bozo_exception'), feedparser.NonXMLContentType)
    if not parsed.entries and (broken or not parsed.version):
        raise ValueError(f'not a feed: {parsed.get("bozo_exception")!r}')
    return parsed


class _TextOnly(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []

    def handle_data(self, data: str) -> None:
        self.parts.append(data)


def _plain(html: str) -> str:
    parser = _TextOnly()
    parser.feed(html)
    parser.close()
    return _SPACE.sub(' ', ' '.join(parser.parts)).strip()


def _entry_time(entry) -> datetime | None:
    parsed = entry.get('published_parsed') or entry.get('updated_parsed')
    return datetime(*parsed[:6]) if parsed else None


def _host(url: str) -> str:
    host = (urlparse(url).hostname or '').lower()
    return host.removeprefix('www.')


def _entry_item(entry, source: Source, now: datetime, lang: str) -> Item | None:
    if is_halt(entry):
        return halt_item(entry, source, now)
    ident = entry.get('id') or entry.get('link')
    if not ident:
        raise ValueError('neither an id nor a link')
    link = entry.get('link', '')
    if not link.startswith(('http://', 'https://')):
        link = ''
    title = _plain(entry.get('title', ''))
    publisher = entry.get('source') or {}
    aggregator_entry = bool(publisher.get('title'))
    if aggregator_entry:
        title = title.removesuffix(f' - {publisher["title"]}').strip()[:MAX_TITLE_CHARS]
        text = title
        author = _host(publisher.get('href', ''))
    else:
        title = title[:MAX_TITLE_CHARS]
        text = _plain(entry.get('summary', '')) or title
        author = _host(link)
    if not text:
        return None
    stated = _entry_time(entry)
    clock_skew = timedelta(minutes=FUTURE_TOLERANCE_MINUTES)
    estimated = stated is None or stated > now + clock_skew
    published = now if estimated else min(stated, now)
    return Item(item_id='rss:' + hashlib.sha1(ident.encode()).hexdigest(), kind=ItemKind.NEWS,
                source_key=source.key, author=author or source.name, published_at=published,
                fetched_at=now, title=title, text=text[:MAX_TEXT_CHARS], url=link, lang=lang,
                date_estimated=estimated)


def _stale_after(source: Source) -> timedelta:
    return timedelta(hours=source.stale_hours or STALE_FEED_HOURS)


def entries_to_items(parsed, source: Source, now: datetime) -> list[Item]:
    newest = max(filter(None, map(_entry_time, parsed.entries)), default=None)
    if newest is not None and now - newest > _stale_after(source):
        raise ValueError(f'stale feed: newest entry {newest:%Y-%m-%d %H:%M} UTC')
    lang = (parsed.feed.get('language') or '').split('-')[0].strip().lower()
    oldest = now - timedelta(days=MAX_ENTRY_AGE_DAYS)
    items, malformed, good = [], 0, 0
    for entry in parsed.entries:
        try:
            item = _entry_item(entry, source, now, lang)
        except (ValidationError, TypeError, ValueError, KeyError) as exc:
            _log.warning('%s: skipped a malformed entry: %r', source.key, exc)
            malformed += 1
            continue
        if item is None:
            continue
        good += 1
        if item.published_at >= oldest and not NO_NEWS_TITLE.search(item.title):
            items.append(item)
    if malformed and not good:
        raise ValueError(f'none of its {malformed} news entries can be read')
    items.sort(key=lambda i: i.published_at, reverse=True)
    return items[:MAX_ENTRIES_PER_FEED]


class _FeedTimes:
    """When each feed was last asked, when it last had entries and since when it fails."""

    def __init__(self, db: Database, keys: list[str], now: datetime):
        state = get(db, StageState, name=FEEDS_STATE)
        stored = state.data if state else {}
        self._db, self.now = db, now
        self.asked, self.filled, self.failing = (
            {key: at for key, at in stored.get(name, {}).items() if key in keys}
            for name in ('asked', 'filled', 'failing'))

    def due(self, source: Source, round_every: timedelta) -> bool:
        if source.fetch_minutes is None or source.key not in self.asked:
            return True
        return self.now - self.asked[source.key] >= timedelta(minutes=source.fetch_minutes) - round_every / 2

    def save(self) -> None:
        upsert(self._db, StageState(name=FEEDS_STATE, data={
            'asked': self.asked, 'filled': self.filled, 'failing': self.failing}))


def _collect(db: Database, source: Source, body: bytes, times: _FeedTimes) -> int:
    parsed = parse_feed(body, source.url)
    items = entries_to_items(parsed, source, times.now)
    filled_at = times.now if parsed.entries else times.filled.get(source.key, times.now)
    times.filled[source.key] = filled_at
    if times.now - filled_at > _stale_after(source):
        raise ValueError(f'no entries since {filled_at:%Y-%m-%d %H:%M} UTC')
    return save_items(db, items)


def run_news_round(db: Database, settings: IntelSettings, fetch: Callable[[str], bytes] = fetch,
                   now: datetime | None = None) -> RoundResult:
    result, errors = RoundResult(), {}
    sources = enabled_sources(db, SourceKind.RSS)
    times = _FeedTimes(db, [s.key for s in sources], now or utcnow())
    due = [s for s in sources if times.due(s, timedelta(minutes=settings.cadence.news_minutes))]
    for source in due:
        times.asked[source.key] = times.now
        try:
            result.saved += _collect(db, source, fetch(source.url), times)
        except SoftTimeLimitExceeded:
            raise
        except Exception as exc:  # pylint: disable=broad-exception-caught
            errors[source.key] = redact_urls(f'{source.key}: {exc!r}')
            _log.warning('source failed: %s', errors[source.key])
        else:
            times.failing.pop(source.key, None)
    most_fail = 2 * len(errors) > len(due)
    for key, error in errors.items():
        if most_fail:
            result.fail(error)
            times.failing.pop(key, None)
        elif times.now - times.failing.setdefault(key, times.now) >= timedelta(hours=FAILING_NOTE_HOURS):
            result.skip(f'news: the feed {key.removeprefix("rss:")} has failed for more than '
                        f'{FAILING_NOTE_HOURS} hours while others work')
    times.save()
    return result
