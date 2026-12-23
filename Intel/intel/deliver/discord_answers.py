"""Answers of the Discord slash commands (WP7.2) as plain zh text, read from Mongo. ``source`` is the only one
that writes. Escaping and splitting into messages is the bot's job."""
from __future__ import annotations

import re
from collections.abc import Iterable
from datetime import datetime, timedelta

from pymongo.database import Database
from pymongo.errors import ExecutionTimeout

from intel import sources
from intel.config import IntelSettings
from intel.contracts import Brief, Call, Direction, Item, Period, Source, Story, Theme, ThemeMetric, ThemeStatus, utcnow
from intel.deliver.email import (DIRECTION_ZH, call_line, cut, describe_calls, safe_url, story_line, theme_line,
                                 theme_sections, theme_text)
from intel.evaluate.forward import ALL_STAGES, HORIZONS, hit_rates
from intel.store import find, get

NOTHING = '没有找到'
LIVE = {'status': {'$in': [ThemeStatus.ACTIVE.value, ThemeStatus.DORMANT.value]}}


def brief(db: Database, settings: IntelSettings, kind: str | None = None) -> str:
    found = find(db, Brief, {'kind': kind} if kind else {}, sort=[('created_at', -1)], limit=1)
    return found[0].text if found else '还没有生成过简报。'


def themes(db: Database, settings: IntelSettings, now: datetime | None = None) -> str:
    now = now or utcnow()
    sections = theme_sections(db, settings, now - timedelta(days=1), now)
    if sections['scored_date'] is None:
        return '还没有主题数据（收盘后计算）。'
    lines = [f'基于 {sections["scored_date"]} 收盘']
    for title, name in (('即将上涨', 'rising'), ('即将向下', 'fading'), ('活跃主题', 'themes')):
        lines += ['', f'{title}：']
        shown = sections[name][:settings.discord.list_limit]
        lines += [line for t in shown for line in theme_text(t, settings)] or ['无']
    return '\n'.join(lines)


def _contains(text: str, *fields: str) -> dict:
    return {'$or': [{f: {'$regex': re.escape(text), '$options': 'i'}} for f in fields]}


def _story_lines(db: Database, settings: IntelSettings, stories: Iterable[Story]) -> list[str]:
    lines = [story_line(db, settings, s, s.last_seen - timedelta(days=1)) for s in stories]
    return [f'- {s.title}（{s.author_count} 位作者，{s.last_seen:%m-%d}）' for s in lines]


def theme(db: Database, settings: IntelSettings, asked: str) -> str:
    asked = asked.strip()
    exact = get(db, Theme, theme_id=asked)
    found = [exact] if exact else asked and find(
        db, Theme, {**LIVE, **_contains(asked, 'name_zh', 'name_en', 'keywords')},
        sort=[('last_active', -1)], limit=settings.discord.list_limit)
    if not found:
        return f'{NOTHING}主题“{asked}”。'
    if len(found) > 1:
        return '\n'.join(['有多个主题符合，请写得更具体：', *(f'- {t.name_zh}（{t.theme_id}）' for t in found)])
    return _theme_detail(db, settings, found[0])


def _theme_detail(db: Database, settings: IntelSettings, found: Theme) -> str:
    lines = [f'{found.name_zh}（{found.name_en}）', found.description]
    days = find(db, ThemeMetric, {'theme_id': found.theme_id, 'period': Period.DAY.value}, sort=[('ts', -1)], limit=1)
    for day in days:
        lines.append(f'\n基于 {day.ts:%Y-%m-%d} 收盘：')
        for direction in Direction:
            scored = theme_text(theme_line(found, day, settings, direction.value), settings)
            lines += [f'{DIRECTION_ZH[direction.value]}：', *scored[1:]]
    stories = find(db, Story, {'merged_into': None, '$or': [{'primary_theme_id': found.theme_id},
                                                    {'secondary_theme_ids': found.theme_id}]}, sort=[('last_seen', -1)],
                   limit=settings.discord.list_limit)
    calls_ = find(db, Call, {'theme_id': found.theme_id}, sort=[('trade_date', -1)], limit=settings.discord.list_limit)
    return '\n'.join([*lines, '\n最近事件：', *(_story_lines(db, settings, stories) or ['无']),
                      '\n判断记录：', *(_call_lines(db, settings, calls_) or ['无'])])


