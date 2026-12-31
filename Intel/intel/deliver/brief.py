from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta

from pymongo.database import Database

from intel.config import IntelSettings
from intel.contracts import (Alert, AlertKind, Brief, Call, Direction, Item, Period, Stance, Story, Theme,
                             ThemeMetric, ThemeStage, ThemeStatus, VideoView, YoutubeVideo)
from intel.evaluate.forward import MAX_GRADE_AGE_DAYS
from intel.deliver.heat import HotEvent, hot_events, outlets
from intel.deliver.render import NAME_CHARS, TEXT_CHARS, TITLE_CHARS, Block, Link, Section, cut, repeats, time_et
from intel.deliver.told import HOT_EVENTS, NEWS_MAILS, block_of, fresh, mailed, told_briefs, told_lines
from intel.market_time import new_york, trading_day
from intel.process.stories import author_key, story_items
from intel.scoring.calls import STAGE_ZH, late_reason
from intel.scoring.daily import day_ts, scored_dates
from intel.scoring.scores import reasons
from intel.sources import author_names
from intel.store import find, get, survivor

MAX_CANDIDATES = 15
MIN_OUTLETS = 2
MAX_VIDEOS = 5
MAX_THEMES = 10
MAX_CALLS = 10
ITEMS_PER_STORY = 3
TICKER_SHARE = 0.25
SUMMARY_CHARS = 500
LOOKBACK = timedelta(hours=48)

DIRECTION_ZH = {'rise': '即将上涨', 'fade': '即将向下'}
_STANCE_ZH = {Stance.BULLISH: '看多', Stance.BEARISH: '看空', Stance.NEUTRAL: '中性', Stance.MIXED: '分歧'}


def item_text(item: Item) -> str:
    return item.ann.summary_zh if item.ann else item.title or item.text


def evidence(name: str, at: datetime, text: str, url: str) -> Block:
    return Block(cut(text, TEXT_CHARS), f'{cut(name, NAME_CHARS) or "—"} · {time_et(at)}', url=url)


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


def _posts_title(items: Sequence[Item]) -> str:
    lead = next((i for i in items if i.ann), items[0] if items else None)
    return cut(item_text(lead) if lead else '', TITLE_CHARS) or '（无标题）'


def story_title(story: Story, items: Sequence[Item]) -> str:
    return cut(story.title_zh, TITLE_CHARS) or _posts_title(items)


@dataclass(frozen=True)
class Told:
    headlines: tuple[Block, ...] = ()
    last_hourly: datetime = datetime.min


def _titles_of_stories(db: Database, brief: Brief) -> list[str]:
    stories = (survivor(db, Story, story_id=ref) for ref in brief.story_ids)
    return [story_title(s, story_items(db, s.story_id)) for s in stories if s]


def told_before(db: Database, start: datetime, end: datetime) -> Told:
    recent = {'kind': {'$in': NEWS_MAILS}, 'created_at': {'$gte': start - LOOKBACK, '$lt': end}}
    mails = [a for a in find(db, Alert, recent, sort=[('created_at', -1)])
             if mailed(a) and (a.kind != AlertKind.BRIEF or a.created_at <= start)]
    titles = [title for b in told_briefs(db, mails) for title in b.titles or _titles_of_stories(db, b)]
    last_hourly = max((m.created_at for m in mails if m.kind == AlertKind.DIGEST), default=datetime.min)
    return Told(tuple(map(block_of, [*titles, *told_lines(mails)])), last_hourly)


def _event_block(db: Database, event: HotEvent) -> Block:
    items, (story_id,) = event.new, event.story_ids
    title, names = _posts_title(items), author_names(db, items)
    writers = distinct(items, lambda i: '')[:ITEMS_PER_STORY]
    statements = distinct(items, item_text, said=[title])[:ITEMS_PER_STORY]
    return Block(title, meta=f'{outlets(items)} 家报道', tickers=shared_tickers(items), ref=story_id,
                 sources=tuple(Link(names[i.item_id], i.url) for i in writers),
                 points=tuple(cut(item_text(i), TEXT_CHARS) for i in statements))


