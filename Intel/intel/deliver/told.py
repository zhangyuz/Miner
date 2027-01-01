from __future__ import annotations

import re
from collections.abc import Iterable, Iterator, Sequence
from datetime import date, datetime
from enum import StrEnum
from typing import NamedTuple

from pymongo.database import Database

from intel.contracts import Alert, AlertKind, Brief, ReportKind
from intel.deliver.mailing import LOG_CHANNEL
from intel.deliver.render import Block, tickers_line
from intel.deliver.same_news import likeness, repeats
from intel.store import get

DAY_SUMMARY, TOP_NEWS, HOT_EVENTS = '今日总结', '先看这', '热门事件'
SAME_EVENT_OVERLAP = 0.5
NEWS_MAILS = (AlertKind.BREAKING, AlertKind.BRIEF, AlertKind.DIGEST)
NEWS_RULE = """\
news：把这一条和“已经发过的”比较，选一种：
  新事件：那里没有说过这件事。
  新进展：说过这件事，但有了那里没有的决定、行动、表态或结果，或者原来的数字变了；标题和内容只写新的事实。
  补充细节：说过这件事，只多了名称、数字、背景或解读。
  已说过：说过这件事，没有多出任何事实，只是换了说法或媒体，又多了几家报道，或者重申原来的立场、仍然没有决定。"""
SUBJECT_RULE = """\
tickers：标题主角的代码，只能从这一条列出的代码里选；消息来源和顺带提到的公司不算，没有就为空列表。"""
_AFTER_HEADLINE = '\t'
_TICKER = re.compile(r'\$([A-Z][A-Z0-9]*(?:[.-][A-Z]+)*)')
_LIST_MARK = re.compile(r'^(?:- |\d+\. )')
_CODES_OR_ADDRESSES = re.compile(r'^\$[A-Z0-9.-]+(?: \$[A-Z0-9.-]+)*$|https?://')


class News(StrEnum):
    EVENT = '新事件'
    PROGRESS = '新进展'
    DETAIL = '补充细节'
    TOLD = '已说过'

    @property
    def repeated(self) -> bool:
        return self in (News.DETAIL, News.TOLD)


class ToldLine(NamedTuple):
    at: datetime
    text: str


def mailed(alert: Alert) -> bool:
    return bool(alert.mailed_to) or LOG_CHANNEL in alert.channels


def report_ref(kind: ReportKind, day: date) -> str:
    return f'{kind}:{day}'


def sums_up_the_day(mail: Alert) -> bool:
    return not mail.ref_id.startswith('premarket:')


def told_briefs(db: Database, mails: Sequence[Alert]) -> list[Brief]:
    keys = (m.ref_id.split(':') for m in mails if m.kind == AlertKind.BRIEF)
    return [b for kind, day in keys if (b := get(db, Brief, kind=kind, day=day))]


def told_lines(mails: Sequence[Alert]) -> list[ToldLine]:
    return [ToldLine(m.created_at, line) for m in mails if m.kind != AlertKind.BRIEF for line in m.body.splitlines()]


def _news_of(brief: Brief) -> Iterator[str]:
    for section in re.split(r'^【', brief.text, flags=re.MULTILINE):
        if section.startswith((DAY_SUMMARY, TOP_NEWS, HOT_EVENTS)):
            lines = section.split('\n\n')[0].splitlines()[1:]
            news = (_LIST_MARK.sub('', line.strip()) for line in lines
                    if line.startswith(' ') or not section.startswith(DAY_SUMMARY))
            yield from (line for line in news if not _CODES_OR_ADDRESSES.search(line))


def all_told(db: Database, mails: Sequence[Alert]) -> list[ToldLine]:
    return [*told_lines(mails),
            *(ToldLine(brief.created_at, line) for brief in told_briefs(db, mails) for line in _news_of(brief))]


def of_subject(named: Iterable[str], listed: Sequence[str]) -> tuple[str, ...]:
    return tuple(t for t in dict.fromkeys(n.lstrip('$') for n in named) if t in listed)


def line_of(title: str, tickers: Sequence[str], text: str = '') -> str:
    return _AFTER_HEADLINE.join(filter(None, [f'{title} {tickers_line(tickers)}'.rstrip(), text]))


def headline_of(line: str) -> str:
    return line.split(_AFTER_HEADLINE)[0]


def as_text(line: str) -> str:
    return line.replace(_AFTER_HEADLINE, '：')


def block_of(line: str) -> Block:
    headline = headline_of(line)
    return Block(_TICKER.sub('', headline), tickers=tuple(_TICKER.findall(headline)))


def _same_event(one: Block, other: Block) -> bool:
    of_other_companies = one.tickers and other.tickers and not set(one.tickers) & set(other.tickers)
    return not of_other_companies and repeats(one.title, [other.title], SAME_EVENT_OVERLAP)


def likely_first(told: Sequence[Block], blocks: Sequence[Block]) -> list[Block]:
    titles = [block.title for block in blocks]
    return sorted(told, key=lambda other: likeness(other.title, titles), reverse=True)


def fresh(blocks: Iterable[Block], told: Sequence[Block]) -> tuple[Block, ...]:
    kept: list[Block] = []
    for block in blocks:
        if not any(_same_event(block, other) for other in (*told, *kept)):
            kept.append(block)
    return tuple(kept)
