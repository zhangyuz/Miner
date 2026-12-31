from __future__ import annotations

import io
import logging
import re
from collections.abc import Callable
from datetime import datetime, timedelta

import feedparser
from celery.exceptions import SoftTimeLimitExceeded
from pydantic import ValidationError
from pymongo.database import Database
from requests import HTTPError

from intel.config import IntelSettings
from intel.contracts import Item, ItemKind, RoundResult, Source, SourceKind, StageState, utcnow
from intel.fetch import fetch
from intel.ingest._archive import archive
from intel.ingest.entries import entry_id, entry_original, entry_time, host_of, plain_text
from intel.ingest.halts import halt_item, is_halt, is_table_of_halts, table_of_halts
from intel.redact import redact_urls
from intel.sources import enabled_sources
from intel.store import get, record_reading, save_items, upsert

MAX_ENTRIES_PER_FEED = 100
MAX_TITLE_CHARS = 500
MAX_TEXT_CHARS = 2000
STALE_FEED_HOURS = 96
MAX_ENTRY_AGE_DAYS = 14
FAILING_NOTE_HOURS = 6
FUTURE_TOLERANCE_MINUTES = 10
LONGEST_BACK_OFF = timedelta(hours=1)
NO_NEWS_TITLE = re.compile(
    r'Stock Price & Latest News|Stock Analysis: Prediction|\| Breaking Stock Market News|^[!-~]+$')

FEEDS_STATE = 'feed_times'
_CHARACTER = re.compile(rb'&#(?:x([0-9a-f]+)|([0-9]+));', re.IGNORECASE)
LAST_CHARACTER, HALVES = 0x10FFFF, range(0xD800, 0xE000)

_log = logging.getLogger(__name__)


def _possible(character: re.Match[bytes]) -> bytes:
    number = int(character[1], 16) if character[1] else int(character[2])
    return b'&#xFFFD;' if number in HALVES or number > LAST_CHARACTER else character[0]


def parse_feed(body: bytes, url: str = '') -> feedparser.FeedParserDict:
    if is_table_of_halts(body):
        return table_of_halts(body)
    headers = {'content-location': url} if url else None
    parsed = feedparser.parse(io.BytesIO(_CHARACTER.sub(_possible, body)), response_headers=headers)
    broken = parsed.bozo and not isinstance(parsed.get('bozo_exception'), feedparser.NonXMLContentType)
    if not parsed.entries and (broken or not parsed.version):
        raise ValueError(f'not a feed: {parsed.get("bozo_exception")!r}')
    return parsed


def _entry_item(entry, source: Source, now: datetime, lang: str) -> Item | None:
    if is_halt(entry):
        return halt_item(entry, entry_id(entry), source, now)
    if not (entry.get('id') or entry.get('link')):
        raise ValueError('neither an id nor a link')
    link = entry.get('link', '')
    if not link.startswith(('http://', 'https://')):
        link = ''
    title = plain_text(entry.get('title', ''))
    publisher = entry.get('source') or {}
    aggregator_entry = bool(publisher.get('title'))
    if aggregator_entry:
        title = title.removesuffix(f' - {publisher["title"]}').strip()[:MAX_TITLE_CHARS]
        text = title
        author = host_of(publisher.get('href', ''))
    else:
        title = title[:MAX_TITLE_CHARS]
        text = plain_text(entry.get('summary', '')) or title
        author = host_of(link)
    if not text:
        return None
    stated = entry_time(entry)
    clock_skew = timedelta(minutes=FUTURE_TOLERANCE_MINUTES)
    estimated = stated is None or stated > now + clock_skew
    published = now if estimated else min(stated, now)
    return Item(item_id=entry_id(entry), kind=ItemKind.NEWS,
                source_key=source.key, author=author or source.name, published_at=published,
                fetched_at=now, title=title, text=text[:MAX_TEXT_CHARS], url=link, lang=lang,
                date_estimated=estimated)


def _stale_after(source: Source) -> timedelta:
    return timedelta(hours=source.stale_hours or STALE_FEED_HOURS)


def entries_to_items(parsed, source: Source, now: datetime) -> list[Item]:
    newest = max(filter(None, map(entry_time, parsed.entries)), default=None)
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
    """When each feed was last asked, when it last had entries, since when it fails and since when its site refuses."""

    def __init__(self, db: Database, keys: list[str], now: datetime):
        state = get(db, StageState, name=FEEDS_STATE)
        stored = state.data if state else {}
        self._db, self.now = db, now
        self.asked, self.filled, self.failing, self.refused = (
            {key: at for key, at in stored.get(name, {}).items() if key in keys}
            for name in ('asked', 'filled', 'failing', 'refused'))

    def _is_due(self, source: Source, round_every: timedelta) -> bool:
        if source.fetch_minutes is None or source.key not in self.asked:
            return True
        asked = self.asked[source.key]
        refused_for = asked - self.refused.get(source.key, asked)
        pause = max(timedelta(minutes=source.fetch_minutes), min(refused_for, LONGEST_BACK_OFF))
        return self.now - asked >= pause - round_every / 2

    def due(self, sources: list[Source], round_every: timedelta) -> list[Source]:
        """Of the feeds of one site that have an interval of their own only the one that waits longest."""
        due = [s for s in sources if self._is_due(s, round_every)]
        waiting = sorted((s for s in due if s.fetch_minutes), key=lambda s: self.asked.get(s.key, datetime.min))
        turns = {host_of(s.url): s.key for s in reversed(waiting)}
        return [s for s in due if not s.fetch_minutes or turns[host_of(s.url)] == s.key]

    def save(self) -> None:
        upsert(self._db, StageState(name=FEEDS_STATE, data={
            'asked': self.asked, 'filled': self.filled, 'failing': self.failing, 'refused': self.refused}))


def _collect(db: Database, source: Source, body: bytes, read_at: datetime, times: _FeedTimes,
             result: RoundResult) -> None:
    parsed = parse_feed(body, source.url)
    archive(db, parsed.entries, lambda entry: [entry_original(entry, source, read_at, entry_id(entry))], result)
    items = entries_to_items(parsed, source, read_at)
    filled_at = read_at if parsed.entries else times.filled.get(source.key, read_at)
    times.filled[source.key] = filled_at
    if read_at - filled_at > _stale_after(source):
        raise ValueError(f'no entries since {filled_at:%Y-%m-%d %H:%M} UTC')
    record_reading(db, source, read_at)
    result.saved += save_items(db, items)


def run_news_round(db: Database, settings: IntelSettings, fetch: Callable[[str], bytes] = fetch,
                   clock: Callable[[], datetime] | None = None) -> RoundResult:
    result, errors, clock = RoundResult(), {}, clock or utcnow
    sources = enabled_sources(db, SourceKind.RSS)
    times = _FeedTimes(db, [s.key for s in sources], clock())
    due = times.due(sources, timedelta(minutes=settings.cadence.news_minutes))
    for source in due:
        times.asked[source.key] = times.now
        try:
            body = fetch(source.url)
            times.refused.pop(source.key, None)
            _collect(db, source, body, clock(), times, result)
        except SoftTimeLimitExceeded:
            raise
        except Exception as exc:  # pylint: disable=broad-exception-caught
            errors[source.key] = redact_urls(f'{source.key}: {exc!r}')
            _log.warning('source failed: %s', errors[source.key])
            if isinstance(exc, HTTPError):
                times.refused.setdefault(source.key, times.now)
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
