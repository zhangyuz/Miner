from __future__ import annotations

import html
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from itertools import groupby
from urllib.parse import urlsplit

from intel.deliver import templates as tpl
from intel.market_time import new_york

TITLE_CHARS = 120
TEXT_CHARS = 280
NAME_CHARS = 40
MAX_TICKERS = 12
MAX_URL_CHARS = 2000
GMAIL_CLIPS_ABOVE_BYTES = 95_000
SHORTENED = '内容过长，已省去部分内容。'
NOTHING = '没有重要事件。'
SAME_NEWS_OVERLAP = 0.25
NOTHING_NEW_OVERLAP = 0.8
_WEEKDAYS = '一二三四五六日'

_SIDE = re.compile(r'(看多|看空|多空)(?: \d+)?')
_CONTROL_OR_LINE_BREAK = re.compile(r'[\x00-\x1f\x7f\u2028\u2029]')
_C1_ZERO_WIDTH_BIDI_AND_BOM = re.compile(r'[\x80-\x9f\u200b-\u200f\u202a-\u202e\u2066-\u2069\ufeff]')


@dataclass(frozen=True)
class Link:
    name: str
    url: str = ''

    def __post_init__(self):
        object.__setattr__(self, 'name', cut(self.name, NAME_CHARS) or '—')
        object.__setattr__(self, 'url', safe_url(self.url))


@dataclass(frozen=True)
class Block:
    title: str
    label: str = ''
    why: str = ''
    meta: str = ''
    url: str = ''
    tickers: tuple[str, ...] = ()
    rows: tuple[tuple[str, str], ...] = ()
    cells: tuple[str, ...] = ()
    sources: tuple[Link, ...] = ()
    points: tuple[str, ...] = ()
    facts: tuple[str, ...] = ()
    ref: str = ''
    group: str = ''

    def __post_init__(self):
        object.__setattr__(self, 'url', safe_url(self.url))


@dataclass(frozen=True)
class Section:
    heading: str = ''
    blocks: tuple[Block, ...] = ()
    note: str = ''
    columns: tuple[str, ...] = ()
    numbered: bool = False
    boxed: bool = False
    cards: str = ''
    lines: bool = False
    left_out: int = 0


@dataclass(frozen=True)
class Rendered:
    subject: str
    text: str
    html: str


def _words(text: str) -> set[str]:
    plain = re.sub(r'https?://\S+', ' ', text.lower())
    return {*re.findall(r'[a-z0-9]+', plain), *re.findall(r'(?=([\u4e00-\u9fff]{2}))', plain)}


def repeats(text: str, said: Iterable[str], overlap: float = SAME_NEWS_OVERLAP) -> bool:
    words = _words(text)
    return any(words & other and len(words & other) >= overlap * min(len(words), len(other))
               for other in map(_words, said))


def _numbers(text: str) -> set[str]:
    return {*re.findall(r'\d+(?:[.,]\d+)*', text)}


def says_nothing_new(text: str, said: Iterable[str]) -> bool:
    words, numbers = _words(text), _numbers(text)
    return any(len(words & _words(other)) >= NOTHING_NEW_OVERLAP * len(words) and numbers <= _numbers(other)
               for other in said)


def cut(value: str, limit: int) -> str:
    visible = _C1_ZERO_WIDTH_BIDI_AND_BOM.sub('', value or '')
    text = ' '.join(_CONTROL_OR_LINE_BREAK.sub(' ', visible).split())
    return text if len(text) <= limit else text[:limit - 1].rstrip() + '…'


def safe_url(url: str) -> str:
    url = (url or '').strip()
    if len(url) > MAX_URL_CHARS or not url.isprintable() or ' ' in url:
        return ''
    try:
        parts = urlsplit(url)
    except ValueError:
        return ''
    return url if parts.scheme.lower() in ('http', 'https') and parts.hostname else ''


def time_et(utc: datetime) -> str:
    return f'{new_york(utc):%m-%d %H:%M} ET'


def day_zh(utc: datetime) -> str:
    day = new_york(utc)
    return f'{day.month}月{day.day}日 周{_WEEKDAYS[day.weekday()]}'


def clock_et(utc: datetime, now: datetime) -> str:
    at = new_york(utc)
    return f'{at:%H:%M}' if at.date() == new_york(now).date() else f'{at:%m-%d %H:%M}'


def window_zh(start: datetime, end: datetime) -> str:
    first, last = new_york(start), new_york(end)
    span = (f'{first:%H:%M}–{last:%H:%M}' if first.date() == last.date() else
            f'{day_zh(start)} {first:%H:%M} 至今天 {last:%H:%M}')
    return f'{span}（美东时间）'


def number_zh(number: int) -> str:
    return f'{number:,}' if number < 10_000 else f'{number / 10_000:,.1f}万'


