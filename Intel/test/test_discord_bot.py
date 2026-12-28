from __future__ import annotations

import asyncio
import os
import unittest
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest import mock
from unittest.mock import AsyncMock

import discord
from pymongo.errors import ExecutionTimeout

from intel.config import DEFAULTS
from intel.contracts import Brief, Call, Item, Source, StageState, Story, Theme, ThemeMetric, XAuthor
from intel.deliver import discord_answers as answers
from intel.deliver.discord_bot import MAX_MESSAGES, IntelBot, main
from intel.scoring.daily import mark_scored
from intel.store import find, get, insert_new, save_items, set_fields

from _intel_testdb import IntelDbTestCase
from test_deliver_discord import CONFIG, ENV
from test_deliver_email import annotation

NOW = datetime(2026, 12, 9, 23)
NUCLEAR, GLP1 = 'th_0000000000a1', 'th_0000000000a2'
OKLO = [{'symbol': 'OKLO', 'weight': 0.25}]
GUILD = discord.Object(id=99)


class AnswerTest(IntelDbTestCase):
    def setUp(self):
        super().setUp()
        day = datetime(2026, 12, 9)
        insert_new(self.db, [
            Theme(theme_id=NUCLEAR, name_zh='AI 数据中心核电', name_en='Nuclear power', description='用电需求',
                  keywords=['SMR'], first_seen=NOW - timedelta(days=2), last_active=NOW, stage='emerging', basket=OKLO),
            Theme(theme_id=GLP1, name_zh='GLP-1 减肥药', name_en='GLP-1 drugs', stage='fading', last_active=NOW,
                  first_seen=NOW - timedelta(days=70)),
            ThemeMetric(theme_id=NUCLEAR, period='day', ts=day, stage='emerging', rise_score=0.56, mentions_w=34,
                        basket=OKLO),
            ThemeMetric(theme_id=GLP1, period='day', ts=day, stage='fading', fade_score=0.4, mentions_w=6),
            self.call(NUCLEAR, '20261209', 'rise'),
            self.call(GLP1, '20261201', 'fade', excess_5d=-0.03, graded_5d_at=NOW),
            self.story('a1', NUCLEAR, title_zh='Oklo 签购电协议'),
            self.story('a2', GLP1, secondary_theme_ids=[NUCLEAR]),
            XAuthor(username='alice', display_name='爱丽丝', updated_at=NOW),
            XAuthor(username='carol', display_name='卡罗尔', updated_at=NOW)])
        mark_scored(self.db, '20261209')
        save_items(self.db, [
            self.item('rss:1', 'news', text='plant', story_id='st_0000000000a2', ann=annotation('反应堆提前重启')),
            self.item('x:1', author='alice', text='Oklo signs a PPA', url='https://x.com/alice/status/1'),
            self.item('x:2', author='bob', text='Oklo old',
                      published_at=NOW - timedelta(days=answers.SEARCH_DAYS + 1))])

    @staticmethod
    def call(theme, day, direction, **grades):
        return Call(theme_id=theme, trade_date=day, as_of=NOW, created_at=NOW, direction=direction, score=0.5,
                    stage='emerging', reasons=['r'], contributions={}, basket=OKLO, **grades)

    @staticmethod
    def story(n, theme, **fields):
        return Story(story_id=f'st_0000000000{n}', first_seen=NOW, last_seen=NOW, item_count=1, author_count=1,
                     source_kinds=['rss'], tickers=['OKLO'], primary_theme_id=theme, **fields)

    @staticmethod
    def item(item_id, kind='tweet', **fields):
        return Item(**{'item_id': item_id, 'kind': kind, 'source_key': 'xlist:1' if kind == 'tweet' else 'rss:f',
                       'published_at': NOW, 'fetched_at': NOW, **fields})

    def ask(self, answer, *args) -> str:
        return answer(self.db, DEFAULTS, *args)

    def test_brief_gives_the_newest_or_the_asked_kind(self):
        self.assertIn('还没有', self.ask(answers.brief))
        insert_new(self.db,
                   [Brief(kind=k, day='2026-12-09', created_at=NOW + timedelta(hours=h), subject=k, text=f'正文{k}')
                    for h, k in enumerate(('premarket', 'close'))])
        self.assertEqual((self.ask(answers.brief), self.ask(answers.brief, 'premarket')), ('正文close', '正文premarket'))

    def test_themes_lists_rising_fading_and_active(self):
        rising, rest = self.ask(answers.themes, NOW).split('即将向下')
        fading, active = rest.split('活跃主题')
        self.assertEqual([('核电' in part, 'GLP-1' in part) for part in (rising, fading, active)],
                         [(True, False), (False, True), (True, True)])

    def test_theme_is_found_by_id_name_or_keyword(self):
        for asked in (NUCLEAR, '核电', 'nuclear', 'smr'):
            text = self.ask(answers.theme, asked)
            for part in ('AI 数据中心核电', '用电需求', '$OKLO', 'Oklo 签购电协议', '反应堆提前重启', '即将上涨', '12-09'):
                self.assertIn(part, text, asked)
        both = self.ask(answers.theme, 'p')
        self.assertTrue(NUCLEAR in both and GLP1 in both)
        for asked in ('不存在的主题', '.*', ' '):
            self.assertIn('没有', self.ask(answers.theme, asked))

    def test_ticker_shows_themes_and_stories(self):
        text = self.ask(answers.ticker, '$oklo', NOW)
        for part in ('AI 数据中心核电', 'Oklo 签购电协议', '反应堆提前重启'):
            self.assertIn(part, text)
        self.assertIn('没有', self.ask(answers.ticker, 'ZZZZ', NOW))

    def test_search_reads_recent_items_and_treats_the_query_as_text(self):
        most = answers.SEARCH_MAX_WORDS
        for query in ('oklo', ' '.join(['oklo'] * most)):
            text = self.ask(answers.search, query, NOW)
            self.assertEqual(text, '- 爱丽丝 · 12-09 18:00 ET：Oklo signs a PPA https://x.com/alice/status/1')
            self.assertNotIn('bob', text)
        for query in ('.*', '  '):
            self.assertIn('没有', self.ask(answers.search, query, NOW))
        self.assertEqual(self.ask(answers.search, 'oklo ' * (most + 1), NOW), f'最多用 {most} 个词搜索。')
        with mock.patch.object(answers, 'find', side_effect=ExecutionTimeout('operation exceeded time limit')):
            self.assertEqual(self.ask(answers.search, 'oklo', NOW), '搜索超时，请换更具体的词。')

    def test_every_list_starts_with_the_newest(self):
        yesterday = NOW - timedelta(days=1)
        set_fields(self.db, Theme, {'theme_id': NUCLEAR}, last_active=yesterday)
        set_fields(self.db, Theme, {'theme_id': GLP1}, basket=OKLO)
        set_fields(self.db, Story, {'story_id': 'st_0000000000a1'}, first_seen=yesterday, last_seen=yesterday)
        insert_new(self.db, [self.call(NUCLEAR, '20261210', 'rise')])
        save_items(self.db, [self.item('x:3', author='carol', text='Oklo again', published_at=NOW + timedelta(hours=1))])
        for text, newer, older in ((self.ask(answers.theme, 'p'), 'GLP-1', '核电'),
                                   (self.ask(answers.theme, NUCLEAR), '反应堆提前重启', 'Oklo 签购电协议'),
                                   (self.ask(answers.theme, NUCLEAR), '收盘日 12-10', '收盘日 12-09'),
                                   (self.ask(answers.ticker, 'OKLO', NOW), 'GLP-1', '核电'),
                                   (self.ask(answers.ticker, 'OKLO', NOW), '反应堆提前重启', 'Oklo 签购电协议'),
                                   (self.ask(answers.search, 'oklo', NOW), '卡罗尔', '爱丽丝')):
            self.assertLess(text.index(newer), text.index(older), text)
        set_fields(self.db, Story, {'story_id': 'st_0000000000a1'}, author_count=3)
        by_authors = self.ask(answers.ticker, 'OKLO', NOW)
        self.assertLess(by_authors.index('Oklo 签购电协议'), by_authors.index('反应堆提前重启'))

    def test_calls_show_results_and_the_hit_rate(self):
        text = self.ask(answers.calls)
        self.assertLess(text.index('12-09'), text.index('12-01'))
        self.assertIn('命中 1/1，平均超额 -3.0%', text)
        self.assertNotIn('未列出', text)

    def test_source_changes_only_what_a_good_request_names(self):
        for action, kind, ident in (('add', 'x', 'not a handle!'), ('flag', 'x', 'nobody'), ('add', 'youtube', 'abc')):
            self.assertIn('没有改动', self.ask(answers.source, action, kind, ident))
        self.assertEqual(find(self.db, Source, {}), [])
        for action, ident in (('add', '@DeItaone'), ('flag', 'deitaone'), ('disable', 'deitaone')):
            self.assertIn('x:deitaone', self.ask(answers.source, action, 'x', ident))
        stored = get(self.db, Source, key='x:deitaone')
        self.assertEqual((stored.flash, stored.enabled), (True, False))