def _call_lines(db: Database, settings: IntelSettings, calls_: list[Call]) -> list[str]:
    return [f'- {call_line(c, settings)}' for c in describe_calls(db, calls_, settings)]


def ticker(db: Database, settings: IntelSettings, symbol: str, now: datetime | None = None) -> str:
    symbol = symbol.strip().lstrip('$').upper()
    since = (now or utcnow()) - timedelta(days=settings.discord.search_days)
    limit = settings.discord.list_limit
    in_themes = find(db, Theme, {**LIVE, 'basket.symbol': symbol}, sort=[('last_active', -1)], limit=limit)
    stories = find(db, Story, {'merged_into': None, 'tickers': symbol, 'last_seen': {'$gte': since}},
                   sort=[('author_count', -1), ('last_seen', -1)], limit=limit)
    if not in_themes and not stories:
        return f'最近 {settings.discord.search_days} 天没有 ${symbol} 的情报。'
    return '\n'.join([f'${symbol}', '主题：', *([f'- {t.name_zh}（{t.theme_id}）' for t in in_themes] or ['无']),
                      f'最近 {settings.discord.search_days} 天的事件：', *(_story_lines(db, settings, stories) or ['无'])])


def search(db: Database, settings: IntelSettings, query: str, now: datetime | None = None) -> str:
    """Items of the last ``discord.search_days`` containing every word of ``query``."""
    cfg, words = settings.discord, query.split()
    if len(words) > cfg.search_max_words:
        return f'最多用 {cfg.search_max_words} 个词搜索。'
    since = (now or utcnow()) - timedelta(days=cfg.search_days)
    try:
        items = words and find(db, Item, {'published_at': {'$gte': since},
                                          '$and': [_contains(w, 'title', 'text', 'ann.summary_zh') for w in words]},
                               sort=[('published_at', -1)], limit=cfg.list_limit,
                               max_time_ms=cfg.search_timeout_s * 1000)
    except ExecutionTimeout:
        return '搜索超时，请换更具体的词。'
    if not items:
        return f'最近 {cfg.search_days} 天没有包含“{query.strip()}”的内容。'
    return '\n'.join(f'- {i.author or i.source_key} · {i.published_at:%m-%d %H:%M} UTC：'
                     f'{cut(i.ann.summary_zh if i.ann else i.title or i.text, settings.email.text_chars)} '
                     f'{safe_url(i.url)}' for i in items)


def calls(db: Database, settings: IntelSettings) -> str:
    """The newest calls, and how all graded ones turned out."""
    newest = find(db, Call, {}, sort=[('trade_date', -1), ('theme_id', 1)], limit=settings.discord.list_limit)
    if not newest:
        return '还没有判断记录。'
    lines = _call_lines(db, settings, newest)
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


def source(db: Database, settings: IntelSettings, action: str, kind: str, ident: str, url: str = '') -> str:
    """Add a source or switch its flash mark / collection on or off."""
    try:
        key = sources.source_key(SOURCE_KINDS[kind], ident)
        if action == 'add':
            sources.add_source(db, SOURCE_KINDS[kind], ident, url=url, settings=settings)
        else:
            setter, value = _SWITCHES[action]
            setter(db, key, value)
    except ValueError as exc:
        return f'没有改动：{exc}'
    stored = get(db, Source, key=key)
    if stored is None:
        return f'没有改动：没有这个来源 {key}'
    return f'{key}：{"采集中" if stored.enabled else "已停用"}，{"快讯源" if stored.flash else "普通来源"}'