def tickers_line(symbols: Sequence[str]) -> str:
    return ' '.join(f'${s}' for s in symbols[:MAX_TICKERS])


def named_cells(columns: Sequence[str], block: Block) -> str:
    return ' · '.join([block.title, *(f'{name} {cell}' for name, cell in zip(columns[1:], block.cells))])


def _origin(block: Block) -> list[str]:
    return [*filter(None, [block.meta]), *(f'{s.name} {s.url}'.rstrip() for s in block.sources)]


def block_text(block: Block, mark: str = '- ', columns: Sequence[str] = ()) -> list[str]:
    title = f'{block.label}：{block.title}' if block.label else named_cells(columns, block)
    below = [block.why, tickers_line(block.tickers), *(f'{name}：{text}' for name, text in block.rows),
             ' · '.join(_origin(block)),
             *(f'- {point}' for point in block.points)]
    return [f'{mark}{title} {block.url}'.rstrip(), *(f'  {line}' for line in below if line)]


def _groups(blocks: Iterable[Block]) -> list[tuple[str, list[Block]]]:
    return [(group, list(members)) for group, members in groupby(blocks, key=lambda b: b.group)]


def _line_text(block: Block) -> list[str]:
    said = '：'.join(filter(None, [block.title, block.why]))
    about = ' '.join(filter(None, [block.label, said, tickers_line(block.tickers)]))
    return [' · '.join([f'- {about}', *_origin(block)]), *(f'  · {point}' for point in block.points)]


def section_text(section: Section) -> list[str]:
    heading = [f'【{section.heading}】{section.note}'] if section.heading else []
    if section.lines:
        blocks = [line for group, members in _groups(section.blocks)
                  for line in [*filter(None, [group]), *(line for b in members for line in _line_text(b))]]
    else:
        blocks = [line for n, block in enumerate(section.blocks, 1)
                  for line in block_text(block, f'{n}. ' if section.numbered else '- ', section.columns)]
    left_out = [f'  另有 {section.left_out} 条未列出'] if section.left_out else []
    return [*heading, *(blocks or ['  无']), *left_out]


def _tag(name: str, style: str, content: str) -> str:
    return f'<{name} style="{style}">{content}</{name}>\n' if content else ''


def _link(text: str, url: str, style: str = tpl.LINK) -> str:
    text = html.escape(text)
    look = f' style="{style}"' if style else ''
    return f'<a href="{html.escape(url)}"{look}>{text}</a>' if url else text


def _rows_html(rows: Sequence[tuple[str, str]]) -> str:
    return _tag('table', tpl.ROWS, ''.join(
        f'<tr>{_tag("td", tpl.ROW_LABEL + tpl.LABEL_COLOURS.get(name, tpl.GREY), html.escape(name))}'
        f'{_tag("td", tpl.ROW_TEXT, html.escape(text))}</tr>' for name, text in rows))


def _chips(block: Block) -> str:
    return ''.join(_tag('span', tpl.CHIP, html.escape(t)) for t in block.tickers[:MAX_TICKERS])


def _points_html(block: Block) -> str:
    return _tag('ul', tpl.POINTS, ''.join(f'<li>{html.escape(p)}</li>' for p in block.points))


def _links(block: Block, style: str = tpl.LINK) -> list[str]:
    return [_link(s.name, s.url, style) for s in block.sources]


def _sides_html(text: str) -> str:
    return _SIDE.sub(lambda m: f'<span class="{tpl.SIDES[m[1]]}">{m[0]}</span>', html.escape(text))


def _origin_html(block: Block) -> str:
    return ' · '.join(filter(None, [html.escape(block.meta), *_links(block)]))


def _block_html(block: Block) -> str:
    return ''.join([
        _tag('div', tpl.SMALL, html.escape(block.label)),
        _tag('div', tpl.TITLE, _link(block.title, block.url, tpl.TITLE_LINK)),
        _tag('div', tpl.TEXT, html.escape(block.why)), _chips(block), _rows_html(block.rows),
        _tag('div', tpl.SMALL, _origin_html(block)), _points_html(block)])


def _card_html(block: Block, style: str) -> str:
    return _tag('div', style, ''.join([
        _tag('div', tpl.TITLE, f'{html.escape(block.title)} {_chips(block)}'),
        _tag('div', tpl.TEXT, html.escape(block.why)), _points_html(block),
        _tag('div', tpl.SMALL, html.escape(block.meta)), _tag('div', tpl.SMALL, ' · '.join(_links(block)))]))


