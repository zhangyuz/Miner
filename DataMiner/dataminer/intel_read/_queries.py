"""Read-only queries over the intel collections. Every function takes the database explicitly.

Nothing here writes, creates indexes or reads the clock except ``search`` (when no ``now`` is given).
Filters are validated (``InvalidQuery`` names the bad field) and every query is bounded by a limit
and ``MAX_TIME_MS``. At most ``MAX_CONCURRENT_QUERIES`` queries run at once per process (``Busy``).
``KINDS``, ``STAGES``, ``STATUSES``, ``DIRECTIONS`` and ``PERIODS`` are the value sets of the contract
enums (checked against ``intel.contracts`` by the consistency test).
"""
from __future__ import annotations

import re
import threading
import unicodedata
from datetime import date, datetime, timedelta, timezone
from typing import Any

from bson.errors import BSONError
from pymongo import ASCENDING, DESCENDING
from pymongo.database import Database
from pymongo.errors import ExecutionTimeout, PyMongoError

from . import _limits as L
from ._models import (CallView, ItemCursor, ItemPage, ItemView, LineageEventView, SearchResult, StoryDetail,
                      StoryView, ThemeDetail, ThemeMetricView, ThemeView, TickerView)

ITEMS, STORIES, THEMES, METRICS, CALLS = (
    'intel_item', 'intel_story', 'intel_theme', 'intel_theme_metric', 'intel_call')

KINDS = frozenset({'tweet', 'video', 'news'})
STAGES = frozenset({'nascent', 'emerging', 'mainstream', 'crowded', 'fading', 'dormant'})
STATUSES = frozenset({'active', 'dormant', 'merged'})
DIRECTIONS = frozenset({'rise', 'fade'})
PERIODS = frozenset({'hour', 'day'})

THEME_ID = re.compile(r'th_[0-9a-f]{12}')
STORY_ID = re.compile(r'st_[0-9a-f]{12}')
_CONTRACT_SYMBOL = re.compile(r'[A-Z][A-Z0-9.\-]{0,6}')


class InvalidQuery(ValueError):
    def __init__(self, field: str, message: str) -> None:
        super().__init__(f'{field}: {message}')
        self.field, self.message = field, message


class DeadlineExceeded(Exception):
    """A query ran past ``MAX_TIME_MS`` (retryable)."""


class Unavailable(Exception):
    """MongoDB could not be reached or failed (retryable)."""


class Busy(Unavailable):
    """Every intel query slot stayed taken for ``QUERY_SLOT_WAIT_S`` (retryable)."""


QUERY_SLOTS = threading.BoundedSemaphore(L.MAX_CONCURRENT_QUERIES)


def _gated(fn):
    """Run one Mongo query in a query slot, with the read layer's error mapping."""
    if not QUERY_SLOTS.acquire(timeout=L.QUERY_SLOT_WAIT_S):
        raise Busy('intel reads are busy, retry shortly')
    try:
        return translate_db_errors(fn)
    finally:
        QUERY_SLOTS.release()


def translate_db_errors(fn, *args, **kwargs):
    """Run ``fn`` and map pymongo/bson failures onto the read layer's errors (callers map those to
    504/503 or deadline_exceeded/dependency_unavailable). Also used around the services' DB providers.
    Inputs are validated first, so a BSON error is a filter MongoDB cannot encode."""
    try:
        return fn(*args, **kwargs)
    except ExecutionTimeout as error:
        raise DeadlineExceeded('intel query exceeded its time limit') from error
    except BSONError as error:
        raise InvalidQuery('query', 'cannot be encoded for MongoDB') from error
    except PyMongoError as error:
        raise Unavailable('intel database unavailable') from error


def normalize_symbol(text: str) -> str:
    """Same normalisation as ``intel.contracts.Symbol``: strip, drop ``$``, upper-case."""
    sym = str(text).strip().lstrip('$').upper()
    if not _CONTRACT_SYMBOL.fullmatch(sym):
        raise InvalidQuery('symbol', f'not a ticker symbol: {text!r}')
    return sym


