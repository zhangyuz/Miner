"""WP7.2 slash commands: the answers, and who may ask. No gateway connection is made."""
from __future__ import annotations

import asyncio
import os
import unittest
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import discord
from pymongo.errors import ExecutionTimeout

from intel.config import DEFAULTS
from intel.contracts import Brief, Call, Item, Source, StageState, Story, Theme, ThemeMetric
from intel.deliver import discord_answers as answers
from intel.deliver.discord_bot import IntelBot, main, messages, record_heartbeat
from intel.scoring.daily import mark_scored
from intel.store import find, get, insert_new, save_items

from _intel_testdb import IntelDbTestCase
from test_deliver_discord import CONFIG, ENV
from test_deliver_email import _ann_of

NOW = datetime(2026, 12, 9, 23)
NUCLEAR, GLP1 = 'th_0000000000a1', 'th_0000000000a2'


class AnswerTest(IntelDbTestCase):
    def setUp(self):
        super().setUp()
        insert_new(self.db, [
            Theme(theme_id=NUCLEAR, name_zh='AI 数据中心核电', name_en='Nuclear power', description='用电需求',
                  keywords=['SMR'], first_seen=NOW - timedelta(days=2), last_active=NOW, stage='emerging',
                  basket=[{'symbol': 'OKLO', 'weight': 0.25}]),
            Theme(theme_id=GLP1, name_zh='GLP-1 减肥药', name_en='GLP-1 drugs', stage='fading',
                  first_seen=NOW - timedelta(days=70), last_active=NOW,
                  basket=[{'symbol': 'LLY', 'weight': 0.25}])])
        day = datetime(2026, 12, 9)
        insert_new(self.db, [
            ThemeMetric(theme_id=NUCLEAR, period='day', ts=day, stage='emerging', rise_score=0.56, mentions_w=34,
                        basket=[{'symbol': 'OKLO', 'weight': 0.25}]),
            ThemeMetric(theme_id=GLP1, period='day', ts=day, stage='fading', fade_score=0.4, mentions_w=6)])
        mark_scored(self.db, '20261209')
        insert_new(self.db, [
            self.call(NUCLEAR, '20261209', 'rise', None), self.call(GLP1, '20261201', 'fade', -0.03)])
        insert_new(self.db, [Story(story_id='st_0000000000a1', title_zh='Oklo 签购电协议', first_seen=NOW, last_seen=NOW,
                                   item_count=3, author_count=3, source_kinds=['rss'], tickers=['OKLO'],
                                   primary_theme_id=NUCLEAR),
                             Story(story_id='st_0000000000a2', first_seen=NOW, last_seen=NOW, item_count=1,
                                   author_count=1, source_kinds=['rss'], tickers=['OKLO'], primary_theme_id=GLP1,
                                   secondary_theme_ids=[NUCLEAR])])
        save_items(self.db, [Item(item_id='rss:1', kind='news', source_key='rss:f', published_at=NOW, fetched_at=NOW,
                                  text='plant', story_id='st_0000000000a2', ann=_ann_of('反应堆提前重启'))])
        save_items(self.db, [
            Item(item_id='x:1', kind='tweet', source_key='xlist:1', author='alice', published_at=NOW, fetched_at=NOW,
                 text='Oklo signs a PPA', url='https://x.com/alice/status/1',
                 ann=_ann_of('Oklo 签署协议')),
            Item(item_id='x:2', kind='tweet', source_key='xlist:1', author='bob', fetched_at=NOW, text='Oklo old post',
                 published_at=NOW - timedelta(days=DEFAULTS.discord.search_days + 1))])

    @staticmethod
    def call(theme, day, direction, excess):
        return Call(theme_id=theme, trade_date=day, as_of=NOW, created_at=NOW, direction=direction, score=0.5,
                    stage='emerging', reasons=['r'], contributions={}, basket=[{'symbol': 'OKLO', 'weight': 0.25}],
                    excess_5d=excess, graded_5d_at=NOW if excess is not None else None)

    def test_brief_gives_the_newest_or_the_asked_kind(self):
        self.assertIn('还没有', answers.brief(self.db, DEFAULTS))
        insert_new(self.db, [Brief(kind=k, day='2026-12-09', created_at=NOW + timedelta(hours=h), subject=k, text=f'正文{k}')
                             for h, k in enumerate(('premarket', 'close'))])
        self.assertIn('正文close', answers.brief(self.db, DEFAULTS))
        self.assertIn('正文premarket', answers.brief(self.db, DEFAULTS, 'premarket'))

    def test_themes_lists_rising_fading_and_active(self):
        rising, rest = answers.themes(self.db, DEFAULTS, NOW).split('即将向下')
        fading, active = rest.split('活跃主题')
        self.assertIn('核电', rising)
        self.assertIn('GLP-1', fading)
        self.assertTrue('核电' in active and 'GLP-1' in active)

    def test_theme_is_found_by_id_name_or_keyword(self):
        for asked in (NUCLEAR, '核电', 'nuclear', 'smr'):
            with self.subTest(asked=asked):
                text = answers.theme(self.db, DEFAULTS, asked)
                for part in ('AI 数据中心核电', '用电需求', '$OKLO', 'Oklo 签购电协议', '即将上涨'):
                    self.assertIn(part, text)

    def test_an_event_without_a_headline_shows_its_summary(self):
        for text in (answers.theme(self.db, DEFAULTS, NUCLEAR), answers.ticker(self.db, DEFAULTS, 'OKLO', NOW)):
            self.assertIn('反应堆提前重启', text)

    def test_theme_names_the_choices_or_says_there_is_none(self):
        both = answers.theme(self.db, DEFAULTS, 'p')
        self.assertTrue(NUCLEAR in both and GLP1 in both)
        self.assertIn('没有', answers.theme(self.db, DEFAULTS, '不存在的主题'))
        self.assertIn('没有', answers.theme(self.db, DEFAULTS, '.*'))

    def test_lists_are_newest_first(self):
        later = NOW + timedelta(hours=1)
        insert_new(self.db, [
            Theme(theme_id='th_0000000000a3', name_zh='核聚变', name_en='Fusion', first_seen=NOW, last_active=later,
                  basket=[{'symbol': 'OKLO', 'weight': 0.25}]),
            ThemeMetric(theme_id=NUCLEAR, period='day', ts=datetime(2026, 12, 8), stage='nascent'),
            self.call(NUCLEAR, '20261208', 'rise', None),
            Story(story_id='st_0000000000a3', title_zh='更新的事件', first_seen=NOW, last_seen=later, item_count=1,
                  author_count=1, source_kinds=['rss'], tickers=['OKLO'], primary_theme_id=NUCLEAR)])
        save_items(self.db, [Item(item_id='x:3', kind='tweet', source_key='xlist:1', published_at=later,
                                  fetched_at=later, text='Oklo raw text')])
        insert_new(self.db, [Brief(kind='close', day=d, created_at=at, subject='s', text=d)
                             for d, at in (('2026-12-09', later), ('2026-12-08', NOW))])
        detail = answers.theme(self.db, DEFAULTS, NUCLEAR)
        found = answers.search(self.db, DEFAULTS, 'oklo', later)
        for text, first, second in ((answers.theme(self.db, DEFAULTS, '核'), '核聚变', 'AI 数据中心核电'),
                                    (answers.ticker(self.db, DEFAULTS, 'OKLO', later), '核聚变', 'AI 数据中心核电'),
                                    (answers.ticker(self.db, DEFAULTS, 'OKLO', later), 'Oklo 签购电协议', '更新的事件'),
                                    (detail, '更新的事件', 'Oklo 签购电协议'), (detail, '20261209', '20261208'),
                                    (found, 'xlist:1 · 12-10 00:00 UTC：Oklo raw text', 'alice')):
            with self.subTest(first=first):
                self.assertLess(text.index(first), text.index(second))
        self.assertIn('基于 2026-12-09 收盘', detail)
        self.assertEqual(detail.count('AI 数据中心核电（'), 1)
        self.assertEqual(answers.brief(self.db, DEFAULTS), '2026-12-09')

    def test_ticker_known_only_from_a_theme_or_only_from_an_event(self):
        self.assertIn('GLP-1', answers.ticker(self.db, DEFAULTS, 'LLY', NOW))
        insert_new(self.db, [Story(story_id='st_0000000000a4', title_zh='波音停产', first_seen=NOW, last_seen=NOW,
                                   item_count=1, author_count=1, source_kinds=['rss'], tickers=['BA'])])
        self.assertIn('波音停产', answers.ticker(self.db, DEFAULTS, 'BA', NOW))

    def test_ticker_shows_themes_and_stories(self):
        text = answers.ticker(self.db, DEFAULTS, '$oklo', NOW)
        self.assertIn('AI 数据中心核电', text)
        self.assertIn('Oklo 签购电协议', text)
        self.assertIn('没有', answers.ticker(self.db, DEFAULTS, 'ZZZZ', NOW))

    def test_search_reads_recent_items_and_treats_the_query_as_text(self):
        text = answers.search(self.db, DEFAULTS, 'oklo', NOW)
        self.assertIn('https://x.com/alice/status/1', text)
        self.assertNotIn('bob', text)
        self.assertIn('没有', answers.search(self.db, DEFAULTS, '.*', NOW))
        self.assertIn('没有', answers.search(self.db, DEFAULTS, '  ', NOW))

    def test_search_takes_a_bounded_number_of_words(self):
        most = DEFAULTS.discord.search_max_words
        self.assertIn('alice', answers.search(self.db, DEFAULTS, ' '.join(['oklo'] * most), NOW))
        self.assertEqual(answers.search(self.db, DEFAULTS, ' '.join(['oklo'] * (most + 1)), NOW),
                         f'最多用 {most} 个词搜索。')

    def test_a_search_that_takes_too_long_says_so(self):
        with patch.object(answers, 'find', side_effect=ExecutionTimeout('operation exceeded time limit')) as find:
            self.assertEqual(answers.search(self.db, DEFAULTS, 'oklo', NOW), '搜索超时，请换更具体的词。')
        self.assertEqual(find.call_args.kwargs['max_time_ms'], DEFAULTS.discord.search_timeout_s * 1000)

    def test_calls_show_results_and_the_hit_rate(self):
        text = answers.calls(self.db, DEFAULTS)
        self.assertLess(text.index('20261209'), text.index('20261201'))
        self.assertIn('-3.0%', text)
        self.assertIn('命中 1/1，平均超额 -3.0%', text)

    def test_source_add_flag_and_disable(self):
        self.assertIn('x:deitaone', answers.source(self.db, DEFAULTS, 'add', 'x', '@DeItaone'))
        answers.source(self.db, DEFAULTS, 'flag', 'x', 'deitaone')
        answers.source(self.db, DEFAULTS, 'disable', 'x', 'deitaone')
        stored = get(self.db, Source, key='x:deitaone')
        self.assertEqual((stored.flash, stored.enabled), (True, False))

    def test_source_explains_a_bad_request_and_changes_nothing(self):
        for action, kind, ident in (('add', 'x', 'not a handle!'), ('flag', 'x', 'nobody'), ('add', 'youtube', 'abc')):
            with self.subTest(ident=ident):
                self.assertIn('没有改动', answers.source(self.db, DEFAULTS, action, kind, ident))
        self.assertEqual(find(self.db, Source, {}), [])


