from __future__ import annotations

import re
from collections.abc import Iterable
from datetime import datetime, timedelta

from pymongo.database import Database
from pymongo.errors import ExecutionTimeout

from intel import sources
from intel.config import IntelSettings
from intel.contracts import Brief, Call, Direction, Item, Period, Source, Story, Theme, ThemeMetric, ThemeStatus, utcnow
from intel.deliver.brief import (DIRECTION_ZH, calls_table, evidence, item_text, story_title, theme_sections,
                                 theme_table)
from intel.deliver.render import block_text, section_text
from intel.evaluate.forward import ALL_STAGES, HORIZONS, hit_rates
from intel.process.stories import story_items
from intel.sources import author_names
from intel.store import find, get

SEARCH_DAYS = 7
SEARCH_MAX_WORDS = 8
SEARCH_TIMEOUT_S = 10
LIST_LIMIT = 10

NOTHING = '没有找到'
LIVE = {'status': {'$in': [ThemeStatus.ACTIVE.value, ThemeStatus.DORMANT.value]}}


def brief(db: Database, _settings: IntelSettings, kind: str | None = None) -> str:
    found = find(db, Brief, {'kind': kind} if kind else {}, sort=[('created_at', -1)], limit=1)
    return found[0].text if found else '还没有生成过简报。'


def themes(db: Database, settings: IntelSettings, now: datetime | None = None) -> str:
    sections = theme_sections(db, settings, now or utcnow())
    return '\n\n'.join('\n'.join(section_text(s)) for s in sections) or '还没有主题数据（收盘后计算）。'


def _contains(text: str, *fields: str) -> dict:
    return {'$or': [{f: {'$regex': re.escape(text), '$options': 'i'}} for f in fields]}


def _bullets(lines: Iterable[str]) -> list[str]:
    return [f'- {line}' for line in lines] or ['无']


def _story_lines(db: Database, stories: Iterable[Story]) -> list[str]:
    def line(story: Story) -> str:
        title = story_title(story, story_items(db, story.story_id))
        return f'{title}（{story.author_count} 位作者，{story.last_seen:%m-%d}）'
    return _bullets(map(line, stories))


def theme(db: Database, settings: IntelSettings, asked: str) -> str:
    asked = asked.strip()
    exact = get(db, Theme, theme_id=asked)
    found = [exact] if exact else asked and find(
        db, Theme, {**LIVE, **_contains(asked, 'name_zh', 'name_en', 'keywords')},
        sort=[('last_active', -1)], limit=LIST_LIMIT)
    if not found:
        return f'{NOTHING}主题“{asked}”。'
    if len(found) > 1:
        return '\n'.join(['有多个主题符合，请写得更具体：', *(f'- {t.name_zh}（{t.theme_id}）' for t in found)])
    return _theme_detail(db, settings, found[0])


def _theme_detail(db: Database, settings: IntelSettings, found: Theme) -> str:
    lines = [f'{found.name_zh}（{found.name_en}）', found.description]
    for day in find(db, ThemeMetric, {'theme_id': found.theme_id, 'period': Period.DAY.value}, sort=[('ts', -1)],
                    limit=1):
        lines.append(f'\n基于 {day.ts:%Y-%m-%d} 收盘：')
        for direction in Direction:
            lines += section_text(theme_table(DIRECTION_ZH[direction.value], [(found, day)], settings,
                                              direction=direction))
    stories = find(db, Story, {'merged_into': None, '$or': [{'primary_theme_id': found.theme_id},
                                                            {'secondary_theme_ids': found.theme_id}]},
                   sort=[('last_seen', -1)], limit=LIST_LIMIT)
    calls_ = find(db, Call, {'theme_id': found.theme_id}, sort=[('trade_date', -1)], limit=LIST_LIMIT)
    return '\n'.join([*lines, '\n最近事件：', *_story_lines(db, stories),
                      '', *section_text(calls_table(db, calls_))])


