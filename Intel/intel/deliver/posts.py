from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Iterable, Sequence
from datetime import datetime

from intel.contracts import Item, Story
from intel.deliver.render import TITLE_CHARS, clock_et, cut
from intel.deliver.same_news import repeats
from intel.process.stories import author_key

TICKER_SHARE = 0.25
REPORT_CHARS = 300


def item_text(item: Item) -> str:
    return item.ann.summary_zh if item.ann else item.title or item.text


def reports_line(posts: Iterable[Item], now: datetime) -> str:
    return '；'.join(f'{clock_et(p.published_at, now)} {cut(item_text(p), REPORT_CHARS)}' for p in posts)


def distinct(items: Iterable[Item], text: Callable[[Item], str], said: Iterable[str] = ()) -> list[Item]:
    out: dict[str, Item] = {}
    said = list(said)
    for item in items:
        if author_key(item) not in out and not repeats(text(item), said):
            out[author_key(item)] = item
            said.append(text(item))
    return list(out.values())


def _authors(items: Iterable[Item]) -> int:
    return len({author_key(i) for i in items})


def shared_tickers(items: Iterable[Item]) -> tuple[str, ...]:
    items = list(items)
    named: dict[str, set[str]] = defaultdict(set)
    for item in items:
        for ticker in item.tickers:
            named[ticker].add(author_key(item))
    shared = [t for t, authors in named.items() if len(authors) >= TICKER_SHARE * _authors(items)]
    return tuple(sorted(shared, key=lambda t: (-len(named[t]), t)))


def posts_title(items: Sequence[Item]) -> str:
    lead = next((i for i in items if i.ann), items[0] if items else None)
    return cut(item_text(lead) if lead else '', TITLE_CHARS) or '（无标题）'


def story_title(story: Story, items: Sequence[Item]) -> str:
    return cut(story.title_zh, TITLE_CHARS) or posts_title(items)
