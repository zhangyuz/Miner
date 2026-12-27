"""News RSS collector: every enabled ``rss`` source -> ``news`` items in ``intel_item``.

One round fetches each feed that is due (``Source.fetch_minutes``; requests, timeout and user agent from
``NewsCfg``), parses it with feedparser and stores new entries with ``save_items``. A feed that fails does not stop the
others; it is logged, and named in a skipped note once it has failed for ``news.failing_note_hours``. Mapping rules: see
the WP1.2 plan, Decisions 4-10; trade halts: ``intel.ingest.halts``.
"""
from __future__ import annotations

import hashlib
import io
import logging
import re
import time
from collections.abc import Callable, Collection
from datetime import datetime, timedelta
from html.parser import HTMLParser
from urllib.parse import urlparse

import feedparser
import requests
from celery.exceptions import SoftTimeLimitExceeded
from pydantic import ValidationError
from pymongo.database import Database

from intel.config import IntelSettings
from intel.config.defaults import NewsCfg
from intel.contracts import Item, ItemKind, RoundResult, Source, SourceKind, StageState, utcnow
from intel.ingest._tally import SourceTally
from intel.ingest.halts import halt_item, is_halt
from intel.sources import enabled_sources
from intel.store import get, save_items, upsert

_log = logging.getLogger(__name__)
FEEDS_STATE = 'news_feeds'
_SPACE = re.compile(r'\s+')
_CHUNK_BYTES = 64 * 1024


def fetch_feed(url: str, cfg: NewsCfg) -> bytes:
    """GET a feed body, bounded in size (``max_body_bytes``) and wall-clock time
    (``total_timeout_s``; ``timeout_s`` alone bounds each read, not a slow trickle). ``read1`` returns what has
    arrived; ``iter_content`` would wait for a whole chunk without a look at the clock."""
    deadline = time.monotonic() + cfg.total_timeout_s
    resp = requests.get(url, timeout=cfg.timeout_s, headers={'User-Agent': cfg.user_agent},
                        stream=True)
    try:
        resp.raise_for_status()
        chunks, size = [], 0
        while chunk := resp.raw.read1(_CHUNK_BYTES, decode_content=True):
            size += len(chunk)
            if size > cfg.max_body_bytes:
                raise ValueError(f'response over {cfg.max_body_bytes} bytes')
            if time.monotonic() > deadline:
                raise TimeoutError(f'response not complete within {cfg.total_timeout_s:g} s')
            chunks.append(chunk)
        return b''.join(chunks)
    finally:
        resp.close()


def parse_feed(body: bytes, url: str = '') -> feedparser.FeedParserDict:
    """Parse a feed body. A BytesIO, so feedparser never treats the body as a URL or path. It also calls a body
    without its HTTP content type broken (``NonXMLContentType``), which says nothing about the feed."""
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
    """Text of ``html``: entities decoded, tags dropped."""
    parser = _TextOnly()
    parser.feed(html)
    parser.close()
    return _SPACE.sub(' ', ' '.join(parser.parts)).strip()


def _entry_time(entry) -> datetime | None:
    """The entry's date as naive UTC (feedparser's parsed times are already UTC)."""
    parsed = entry.get('published_parsed') or entry.get('updated_parsed')
    return datetime(*parsed[:6]) if parsed else None


def _host(url: str) -> str:
    host = (urlparse(url).hostname or '').lower()
    return host.removeprefix('www.')


def _entry_item(entry, source: Source, cfg: NewsCfg, now: datetime, lang: str) -> Item | None:
    """The item of one feed entry, or None without an id or anything to read. A link that is not
    http(s) (e.g. a non-URL guid feedparser promoted to the link) is dropped. An aggregator entry
    (Google News) wraps the link, so its author is the publisher's host."""
    if is_halt(entry):
        return halt_item(entry, source, now)
    ident = entry.get('id') or entry.get('link')
    if not ident:
        return None
    link = entry.get('link', '')
    if not link.startswith(('http://', 'https://')):
        link = ''
    title = _plain(entry.get('title', ''))
    publisher = entry.get('source') or {}
    aggregator_entry = bool(publisher.get('title'))
    if aggregator_entry:
        title = title.removesuffix(f' - {publisher["title"]}').strip()[:cfg.max_title_chars]
        text = title
        author = _host(publisher.get('href', ''))
    else:
        title = title[:cfg.max_title_chars]
        text = _plain(entry.get('summary', '')) or title
        author = _host(link)
    if not text:
        return None
    stated = _entry_time(entry)
    clock_skew = timedelta(minutes=cfg.future_tolerance_minutes)
    estimated = stated is None or stated > now + clock_skew
    published = now if estimated else min(stated, now)
    return Item(item_id='rss:' + hashlib.sha1(ident.encode()).hexdigest(), kind=ItemKind.NEWS,
                source_key=source.key, author=author or source.name, published_at=published,
                fetched_at=now, title=title, text=text[:cfg.max_text_chars], url=link, lang=lang,
                date_estimated=estimated)


def _stale_after(source: Source, cfg: NewsCfg) -> timedelta:
    return timedelta(hours=source.stale_hours or cfg.stale_feed_hours)


