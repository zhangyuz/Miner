"""WP7.2 posts: what reaches which Discord channel, once, and what happens when it cannot."""
from __future__ import annotations

import os
import unittest
from dataclasses import replace
from datetime import datetime, timedelta
from unittest.mock import MagicMock, patch

from detonator import DiscordSendResult

from intel.config import DEFAULTS, IntelSettings
from intel.contracts import Alert, Brief, Call, Item, Theme, ThemeMetric, YoutubeVideo
from intel.deliver import discord as dc
from intel.deliver.email import EmailSender
from intel.store import ensure_indexes, find, insert_new, save_items, set_fields
from intel.tasks import process

from _intel_testdb import IntelDbTestCase
from test_deliver_email import _ann_of, fed_cut_payload

NOW = datetime(2026, 12, 9, 22, 35)
CHANNELS = 'breaking=11,brief=12,youtube=13,themes=14,calls=15'
ENV = {'INTEL_DISCORD_BOT_TOKEN': 'secret-token', 'INTEL_DISCORD_GUILD_ID': '99', 'INTEL_DISCORD_CHANNELS': CHANNELS}
CONFIG = dc.DiscordConfig.from_env(ENV)
THEME = 'th_0000000000a1'
OK = DiscordSendResult(ok=True, parts_sent=1)


class ConfigTest(unittest.TestCase):
    def test_off_without_a_token(self):
        self.assertIsNone(dc.DiscordConfig.from_env({}))
        self.assertIsNone(dc.DiscordConfig.from_env({**ENV, 'INTEL_DISCORD_BOT_TOKEN': ' '}))

    def test_reads_server_and_channels(self):
        self.assertEqual((CONFIG.guild_id, CONFIG.channels['calls']), (99, '15'))

    def test_the_token_is_not_in_its_repr(self):
        self.assertNotIn('secret-token', repr(CONFIG))

    def test_bad_values_name_the_variable(self):
        for name, value in (('INTEL_DISCORD_GUILD_ID', ''), ('INTEL_DISCORD_GUILD_ID', 'my server'),
                            ('INTEL_DISCORD_CHANNELS', 'breaking'), ('INTEL_DISCORD_CHANNELS', 'breaking=abc'),
                            ('INTEL_DISCORD_CHANNELS', 'news=12')):
            with self.subTest(name=name, value=value), self.assertRaisesRegex(ValueError, name):
                dc.DiscordConfig.from_env({**ENV, name: value})


class MarkdownTest(unittest.TestCase):
    def test_web_text_cannot_format_link_or_mention(self):
        self.assertEqual(dc.plain('**x** [y](z) <@1> `c` ||s|| # h'),
                         r'\*\*x\*\* \[y\](z) \<@1\> \`c\` \|\|s\|\| \# h')

    def test_urls_stay_intact_and_show_no_preview(self):
        self.assertEqual(dc.plain('看 https://x.com/a_b/status/1 吧'), '看 <https://x.com/a_b/status/1> 吧')

    def test_chinese_text_right_after_a_url_is_not_part_of_the_link(self):
        for after in ('，*详见*公告', '详见_公告_', '。', '（见图）', '”', '…', '한국'):
            with self.subTest(after=after):
                self.assertEqual(dc.plain(f'https://x.com/a_b{after}'), f'<https://x.com/a_b>{dc.plain(after)}')

    def test_a_chinese_host_name_is_a_link_and_other_chinese_text_is_not(self):
        self.assertEqual(dc.plain('见 https://例子.中国/a_b 吧'), '见 <https://例子.中国/a_b> 吧')
        self.assertEqual(dc.plain('https://新闻.example.com，*详*'), r'<https://新闻.example.com>，\*详\*')
        self.assertEqual(dc.plain('https://www.例子.中国/a_b。'), '<https://www.例子.中国/a_b>。')
        self.assertEqual(dc.plain('https://x.com详见.公告.txt'), '<https://x.com>详见.公告.txt')
        self.assertEqual(dc.plain('https://之后_的字'), r'https://之后\_的字')

    def test_an_accented_url_stays_whole(self):
        self.assertEqual(dc.plain('https://lemonde.fr/été_1'), '<https://lemonde.fr/été_1>')

    def test_a_url_too_long_for_a_link_is_escaped_text(self):
        fits = 'https://a.example/' + '_' * (dc.MAX_LINK_CHARS - 18)
        self.assertEqual(dc.plain(fits), f'<{fits}>')
        self.assertEqual(dc.plain(fits + '_'), 'https://a.example/' + r'\_' * (dc.MAX_LINK_CHARS - 17))

    def test_a_masked_link_is_unmasked(self):
        self.assertTrue(dc.plain('[bank.com](https://evil.example/x)').startswith(r'\[bank.com\]('))


