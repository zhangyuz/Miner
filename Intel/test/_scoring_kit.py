"""Builders of real-shaped intel documents for the scoring tests (synthetic ids and handles)."""
from __future__ import annotations

import itertools
from datetime import date, datetime, timedelta

from intel.contracts import (Annotation, BasketMember, Item, Source, Story, Theme, XAuthor)
from intel.store import insert_new, save_items, upsert

DAILY = 'ticker_daily_info'
_ids = itertools.count(1)


def hexid(prefix: str, n: int) -> str:
    return f'{prefix}_{n:012x}'


def theme(n: int, first_seen: datetime, *, status='active', stage='nascent', merged_into=None,
          reactivated_at=None, basket=(), last_active=None, name_zh=None) -> Theme:
    return Theme(theme_id=hexid('th', n), name_zh=name_zh or f'主题{n}', name_en=f'Theme {n}',
                 first_seen=first_seen, last_active=last_active or first_seen, status=status, stage=stage,
                 merged_into=merged_into, reactivated_at=reactivated_at,
                 basket=[BasketMember(symbol=s, weight=w) for s, w in basket])


def story(n: int, first: datetime, last: datetime | None = None, *, primary=None, secondary=(),
          merged_into=None) -> Story:
    return Story(story_id=hexid('st', n), first_seen=first, last_seen=last or first, item_count=1,
                 author_count=1, source_kinds=['x_list'], primary_theme_id=primary,
                 secondary_theme_ids=list(secondary), merged_into=merged_into)


def annotation(stance: str, at: datetime) -> Annotation:
    return Annotation(lang='en', market_relevant=True, event_type='other', stance=stance, is_fact=False,
                      breaking_candidate=False, summary_zh='摘要', model='fake', annotated_at=at)


def item(story_id: str | None, published: datetime, author: str = 'syn_alice', *, kind='tweet',
         source_key='xlist:1', stance=None, item_id=None) -> Item:
    prefix = {'tweet': 'x', 'news': 'rss', 'video': 'yt'}[kind]
    return Item(item_id=item_id or f'{prefix}:{next(_ids)}', kind=kind, source_key=source_key, author=author,
                published_at=published, fetched_at=published, text='synthetic text', story_id=story_id,
                ann=annotation(stance, published) if stance else None)


def source(key: str, kind: str, weight: float = 1.0) -> Source:
    return Source(key=key, kind=kind, name=key, weight=weight, added_at=datetime(2026, 1, 1))


def x_author(handle: str, followers: int) -> XAuthor:
    return XAuthor(username=handle, followers=followers, updated_at=datetime(2026, 1, 1))


def store(db, *, themes=(), stories=(), items=(), sources=(), authors=()):
    for t in themes:
        upsert(db, t)
    insert_new(db, list(stories))
    save_items(db, list(items))
    for s in sources:
        upsert(db, s)
    for a in authors:
        upsert(db, a)


def weekdays(start: date, n: int) -> list[date]:
    out, day = [], start
    while len(out) < n:
        if day.weekday() < 5:
            out.append(day)
        day += timedelta(days=1)
    return out


def insert_bars(db, ticker: str, days, closes, volume: float = 1e6):
    db[DAILY].insert_many([
        {'ticker': ticker, 'interval': '1d', 'trade_date': d.strftime('%Y,%m,%d,') + '00,00,00,000000',
         'open': c, 'high': c, 'low': c, 'close': c, 'volume': volume, 'stock_splits': 0.0}
        for d, c in zip(days, closes)])
