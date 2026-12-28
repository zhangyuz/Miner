from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Iterable, Sequence
from datetime import datetime, timedelta

from pymongo.database import Database

from intel.config import IntelSettings
from intel.contracts import (Alert, AlertKind, Call, Direction, Item, ItemKind, Period, Stance, Story, Theme,
                             ThemeMetric, ThemeStage, ThemeStatus, YoutubeVideo)
from intel.evaluate.forward import MAX_GRADE_AGE_DAYS
from intel.deliver.render import TEXT_CHARS, TITLE_CHARS, Block, Section, cut, kinds_zh, repeats, tickers_line, time_et
from intel.process.breaking import event_posts, trigger_at
from intel.process.stories import author_key, story_items
from intel.scoring.calls import STAGE_ZH, late_reason
from intel.scoring.daily import day_ts, scored_dates
from intel.scoring.scores import reasons
from intel.store import find, get, survivor

MAX_BREAKING = 10
MAX_TOP_STORIES = 10
MIN_STORY_AUTHORS = 2
SAME_EVENT_OVERLAP = 0.5
MAX_VIDEOS = 5
MAX_THEMES = 10
MAX_CALLS = 10
ITEMS_PER_STORY = 3
SUMMARY_CHARS = 500
LOOKBACK = timedelta(hours=48)

DIRECTION_ZH = {'rise': '即将上涨', 'fade': '即将向下'}
_STANCE_ZH = {Stance.BULLISH: '看多', Stance.BEARISH: '看空', Stance.NEUTRAL: '中性', Stance.MIXED: '多空都有'}


def item_text(item: Item) -> str:
    return item.ann.summary_zh if item.ann else item.title or item.text


def evidence(author: str, kind: str, at: datetime, text: str, url: str) -> Block:
    return Block(f'{cut(author, 80) or "—"} · {kinds_zh([kind])} · {time_et(at)}: {cut(text, TEXT_CHARS)}', url=url)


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


def story_block(story: Story, items: Sequence[Item]) -> Block:
    lead = next((i for i in items if i.ann), items[0] if items else None)
    title = story.title_zh or (item_text(lead) if lead else '')
    meta = [f'首次 {time_et(story.first_seen)}', f'{_authors(items)} 位作者', f'{len(items)} 条',
            f'来源 {kinds_zh(story.source_kinds)}', tickers_line(story.tickers)]
    return Block(cut(title, TITLE_CHARS) or '（无标题）', ' · '.join(filter(None, meta)), lead.url if lead else '',
                 tuple(evidence(i.author or i.source_key.split(':', 1)[-1], i.kind, i.published_at, item_text(i), i.url)
                       for i in distinct(items, item_text, said=[title])[:ITEMS_PER_STORY]))


def _breaking(db: Database, settings: IntelSettings, start: datetime, end: datetime) -> list[tuple[datetime, Story]]:
    window = {'$gte': start, '$lt': end}
    flagged = find(db, Story, {'last_seen': {'$gte': start - timedelta(hours=settings.story.window_hours)},
                               'breaking': True, 'breaking_confirmed_at': window},
                   sort=[('breaking_confirmed_at', -1)], limit=MAX_BREAKING)
    alerts = find(db, Alert, {'alert_id': {'$regex': f'^{AlertKind.BREAKING.value}:'}, 'created_at': window},
                  sort=[('created_at', -1)], limit=MAX_BREAKING)
    found = [(s.breaking_confirmed_at, s) for s in flagged]
    found += [(a.created_at, s) for a in alerts if (s := get(db, Story, story_id=a.ref_id))]
    out: dict[str, tuple[datetime, Story]] = {}
    for at, story in found:
        live = survivor(db, Story, story_id=story.story_id)
        if live is not None:
            before = out.get(live.story_id, (at, live))[0]
            out[live.story_id] = (min(at, before), live.model_copy(update={'first_seen': story.first_seen}))
    newest = sorted(out.values(), key=lambda pair: pair[0], reverse=True)[:MAX_BREAKING]
    return newest[::-1]


def _top_stories(db: Database, start: datetime, end: datetime) -> list[tuple[Story, list[Item]]]:
    by_story: dict[str, list[Item]] = defaultdict(list)
    for item in find(db, Item, {'clustered_at': {'$gte': start, '$lt': end}, 'published_at': {'$gte': start - LOOKBACK},
                                'kind': {'$ne': ItemKind.VIDEO.value}, 'retweeted_id': None,
                                'ann.market_relevant': {'$ne': False}}, sort=[('published_at', 1), ('item_id', 1)]):
        by_story[item.story_id].append(item)
    enough = [s for s, items in by_story.items() if _authors(items) >= MIN_STORY_AUTHORS]
    found = find(db, Story, {'story_id': {'$in': enough}}, sort=[('last_seen', -1)])
    found.sort(key=lambda s: (_authors(by_story[s.story_id]), len(by_story[s.story_id])), reverse=True)
    return [(s, by_story[s.story_id]) for s in found]


def _breaking_block(db: Database, settings: IntelSettings, at: datetime, story: Story) -> Block:
    items = story_items(db, story.story_id)
    return story_block(story, event_posts(items, trigger_at(at, items, settings).since))


