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
from intel.ingest.halts import halt_item, is_halt
from intel.redact import redact_urls
from intel.sources import enabled_sources
from intel.store import get, save_items, upsert

_log = logging.getLogger(__name__)
FEEDS_STATE = 'news_feeds'
_SPACE = re.compile(r'\s+')
_CHUNK_BYTES = 64 * 1024


def fetch_feed(url: str, cfg: NewsCfg) -> bytes:
    """``iter_content`` would wait for a whole chunk without a look at the clock."""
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


def _entry_item(entry, source: Source, cfg: NewsCfg, now: datetime, lang: str) -> Item | None:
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
    newest = max(filter(None, map(_entry_time, parsed.entries)), default=None)
    if newest is not None and now - newest > _stale_after(source, cfg):
        raise ValueError(f'stale feed: newest entry {newest:%Y-%m-%d %H:%M} UTC')
    lang = (parsed.feed.get('language') or '').split('-')[0].strip().lower()
    excluded = [re.compile(p) for p in cfg.exclude_title_patterns]
    oldest = now - timedelta(days=cfg.max_entry_age_days)
    items, malformed, good = [], 0, 0
    for entry in parsed.entries:
        try:
            item = _entry_item(entry, source, cfg, now, lang)
        except (ValidationError, TypeError, ValueError, KeyError) as exc:
            _log.warning('%s: skipped a malformed entry: %r', source.key, exc)
            malformed += 1
            continue
        if item is None:
            continue
        good += 1
        if item.published_at >= oldest and not any(p.search(item.title) for p in excluded):
            items.append(item)
    if malformed and not good:
        raise ValueError(f'none of its {malformed} news entries can be read')
    items.sort(key=lambda i: i.published_at, reverse=True)
    return items[:cfg.max_entries_per_feed]


class _FeedLog:
    ASKED_AT, EMPTY_SINCE, BROKEN_SINCE = 'asked_at', 'empty_since', 'broken_since'
    FAILED_AT, FAILED_S = 'failed_at', 'failed_s'
    _WORKED_AT = 'worked_at'

    def __init__(self, db: Database, enabled: Collection[str]):
        self._db, self._enabled = db, enabled
        state = get(db, StageState, name=FEEDS_STATE)
        stored = state.data if state else {}
        self._by_feed = {what: {key: value for key, value in stored.get(what, {}).items() if key in enabled}
                         for what in (self.ASKED_AT, self.EMPTY_SINCE, self.BROKEN_SINCE, self.FAILED_AT, self.FAILED_S)}
        worked_at = stored.get(self._WORKED_AT)
        self.worked_at = datetime.fromisoformat(worked_at) if worked_at else None

    def set(self, what: str, key: str, now: datetime) -> None:
        self._by_feed[what][key] = now.isoformat()

    def clear(self, key: str, *whats: str) -> None:
        for what in whats:
            self._by_feed[what].pop(key, None)

    def get(self, what: str, key: str) -> datetime | None:
        at = self._by_feed[what].get(key)
        return datetime.fromisoformat(at) if at else None

    def since(self, what: str, key: str, now: datetime) -> datetime:
        if self.get(what, key) is None:
            self.set(what, key, now)
        return self.get(what, key)

    def settle(self, failed: Collection[str], any_works: bool, now: datetime) -> None:
        if any_works:
            self.worked_at = now
        for key in failed:
            self.since(self.BROKEN_SINCE, key, now)
            before = self.get(self.FAILED_AT, key)
            if before and self.worked_at and self.worked_at > before:
                failed_s = self._by_feed[self.FAILED_S]
                failed_s[key] = failed_s.get(key, 0) + (now - before).total_seconds()
            self.set(self.FAILED_AT, key, now)

    def outage(self) -> bool:
        broken = set(self._by_feed[self.BROKEN_SINCE])
        if self.worked_at is None:
            fresh, failed_since = broken, bool(broken)
        else:
            fresh = {key for key in broken if self.get(self.BROKEN_SINCE, key) >= self.worked_at}
            failed_since = any(self.get(self.FAILED_AT, key) > self.worked_at for key in fresh)
        could_work = set(self._enabled) - (broken - fresh) - (set(self._by_feed[self.EMPTY_SINCE]) - broken)
        return failed_since and 2 * len(fresh) > len(could_work)

    def failing_for(self, limit: timedelta) -> list[str]:
        return sorted(key for key, failed_s in self._by_feed[self.FAILED_S].items() if failed_s >= limit.total_seconds())

    def save(self) -> None:
        worked_at = self.worked_at.isoformat() if self.worked_at else None
        upsert(self._db, StageState(name=FEEDS_STATE, data={**self._by_feed, self._WORKED_AT: worked_at}))


