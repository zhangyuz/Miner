from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta

from pymongo.database import Database

from intel.contracts import Desk, Item, Stance
from intel.process.stories import author_key
from intel.sources import desk_of, desks_of_lists
from intel.store import find

MEMBERS_WITHIN = timedelta(days=14)
STANCE_ZH = {Stance.BULLISH: '看多', Stance.BEARISH: '看空', Stance.NEUTRAL: '中性', Stance.MIXED: '多空都有'}


@dataclass(frozen=True)
class ViewDesk:
    heading: str
    rules: str
    note_label: str = ''
    takes_sides: bool = True
    with_signals: bool = False
    with_news: bool = False
    only_relevant: bool = False


DESKS: dict[Desk, ViewDesk] = {
    'traders': ViewDesk('交易员看法', """\
作者是看图和做期权的交易员。按股票、ETF 或指数归组，谈整个板块的归到板块，谈整个市场的归到“大盘”。写走势或形态（突破、\
回踩、连跌、站上或跌破均线，写明时间周期），关键价位（支撑、阻力、止损、目标），大额期权买卖（到期、行权价、金额；买看涨\
是 bullish，买看跌是 bearish），以及对个股、板块或大盘的其他判断。价位优先用“图”里的。note_zh 一律留空。""",
                        with_signals=True),
    'macro': ViewDesk('宏观看法', """\
作者是策略师、经济学家和财经媒体。观点、数据发布、统计、图表和事件都要写。按议题归组，例如“美联储”“通胀”“就业”“美债\
利率”“美元”“流动性”“股市估值”“原油”“中国经济”，ticker 留空。数据写明数值，帖子里有前值、预期或同比的一起写。stance \
是对美股的方向，看不出就用 neutral。note_zh：同一议题里看法相反时，用一句不超过 40 字的话写明分歧在哪里，否则留空。""",
                      '分歧', takes_sides=False, with_news=True),
    'influencers': ViewDesk('大V看法', """\
作者是评论员、行业研究者和名人。谈个股的归到该股票，谈行业或大主题的归到主题；企业负责人谈自己公司的话归到该公司的股票。\
作者自己的研究和一手数据也要写。note_zh：和“已经发过的”相比，对这个标的的看法变了（方向变了、理由变了），用一句不超过 \
40 字的话写明怎么变的，否则留空。""", '变化', only_relevant=True),
}


def sides_zh(people: Mapping[Stance, int]) -> list[str]:
    return [f'{STANCE_ZH[s]} {people[s]}' for s in (Stance.BULLISH, Stance.BEARISH) if people[s]]


def _members(ident: str, posts: Sequence[Item]) -> set[tuple[str, str]]:
    """A list also brings what its members refer to: the author of a post nobody in the list refers to is a member."""
    cited = {ref for p in posts for ref in (p.quoted_id, p.retweeted_id, p.reply_to_id)}
    return {(ident, author_key(p)) for p in posts if p.item_id not in cited}


def posts_of_lists(db: Database, now: datetime) -> dict[Desk, list[Item]]:
    """The own posts of the members of the lists of views, the newest first."""
    desks, out = desks_of_lists(db), {desk: [] for desk in DESKS}
    views = [ident for ident, desk in desks.items() if desk in DESKS]
    rows = find(db, Item, {'list_ids': {'$in': views}, 'published_at': {'$gte': now - MEMBERS_WITHIN, '$lte': now}},
                sort=[('published_at', -1), ('item_id', 1)], omit=('links', 'media'))
    members = set().union(*(_members(ident, [r for r in rows if ident in r.list_ids]) for ident in views))
    for post in rows:
        desk = desk_of(post, {i: d for i, d in desks.items() if d == 'news' or (i, author_key(post)) in members})
        if desk in out and post.ann and not post.retweeted_id:
            out[desk].append(post)
    return out