def entries_to_items(parsed, source: Source, cfg: NewsCfg, now: datetime) -> list[Item]:
    """Map a parsed feed to items, newest first, without those over ``max_entry_age_days``. ValueError for a stale
    feed."""
    newest = max(filter(None, map(_entry_time, parsed.entries)), default=None)
    if newest is not None and now - newest > _stale_after(source, cfg):
        raise ValueError(f'stale feed: newest entry {newest:%Y-%m-%d %H:%M} UTC')
    lang = (parsed.feed.get('language') or '').split('-')[0].strip().lower()
    excluded = [re.compile(p) for p in cfg.exclude_title_patterns]
    oldest = now - timedelta(days=cfg.max_entry_age_days)
    items = []
    for entry in parsed.entries:
        try:
            item = _entry_item(entry, source, cfg, now, lang)
        except (ValidationError, TypeError, ValueError) as exc:
            _log.warning('%s: skipped a malformed entry: %r', source.key, exc)
            continue
        if item is not None and item.published_at >= oldest and not any(p.search(item.title) for p in excluded):
            items.append(item)
    items.sort(key=lambda i: i.published_at, reverse=True)
    return items[:cfg.max_entries_per_feed]


class _FeedLog:
    """Times of each enabled feed that outlive a round (``intel_state`` row ``FEEDS_STATE``)."""
    ASKED_AT, EMPTY_SINCE, FAILING_SINCE = 'asked_at', 'empty_since', 'failing_since'

    def __init__(self, db: Database, enabled: Collection[str]):
        self._db = db
        state = get(db, StageState, name=FEEDS_STATE)
        stored = state.data if state else {}
        self._times = {what: {key: at for key, at in stored.get(what, {}).items() if key in enabled}
                       for what in (self.ASKED_AT, self.EMPTY_SINCE, self.FAILING_SINCE)}

    def set(self, what: str, key: str, now: datetime) -> None:
        self._times[what][key] = now.isoformat()

    def clear(self, what: str, key: str) -> None:
        self._times[what].pop(key, None)

    def get(self, what: str, key: str) -> datetime | None:
        at = self._times[what].get(key)
        return datetime.fromisoformat(at) if at else None

    def since(self, what: str, key: str, now: datetime) -> datetime:
        """The stored time, or ``now``, which it stores."""
        if self.get(what, key) is None:
            self.set(what, key, now)
        return self.get(what, key)

    def failing_since_before(self, limit: datetime) -> list[str]:
        failing = self._times[self.FAILING_SINCE]
        return sorted(key for key in failing if self.get(self.FAILING_SINCE, key) <= limit)

    def save(self) -> None:
        upsert(self._db, StageState(name=FEEDS_STATE, data=self._times))


def _due(source: Source, feeds: _FeedLog, now: datetime, round_every: timedelta) -> bool:
    """Whether ``fetch_minutes`` have passed since the feed was last asked, to the nearest round."""
    asked_at = feeds.get(feeds.ASKED_AT, source.key)
    if source.fetch_minutes is None or asked_at is None:
        return True
    return now - asked_at >= timedelta(minutes=source.fetch_minutes) - round_every / 2


def _collect(db: Database, source: Source, body: bytes, cfg: NewsCfg, feeds: _FeedLog) -> tuple[int, bool]:
    """(new items, whether the feed has entries). ValueError when it has had none for as long as a stale feed."""
    parsed, now = parse_feed(body, source.url), utcnow()
    saved = save_items(db, entries_to_items(parsed, source, cfg, now))
    if parsed.entries:
        feeds.clear(feeds.EMPTY_SINCE, source.key)
        return saved, True
    empty_since = feeds.since(feeds.EMPTY_SINCE, source.key, now)
    if now - empty_since > _stale_after(source, cfg):
        raise ValueError(f'no entries since {empty_since:%Y-%m-%d %H:%M} UTC')
    return saved, False


def _ask(db: Database, source: Source, fetch: Callable[[str], bytes], cfg: NewsCfg, feeds: _FeedLog,
         tally: SourceTally, now: datetime) -> int:
    """New items of one feed; ``feeds`` and ``tally`` learn how it went."""
    feeds.set(feeds.ASKED_AT, source.key, now)
    try:
        saved, has_entries = _collect(db, source, fetch(source.url), cfg, feeds)
    except SoftTimeLimitExceeded:
        raise
    except Exception as exc:  # pylint: disable=broad-exception-caught
        tally.failure(f'{source.key}: {exc!r}')
        feeds.since(feeds.FAILING_SINCE, source.key, now)
        return 0
    feeds.clear(feeds.FAILING_SINCE, source.key)
    if has_entries:
        tally.success()
    else:
        _log.info('%s: the feed has no entries', source.key)
    return saved


def run_news_round(db: Database, settings: IntelSettings,
                   fetch: Callable[[str], bytes] | None = None) -> RoundResult:
    """Fetch every enabled RSS source that is due, once; ``saved`` counts items new to ``intel_item``. A round in which
    every asked feed failed fails. A feed without entries, or not asked in this round, counts as neither. The
    Celery task's soft time limit ends the whole round."""
    cfg = settings.news
    if fetch is None:
        def fetch(url: str) -> bytes:
            return fetch_feed(url, cfg)
    result, tally, started = RoundResult(), SourceTally(None, _log), utcnow()
    round_every = timedelta(minutes=settings.cadence.news_minutes)
    enabled = enabled_sources(db, SourceKind.RSS)
    feeds = _FeedLog(db, {source.key for source in enabled})
    try:
        for source in enabled:
            if _due(source, feeds, started, round_every):
                result.saved += _ask(db, source, fetch, cfg, feeds, tally, started)
    finally:
        feeds.save()
    tally.settle(result)
    failing = feeds.failing_since_before(started - timedelta(hours=cfg.failing_note_hours))
    if tally.successes and failing:
        result.skip(f'news: failing for more than {cfg.failing_note_hours} hours while others work: '
                    f'{", ".join(failing)}')
    return result