def _lines_html(blocks: Iterable[Block]) -> str:
    def row(block: Block) -> str:
        title, why = html.escape(block.title), html.escape(block.why)
        said = f'<b>{title}</b> {_chips(block)} {why}' if why else f'{title} {_chips(block)}'
        origin = ' · '.join(filter(None, [_sides_html(block.meta), *_links(block, style='')]))
        points = ''.join(f'<div class="more">· {html.escape(point)}</div>' for point in block.points)
        return (f'<tr><td class="time">{_sides_html(block.label)}</td><td class="line">{said}'
                f'{" " if block.sources else "<br>"}<small>{origin}</small>{points}</td></tr>')
    return ''.join(_tag('div', tpl.GROUP, _sides_html(group)) + _tag('table', tpl.TABLE, ''.join(map(row, members)))
                   for group, members in _groups(blocks))


def _blocks_html(section: Section) -> str:
    if section.cards:
        return ''.join(_card_html(b, tpl.CARDS[section.cards]) for b in section.blocks)
    if section.lines:
        return _lines_html(section.blocks)
    if section.columns:
        head = ''.join(_tag('th', tpl.COLUMN, html.escape(c)) for c in section.columns)
        return _tag('table', tpl.TABLE, f'<tr>{head}</tr>' + ''.join(
            f'<tr>{_tag("td", tpl.CELL, _block_html(b))}'
            f'{"".join(_tag("td", tpl.CELL, html.escape(c)) for c in b.cells)}</tr>' for b in section.blocks))
    if section.numbered:
        return _tag('table', tpl.TABLE, ''.join(
            f'<tr>{_tag("td", tpl.NUMBER, str(n))}{_tag("td", tpl.NUMBERED, _block_html(b))}</tr>'
            for n, b in enumerate(section.blocks, 1)))
    return ''.join(_tag('div', tpl.ENTRY, _block_html(b)) for b in section.blocks)


def _section_html(section: Section) -> str:
    left_out = f'另有 {section.left_out} 条未列出' if section.left_out else ''
    content = _blocks_html(section) + _tag('div', tpl.NOTE, left_out)
    heading = html.escape(section.heading) + (
        f' <span style="{tpl.NOTE_BESIDE}">{html.escape(section.note)}</span>' if section.note else '')
    if section.boxed:
        return _tag('div', tpl.BOX, _tag('div', tpl.BOX_HEADING, heading) + content)
    return _tag('div', tpl.HEADING, heading) + content


@dataclass(frozen=True)
class _Frame:
    heading: str
    meta: str
    ref: str
    note: str

    def page(self, sections: Sequence[Section], shortened: str = '') -> Rendered:
        sections = [s for s in sections if s.blocks]
        notes = [*filter(None, [NOTHING if not sections else shortened, self.note]),
                 f'Miner 情报 · {self.ref} · 只发给本人，请勿转发']
        body = ''.join([*map(_section_html, sections), *(_tag('div', tpl.NOTE, html.escape(n)) for n in notes)])
        lines = [self.heading, self.meta, '',
                 *(line for s in sections for line in [*section_text(s), '']), '\n\n'.join(notes), '']
        return Rendered(self.heading, '\n'.join(lines), tpl.PAGE.substitute(
            heading=html.escape(self.heading), meta=html.escape(self.meta), body=body))


def _importance(section: Section) -> int:
    return 2 if section.numbered or section.cards else 1 if section.columns or section.lines else 0


def _with_fewer_points(section: Section) -> Section:
    if section.lines:
        return section
    return replace(section, blocks=tuple(replace(b, points=b.points[:len(b.points) // 2]) for b in section.blocks))


def _without_links(section: Section) -> Section:
    if not (section.lines or section.cards):
        return section
    return replace(section, blocks=tuple(replace(b, sources=tuple(Link(s.name) for s in b.sources))
                                         for b in section.blocks))


def _with_fewer_rows(section: Section) -> Section:
    if not section.columns:
        return section
    kept = (len(section.blocks) + 1) // 2
    return replace(section, blocks=section.blocks[:kept], left_out=section.left_out + len(section.blocks) - kept)


def _shorter(sections: Sequence[Section]) -> list[Section]:
    for importance in range(3):
        for less in (_with_fewer_points, _without_links, _with_fewer_rows):
            for n, section in reversed([*enumerate(sections)]):
                if _importance(section) == importance and not section.boxed and (shorter := less(section)) != section:
                    return [*sections[:n], shorter, *sections[n + 1:]]
    return list(sections)


def render(heading: str, meta: str, sections: Sequence[Section], ref: str, note: str = '') -> Rendered:
    """A mail that does not fit without its details goes out whole: Gmail offers the whole of a mail it clips."""
    frame = _Frame(cut(heading, TITLE_CHARS), meta, ref, note)
    whole = page = frame.page(sections)
    while len(page.html.encode()) > GMAIL_CLIPS_ABOVE_BYTES:
        shorter = _shorter(sections)
        if shorter == list(sections):
            return whole
        sections, page = shorter, frame.page(shorter, SHORTENED)
    return page
