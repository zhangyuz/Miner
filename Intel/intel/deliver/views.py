from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Collection, Iterable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime

from pymongo.database import Database

from intel.contracts import Desk, Item, Stance
from intel.deliver.desks import DESKS, STANCE_ZH, ViewDesk, sides_zh
from intel.deliver.posts import distinct
from intel.deliver.reading import Subject, is_long, read_views
from intel.deliver.render import Block, Link, Section, clock_et, cut
from intel.deliver.same_news import says_nothing_new
from intel.llm.base import LLMClient
from intel.process.stories import author_key
from intel.scoring.signals import Signal, signals
from intel.sources import author_names, news_only
from intel.store import find

POST_CHARS, QUOTE_CHARS = 16_000, 1000
WEDGE_ZH = {'pop': 'Wedge Pop', 'drop': 'Wedge Drop'}
OTHERS = '其他'
_SIDES = (Stance.BULLISH, Stance.BEARISH, Stance.MIXED, Stance.NEUTRAL)
_ADDRESSES_AND_NAMES = re.compile(r'https?://\S+|@\w+')


def _says_something(post: Item) -> bool:
    return bool(post.chart_zh or post.quoted_id or _ADDRESSES_AND_NAMES.sub('', post.text).strip())


def _left_to_the_news(db: Database, posts: Iterable[Item]) -> list[Item]:
    """A chart or a long post holds more than the fact the media tell."""
    facts = [p for p in posts if p.story_id and p.ann.is_fact and not p.chart_zh and not is_long(p)]
    told = {i.story_id for i in find(db, Item, {'story_id': {'$in': [p.story_id for p in facts]}, **news_only(db)})}
    return [p for p in facts if p.story_id in told]


def _text(post: Item, names: Mapping[str, str], quoted: Item | None, now: datetime) -> str:
    long = '（长文）' if is_long(post) else ''
    lines = [f'{clock_et(post.published_at, now)} {names[post.item_id]}{long}：{cut(post.text, POST_CHARS)}']
    if post.chart_zh:
        lines.append(f'  图：{cut(post.chart_zh, POST_CHARS)}')
    if quoted:
        lines.append(f'  引用 {names[quoted.item_id]}：{cut(quoted.text, QUOTE_CHARS)}')
    return '\n'.join(lines)


def _texts(db: Database, posts: Sequence[Item], now: datetime) -> dict[str, str]:
    quoted = {i.item_id: i for i in find(db, Item, {'item_id': {'$in': [p.quoted_id for p in posts if p.quoted_id]}})}
    names = author_names(db, [*posts, *quoted.values()])
    return {p.item_id: _text(p, names, quoted.get(p.quoted_id), now) for p in posts}


def _heading(desk: ViewDesk, subject: Subject) -> str:
    if subject.people() < 2:
        return subject.title
    sides = sides_zh({s: subject.people(s) for s in Stance}) if desk.takes_sides else []
    return ' · '.join([subject.title, f'{subject.people()} 人', *sides])


def _signal_text(signal: Signal) -> str:
    def day(trade_date: str) -> str:
        return f'{trade_date[4:6]}-{trade_date[6:]}'
    fast, slow = ('高于' if signal.close >= average else '低于' for average in (signal.ema10, signal.ema20))
    averages = (f'{fast} 10 日线 {signal.ema10:,.2f} 和 20 日线 {signal.ema20:,.2f}' if fast == slow else
                f'{fast} 10 日线 {signal.ema10:,.2f}，{slow} 20 日线 {signal.ema20:,.2f}')
    return ' · '.join(filter(None, [
        f'{day(signal.trade_date)} 收盘 {signal.close:,.2f}，{averages}',
        signal.wedge and f'{day(signal.wedge_date)} {WEDGE_ZH[signal.wedge]}', '自选股' if signal.watched else '']))


def _one_remark(desk: ViewDesk, subject: Subject, signal: Signal | None) -> bool:
    return subject.people() == len(subject.views) == 1 and not signal and not (subject.note and desk.note_label)


def _blocks(desk: ViewDesk, subject: Subject, signal: Signal | None, group: str, names: Mapping[str, str],
            now: datetime) -> Iterable[Block]:
    said: list[str] = []
    for view in subject.views:
        time_or_day = clock_et(view.posts[0].published_at, now).split()[0]
        side = STANCE_ZH[view.stance] if view.stance != Stance.NEUTRAL else ''
        label, meta = (side, time_or_day) if desk.takes_sides else (time_or_day, '')
        title, why = (subject.title, view.text) if group == OTHERS and subject.title else (view.text, '')
        points = tuple(p for p in view.points if not says_nothing_new(p, [view.text, *said]))
        said += points
        yield Block(title, label, why, meta, group=group, points=points,
                    sources=tuple(Link(names[p.item_id], p.url) for p in distinct(view.posts, lambda p: '')))
    if subject.note and desk.note_label:
        yield Block(subject.note, desk.note_label, group=group)
    if signal:
        yield Block(_signal_text(signal), '数据', group=group)


def _same_remarks_joined(subjects: Iterable[Subject]) -> list[Subject]:
    about: dict[tuple, list[Subject]] = defaultdict(list)
    for subject in subjects:
        view, = subject.views
        about[tuple(p.item_id for p in view.posts), view.stance, view.text, view.points].append(subject)
    return [replace(same[0], name='、'.join(s.title for s in same), ticker='') for same in about.values()]


def _told_lines(subject: Subject, names: Mapping[str, str]) -> Iterable[str]:
    for view in subject.views:
        people = '、'.join(dict.fromkeys(names[p.item_id] for p in view.posts))
        yield f'{subject.title} {STANCE_ZH[view.stance]}（{people}）{view.text}'.lstrip()


def _note(told: Collection[str], posts: Sequence[Item], in_the_news: int) -> str:
    people, rest = len({author_key(p) for p in posts if p.item_id in told}), len(posts) - len(told) - in_the_news
    return (f'{people} 人 · {len(told)} 条帖子' + (f'，略去闲聊、广告等 {rest} 条' if rest else '')
            + (f'，另 {in_the_news} 条已见新闻' if in_the_news else ''))


def views_of(db: Database, client: LLMClient, requests: ThreadPoolExecutor, name: Desk, posts: Sequence[Item],
             now: datetime, told: Sequence[str]) -> tuple[Section | None, list[str]]:
    desk, names = DESKS[name], author_names(db, posts)
    in_the_news = [] if desk.with_news else _left_to_the_news(db, posts)
    worth = [p for p in posts if p not in in_the_news and _says_something(p)]
    subjects = read_views(client, requests, desk, worth, _texts(db, worth, now), told)
    if not subjects:
        return None, []
    own = signals(db, {s.ticker for s in subjects if s.listed}, now) if desk.with_signals else {}
    alone = [s for s in subjects if _one_remark(desk, s, own.get(s.ticker))]
    others = _same_remarks_joined(alone)
    if desk.takes_sides:
        others.sort(key=lambda s: _SIDES.index(s.views[0].stance))
    shared = sorted((s for s in subjects if s not in alone),
                    key=lambda s: (not (s.ticker in own and own[s.ticker].watched), -s.people()))
    grouped = [*((s, _heading(desk, s)) for s in shared), *((s, OTHERS) for s in others)]
    blocks = tuple(b for s, group in grouped for b in _blocks(desk, s, own.get(s.ticker), group, names, now))
    told_now = {p.item_id for s in subjects for p in s.posts}
    return (Section(desk.heading, blocks, _note(told_now, posts, len(in_the_news)), lines=True),
            [line for s, _ in grouped for line in _told_lines(s, names)])
