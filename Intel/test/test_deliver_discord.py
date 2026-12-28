from __future__ import annotations

import os
import unittest
from datetime import datetime, timedelta
from unittest import mock

from detonator import DiscordSendResult

from intel.config import DEFAULTS
from intel.contracts import Alert, Brief, Call, Item, Theme, ThemeMetric, YoutubeVideo
from intel.deliver import discord as dc
from intel.deliver.channels import breaking_senders
from intel.deliver.email import EmailSender
from intel.store import find, insert_new, save_items, set_fields

from _intel_testdb import IntelDbTestCase
from test_deliver_email import annotation, payload

NOW = datetime(2026, 12, 9, 22, 35)
ENV = {'INTEL_DISCORD_BOT_TOKEN': 'secret-token', 'INTEL_DISCORD_GUILD_ID': '99',
       'INTEL_DISCORD_CHANNELS': 'breaking=11,brief=12,youtube=13,themes=14,calls=15'}
CONFIG = dc.DiscordConfig.from_env(ENV)
THEME = 'th_0000000000a1'
BASKET = [{'symbol': 'OKLO', 'weight': 0.25}]


class Outbox:
    def __init__(self):
        self.posts = []

    def __call__(self, channel: str, text: str, once: str, parts_done: int = 0) -> DiscordSendResult:
        self.posts.append((channel, text, once))
        return DiscordSendResult(ok=True, parts_sent=1)

    def to(self, channel: str) -> list[str]:
        return [text for c, text, _ in self.posts if c == channel]


class PostTest(unittest.TestCase):
    def test_the_token_is_not_in_the_repr(self):
        self.assertNotIn('secret-token', repr(CONFIG))

    def test_web_text_cannot_format_link_or_mention(self):
        self.assertEqual(dc.plain('**x** [y](z) <@1> `c` ||s|| # h'),
                         r'\*\*x\*\* \[y\](z) \<@1\> \`c\` \|\|s\|\| \# h')
        fits = 'https://a.example/' + '_' * (dc.MAX_LINK_CHARS - 18)
        self.assertEqual(dc.plain(fits), f'<{fits}>')
        self.assertEqual(dc.plain(fits + '_'), 'https://a.example/' + r'\_' * (dc.MAX_LINK_CHARS - 17))

    def test_an_alert_and_each_of_its_updates_have_one_key(self):
        out = Outbox()
        sender = dc.DiscordSender(CONFIG, out)
        for given in (payload(), payload(title_zh='改写'), payload('第一条'), payload('第一条', title_zh='改写'), payload('第二条')):
            self.assertTrue(sender.send(given))
        first, again, update, update_again, second = (once for *_, once in out.posts)
        self.assertEqual((first, update), (again, update_again))
        self.assertEqual(len({first, update, second}), 3)

    def test_a_channel_that_is_not_configured_is_settled_without_a_post(self):
        config = dc.DiscordConfig.from_env({**ENV, 'INTEL_DISCORD_CHANNELS': 'brief=12'})
        with mock.patch.object(dc, 'send_discord_bot_messages') as send:
            self.assertTrue(dc.poster(config)('calls', 'hi', 'once').ok)
        send.assert_not_called()


