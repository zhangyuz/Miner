from __future__ import annotations

import json
import re
from collections.abc import Callable
from datetime import datetime

from celery.exceptions import SoftTimeLimitExceeded
from pymongo.database import Database
from twscrape import api as twscrape_api
from twscrape.queue_client import AbortReqError

from intel.contracts import StageState
from intel.fetch import fetch
from intel.store import get, upsert

TABLE_URL = 'https://raw.githubusercontent.com/fa0311/TwitterInternalAPIDocument/develop/docs/json/GraphQL.json'

OPERATION = 'ListLatestTweetsTimeline'
PINNED = twscrape_api.OP_ListLatestTweetsTimeline.split('/')[0]
STATE_NAME = 'x_query_id'

_QUERY_ID = re.compile(r'[A-Za-z0-9_-]{16,40}')
_TOGGLES = {'withArticleRichContentState': False}

Fetch = Callable[[str], bytes]


class QueryTableError(Exception):
    pass


def published_query_id(fetch: Fetch = fetch) -> str:
    try:
        entries = json.loads(fetch(TABLE_URL))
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
    state = get(db, StageState, name=STATE_NAME)
    if state is None or state.data.get('pinned') != PINNED:
        return PINNED
    return state.data['query_id']


def remember_query_id(db: Database, query_id: str, now: datetime) -> None:
    upsert(db, StageState(name=STATE_NAME, data={'pinned': PINNED, 'query_id': query_id,
                                                 'found_at': now.isoformat()}))


def is_refused(exc: BaseException) -> bool:
    return isinstance(exc, AbortReqError) and 'XClIdGen' in str(exc)


def list_pages(api, list_id: int, query_id: str):
    if query_id == PINNED:
        return api.list_timeline_raw(list_id)
    return api._gql_items(f'{query_id}/{OPERATION}', {'listId': str(list_id), 'count': 20},
                          toggles=_TOGGLES)  # pylint: disable=protected-access