class Outbox:
    """A poster that records posts; ``down`` channels refuse."""

    def __init__(self, down=()):
        self.down, self.posts = set(down), []

    def __call__(self, channel: str, text: str, once: str, parts_done: int = 0) -> DiscordSendResult:
        if channel in self.down:
            return DiscordSendResult(ok=False, parts_sent=parts_done)
        self.posts.append((channel, text))
        return DiscordSendResult(ok=True, parts_sent=1)

    def to(self, channel: str) -> list[str]:
        return [t for c, t in self.posts if c == channel]


class SenderTest(unittest.TestCase):
    def test_breaking_goes_to_its_channel(self):
        out = Outbox()
        sender = dc.DiscordSender(DEFAULTS, CONFIG, post=out)
        self.assertEqual(sender.channel, 'discord')
        self.assertTrue(sender.send(fed_cut_payload()))
        text, = out.to('breaking')
        self.assertTrue(text.startswith('【突发】'))
        self.assertEqual(text.count('【突发】'), 1)

    def test_a_refused_post_is_reported(self):
        self.assertFalse(dc.DiscordSender(DEFAULTS, CONFIG, post=Outbox(['breaking'])).send(fed_cut_payload()))

    def test_a_resent_alert_is_the_same_message_and_each_update_is_another(self):
        alert = fed_cut_payload()
        update = replace(alert, kind='update', update_text='第一条')
        keys = []
        sender = dc.DiscordSender(DEFAULTS, CONFIG, post=lambda channel, text, once: keys.append(once) or OK)
        for payload in (alert, replace(alert, reason_zh='改写'), update, replace(update, author_count=99),
                        replace(update, update_text='第二条')):
            sender.send(payload)
        self.assertEqual((keys[0], keys[2]), (keys[1], keys[3]))
        self.assertEqual(len(set(keys)), 3)

    def test_posting_uses_the_bot_token_pings_nobody_and_hides_previews(self):
        with patch.object(dc, 'send_discord_bot_messages', return_value=DiscordSendResult(ok=True)) as send:
            self.assertTrue(dc.poster(CONFIG)('calls', 'hi', 'discord:rise:1', 2).ok)
        self.assertEqual(send.call_args.kwargs['channel_ids'], ['15'])
        self.assertEqual(send.call_args.kwargs['bot_token'], 'secret-token')
        self.assertEqual(send.call_args.kwargs['message_fields'],
                         {'allowed_mentions': {'parse': []}, 'flags': dc.SUPPRESS_EMBEDS})
        self.assertEqual((send.call_args.kwargs['once'], send.call_args.kwargs['parts_done']), ('discord:rise:1', 2))

    def test_a_channel_that_is_not_configured_is_settled_without_a_post(self):
        config = dc.DiscordConfig.from_env({**ENV, 'INTEL_DISCORD_CHANNELS': 'brief=12'})
        with patch.object(dc, 'send_discord_bot_messages') as send:
            self.assertTrue(dc.poster(config)('calls', 'hi', 'discord:rise:1').ok)
        send.assert_not_called()


