"""The persisted-query id the X list reader sends, and X's current one.

twscrape pins the id of ``ListLatestTweetsTimeline``. X retires ids when it ships a new web client and answers a
retired one with 404, which twscrape reports as a failure to get its XClIdGen. X's current id comes from a public
table extracted daily from x.com's own bundles (``x.query_table_url``). An id found there and accepted by X is
remembered until twscrape pins another (``StageState`` ``STATE_NAME``). The X round also reads the table every
``x.query_check_days`` and keeps what it found (``CHECK_STATE``), or since when the table cannot be read, for the
health round to mail.
"""
from __future__ import annotations

import json
import re
from collections.abc import Callable
from datetime import datetime, timedelta

from celery.exceptions import SoftTimeLimitExceeded
from pymongo.database import Database
from twscrape import api as twscrape_api
from twscrape.queue_client import AbortReqError

from intel.config import IntelSettings
from intel.config.defaults import NewsCfg
from intel.contracts import StageState
from intel.ingest.news import fetch_feed
from intel.store import get, upsert

OPERATION = 'ListLatestTweetsTimeline'
PINNED = twscrape_api.OP_ListLatestTweetsTimeline.split('/')[0]
STATE_NAME = 'x_query_id'
CHECK_STATE = 'x_query_check'
UNREADABLE_SINCE = 'unreadable_since'

_QUERY_ID = re.compile(r'[A-Za-z0-9_-]{16,40}')
_TOGGLES = {'withArticleRichContentState': False}

Fetch = Callable[[str, NewsCfg], bytes]


class QueryTableError(Exception):
    """The public table could not give one current id for ``OPERATION``."""


def published_query_id(settings: IntelSettings, fetch: Fetch = fetch_feed) -> str:
    """X's current id of ``OPERATION``, from the public table (downloaded within ``news`` limits)."""
    try:
        entries = json.loads(fetch(settings.x.query_table_url, settings.news))
    except SoftTimeLimitExceeded:
        raise
    except Exception as exc:
        raise QueryTableError(f'query table: {type(exc).__name__}: {exc}') from exc
    if not isinstance(entries, list):
        raise QueryTableError('query table: not a list of operations')
    exports = [e.get('exports') for e in entries if isinstance(e, dict)]
    found = [e.get('queryId') for e in exports if isinstance(e, dict) and e.get('operationName') == OPERATION]
    if not found:
        raise QueryTableError(f'query table: no {OPERATION}')
    for query_id in found:
        if not isinstance(query_id, str) or not _QUERY_ID.fullmatch(query_id):
            raise QueryTableError(f'query table: {OPERATION} has {str(query_id)[:50]!r}, not a query id')
    if len(set(found)) > 1:
        raise QueryTableError(f'query table: {OPERATION} is ambiguous ({len(set(found))} ids)')
    return found[0]


def query_id_in_use(db: Database) -> str:
    """The remembered id while twscrape still pins the one it replaced, else twscrape's pin."""
    state = get(db, StageState, name=STATE_NAME)
    if state is None or state.data.get('pinned') != PINNED:
        return PINNED
    return state.data['query_id']


def remember_query_id(db: Database, query_id: str, now: datetime) -> None:
    upsert(db, StageState(name=STATE_NAME, data={'pinned': PINNED, 'query_id': query_id,
                                                 'found_at': now.isoformat()}))


def check_due(db: Database, settings: IntelSettings, now: datetime) -> bool:
    state = get(db, StageState, name=CHECK_STATE)
    return (state is None or state.watermark is None
            or now - state.watermark >= timedelta(days=settings.x.query_check_days))


def record_check(db: Database, published: str | None, now: datetime) -> None:
    """Keep X's current id (None: the table could not be read) and when it was looked up."""
    data = {'published': published}
    if published is None:
        state = get(db, StageState, name=CHECK_STATE)
        data[UNREADABLE_SINCE] = (state.data.get(UNREADABLE_SINCE) if state else None) or now.isoformat()
    upsert(db, StageState(name=CHECK_STATE, watermark=now, data=data))


def last_published(db: Database) -> str | None:
    state = get(db, StageState, name=CHECK_STATE)
    return state.data.get('published') if state else None


def table_unreadable_since(db: Database, settings: IntelSettings) -> datetime | None:
    """The first of the failed lookups in a row, once they span ``x.query_check_days``; else None."""
    state = get(db, StageState, name=CHECK_STATE)
    if state is None or UNREADABLE_SINCE not in state.data:
        return None
    since = datetime.fromisoformat(state.data[UNREADABLE_SINCE])
    return since if state.watermark - since >= timedelta(days=settings.x.query_check_days) else None


def is_refused(exc: BaseException) -> bool:
    """twscrape gave up after X answered 404 to every try of the request."""
    return isinstance(exc, AbortReqError) and 'XClIdGen' in str(exc)


def list_pages(api, list_id: int, query_id: str):
    """The list timeline pages, through twscrape's pager, under ``query_id``."""
    if query_id == PINNED:
        return api.list_timeline_raw(list_id)
    return api._gql_items(f'{query_id}/{OPERATION}', {'listId': str(list_id), 'count': 20},
                          toggles=_TOGGLES)  # pylint: disable=protected-access