def story_sections(db: Database, settings: IntelSettings, start: datetime, end: datetime) -> list[Section]:
    found = _breaking(db, settings, start, end)
    listed = {s.story_id for _, s in found}
    breaking = [_breaking_block(db, settings, at, s) for at, s in found]
    top: list[Block] = []
    for story, items in _top_stories(db, start, end):
        block = story_block(story, items)
        told = repeats(block.title, (b.title for b in (*breaking, *top)), SAME_EVENT_OVERLAP)
        if story.story_id not in listed and not told:
            top.append(block)
    return [Section('突发', tuple(breaking)), Section('热门事件（按作者数）', tuple(top[:MAX_TOP_STORIES]))]


def _video_block(title: str, channel: str, at: datetime, summary: str, url: str, points: Sequence[str] = ()) -> Block:
    heading = f'{cut(channel, 40) or "—"}《{cut(title, TITLE_CHARS)}》（{time_et(at)}）'
    return Block(f'{heading}：{cut(summary, SUMMARY_CHARS)}', url=url,
                 points=tuple(Block(cut(p, TEXT_CHARS)) for p in points))


def recent_videos(db: Database, start: datetime, end: datetime, limit: int = MAX_VIDEOS) -> dict[str, Block]:
    window = {'$gte': start, '$lt': end}
    ranked: list[tuple[datetime, str, Block]] = []
    for video in find(db, YoutubeVideo, {'summarized_at': window}, sort=[('published_at', -1)], limit=limit,
                      omit=['transcript']):
        item = get(db, Item, item_id=f'yt:{video.video_id}')
        views = (f'{_STANCE_ZH[v.stance]} {v.name} {v.symbol}'.rstrip() + f'：{v.reason_zh}'
                 for v in video.summary_views)
        ranked.append((video.published_at, f'{video.video_id}:full', _video_block(
            video.title, item.author if item else '', video.published_at, video.summary_zh, video.url,
            [*video.summary_points, *views])))
    for item in find(db, Item, {'kind': 'video', 'published_at': {'$gte': start - LOOKBACK, '$lt': end},
                                'ann.annotated_at': window}, sort=[('ann.annotated_at', -1)], limit=limit):
        video_id = item.item_id.removeprefix('yt:')
        if not find(db, YoutubeVideo, {'video_id': video_id, 'summarized_at': {'$ne': None}}, limit=1,
                    omit=['transcript']):
            ranked.append((item.ann.annotated_at, video_id, _video_block(
                item.title, item.author, item.published_at, item.ann.summary_zh, item.url)))
    ranked.sort(key=lambda r: r[0], reverse=True)
    return {ref: block for _, ref, block in ranked[:limit]}


def theme_block(theme: Theme, row: ThemeMetric, settings: IntelSettings, direction: Direction | None = None) -> Block:
    score = {Direction.RISE: row.rise_score, Direction.FADE: row.fade_score}.get(direction)
    meta = [f'阶段 {STAGE_ZH.get(row.stage, row.stage)}' if row.stage else '',
            '' if score is None else f'分数 {score:.2f}',
            f'篮子 {tickers_line([m.symbol for m in row.basket])}' if row.basket else '']
    why = reasons(row, direction.value, settings.scores) if direction else []
    return Block(f'{cut(theme.name_zh, TITLE_CHARS)}（{cut(theme.name_en, TITLE_CHARS)}）',
                 ' · '.join(filter(None, meta)) or '—',
                 points=tuple(Block(f'{cut(r.text, TEXT_CHARS)}（{r.contribution:+.2f}）') for r in why))


def _last_scored(db: Database, end: datetime) -> datetime | None:
    return max((ts for d in scored_dates(db) if (ts := day_ts(d)) <= end), default=None)


def _basis(scored: datetime) -> str:
    return f'（基于 {scored.month}月{scored.day}日收盘）'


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
        return Section(heading, tuple(theme_block(t, row, settings, direction) for _, t, row in ranked[:MAX_THEMES]),
                       basis=_basis(scored))

    def scored_for(direction: Direction) -> list:
        ranked = [(getattr(row, f'{direction.value}_score') or 0.0, theme, row) for theme, row in rows]
        return [(score, theme, row) for score, theme, row in ranked
                if score >= settings.scores.list_min_score or (direction.value, theme.theme_id) in called]

    active = [(row.mentions_w or 0.0, theme, row) for theme, row in rows if row.stage != ThemeStage.DORMANT.value]
    return [*(section(DIRECTION_ZH[d.value], scored_for(d), d) for d in (Direction.RISE, Direction.FADE)),
            section('活跃主题', active)]


def call_blocks(db: Database, calls: Sequence[Call]) -> tuple[Block, ...]:
    def percent(value: float | None) -> str:
        return '—' if value is None else f'{value * 100:+.1f}%'

    out = []
    for call in calls:
        theme = survivor(db, Theme, theme_id=call.theme_id)
        out.append(Block(' · '.join(filter(None, [
            cut(theme.name_zh, TITLE_CHARS) if theme else call.theme_id, DIRECTION_ZH[call.direction],
            f'分数 {call.score:.2f}', call.trade_date, f'5日超额 {percent(call.excess_5d)}',
            f'20日超额 {percent(call.excess_20d)}', late_reason(call.trade_date, call.created_at)]))))
    return tuple(out)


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
    return [Section('判断记录', call_blocks(db, calls[:MAX_CALLS]), basis=_basis(scored),
                    left_out=max(len(calls) - MAX_CALLS, 0))]


def collect(db: Database, settings: IntelSettings, start: datetime, end: datetime) -> list[Section]:
    return [*story_sections(db, settings, start, end), *theme_sections(db, settings, end),
            Section('视频摘要', tuple(recent_videos(db, start, end).values())), *calls_section(db, start, end)]
