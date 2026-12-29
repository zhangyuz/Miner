from __future__ import annotations

import re
from collections.abc import Iterable, Sequence

from pymongo.database import Database

from intel.contracts import Alert, AlertKind, Brief
from intel.deliver.mailing import LOG_CHANNEL
from intel.deliver.render import Block, cut, repeats, tickers_line
from intel.store import get

BRIEF_CHARS = 4000
SAME_EVENT_OVERLAP = 0.5
NEWS_MAILS = (AlertKind.BREAKING, AlertKind.BRIEF, AlertKind.DIGEST)
REPEATED_RULE = """\
repeated：“已经发过的”里已经有同样的事实时为 true。换一种说法、换一家媒体、补充背景或解读、\
又多了几家报道，都不算新的事实。有还没发过的决定、行动、表态、数字或结果时为 false，\
哪怕它属于已经发过的大事件；这时标题和内容只写新的事实。"""
_AFTER_HEADLINE = '\t'
_TICKER = re.compile(r'\$([A-Z][A-Z.]*)')


def mailed(alert: Alert) -> bool:
    return bool(alert.mailed_to) or LOG_CHANNEL in alert.channels


def sums_up_the_day(mail: Alert) -> bool:
    return not mail.ref_id.startswith('premarket:')


def told_briefs(db: Database, mails: Sequence[Alert]) -> list[Brief]:
    keys = (m.ref_id.split(':') for m in mails if m.kind == AlertKind.BRIEF)
    return [b for kind, day in keys if (b := get(db, Brief, kind=kind, day=day))]


def told_lines(mails: Sequence[Alert]) -> list[str]:
    return [line for m in mails if m.kind != AlertKind.BRIEF for line in m.body.splitlines()]


def told_text(db: Database, mails: Sequence[Alert]) -> str:
    lines = (line.replace(_AFTER_HEADLINE, '：') for line in told_lines(mails))
    return '\n'.join([*lines, *(cut(b.text, BRIEF_CHARS) for b in told_briefs(db, mails))])


def line_of(title: str, tickers: Sequence[str], text: str = '') -> str:
    return _AFTER_HEADLINE.join(filter(None, [f'{title} {tickers_line(tickers)}'.rstrip(), text]))


def block_of(line: str) -> Block:
    headline = line.split(_AFTER_HEADLINE)[0]
    return Block(_TICKER.sub('', headline), tickers=tuple(_TICKER.findall(headline)))


def _same_event(one: Block, other: Block) -> bool:
    of_other_companies = one.tickers and other.tickers and not set(one.tickers) & set(other.tickers)
    return not of_other_companies and repeats(one.title, [other.title], SAME_EVENT_OVERLAP)


def fresh(blocks: Iterable[Block], told: Sequence[Block], limit: int) -> tuple[Block, ...]:
    kept: list[Block] = []
    for block in blocks:
        if len(kept) < limit and not any(_same_event(block, other) for other in (*told, *kept)):
            kept.append(block)
    return tuple(kept)