def _symbol_variants(sym: str) -> list[str]:
    """``BRK.B`` and ``BRK-B`` name the same share class; stored data may use either."""
    return sorted({sym, sym.replace('.', '-'), sym.replace('-', '.')})


def to_naive_utc(value: datetime, field: str = 'since') -> datetime:
    """Aware -> UTC without tzinfo; naive values are taken as UTC (the stored convention)."""
    if value.tzinfo is not None:
        try:
            value = value.astimezone(timezone.utc).replace(tzinfo=None)
        except (OverflowError, ValueError) as error:
            raise InvalidQuery(field, 'datetime out of range') from error
    return value


def _limit(value: int, cap: int = L.MAX_LIMIT, field: str = 'limit') -> int:
    if not isinstance(value, int) or isinstance(value, bool) or not 1 <= value <= cap:
        raise InvalidQuery(field, f'must be an integer from 1 to {cap}')
    return value


def _one_of(value: str | None, allowed: frozenset[str], field: str) -> str | None:
    if value is not None and value not in allowed:
        raise InvalidQuery(field, f'must be one of {sorted(allowed)}')
    return value


def _match(pattern: re.Pattern, value: str | None, field: str) -> str | None:
    if value is not None and not pattern.fullmatch(value):
        raise InvalidQuery(field, f'malformed {field}: {value!r}')
    return value


def _find(db: Database, name: str, flt: dict, sort: list[tuple[str, int]], limit: int) -> list[dict]:
    return _gated(lambda: list(db[name].find(flt, {'_id': 0}).sort(sort).limit(limit).max_time_ms(L.MAX_TIME_MS)))


def _find_one(db: Database, name: str, flt: dict) -> dict | None:
    docs = _gated(lambda: list(db[name].find(flt, {'_id': 0}).limit(1).max_time_ms(L.MAX_TIME_MS)))
    return docs[0] if docs else None


_TEXT = {'$ifNull': ['$text', '']}
_PREVIEW_PROJECTION = {
    '_id': 0,
    **{name: 1 for name in ItemView.model_fields if name not in ('text', 'text_truncated')},
    'text': {'$substrCP': [_TEXT, 0, L.TEXT_PREVIEW_CHARS]},
    'text_truncated': {'$gt': [{'$strLenCP': _TEXT}, L.TEXT_PREVIEW_CHARS]},
}


def _find_previews(db: Database, flt: dict, sort: list[tuple[str, int]], limit: int) -> list[ItemView]:
    """Items as list rows: MongoDB cuts ``text`` to ``TEXT_PREVIEW_CHARS`` code points, so a long
    transcript never reaches this process whole."""
    docs = _gated(lambda: list(
        db[ITEMS].find(flt, _PREVIEW_PROJECTION).sort(sort).limit(limit).max_time_ms(L.MAX_TIME_MS)))
    return [ItemView.model_validate(d) for d in docs]


def _item_filter(kind: str | None, ticker: str | None) -> dict[str, Any]:
    flt: dict[str, Any] = {}
    if _one_of(kind, KINDS, 'kind'):
        flt['kind'] = kind
    if ticker is not None:
        flt['tickers'] = {'$in': _symbol_variants(normalize_symbol(ticker))}
    return flt


def _item_id(value: str | None, field: str) -> str | None:
    if value is not None and not (0 < len(value) <= L.MAX_ITEM_ID_CHARS and ':' in value):
        raise InvalidQuery(field, 'malformed item id')
    return value


def _after(field: str, at: datetime, item_id: str | None, op: str) -> dict:
    """Strictly past the cursor in (field, item_id) order: ``op`` is ``$lt`` (descending) or ``$gt``."""
    if item_id is None:
        return {field: {op: at}}
    return {'$or': [{field: {op: at}}, {field: at, 'item_id': {op: item_id}}]}


