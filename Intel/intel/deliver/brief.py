from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime, timedelta

from pymongo.database import Database

from intel.config import IntelSettings
from intel.contracts import (Alert, AlertKind, Call, Direction, Item, Period, Stance, Story, Theme, ThemeMetric,
                             ThemeStage, ThemeStatus, YoutubeVideo)
from intel.evaluate.forward import MAX_GRADE_AGE_DAYS
from intel.deliver.render import TEXT_CHARS, TITLE_CHARS, Block, Section, cut, kinds_zh, tickers_line, time_et
from intel.process.breaking import BURST_LAG
from intel.scoring.calls import STAGE_ZH, late_reason
from intel.scoring.daily import day_ts, scored_dates
from intel.scoring.scores import reasons
from intel.store import find, get, survivor

MAX_BREAKING = 10
MAX_TOP_STORIES = 10
MIN_STORY_AUTHORS = 2
MAX_VIDEOS = 5
MAX_THEMES = 10
MAX_CALLS = 10
ITEMS_PER_STORY = 3
ITEMS_SCANNED = 50
SUMMARY_CHARS = 500
VIDEO_LOOKBACK = timedelta(hours=48)

DIRECTION_ZH = {'rise': '即将上涨', 'fade': '即将向下'}
_STANCE_ZH = {Stance.BULLISH: '看多', Stance.BEARISH: '看空', Stance.NEUTRAL: '中性', Stance.MIXED: '多空都有'}


def item_text(item: Item) -> str:
    return item.ann.summary_zh if item.ann else item.title or item.text


def evidence(author: str, kind: str, at: datetime, text: str, url: str) -> Block:
    return Block(f'{cut(author, 80) or "—"} · {kinds_zh([kind])} · {time_et(at)}: {cut(text, TEXT_CHARS)}', url=url)


def _oldest_items_from(db: Database, story: Story, since: datetime) -> list[Item]:
    out: list[Item] = []
    for published in ({'$gte': since}, {'$lt': since}):
        if len(out) < ITEMS_SCANNED:
            out += find(db, Item, {'story_id': story.story_id, 'published_at': published},
                        sort=[('published_at', 1), ('item_id', 1)], limit=ITEMS_SCANNED - len(out))
    return out


def story_block(db: Database, story: Story, since: datetime) -> Block:
    items = _oldest_items_from(db, story, since)
    first_by_author: dict[str, Item] = {}
    for item in items:
        if not item.retweeted_id:
            first_by_author.setdefault(item.author.strip().lower() or item.source_key, item)
    title = story.title_zh or next((i.ann.summary_zh for i in items if i.ann), '') or \
        next((i.title or i.text for i in items), '')
    meta = [f'首次 {time_et(story.first_seen)}', f'{story.author_count} 位作者', f'{story.item_count} 条',
            f'来源 {kinds_zh(story.source_kinds)}', tickers_line(story.tickers)]
    return Block(cut(title, TITLE_CHARS) or '（无标题）', ' · '.join(filter(None, meta)),
                 points=tuple(evidence(i.author or i.source_key.split(':', 1)[-1], i.kind, i.published_at, item_text(i),
                                       i.url)
                              for i in list(first_by_author.values())[:ITEMS_PER_STORY]))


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


def story_sections(db: Database, settings: IntelSettings, start: datetime, end: datetime) -> list[Section]:
    breaking = _breaking(db, settings, start, end)
    listed = {s.story_id for _, s in breaking}
    burst = timedelta(minutes=settings.breaking.window_minutes) + BURST_LAG
    top = find(db, Story, {'merged_into': None, 'last_seen': {'$gte': start, '$lt': end},
                           'author_count': {'$gte': MIN_STORY_AUTHORS}},
               sort=[('author_count', -1), ('item_count', -1), ('last_seen', -1)], limit=MAX_TOP_STORIES + len(listed))
    top = [s for s in top if s.story_id not in listed][:MAX_TOP_STORIES]
    return [Section('突发', tuple(story_block(db, s, at - burst) for at, s in breaking)),
            Section('热门事件（按作者数）', tuple(story_block(db, s, start) for s in top))]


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
    for item in find(db, Item, {'kind': 'video', 'published_at': {'$gte': start - VIDEO_LOOKBACK, '$lt': end},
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
