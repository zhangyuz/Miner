from __future__ import annotations

import os
from datetime import datetime
from unittest import mock

from intel.contracts import Alert, AlertKind, Annotation, Item, Source, Story, alert_id
from intel.store import upsert

ME, OTHER = 'me@example.com', 'second@example.com'
OPEN = datetime(2026, 12, 9, 13, 30)
T = datetime(2026, 12, 9, 15)


def receivers(*addresses):
    return mock.patch.dict(os.environ, {'INTEL_MAIL_RECEIVERS': ', '.join(addresses)})


def annotation(summary: str, at=T) -> Annotation:
    return Annotation(lang='en', market_relevant=True, event_type='other', stance='neutral', is_fact=True,
                      breaking_candidate=False, summary_zh=summary, model='fake', annotated_at=at)


def item(item_id: str, story: str | None = None, author='a', at=T, *, summary='', text='text', **fields) -> Item:
    kind, source = {'x': ('tweet', 'xlist:1'), 'yt': ('video', 'yt:c'),
                    'rss': ('news', 'rss:feed')}[item_id.split(':')[0]]
    return Item(item_id=item_id, kind=kind, source_key=source, author=author, published_at=at, text=text,
                story_id=story and f'st_{story:0>12}', ann=annotation(summary, at) if summary else None,
                **{'fetched_at': at, 'clustered_at': at, 'ann_attempts': 0 if summary else 3, **fields})


def add_lists(db, **desks: str) -> None:
    for name, desk in desks.items():
        upsert(db, Source(key=f'xlist:{name.strip("_")}', kind='x_list', name=desk, desk=desk, added_at=T))


def story(n: str, authors: int, first=T, last=T, **fields) -> Story:
    return Story(**{'story_id': f'st_{n:0>12}', 'first_seen': first, 'last_seen': last, 'item_count': authors,
                    'author_count': authors, 'source_kinds': ['x_account'], **fields})


def mailed(ref: str, at=T, kind=AlertKind.DIGEST, **fields) -> Alert:
    return Alert(**{'alert_id': alert_id(kind, ref), 'kind': kind, 'ref_id': ref, 'created_at': at,
                    'mailed_to': ['me'], **fields})


class Mailbox:
    def __init__(self, *refused: str):
        self.refused, self.sent = refused, []

    def __call__(self, subject, text, html, to):
        self.sent.append((to, subject, text, html))
        return not set(to) & set(self.refused)

    def to(self) -> list[str]:
        return [address for to, *_ in self.sent for address in to]
