from __future__ import annotations

import html
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from urllib.parse import urlsplit

from intel.deliver import templates as tpl
from intel.market_time import new_york

TITLE_CHARS = 120
TEXT_CHARS = 280
MAX_TICKERS = 12
MAX_URL_CHARS = 2000
GMAIL_CLIPS_ABOVE_BYTES = 95_000
SHORTENED = '内容过长，列表已截短。'
SAME_NEWS_OVERLAP = 0.25

_KIND_ZH = {'x': 'X', 'x_list': 'X', 'x_account': 'X', 'tweet': 'X', 'youtube': 'YouTube', 'video': 'YouTube',
            'rss': '新闻', 'news': '新闻', 'gdelt': 'GDELT'}
_CONTROL_OR_LINE_BREAK = re.compile(r'[\x00-\x1f\x7f\u2028\u2029]')
_C1_ZERO_WIDTH_BIDI_AND_BOM = re.compile(r'[\x80-\x9f\u200b-\u200f\u202a-\u202e\u2066-\u2069\ufeff]')


@dataclass(frozen=True)
class Block:
    title: str
    meta: str = ''
    url: str = ''
    points: tuple[Block, ...] = ()

    def __post_init__(self):
        object.__setattr__(self, 'url', safe_url(self.url))


@dataclass(frozen=True)
class Section:
    heading: str
    blocks: tuple[Block, ...] = ()
    text: str = ''
    basis: str = ''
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


def kinds_zh(kinds: Sequence[str]) -> str:
    return '、'.join(dict.fromkeys(_KIND_ZH.get(k, k) for k in kinds)) or '—'


def tickers_line(symbols: Sequence[str]) -> str:
    return ' '.join(f'${s}' for s in symbols[:MAX_TICKERS])


def block_text(block: Block, indent: str = '') -> list[str]:
    return [f'{indent}- {block.title} {block.url}'.rstrip(), *([f'{indent}  {block.meta}'] if block.meta else []),
            *(line for point in block.points for line in block_text(point, f'{indent}  '))]


def _block_html(block: Block) -> str:
    link = tpl.LINK.substitute(href=html.escape(block.url)) if block.url else ''
    template = tpl.STORY if block.meta else tpl.ROW
    return template.substitute(title=html.escape(block.title) + link, meta=html.escape(block.meta),
                               points=_blocks_html(block.points))


def _blocks_html(blocks: Sequence[Block]) -> str:
    rows = ''.join(map(_block_html, blocks))
    return tpl.LIST.substitute(rows=rows) if blocks and not blocks[0].meta else rows


def section_text(section: Section) -> list[str]:
    heading = f'{section.heading}{section.basis}：'
    if section.text:
        return [heading + section.text]
    left_out = [f'  另有 {section.left_out} 条未列出'] if section.left_out else []
    return [heading, *([line for b in section.blocks for line in block_text(b)] or ['  无']), *left_out]


def _section_html(section: Section) -> str:
    content = tpl.PARAGRAPH.substitute(text=html.escape(section.text)) if section.text else (
        _blocks_html(section.blocks) or tpl.EMPTY)
    if section.left_out:
        content += tpl.NOTE.substitute(text=f'另有 {section.left_out} 条未列出')
    return tpl.SECTION.substitute(heading=html.escape(section.heading + section.basis), content=content)


def _page(heading: str, meta: str, sections: Sequence[Section], ref: str, note: str) -> Rendered:
    footer = f'Miner 情报 · {ref} · 只发给本人，请勿转发'
    lines = [heading, meta, '', *(line for s in sections for line in [*section_text(s), '']),
             *([note, ''] if note else [])]
    body = ''.join(map(_section_html, sections)) + (tpl.NOTE.substitute(text=note) if note else '')
    return Rendered(subject=heading, text='\n'.join([*lines, footer, '']),
                    html=tpl.PAGE.substitute(heading=html.escape(heading), meta=html.escape(meta), body=body,
                                             footer=footer))


def _shorter(section: Section) -> Section:
    if any(b.points for b in section.blocks):
        return replace(section, blocks=tuple(replace(b, points=b.points[:len(b.points) // 2]) for b in section.blocks))
    return replace(section, blocks=section.blocks[:len(section.blocks) // 2])


def render(heading: str, meta: str, sections: Sequence[Section], ref: str) -> Rendered:
    heading = cut(heading, TITLE_CHARS)
    page = _page(heading, meta, sections, ref, '')
    while len(page.html.encode()) > GMAIL_CLIPS_ABOVE_BYTES and any(s.blocks for s in sections):
        sections = [_shorter(s) for s in sections]
        page = _page(heading, meta, sections, ref, SHORTENED)
    return page