def ticker(db: Database, _settings: IntelSettings, symbol: str, now: datetime | None = None) -> str:
    symbol = symbol.strip().lstrip('$').upper()
    since = (now or utcnow()) - timedelta(days=SEARCH_DAYS)
    in_themes = find(db, Theme, {**LIVE, 'basket.symbol': symbol}, sort=[('last_active', -1)], limit=LIST_LIMIT)
    stories = find(db, Story, {'merged_into': None, 'tickers': symbol, 'last_seen': {'$gte': since}},
                   sort=[('author_count', -1), ('last_seen', -1)], limit=LIST_LIMIT)
    if not in_themes and not stories:
        return f'最近 {SEARCH_DAYS} 天没有 ${symbol} 的情报。'
    return '\n'.join([f'${symbol}', '主题：', *_bullets(f'{t.name_zh}（{t.theme_id}）' for t in in_themes),
                      f'最近 {SEARCH_DAYS} 天的事件：', *_story_lines(db, stories)])


def search(db: Database, _settings: IntelSettings, query: str, now: datetime | None = None) -> str:
    words = query.split()
    if len(words) > SEARCH_MAX_WORDS:
        return f'最多用 {SEARCH_MAX_WORDS} 个词搜索。'
    since = (now or utcnow()) - timedelta(days=SEARCH_DAYS)
    try:
        items = words and find(db, Item, {'published_at': {'$gte': since},
                                          '$and': [_contains(w, 'title', 'text', 'ann.summary_zh') for w in words]},
                               sort=[('published_at', -1)], limit=LIST_LIMIT,
                               max_time_ms=SEARCH_TIMEOUT_S * 1000)
    except ExecutionTimeout:
        return '搜索超时，请换更具体的词。'
    if not items:
        return f'最近 {SEARCH_DAYS} 天没有包含“{query.strip()}”的内容。'
    names = author_names(db, items)
    return '\n'.join(line for i in items for line in block_text(
        evidence(names[i.item_id], i.published_at, item_text(i), i.url)))


def calls(db: Database, _settings: IntelSettings) -> str:
    newest = find(db, Call, {}, sort=[('trade_date', -1), ('theme_id', 1)], limit=LIST_LIMIT)
    if not newest:
        return '还没有判断记录。'
    lines = section_text(calls_table(db, newest))
    for horizon, (value_field, _) in HORIZONS.items():
        graded = find(db, Call, {value_field: {'$ne': None}})
        rates = hit_rates(graded, horizon)
        for direction in Direction:
            rate = rates.get((direction.value, ALL_STAGES))
            if rate:
                lines.append(f'{horizon} 日 {DIRECTION_ZH[direction.value]}：命中 {rate.hits}/{rate.calls}，'
                             f'平均超额 {rate.mean_excess * 100:+.1f}%')
    return '\n'.join(lines)


_SWITCHES = {'flag': (sources.set_flash, True), 'unflag': (sources.set_flash, False),
             'enable': (sources.set_enabled, True), 'disable': (sources.set_enabled, False)}
SOURCE_ACTIONS = ('add', *_SWITCHES)
SOURCE_KINDS = {'x': 'x_account', 'xlist': 'x_list', 'youtube': 'youtube', 'rss': 'rss'}


def source(db: Database, _settings: IntelSettings, action: str, kind: str, ident: str, url: str = '') -> str:
    try:
        key = sources.source_key(SOURCE_KINDS[kind], ident)
        if action == 'add':
            sources.add_source(db, SOURCE_KINDS[kind], ident, url=url)
        else:
            setter, value = _SWITCHES[action]
            setter(db, key, value)
    except ValueError as exc:
        return f'没有改动：{exc}'
    stored = get(db, Source, key=key)
    if stored is None:
        return f'没有改动：没有这个来源 {key}'
    return f'{key}：{"采集中" if stored.enabled else "已停用"}，{"快讯源" if stored.flash else "普通来源"}'