def interaction(guild_id=99, manage=True):
    return SimpleNamespace(guild_id=guild_id, permissions=discord.Permissions(manage_guild=manage),
                           response=SimpleNamespace(defer=AsyncMock(), send_message=AsyncMock()),
                           followup=SimpleNamespace(send=AsyncMock()))


class MessagesTest(unittest.TestCase):
    def test_an_answer_that_just_fits_is_not_marked_as_cut(self):
        pages = [c * 1990 for c in 'abc']
        self.assertEqual(messages('\n'.join(pages), 3), pages)

    def test_a_cut_answer_keeps_its_first_pages(self):
        pages = [c * 1990 for c in 'abcd']
        kept = messages('\n'.join(pages), 3)
        self.assertEqual(kept[:2], pages[:2])
        self.assertTrue(kept[2].startswith('c' * 1900))
        self.assertTrue(kept[2].endswith('已截短）'))
        self.assertEqual(len(kept[2]), 2000)


    def test_a_cut_answer_shows_no_half_link_or_escape(self):
        for tail in ('https://x.com/' + 'a_' * 200, '*' * 400):
            with self.subTest(tail=tail[:5]):
                [kept] = messages('b' * 1800 + tail + '\n' + 'c' * 500, 1)
                body = kept.removesuffix('\n…（内容过长，已截短）')
                self.assertNotIn('<', body)
                self.assertEqual(body.count('\\'), body.count('*'))