def latest_items(db: Database, *, kind: str | None = None, ticker: str | None = None,
                 since: datetime | None = None, before: datetime | None = None, before_id: str | None = None,
                 limit: int = L.DEFAULT_LIMIT) -> ItemPage:
    """Browse: newest source time first, ties by ``item_id``. ``since`` = published after (exclusive);
    page with ``next_cursor`` as ``before``/``before_id``. Items that arrive late with an old source time
    never show up above ``since``: pollers use ``items_fetched_since``."""
    limit = _limit(limit)
    _item_id(before_id, 'before_id')
    if before_id is not None and before is None:
        raise InvalidQuery('before_id', 'needs before')
    clauses: list[dict] = [_item_filter(kind, ticker)]
    if since is not None:
        clauses.append({'published_at': {'$gt': to_naive_utc(since, 'since')}})
    if before is not None:
        clauses.append(_after('published_at', to_naive_utc(before, 'before'), before_id, '$lt'))
    items = _find_previews(db, {'$and': clauses}, [('published_at', DESCENDING), ('item_id', DESCENDING)], limit)
    last = items[-1] if len(items) == limit else None
    return ItemPage(order='published_desc', items=items,
                    next_cursor=ItemCursor(at=last.published_at, item_id=last.item_id) if last else None)


def items_fetched_since(db: Database, *, fetched_since: datetime, fetched_since_id: str | None = None,
                        kind: str | None = None, ticker: str | None = None, limit: int = L.DEFAULT_LIMIT,
                        now: datetime | None = None) -> ItemPage:
    """Poll: items stored after the cursor, oldest fetch first (ties by ``item_id``), so late arrivals with
    old source times are not missed. Items fetched in the last ``POLL_SETTLE_S`` are held back: a collector
    stamps ``fetched_at`` before it saves, and a poll in between must not move past an unsaved item."""
    limit = _limit(limit)
    _item_id(fetched_since_id, 'fetched_since_id')
    now = to_naive_utc(now, 'now') if now is not None else datetime.now(timezone.utc).replace(tzinfo=None)
    clauses = [_item_filter(kind, ticker),
               _after('fetched_at', to_naive_utc(fetched_since, 'fetched_since'), fetched_since_id, '$gt'),
               {'fetched_at': {'$lte': now - timedelta(seconds=L.POLL_SETTLE_S)}}]
    items = _find_previews(db, {'$and': clauses}, [('fetched_at', ASCENDING), ('item_id', ASCENDING)], limit)
    last = items[-1] if items else None
    return ItemPage(order='fetched_asc', items=items,
                    next_cursor=ItemCursor(at=last.fetched_at, item_id=last.item_id) if last else None)


def list_stories(db: Database, *, since: datetime | None = None, ticker: str | None = None,
                 theme_id: str | None = None, breaking: bool | None = None,
                 limit: int = L.DEFAULT_LIMIT) -> list[StoryView]:
    """Most recently active live stories first (merged ones are left out; ``story_detail`` still
    resolves them); ``since`` is exclusive on ``last_seen``."""
    limit = _limit(limit)
    flt: dict[str, Any] = {'merged_into': None}
    if since is not None:
        flt['last_seen'] = {'$gt': to_naive_utc(since)}
    if ticker is not None:
        flt['tickers'] = {'$in': _symbol_variants(normalize_symbol(ticker))}
    if _match(THEME_ID, theme_id, 'theme_id'):
        flt['$or'] = [{'primary_theme_id': theme_id}, {'secondary_theme_ids': theme_id}]
    if breaking is not None:
        flt['breaking'] = bool(breaking)
    return [StoryView.model_validate(d) for d in _find(db, STORIES, flt, [('last_seen', DESCENDING)], limit)]


def _surviving_story(db: Database, story_id: str) -> dict | None:
    """The stored story, or the one it was merged into (merges can chain)."""
    doc, seen = _find_one(db, STORIES, {'story_id': story_id}), {story_id}
    while doc is not None and doc.get('merged_into') and doc['merged_into'] not in seen:
        seen.add(doc['merged_into'])
        survivor = _find_one(db, STORIES, {'story_id': doc['merged_into']})
        if survivor is None:
            break
        doc = survivor
    return doc