class RoundTest(IntelDbTestCase):
    def setUp(self):
        super().setUp()
        self.out = Outbox()

    def round(self, minutes=0, post=None, config=CONFIG):
        return dc.run_discord_round(self.db, DEFAULTS, config=config, post=post or self.out,
                                    now=NOW + timedelta(minutes=minutes))

    def add_brief(self, created=NOW, text='今天的要点'):
        insert_new(self.db, [Brief(kind='close', day='2026-12-09', created_at=created, subject='收盘日报', text=text)])

    def add_theme(self, created=NOW - timedelta(days=9), stages=('nascent', 'emerging')):
        insert_new(self.db, [
            Theme(theme_id=THEME, name_zh='核电', name_en='Nuclear', description='数据中心用电', basket=BASKET,
                  first_seen=NOW - timedelta(days=10), last_active=NOW, created_at=created),
            *(ThemeMetric(theme_id=THEME, period='day', stage=stage, ts=datetime(2026, 12, 9 - back))
              for back, stage in enumerate(reversed(stages)))])

    def add_call(self, created=NOW):
        insert_new(self.db, [Call(theme_id=THEME, trade_date='20261209', as_of=created, created_at=created,
                                  direction='rise', score=0.56, stage='emerging', contributions={}, basket=BASKET,
                                  reasons=['阶段变为升温'])])

    def add_video(self):
        url = 'https://www.youtube.com/watch?v=vid0'
        save_items(self.db, [Item(item_id='yt:vid0', kind='video', source_key='yt:c', author='频道', title='核电解析',
                                  text='字幕', published_at=NOW, fetched_at=NOW, url=url,
                                  ann=annotation('视频摘要内容').model_copy(update={'annotated_at': NOW}))])
        insert_new(self.db, [YoutubeVideo(video_id='vid0', channel_id='UCx', title='核电解析', published_at=NOW, url=url)])

    def test_each_thing_goes_to_its_channel_once(self):
        for add in (self.add_brief, self.add_theme, self.add_call, self.add_video):
            add()
        self.assertEqual([self.round(m).saved for m in (1, 6)], [4, 0])
        self.assertEqual(self.out.to('themes'), ['核电：萌芽 → 升温（12-09 收盘）'])
        self.assertEqual(self.out.to('calls'), ['即将上涨：核电\n分数 0.56 · 20261209 收盘 · 篮子 $OKLO\n- 阶段变为升温'])
        self.assertEqual(self.out.to('brief'), ['今天的要点'])
        self.assertIn('视频摘要内容', self.out.to('youtube')[0])

    def test_the_full_summary_of_a_video_is_posted_once_after_the_annotation(self):
        self.add_video()
        self.round(1)
        set_fields(self.db, YoutubeVideo, {'video_id': 'vid0'}, summary_zh='全文', summary_points=['要点一'],
                   summarized_at=NOW + timedelta(minutes=2))
        self.round(5)
        self.round(10)
        first, second = self.out.to('youtube')
        self.assertIn('视频摘要内容', first)
        self.assertRegex(second, r'全文 .*\n  - 要点一')

    def test_a_new_theme_is_announced_once(self):
        self.add_theme(created=NOW - timedelta(hours=2), stages=('nascent',))
        self.round()
        self.round(5)
        self.assertEqual(self.out.to('themes'), ['新主题：核电（Nuclear）\n数据中心用电\n篮子 $OKLO'])

    def test_what_is_older_than_a_day_is_not_posted(self):
        old = NOW - timedelta(hours=dc.LOOKBACK_HOURS + 1)
        self.add_brief(old)
        self.add_call(old)
        self.assertEqual(self.round().saved, 0)

    def test_a_long_post_goes_on_where_it_was_refused(self):
        text, arrived = 'a' * 2000 + 'b' * 2000 + 'c' * 10, []
        self.add_brief(text=text)

        def answering(*answers):
            left = iter(answers)

            def post(_url, *, json, **_kwargs):
                status = next(left)
                if status == 200:
                    arrived.append(json['content'])
                return mock.MagicMock(status_code=status)
            return mock.patch('detonator._discord_notify.requests.post', side_effect=post)

        for minutes, answers, ok in ((0, (200, 500), False), (60, (200, 200), True)):
            with answering(*answers):
                self.assertEqual(self.round(minutes, dc.poster(CONFIG)).ok, ok)
            set_fields(self.db, Brief, {'kind': 'close', 'day': '2026-12-09'}, text='rewritten')
        self.assertEqual(''.join(arrived), text)

    def test_a_channel_added_later_still_gets_the_last_day(self):
        self.add_brief()
        only_calls = dc.DiscordConfig.from_env({**ENV, 'INTEL_DISCORD_CHANNELS': 'calls=15'})
        result = self.round(config=only_calls)
        self.assertEqual((result.ok, result.saved, self.round().saved), (True, 0, 1))

    def test_a_claim_lost_in_a_crash_is_posted(self):
        self.add_brief()
        with self.assertRaises(KeyboardInterrupt):
            self.round(post=mock.Mock(side_effect=KeyboardInterrupt))
        self.assertEqual(self.round(5).saved, 1)

    def test_a_round_posts_a_bounded_number(self):
        self.add_brief()
        self.add_call()
        with mock.patch.object(dc, 'MAX_POSTS_PER_ROUND', 1):
            self.assertEqual([self.round().saved for _ in range(3)], [1, 1, 0])

    def test_without_a_configuration_nothing_happens_and_a_bad_one_is_named(self):
        self.add_brief()
        for env, errors in (({}, []), ({**ENV, 'INTEL_DISCORD_GUILD_ID': 'x'}, ['INTEL_DISCORD_GUILD_ID'])):
            with mock.patch.dict(os.environ, env, clear=True):
                result = dc.run_discord_round(self.db, DEFAULTS, now=NOW)
            self.assertEqual((result.saved, [e.split()[1] for e in result.errors]), (0, errors))
        self.assertEqual(find(self.db, Alert, {}), [])

    def test_a_bad_discord_setting_never_stops_the_breaking_mail(self):
        for channels, senders in (('breaking=11', [EmailSender, dc.DiscordSender]), ('brief=12', [EmailSender]),
                                  ('???', [EmailSender])):
            with mock.patch.dict(os.environ, {**ENV, 'INTEL_DISCORD_CHANNELS': channels}):
                self.assertEqual([type(s) for s in breaking_senders(self.db)], senders)


if __name__ == '__main__':
    unittest.main()