def event_section(db: Database, told: Told, start: datetime, end: datetime) -> Section:
    """An hourly mail tells everything that is new until its time, so only what came after it is left."""
    events = [_event_block(db, e) for e in hot_events(db, max(start, told.last_hourly), end)
              if outlets(e.new) >= MIN_OUTLETS]
    return Section(HOT_EVENTS, fresh(events, told.headlines, MAX_CANDIDATES), note='上一封每小时速递之后的，按热度',
                   numbered=True)


def _video_block(title: str, channel: str, at: datetime, summary: str, url: str, views: Sequence[VideoView] = (),
                 points: Sequence[str] = ()) -> Block:
    named: dict[Stance, list[str]] = defaultdict(list)
    for view in views:
        named[view.stance].append(view.symbol or cut(view.name, NAME_CHARS))
    said = (f'{_STANCE_ZH[v.stance]} {v.name if v.symbol in v.name else f"{v.name} {v.symbol}"}：{v.reason_zh}'
            for v in views)
    return Block(cut(title, TITLE_CHARS), f'{cut(channel, NAME_CHARS) or "—"} · {new_york(at):%m-%d}',
                 cut(summary, SUMMARY_CHARS), url=url,
                 rows=tuple((label, '、'.join(named[s])) for s, label in _STANCE_ZH.items() if named[s]),
                 points=tuple(cut(p, TEXT_CHARS) for p in (*points, *said)))


def recent_videos(db: Database, start: datetime, end: datetime, limit: int = MAX_VIDEOS) -> dict[str, Block]:
    window = {'$gte': start, '$lt': end}
    ranked: list[tuple[datetime, str, Block]] = []
    for video in find(db, YoutubeVideo, {'summarized_at': window}, sort=[('published_at', -1)], limit=limit,
                      omit=['transcript']):
        item = get(db, Item, item_id=f'yt:{video.video_id}')
        ranked.append((video.published_at, f'{video.video_id}:full', _video_block(
            video.title, item.author if item else '', video.published_at, video.summary_zh, video.url,
            video.summary_views, video.summary_points)))
    for item in find(db, Item, {'kind': 'video', 'published_at': {'$gte': start - LOOKBACK, '$lt': end},
                                'ann.annotated_at': window}, sort=[('ann.annotated_at', -1)], limit=limit):
        video_id = item.item_id.removeprefix('yt:')
        if not find(db, YoutubeVideo, {'video_id': video_id, 'summarized_at': {'$ne': None}}, limit=1,
                    omit=['transcript']):
            ranked.append((item.ann.annotated_at, video_id, _video_block(
                item.title, item.author, item.published_at, item.ann.summary_zh, item.url)))
    ranked.sort(key=lambda r: r[0], reverse=True)
    return {ref: block for _, ref, block in ranked[:limit]}


def video_sections(db: Database, start: datetime, end: datetime) -> list[Section]:
    videos = list(recent_videos(db, start, end).values())
    short = (replace(v, why='', points=(), meta='要点见文末', facts=(v.why, *v.points)) for v in videos)
    return [Section('视频观点', tuple(short), numbered=True),
            Section('附：视频要点全文', tuple(replace(v, rows=()) for v in videos))]


def theme_table(heading: str, rows: Iterable[tuple[Theme, ThemeMetric]], settings: IntelSettings, note: str = '',
                direction: Direction | None = None) -> Section:
    def block(theme: Theme, row: ThemeMetric) -> Block:
        score = {Direction.RISE: row.rise_score, Direction.FADE: row.fade_score}.get(direction)
        why = reasons(row, direction.value) if direction else []
        return Block(f'{cut(theme.name_zh, TITLE_CHARS)}（{cut(theme.name_en, TITLE_CHARS)}）',
                     tickers=tuple(m.symbol for m in row.basket),
                     cells=(STAGE_ZH.get(row.stage, row.stage) or '—',
                            *(['—' if score is None else f'{score:.2f}'] if direction else [])),
                     points=tuple(f'{cut(r.text, TEXT_CHARS)}（{r.contribution:+.2f}）' for r in why))
    return Section(heading, tuple(block(*pair) for pair in rows), note,
                   columns=('主题', '阶段', '分数') if direction else ('主题', '阶段'))