def interaction(guild_id=99, manage=True):
    return SimpleNamespace(guild_id=guild_id, permissions=discord.Permissions(manage_guild=manage),
                           response=SimpleNamespace(defer=AsyncMock(), send_message=AsyncMock()),
                           followup=SimpleNamespace(send=AsyncMock()))


class BotTest(unittest.TestCase):
    def setUp(self):
        self.bot = IntelBot(CONFIG, connect=lambda: 'db')

    def reply(self, answer, *args, **where) -> list:
        asked = interaction(**where)
        asyncio.run(self.bot.reply(asked, answer, *args))
        return asked.followup.send.await_args_list

    def test_commands_exist_in_the_private_server_only(self):
        self.assertEqual({c.name for c in self.bot.tree.get_commands(guild=GUILD)},
                         {'brief', 'themes', 'theme', 'ticker', 'search', 'calls', 'source'})
        self.assertEqual(self.bot.tree.get_commands(), [])
        self.assertTrue(self.bot.tree.get_command('source', guild=GUILD).default_permissions.manage_guild)
        self.assertEqual(self.reply(lambda *_: self.fail('must not be read'), guild_id=5), [])

    def test_a_long_answer_is_escaped_split_cut_and_pings_nobody(self):
        sent = self.reply(lambda db, settings, word: f'@everyone **{word}**\n' + '行\n' * 20_000, 'hi')
        self.assertTrue(sent[0].args[0].startswith(r'@everyone \*\*hi\*\*'))
        self.assertIn('截短', sent[-1].args[0])
        self.assertEqual(len(sent), MAX_MESSAGES)
        for call in sent:
            self.assertLessEqual(len(call.args[0]), 2000)
            self.assertEqual(call.kwargs['allowed_mentions'].to_dict(), discord.AllowedMentions.none().to_dict())
            self.assertTrue(call.kwargs['suppress_embeds'])

    def test_only_changing_sources_needs_manage_server(self):
        for command, args, member_may in (
                ('source', ('add', 'x', 'deitaone'), False), ('brief', (), True), ('themes', (), True),
                ('theme', ('a',), True),
                ('ticker', ('A',), True), ('search', ('a',), True), ('calls', (), True)):
            for manage in (False, True):
                callback = self.bot.tree.get_command(command, guild=GUILD).callback
                with mock.patch.object(self.bot, '_answer', return_value=['ok']) as looked_up:
                    asyncio.run(callback(interaction(manage=manage), *args))
                self.assertEqual(looked_up.called, manage or member_may, command)

    def test_a_failing_answer_says_so_without_details(self):
        with self.assertLogs('intel.deliver.discord_bot', 'ERROR'):
            sent, = self.reply(mock.Mock(side_effect=RuntimeError('mongodb://user:pw@host')))
        self.assertNotIn('pw', sent.args[0])


