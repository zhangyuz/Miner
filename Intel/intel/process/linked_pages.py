from __future__ import annotations

import re
from collections.abc import Sequence
from datetime import datetime, timedelta

from pymongo.database import Database

from intel.contracts import NOT_FINISHED, Download, Item, ItemKind
from intel.originals import Original, page_id
from intel.store import find, is_page

LONGEST_WAIT = timedelta(minutes=10)
MIN_OWN_CHARS = 40
_LINK = re.compile(r'https?://\S+')


def _linked_pages(item: Item) -> list[str]:
    if item.kind != ItemKind.TWEET or len(_LINK.sub('', item.text).strip()) >= MIN_OWN_CHARS:
        return []
    return [url for url in item.links if is_page(url)]


def _told(page: Original) -> str:
    return f'The page behind the link, dated {page.raw.get("stated_date")}: {page.title}\n{page.text}'


def with_linked_pages(db: Database, items: Sequence[Item], now: datetime) -> list[Item]:
    """A post that is little more than a link is read with the page behind it, and waits some minutes for that page."""
    ready = []
    for item in items:
        urls = _linked_pages(item)
        settled = {d.url for d in find(db, Download, {'url': {'$in': urls}, 'error': {'$ne': NOT_FINISHED}})}
        if set(urls) - settled and item.fetched_at > now - LONGEST_WAIT:
            continue
        pages = find(db, Original, {'item_id': {'$in': [page_id(url) for url in urls]}})
        text = '\n\n'.join([item.text, *map(_told, pages)])
        ready.append(item.model_copy(update={'text': text}))
    return ready