def story_detail(db: Database, story_id: str, *, item_limit: int = L.DEFAULT_DETAIL_ITEMS) -> StoryDetail | None:
    """A story with its first ``item_limit`` items (oldest first); ``items_truncated`` when there are more. A merged
    story's id gives the story it was merged into."""
    _match(STORY_ID, story_id, 'story_id')
    limit = _limit(item_limit, L.MAX_DETAIL_ITEMS, 'item_limit')
    doc = _surviving_story(db, story_id)
    if doc is None:
        return None
    items = _find_previews(db, {'story_id': doc['story_id']}, [('published_at', ASCENDING), ('item_id', ASCENDING)],
                           limit + 1)
    return StoryDetail(story=StoryView.model_validate(doc), items=items[:limit], items_truncated=len(items) > limit)


def list_themes(db: Database, *, status: str | None = 'active', stage: str | None = None,
                limit: int = L.DEFAULT_THEMES) -> list[ThemeView]:
    """Most recently active themes first. ``status=None`` lists every status, merged ones included."""
    limit = _limit(limit)
    flt: dict[str, Any] = {}
    if _one_of(status, STATUSES, 'status'):
        flt['status'] = status
    if _one_of(stage, STAGES, 'stage'):
        flt['stage'] = stage
    return [ThemeView.model_validate(d) for d in _find(db, THEMES, flt, [('last_active', DESCENDING)], limit)]


def theme_detail(db: Database, theme_id: str, *, period: str = 'day', metric_limit: int = L.DEFAULT_METRICS,
                 story_limit: int = 20, call_limit: int = 20) -> ThemeDetail | None:
    """A theme with its lineage, newest metrics of ``period``, recent stories and calls; None if unknown."""
    _match(THEME_ID, theme_id, 'theme_id')
    if period not in PERIODS:
        raise InvalidQuery('period', f'must be one of {sorted(PERIODS)}')
    metric_limit = _limit(metric_limit, L.MAX_METRICS, 'metric_limit')
    doc = _find_one(db, THEMES, {'theme_id': theme_id})
    if doc is None:
        return None
    metrics = _find(db, METRICS, {'theme_id': theme_id, 'period': period}, [('ts', DESCENDING)], metric_limit)
    return ThemeDetail(
        theme=ThemeView.model_validate(doc),
        lineage=[LineageEventView.model_validate(e) for e in doc.get('lineage') or []],
        metrics=[ThemeMetricView.model_validate(m) for m in metrics],
        stories=list_stories(db, theme_id=theme_id, limit=_limit(story_limit, field='story_limit')),
        calls=list_calls(db, theme_id=theme_id, limit=_limit(call_limit, field='call_limit')))


def list_calls(db: Database, *, theme_id: str | None = None, direction: str | None = None,
               since_date: date | None = None, limit: int = L.DEFAULT_LIMIT) -> list[CallView]:
    """Calls, newest trade date first; ``since_date`` (a trade date) is inclusive."""
    limit = _limit(limit)
    flt: dict[str, Any] = {}
    if _match(THEME_ID, theme_id, 'theme_id'):
        flt['theme_id'] = theme_id
    if _one_of(direction, DIRECTIONS, 'direction'):
        flt['direction'] = direction
    if since_date is not None:
        if not isinstance(since_date, date) or isinstance(since_date, datetime):
            raise InvalidQuery('since_date', 'must be a date')
        flt['trade_date'] = {'$gte': since_date.strftime('%Y%m%d')}
    docs = _find(db, CALLS, flt, [('trade_date', DESCENDING)], limit)
    return [CallView.model_validate(d) for d in docs]


def ticker_view(db: Database, symbol: str, *, since: datetime | None = None,
                limit: int = L.DEFAULT_LIMIT) -> TickerView:
    """Items and stories mentioning ``symbol``, and the themes holding it or its stories; a merged theme is
    replaced by its survivor. ``symbol`` in the answer is the form the pipeline stored (BRK.B vs BRK-B)."""
    sym = normalize_symbol(symbol)
    variants = _symbol_variants(sym)
    items = latest_items(db, ticker=sym, since=since, limit=limit).items
    stories = list_stories(db, ticker=sym, since=since, limit=limit)
    story_themes = sorted({s.primary_theme_id for s in stories if s.primary_theme_id})
    flt = {'$or': [{'basket.symbol': {'$in': variants}}, {'theme_id': {'$in': story_themes}}]}
    found = _find(db, THEMES, flt, [('last_active', DESCENDING)], _limit(limit))
    themes = _survivors(db, found)
    stored = [t for x in items for t in x.tickers] + [t for s in stories for t in s.tickers] + [
        m['symbol'] for d in found for m in d.get('basket') or []]
    canonical = next((t for t in stored if t in variants), sym)
    return TickerView(symbol=canonical, items=items, stories=stories, themes=themes)