class BotTest(unittest.TestCase):
    def setUp(self):
        self.bot = IntelBot(CONFIG, connect=lambda: ('db', DEFAULTS))

    def reply(self, inter, answer, *args, **kw):
        asyncio.run(self.bot.reply(inter, answer, *args, **kw))

    def test_commands_exist_in_the_private_server_only(self):
        guild = discord.Object(id=99)
        self.assertEqual({c.name for c in self.bot.tree.get_commands(guild=guild)},
                         {'brief', 'themes', 'theme', 'ticker', 'search', 'calls', 'source'})
        self.assertEqual(self.bot.tree.get_commands(), [])
        source = self.bot.tree.get_command('source', guild=guild)
        self.assertTrue(source.default_permissions.manage_guild)

    def test_an_answer_is_escaped_split_and_pings_nobody(self):
        inter = interaction()
        self.reply(inter, lambda db, settings, word: f'@everyone **{word}**\n' + '行\n' * 1500, 'hi')
        sent = inter.followup.send.await_args_list
        self.assertGreater(len(sent), 1)
        self.assertTrue(sent[0].args[0].startswith(r'@everyone \*\*hi\*\*'))
        for call in sent:
            self.assertLessEqual(len(call.args[0]), 2000)
            self.assertEqual(call.kwargs['allowed_mentions'].to_dict(), discord.AllowedMentions.none().to_dict())
            self.assertTrue(call.kwargs['suppress_embeds'])

    def test_a_long_answer_stops_at_the_message_limit(self):
        inter = interaction()
        self.reply(inter, lambda db, settings: '行\n' * 20_000)
        sent = inter.followup.send.await_args_list
        self.assertEqual(len(sent), DEFAULTS.discord.max_messages)
        self.assertIn('截短', sent[-1].args[0])

    def test_another_server_gets_no_data(self):
        inter = interaction(guild_id=5)
        self.reply(inter, lambda db, settings: self.fail('must not be read'))
        inter.followup.send.assert_not_awaited()
        inter.response.send_message.assert_awaited_once()

    def use(self, command, inter, *args):
        """The command as a server member runs it; True when its answer was looked up."""
        callback = self.bot.tree.get_command(command, guild=discord.Object(id=99)).callback
        with patch.object(self.bot, '_answer', return_value=['ok']) as looked_up:
            asyncio.run(callback(inter, *args))
        return looked_up.called

    def test_only_changing_sources_needs_manage_server(self):
        member = interaction(manage=False)
        self.assertFalse(self.use('source', member, 'add', 'x', 'deitaone'))
        self.assertTrue(member.response.send_message.await_args.kwargs['ephemeral'])
        self.assertTrue(self.use('source', interaction(), 'add', 'x', 'deitaone'))
        for command, args in (('brief', ()), ('themes', ()), ('theme', ('a',)), ('ticker', ('A',)), ('search', ('a',)),
                              ('calls', ())):
            self.assertTrue(self.use(command, interaction(manage=False), *args), command)

    def test_a_failing_answer_says_so_without_details(self):
        inter = interaction()

        def broken(db, settings):
            raise RuntimeError('mongodb://user:pw@host')

        with self.assertLogs('intel.deliver.discord_bot', 'ERROR'):
            self.reply(inter, broken)
        self.assertNotIn('pw', inter.followup.send.await_args.args[0])


