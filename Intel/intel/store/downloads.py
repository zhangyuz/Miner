from __future__ import annotations

import re
from datetime import datetime, timedelta

from pymongo.database import Database

from intel.contracts import Download, DownloadKind, Item
from intel.store.collections import SPECS

LOOK_BACK = timedelta(days=7)
_URLS = {DownloadKind.PICTURE: '$media'}
_WANTED = {DownloadKind.PICTURE: re.compile(r'^https://pbs\.twimg\.com/')}


def due_urls(db: Database, kind: DownloadKind, now: datetime, limit: int) -> list[str]:
    """The addresses in recent items, the newest first, that were never asked for or are to be asked for again."""
    return [row['_id'] for row in db[SPECS[Item].name].aggregate([
        {'$match': {'fetched_at': {'$gte': now - LOOK_BACK}}},
        {'$project': {'fetched_at': 1, 'url': _URLS[kind]}},
        {'$unwind': '$url'},
        {'$match': {'url': _WANTED[kind]}},
        {'$group': {'_id': '$url', 'fetched_at': {'$max': '$fetched_at'}}},
        {'$lookup': {'from': SPECS[Download].name, 'localField': '_id', 'foreignField': 'url', 'as': 'known'}},
        {'$match': {'$or': [{'known': []}, {'known.retry_at': {'$lte': now}}]}},
        {'$sort': {'fetched_at': -1, '_id': 1}},
        {'$limit': limit}])]