class MainTest(unittest.TestCase):
    def test_the_exit_code_says_whether_to_start_again(self):
        refused = discord.Forbidden(SimpleNamespace(status=403, reason='Forbidden'), 'Missing Access')
        for env, failure, code, started in (
                ({}, None, 0, False), ({**ENV, 'INTEL_DISCORD_GUILD_ID': 'x'}, None, 2, False),
                (ENV, discord.LoginFailure('bad token'), 2, True), (ENV, refused, 2, True), (ENV, None, 1, True)):
            with mock.patch.dict(os.environ, env, clear=True), mock.patch('intel.deliver.discord_bot.log'), \
                    mock.patch.object(IntelBot, 'run', side_effect=failure) as run:
                self.assertEqual((main(), run.called), (code, started))


class HeartbeatTest(IntelDbTestCase):
    def test_it_is_recorded_only_while_connected(self):
        bot = IntelBot(CONFIG, connect=lambda: self.db)
        for event, connected in ((None, False), ('on_ready', True), ('on_disconnect', False), ('on_resumed', True)):
            self.db.intel_state.delete_many({})
            asyncio.run(getattr(bot, event)()) if event else None
            asyncio.run(bot.heartbeat())
            self.assertEqual(get(self.db, StageState, name='discord_bot') is not None, connected, event)


if __name__ == '__main__':
    unittest.main()