class MainTest(unittest.TestCase):
    """Exit codes: 0 and 2 are final for the container's loop, anything else is started again."""

    def exit_code(self, failure=None, **env):
        ready = {} if 'INTEL_DISCORD_BOT_TOKEN' in env and not env['INTEL_DISCORD_BOT_TOKEN'] else ENV
        with patch.dict(os.environ, {**ready, **env}), patch.object(IntelBot, 'run', side_effect=failure) as run, \
                patch('intel.deliver.discord_bot.log'):
            code = main()
        return code, run.called

    def test_not_configured_or_wrongly_configured_never_connects(self):
        self.assertEqual(self.exit_code(INTEL_DISCORD_BOT_TOKEN=''), (0, False))
        self.assertEqual(self.exit_code(INTEL_DISCORD_GUILD_ID='x'), (2, False))

    def test_a_refused_token_or_server_is_final(self):
        refused = discord.Forbidden(SimpleNamespace(status=403, reason='Forbidden'), 'Missing Access')
        for failure in (discord.LoginFailure('bad token'), refused):
            self.assertEqual(self.exit_code(failure), (2, True))

    def test_a_bot_that_ended_is_started_again(self):
        self.assertEqual(self.exit_code(), (1, True))


class HeartbeatTest(IntelDbTestCase):
    def test_it_is_recorded_only_while_connected(self):
        bot = IntelBot(CONFIG, connect=lambda: (self.db, DEFAULTS))

        def recorded():
            self.db.intel_state.delete_many({})
            asyncio.run(bot.heartbeat())
            return get(self.db, StageState, name='discord_bot') is not None

        self.assertFalse(recorded())
        for event, connected in (('on_ready', True), ('on_disconnect', False), ('on_disconnect', False),
                                 ('on_resumed', True), ('on_disconnect', False), ('on_ready', True)):
            asyncio.run(getattr(bot, event)())
            self.assertEqual(recorded(), connected, event)

    def test_a_connected_bot_keeps_its_stage_healthy(self):
        record_heartbeat(self.db)
        self.assertIsNotNone(get(self.db, StageState, name='discord_bot').last_ok_at)
        self.assertIn('discord_bot', type(DEFAULTS.health.stale_minutes).model_fields)
        self.assertIn('discord_posts', type(DEFAULTS.health.stale_minutes).model_fields)


if __name__ == '__main__':
    unittest.main()
