"""News RSS collector: every enabled ``rss`` source -> ``news`` items in ``intel_item``.

One round fetches each feed (requests, timeout and user agent from ``NewsCfg``), parses it with
feedparser and stores new entries with ``save_items``; a failing feed is reported in the
``RoundResult`` (a fixed skipped note while any feed works) and the others still run. Mapping rules: see the WP1.2 plan, Decisions 4-10.
"""
from __future__ import annotations

import hashlib
import io
import logging
import re
import time
from collections.abc import Callable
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
from intel.sources import enabled_sources
from intel.store import get, save_items, upsert

_log = logging.getLogger(__name__)
FEED_FAILED_NOTE = 'news: a feed failed (others work); see the log'
EMPTY_FEEDS_STATE = 'news_empty_feeds'
_EMPTY_SINCE = 'since'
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


def entries_to_items(parsed, source: Source, cfg: NewsCfg, now: datetime) -> list[Item]:
    """Map a parsed feed to items, newest first. ValueError for a stale feed."""
    newest = max(filter(None, map(_entry_time, parsed.entries)), default=None)
    if newest is not None and now - newest > timedelta(hours=cfg.stale_feed_hours):
        raise ValueError(f'stale feed: newest entry {newest:%Y-%m-%d %H:%M} UTC')
    lang = (parsed.feed.get('language') or '').split('-')[0].strip().lower()
    excluded = [re.compile(p) for p in cfg.exclude_title_patterns]
    items = []
    for entry in parsed.entries:
        try:
            item = _entry_item(entry, source, cfg, now, lang)
        except (ValidationError, TypeError, ValueError) as exc:
            _log.warning('%s: skipped a malformed entry: %r', source.key, exc)
            continue
        if item is not None and not any(p.search(item.title) for p in excluded):
            items.append(item)
    items.sort(key=lambda i: i.published_at, reverse=True)
    return items[:cfg.max_entries_per_feed]


class _EmptyFeeds:
    """Since when each feed has been answering without entries (``intel_state`` row ``EMPTY_FEEDS_STATE``)."""

    def __init__(self, db: Database):
        self._db = db
        state = get(db, StageState, name=EMPTY_FEEDS_STATE)
        self._stored: dict[str, str] = state.data.get(_EMPTY_SINCE, {}) if state else {}
        self._since = dict(self._stored)

    def record(self, key: str, *, empty: bool, now: datetime) -> datetime:
        """Since when ``key`` has had no entries (``now`` when it has some)."""
        if not empty:
            self._since.pop(key, None)
            return now
        return datetime.fromisoformat(self._since.setdefault(key, now.isoformat()))

    def save(self) -> None:
        if self._since != self._stored:
            upsert(self._db, StageState(name=EMPTY_FEEDS_STATE, data={_EMPTY_SINCE: self._since}))


def run_news_round(db: Database, settings: IntelSettings,
                   fetch: Callable[[str], bytes] | None = None) -> RoundResult:
    """Fetch every enabled RSS source once; ``saved`` counts items new to ``intel_item``.
    Failed feeds are ``FEED_FAILED_NOTE`` while any feed works; all failing fails the round. A feed without
    entries counts as neither, until it has had none for ``news.stale_feed_hours``: then it counts as failed. The
    Celery task's soft time limit ends the whole round."""
    cfg = settings.news
    if fetch is None:
        def fetch(url: str) -> bytes:
            return fetch_feed(url, cfg)
    result = RoundResult()
    tally, empty_feeds = SourceTally(FEED_FAILED_NOTE, _log), _EmptyFeeds(db)
    for source in enabled_sources(db, SourceKind.RSS):
        try:
            parsed = parse_feed(fetch(source.url), source.url)
            now = utcnow()
            result.saved += save_items(db, entries_to_items(parsed, source, cfg, now))
            empty_since = empty_feeds.record(source.key, empty=not parsed.entries, now=now)
        except SoftTimeLimitExceeded:
            raise
        except Exception as exc:  # pylint: disable=broad-exception-caught
            tally.failure(f'{source.key}: {exc!r}')
        else:
            if parsed.entries:
                tally.success()
            elif now - empty_since > timedelta(hours=cfg.stale_feed_hours):
                tally.failure(f'{source.key}: no entries since {empty_since:%Y-%m-%d %H:%M} UTC')
            else:
                _log.info('%s: the feed has no entries', source.key)
    empty_feeds.save()
    tally.settle(result)
    return result