def _survivors(db: Database, docs: list[dict]) -> list[ThemeView]:
    """Each theme, or for a merged one the end of its ``merged_into`` chain; deduplicated, most recently
    active first. A chain that loops or runs past ``MAX_MERGE_HOPS`` has no survivor and is dropped."""
    out: dict[str, dict] = {}
    for doc in docs:
        seen = set()
        while doc is not None and doc.get('status') == 'merged' and len(seen) < L.MAX_MERGE_HOPS:
            seen.add(doc['theme_id'])
            target = doc.get('merged_into')
            doc = None if not target or target in seen else _find_one(db, THEMES, {'theme_id': target})
        if doc is not None and doc.get('status') != 'merged':
            out.setdefault(doc['theme_id'], doc)
    return sorted((ThemeView.model_validate(d) for d in out.values()), key=lambda t: t.last_active, reverse=True)


def _terms(q: str) -> list[str]:
    terms = str(q).split()
    if not terms:
        raise InvalidQuery('q', 'empty query')
    if len(terms) > L.SEARCH_MAX_TERMS:
        raise InvalidQuery('q', f'at most {L.SEARCH_MAX_TERMS} terms')
    if any(unicodedata.category(c) == 'Cc' for t in terms for c in t):
        raise InvalidQuery('q', 'control characters are not allowed')
    if any(len(t) > L.SEARCH_MAX_TERM_CHARS for t in terms):
        raise InvalidQuery('q', f'a term is longer than {L.SEARCH_MAX_TERM_CHARS} characters')
    return terms


def _term_clause(term: str, fields: tuple[str, ...], symbol_field: str | None) -> dict:
    """One term: a literal, case-insensitive substring of any field (or a ticker symbol)."""
    rx = re.compile(re.escape(term), re.IGNORECASE)
    alts: list[dict] = [{f: rx} for f in fields]
    bare = term.lstrip('$')
    if symbol_field and (term.startswith('$') or bare.isupper()) and _CONTRACT_SYMBOL.fullmatch(bare.upper()):
        alts.append({symbol_field: {'$in': _symbol_variants(bare.upper())}})
    return {'$or': alts}


def search(db: Database, q: str, *, days: int = L.SEARCH_DEFAULT_DAYS, limit: int = 20,
           now: datetime | None = None) -> SearchResult:
    """Keyword search (every term must match) over items and stories of the last ``days`` and over
    themes (merged ones excluded: their survivor carries the narrative, usually in the same words). Not
    semantic: see the WP7.3 plan, decision 2."""
    terms = _terms(q)
    days = _limit(days, L.SEARCH_MAX_DAYS, 'days')
    limit = _limit(limit)
    now = to_naive_utc(now, 'now') if now is not None else datetime.now(timezone.utc).replace(tzinfo=None)
    start = now - timedelta(days=days)

    def flt(fields: tuple[str, ...], symbol_field: str | None, window: dict) -> dict:
        return {'$and': [*([window] if window else []), *(_term_clause(t, fields, symbol_field) for t in terms)]}

    items = _find_previews(db, flt(('title', 'text', 'ann.summary_zh'), 'tickers', {'published_at': {'$gte': start}}),
                           [('published_at', DESCENDING)], limit)
    stories = _find(db, STORIES, flt(('title_zh',), 'tickers', {'last_seen': {'$gte': start}, 'merged_into': None}),
                    [('last_seen', DESCENDING)], limit)
    themes = _find(db, THEMES, flt(('name_zh', 'name_en', 'description', 'keywords'), 'basket.symbol',
                                   {'status': {'$ne': 'merged'}}),
                   [('last_active', DESCENDING)], limit)
    return SearchResult(query=' '.join(terms), days=days,
                        items=items,
                        stories=[StoryView.model_validate(d) for d in stories],
                        themes=[ThemeView.model_validate(d) for d in themes])