def _last_scored(db: Database, end: datetime) -> datetime | None:
    return max((ts for d in scored_dates(db) if (ts := day_ts(d)) <= end), default=None)


def _basis(scored: datetime) -> str:
    return f'基于 {scored.month}月{scored.day}日收盘'


def theme_sections(db: Database, settings: IntelSettings, end: datetime) -> list[Section]:
    scored = _last_scored(db, end)
    if scored is None:
        return []
    live = find(db, Theme, {'status': {'$in': [ThemeStatus.ACTIVE.value, ThemeStatus.DORMANT.value]}},
                sort=[('theme_id', 1)])
    rows = [(theme, row) for theme in live
            if (row := get(db, ThemeMetric, theme_id=theme.theme_id, period=Period.DAY.value, ts=scored))]
    called = {(c.direction, c.theme_id) for c in find(db, Call, {'trade_date': f'{scored:%Y%m%d}'})}

    def section(heading: str, ranked: list, direction: Direction | None = None) -> Section:
        ranked.sort(key=lambda r: -r[0])
        return theme_table(heading, [pair for _, *pair in ranked[:MAX_THEMES]], settings, _basis(scored), direction)

    def scored_for(direction: Direction) -> list:
        ranked = [(getattr(row, f'{direction.value}_score') or 0.0, theme, row) for theme, row in rows]
        return [(score, theme, row) for score, theme, row in ranked
                if score >= settings.scores.list_min_score or (direction.value, theme.theme_id) in called]

    active = [(row.mentions_w or 0.0, theme, row) for theme, row in rows if row.stage != ThemeStage.DORMANT.value]
    return [*(section(DIRECTION_ZH[d.value], scored_for(d), d) for d in (Direction.RISE, Direction.FADE)),
            section('活跃主题', active)]


def calls_table(db: Database, calls: Sequence[Call], note: str = '', left_out: int = 0) -> Section:
    def percent(value: float | None) -> str:
        return '—' if value is None else f'{value * 100:+.1f}%'

    def block(call: Call) -> Block:
        theme = survivor(db, Theme, theme_id=call.theme_id)
        return Block(cut(theme.name_zh, TITLE_CHARS) if theme else call.theme_id,
                     meta=late_reason(call.trade_date, call.created_at),
                     cells=(DIRECTION_ZH[call.direction], f'{call.score:.2f}',
                            f'{call.trade_date[4:6]}-{call.trade_date[6:]}', percent(call.excess_5d),
                            percent(call.excess_20d)))
    return Section('判断记录', tuple(map(block, calls)), note, left_out=left_out,
                   columns=('主题', '判断', '分数', '收盘日', '5日超额', '20日超额'))


def calls_section(db: Database, start: datetime, end: datetime) -> list[Section]:
    scored = _last_scored(db, end)
    if scored is None:
        return []
    window = {'$gte': start, '$lt': end}
    oldest = start - timedelta(days=MAX_GRADE_AGE_DAYS)
    calls = find(db, Call, {'trade_date': {'$gte': f'{oldest:%Y%m%d}'},
                            '$or': [{'trade_date': f'{scored:%Y%m%d}'}, {'created_at': window},
                                    {'graded_5d_at': window},
                                    {'graded_20d_at': window}]},
                 sort=[('trade_date', -1), ('created_at', -1), ('theme_id', 1)])
    return [calls_table(db, calls[:MAX_CALLS], _basis(scored), max(len(calls) - MAX_CALLS, 0))]


def collect(db: Database, settings: IntelSettings, told: Told, start: datetime, end: datetime) -> list[Section]:
    videos, points = video_sections(db, start, end)
    themes, calls = ((theme_sections(db, settings, end), calls_section(db, start, end))
                     if trading_day(new_york(end).date()) else ([], []))
    return [event_section(db, told, start, end), *themes, videos, *calls, points]
