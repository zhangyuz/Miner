from __future__ import annotations

import os
from datetime import datetime, timedelta
from unittest import mock

from intel.contracts import Alert, AlertKind, Annotation, Item, Story, alert_id
from intel.process.breaking import BreakingPayload

ME, OTHER = 'me@example.com', 'second@example.com'
OPEN = datetime(2026, 12, 9, 13, 30)
T = datetime(2026, 12, 9, 15)


def receivers(*addresses):
    return mock.patch.dict(os.environ, {'INTEL_MAIL_RECEIVERS': ', '.join(addresses)})


def annotation(summary: str) -> Annotation:
    return Annotation(lang='en', market_relevant=True, event_type='other', stance='neutral', is_fact=True,
                      breaking_candidate=False, summary_zh=summary, model='fake', annotated_at=T)


def item(item_id: str, story: str | None = None, author='a', at=T, *, summary='', text='text', **fields) -> Item:
    kind, source = {'x': ('tweet', 'xlist:1'), 'yt': ('video', 'yt:c'),
                    'rss': ('news', 'rss:feed')}[item_id.split(':')[0]]
    return Item(item_id=item_id, kind=kind, source_key=source, author=author, published_at=at, text=text,
                story_id=story and f'st_{story:0>12}', ann=annotation(summary) if summary else None,
                **{'fetched_at': at, 'clustered_at': at, **fields})


def story(n: str, authors: int, first=T, last=T, **fields) -> Story:
    return Story(**{'story_id': f'st_{n:0>12}', 'first_seen': first, 'last_seen': last, 'item_count': authors,
                    'author_count': authors, 'source_kinds': ['x_account'], **fields})


def mailed(ref: str, at=T, kind=AlertKind.BREAKING, **fields) -> Alert:
    return Alert(**{'alert_id': alert_id(kind, ref), 'kind': kind, 'ref_id': ref, 'created_at': at,
                    'mailed_to': ['me'], **fields})


def breaking(n: str, at=T, **fields) -> Alert:
    return mailed(f'st_{n:0>12}', at, **fields)


def payload(items=(), **fields) -> BreakingPayload:
    subject = story('b1', 4, OPEN, title_zh='紧急降息', breaking_what='降息50基点', breaking_reason='影响全市场',
                    breaking_confirmed_at=OPEN, **fields) if not fields else story('b1', 4, OPEN, **fields)
    return BreakingPayload(f'breaking:{subject.story_id}', subject, tuple(items),
                           {i.item_id: i.author or 'Flash Wire' for i in items}, 'authors',
                           OPEN + timedelta(minutes=5))


class Mailbox:
    def __init__(self, *refused: str):
        self.refused, self.sent = refused, []

    def __call__(self, subject, text, html, to):
        self.sent.append((to, subject, text, html))
        return not set(to) & set(self.refused)

    def to(self) -> list[str]:
        return [address for to, *_ in self.sent for address in to]