def _due(source: Source, feeds: _FeedLog, now: datetime, round_every: timedelta) -> bool:
    asked_at = feeds.get(feeds.ASKED_AT, source.key)
    if source.fetch_minutes is None or asked_at is None:
        return True
    return now - asked_at >= timedelta(minutes=source.fetch_minutes) - round_every / 2


def _collect(db: Database, source: Source, body: bytes, cfg: NewsCfg, feeds: _FeedLog) -> tuple[int, bool]:
    parsed, now = parse_feed(body, source.url), utcnow()
    saved = save_items(db, entries_to_items(parsed, source, cfg, now))
    if parsed.entries:
        feeds.clear(source.key, feeds.EMPTY_SINCE)
        return saved, True
    empty_since = feeds.since(feeds.EMPTY_SINCE, source.key, now)
    if now - empty_since > _stale_after(source, cfg):
        raise ValueError(f'no entries since {empty_since:%Y-%m-%d %H:%M} UTC')
    return saved, False


def _ask(db: Database, source: Source, fetch: Callable[[str], bytes], cfg: NewsCfg, feeds: _FeedLog,
         now: datetime) -> tuple[int, bool]:
    feeds.set(feeds.ASKED_AT, source.key, now)
    saved, has_entries = _collect(db, source, fetch(source.url), cfg, feeds)
    feeds.clear(source.key, feeds.BROKEN_SINCE, feeds.FAILED_AT, feeds.FAILED_S)
    if not has_entries:
        _log.info('%s: the feed has no entries', source.key)
    return saved, has_entries


def run_news_round(db: Database, settings: IntelSettings,
                   fetch: Callable[[str], bytes] | None = None) -> RoundResult:
    cfg = settings.news
    if fetch is None:
        def fetch(url: str) -> bytes:
            return fetch_feed(url, cfg)
    result, started = RoundResult(), utcnow()
    errors: dict[str, str] = {}
    any_works = False
    round_every = timedelta(minutes=settings.cadence.news_minutes)
    enabled = enabled_sources(db, SourceKind.RSS)
    feeds = _FeedLog(db, {source.key for source in enabled})
    try:
        for source in enabled:
            if not _due(source, feeds, started, round_every):
                continue
            try:
                saved, has_entries = _ask(db, source, fetch, cfg, feeds, started)
            except SoftTimeLimitExceeded:
                raise
            except Exception as exc:  # pylint: disable=broad-exception-caught
                errors[source.key] = redact_urls(f'{source.key}: {exc!r}')
                _log.warning('source failed: %s', errors[source.key])
                continue
            result.saved += saved
            any_works = any_works or has_entries
        feeds.settle(errors, any_works, started)
    finally:
        feeds.save()
    if feeds.outage():
        since = f'since {feeds.worked_at:%Y-%m-%d %H:%M} UTC' if feeds.worked_at else 'yet'
        for error in errors.values() or [f'no feed has worked {since}']:
            result.fail(error)
        return result
    for key in feeds.failing_for(timedelta(hours=cfg.failing_note_hours)):
        slug = key.removeprefix('rss:')
        result.skip(f'news: the feed {slug} has failed for more than {cfg.failing_note_hours} hours while others work')
    return result