class RoundTest(IntelDbTestCase):
    def setUp(self):
        super().setUp()
        self.out = Outbox()

    def round(self, now=NOW, settings=DEFAULTS, out=None):
        return dc.run_discord_round(self.db, settings, config=CONFIG, post=out or self.out, now=now)

    def add_brief(self, created=NOW, text='今天的要点'):
        insert_new(self.db, [Brief(kind='close', day='2026-12-09', created_at=created, subject='收盘日报 2026-12-09',
                                   text=text)])

    def add_theme(self, created=NOW - timedelta(days=9), stages=('nascent', 'emerging')):
        insert_new(self.db, [Theme(theme_id=THEME, name_zh='核电', name_en='Nuclear', description='数据中心用电',
                                   first_seen=NOW - timedelta(days=10), last_active=NOW, created_at=created,
                                   basket=[{'symbol': 'OKLO', 'weight': 0.25}])])
        insert_new(self.db, [ThemeMetric(theme_id=THEME, period='day', stage=stage,
                                         ts=datetime(2026, 12, 9 - back))
                             for back, stage in enumerate(reversed(stages))])

    def add_call(self, created=NOW):
        insert_new(self.db, [Call(theme_id=THEME, trade_date='20261209', as_of=created, created_at=created,
                                  direction='rise', score=0.56, stage='emerging', contributions={},
                                  reasons=['阶段变为升温', '关注度加速 5.0 倍'],
                                  basket=[{'symbol': 'OKLO', 'weight': 0.25}])])

    def add_videos(self, count):
        save_items(self.db, [Item(item_id=f'yt:vid{n}', kind='video', source_key='yt:c', author='频道',
                                  title='核电解析', text='字幕', published_at=NOW, fetched_at=NOW,
                                  url=f'https://www.youtube.com/watch?v=vid{n}',
                                  ann=_ann_of('视频摘要内容').model_copy(update={'annotated_at': NOW}))
                             for n in range(count)])

    def test_a_batch_of_videos_larger_than_the_emails_list_is_posted_whole(self):
        count = DEFAULTS.email.max_videos + 3
        self.add_videos(count)
        self.assertEqual(self.round(now=NOW + timedelta(minutes=1)).saved, count)

    def test_a_full_summary_is_posted_with_its_points(self):
        insert_new(self.db, [YoutubeVideo(video_id='full', channel_id='UCx', title='核电解析', published_at=NOW,
                                          url='https://www.youtube.com/watch?v=full', summary_zh='全文',
                                          summary_points=['要点一', '要点二'], summarized_at=NOW)])
        self.round(now=NOW + timedelta(minutes=1))
        [text] = self.out.to('youtube')
        self.assertIn('全文\n  · 要点一\n  · 要点二\n<https://www.youtube.com/watch?v=full>', text)

    def test_a_full_summary_is_posted_once_after_the_annotation(self):
        self.add_videos(1)
        insert_new(self.db, [YoutubeVideo(video_id='vid0', channel_id='UCx', title='核电解析', published_at=NOW,
                                          url='https://www.youtube.com/watch?v=vid0')])
        self.round(now=NOW + timedelta(minutes=1))
        set_fields(self.db, YoutubeVideo, {'video_id': 'vid0'}, summary_zh='全文', summary_points=['要点一'],
                   summarized_at=NOW + timedelta(minutes=2))
        for minute in (5, 10):
            self.round(now=NOW + timedelta(minutes=minute))
        first, second = self.out.to('youtube')
        self.assertIn('视频摘要内容', first)
        self.assertIn('全文\n  · 要点一', second)

    def test_nothing_is_posted_when_discord_is_not_configured(self):
        self.add_brief()
        with patch.dict(os.environ, {}, clear=True):
            result = dc.run_discord_round(self.db, DEFAULTS, now=NOW)
        self.assertEqual((result.ok, result.saved, result.skipped), (True, 0, []))
        self.assertEqual(find(self.db, Alert, {}), [])

    def test_each_thing_goes_to_its_channel_once(self):
        self.add_brief()
        self.add_theme()
        self.add_call()
        self.add_videos(1)
        self.assertEqual(self.round(now=NOW + timedelta(minutes=1)).saved, 4)
        self.assertIn('今天的要点', self.out.to('brief')[0])
        self.assertIn('视频摘要内容', self.out.to('youtube')[0])
        self.assertEqual(self.out.to('themes'), ['核电：萌芽 → 升温（12-09 收盘）'])
        for part in ('核电', '即将上涨', '阶段变为升温', '$OKLO'):
            self.assertIn(part, self.out.to('calls')[0])
        self.assertEqual(self.round(now=NOW + timedelta(minutes=6)).saved, 0)
        self.assertEqual(len(self.out.posts), 4)

    def test_a_new_theme_is_announced_once_as_new(self):
        self.add_theme(created=NOW - timedelta(hours=2), stages=('nascent',))
        self.round()
        self.round(now=NOW + timedelta(minutes=5))
        text, = self.out.to('themes')
        self.assertIn('新主题', text)
        self.assertIn('数据中心用电', text)

    def test_a_theme_whose_stage_stayed_is_quiet(self):
        self.add_theme(stages=('emerging', 'emerging'))
        self.assertEqual(self.round().saved, 0)

    def test_switching_it_on_does_not_post_the_past(self):
        old = NOW - timedelta(hours=DEFAULTS.discord.lookback_hours + 1)
        self.add_brief(created=old)
        self.add_call(created=old)
        self.assertEqual(self.round().saved, 0)

    def test_a_refusing_channel_fails_the_round_alone_and_is_retried(self):
        self.add_brief()
        self.add_theme()
        self.add_call()
        down = Outbox(['brief'])
        result = self.round(out=down)
        self.assertFalse(result.ok)
        self.assertEqual((len(down.to('themes')), len(down.to('calls'))), (1, 1))
        again = self.round(now=NOW + timedelta(minutes=5))
        self.assertTrue(again.ok)
        self.assertEqual([c for c, _ in self.out.posts], ['brief'])

    def test_a_long_post_goes_on_where_it_was_refused(self):
        text = 'a' * 2000 + 'b' * 2000 + 'c' * 10
        self.add_brief(text=text)
        arrived = []

        def discord(answers):
            def post(_url, *, json, **_kwargs):
                status = next(answers)
                if status == 200:
                    arrived.append(json['content'])
                return MagicMock(status_code=status)
            return patch('detonator._discord_notify.requests.post', side_effect=post)

        with discord(iter([200, 500])):
            self.assertFalse(self.round(out=dc.poster(CONFIG)).ok)
        with discord(iter([200, 200])):
            self.assertTrue(self.round(now=NOW + timedelta(hours=1), out=dc.poster(CONFIG)).ok)
        self.assertEqual(''.join(arrived), text)

    def test_a_post_cut_off_goes_on_with_its_own_text_and_one_not_begun_with_the_newest(self):
        for arrived_before, expected in ((1, 'old'), (0, 'new')):
            with self.subTest(arrived_before=arrived_before):
                self.db.drop_collection('intel_alert')
                self.db.drop_collection('intel_brief')
                ensure_indexes(self.db)
                self.add_brief(text='old')
                self.round(out=lambda channel, text, once, parts_done: DiscordSendResult(ok=False,
                                                                                         parts_sent=arrived_before))
                set_fields(self.db, Brief, {'kind': 'close', 'day': '2026-12-09'}, text='new')
                posts = []
                self.assertTrue(self.round(out=lambda *post: posts.append(post) or OK).ok)
                self.assertEqual(posts, [('brief', expected, 'discord:brief:close:2026-12-09', arrived_before)])

    def test_a_channel_added_later_still_gets_the_last_day(self):
        self.add_brief()
        only_calls = dc.DiscordConfig.from_env({**ENV, 'INTEL_DISCORD_CHANNELS': 'calls=15'})
        result = dc.run_discord_round(self.db, DEFAULTS, config=only_calls, post=self.out, now=NOW)
        self.assertEqual((result.ok, result.saved), (True, 0))
        self.assertEqual(self.round().saved, 1)

    def test_an_old_stage_change_is_not_posted(self):
        self.add_theme()
        self.assertEqual(self.round(now=NOW + timedelta(days=3)).saved, 0)

    def test_a_claim_lost_in_a_crash_is_posted(self):
        self.add_brief()

        def crash(channel, text, once, parts_done):
            raise KeyboardInterrupt

        with self.assertRaises(KeyboardInterrupt):
            self.round(out=crash)
        self.assertEqual(self.round(now=NOW + timedelta(minutes=5)).saved, 1)

    def test_a_round_posts_a_bounded_number(self):
        settings = IntelSettings.model_validate({'discord': {'max_posts_per_round': 1}})
        self.add_brief()
        self.add_call()
        self.add_theme(stages=('nascent',))
        self.assertEqual([self.round(settings=settings).saved for _ in range(3)], [1, 1, 0])

    def test_a_bad_configuration_fails_the_round_and_names_the_variable(self):
        with patch.dict(os.environ, {**ENV, 'INTEL_DISCORD_GUILD_ID': 'x'}):
            result = dc.run_discord_round(self.db, DEFAULTS, now=NOW)
        self.assertFalse(result.ok)
        self.assertIn('INTEL_DISCORD_GUILD_ID', result.errors[0])


class BreakingSendersTest(IntelDbTestCase):
    def senders(self, env):
        with patch.dict(os.environ, {'INTEL_MAIL_RECEIVERS': 'a@example.com', **env}, clear=True):
            return [type(s) for s in process.breaking_senders(self.db, DEFAULTS)]

    def test_discord_joins_email_when_configured(self):
        self.assertEqual(self.senders({}), [EmailSender])
        self.assertEqual(self.senders(ENV), [EmailSender, dc.DiscordSender])

    def test_a_bad_discord_setting_never_stops_the_email(self):
        self.assertEqual(self.senders({**ENV, 'INTEL_DISCORD_CHANNELS': '???'}), [EmailSender])

    def test_without_a_breaking_channel_only_email_is_used(self):
        self.assertEqual(self.senders({**ENV, 'INTEL_DISCORD_CHANNELS': 'brief=12'}), [EmailSender])


if __name__ == '__main__':
    unittest.main()
