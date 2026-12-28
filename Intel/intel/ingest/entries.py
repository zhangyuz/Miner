from __future__ import annotations

import hashlib
import re
from datetime import datetime
from html.parser import HTMLParser
from urllib.parse import urlparse

from intel.contracts import Source
from intel.ingest.halts import halt_key, is_halt
from intel.originals import Original

_SPACE = re.compile(r'\s+')


class _TextOnly(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []

    def handle_data(self, data: str) -> None:
        self.parts.append(data)


def plain_text(html: str) -> str:
    parser = _TextOnly()
    parser.feed(html)
    parser.close()
    return _SPACE.sub(' ', ' '.join(parser.parts)).strip()


def entry_time(entry) -> datetime | None:
    parsed = entry.get('published_parsed') or entry.get('updated_parsed')
    return datetime(*parsed[:6]) if parsed else None


def host_of(url: str) -> str:
    try:
        return (urlparse(url).hostname or '').lower().removeprefix('www.')
    except ValueError:
        return ''


def entry_id(entry) -> str:
    ident = halt_key(entry) if is_halt(entry) else entry.get('id') or entry.get('link') or entry.get('title', '')
    return 'rss:' + hashlib.sha1(ident.encode()).hexdigest()


def entry_original(entry, source: Source, now: datetime, item_id: str) -> Original:
    link, publisher = entry.get('link', ''), entry.get('source') or {}
    body = next((c.value for c in entry.get('content', []) if c.get('value')), entry.get('summary', ''))
    return Original(item_id=item_id, source_key=source.key, fetched_at=now, published_at=entry_time(entry),
                    author=host_of(publisher.get('href') or link),
                    author_name=entry.get('author') or publisher.get('title') or source.name,
                    title=plain_text(entry.get('title', '')), text=plain_text(body), url=link,
                    raw={name: value for name, value in entry.items() if not name.endswith('_parsed')})
