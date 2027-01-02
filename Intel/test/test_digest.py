from __future__ import annotations

import os
import re
from datetime import datetime, timedelta
from unittest import mock

from celery.exceptions import SoftTimeLimitExceeded

from intel.config import DEFAULTS
from intel.contracts import Alert, AlertKind, Brief, XAuthor, alert_id
from intel.deliver.digest import NO_TEXT_NOTE, NOTHING, run_digest_round
from intel.deliver.hourly import MAX_ALIKE, MAX_ASKED, MAX_OLDER, TOLD_CHARS
from intel.deliver.mailing import SEND_FAILED
from intel.deliver.render import Block, Link, Section, render
from intel.deliver.summary import NO_SUMMARY_NOTE
from intel.deliver.told import DAY_SUMMARY, HOT_EVENTS, TOP_NEWS, block_of
from intel.llm.claude import EFFORT, MAX_TOKENS, TIMEOUT_S
from intel.originals import Reach
from intel.process.alike import Headlines
from intel.sources import PUBLISHER_OF
from intel.store import find, get, insert_new

from _fake_llm import FakeLLM
from _mail_kit import add_lists
from fake_embedder import FakeEmbedder
from test_summary import SUMMARY, NewsTestCase

NOW = datetime(2026, 12, 9, 19)
HOUR, MINUTE = timedelta(hours=1), timedelta(minutes=1)
SINCE = NOW - HOUR
LIST = '新闻清单：'
BUSY_DAY_USD_ESTIMATED, SECONDS_AN_EVENT, TOKENS_AN_EVENT = 0.23, 3.04, 804
GMAIL_CLIPS_ABOVE_BYTES = 102_000
ME, OTHER = 'me@example.com', 'second@example.com'


def line(headline: str, *numbers: int, told_line: int = 0, **fields) -> dict:
    return {'numbers': numbers, 'category': '商品', 'told_line': told_line and MAX_ASKED + told_line, 'news': '新事件', 'headline_zh': headline, 'tickers': [],
            'text_zh': '', 'points': [], **fields}


def point(text: str, *messages: str) -> dict:
    return {'messages': messages, 'text_zh': text}


def llm(*lines: dict, same=(), summary=SUMMARY, **options) -> FakeLLM:
    return FakeLLM({'generate': {'digest': [{'output': {'same': same, 'events': lines or [line('布油涨4%', 1)]}}],
                                 'day_summary': [{'output': summary}]}}, **options)


@mock.patch.dict(os.environ, {'INTEL_MAIL_RECEIVERS': ME})
class DigestTestCase(NewsTestCase):
    def setUp(self):
        super().setUp()
        self.mailbox = mock.Mock(return_value=True)
        self.embedder = FakeEmbedder(4096)

    def news(self, said, *authors, at=NOW - 5 * MINUTE, **fields):
        return super().news(said, *authors, at=at, **fields)

    def late_news(self, said, *authors, hours, now=NOW, **fields):
        return self.news(said, *authors, at=now - hours * HOUR, fetched_at=now - MINUTE, clustered_at=now - MINUTE, **fields)

    def mailed(self, at=SINCE, kind=AlertKind.DIGEST, ref='d', **fields) -> None:
        fields = {'status': 'sent', 'channels': ['email'], 'mailed_to': ['me'], **fields}
        sent_at = at if fields['status'] == 'sent' else None
        insert_new(self.db, [Alert(**{'alert_id': alert_id(kind, ref), 'kind': kind, 'ref_id': ref, 'created_at': at,
                                      'sent_at': sent_at, **fields})])

    def run_round(self, client=None, now=NOW):
        return run_digest_round(self.db, DEFAULTS, client or llm(), Headlines(self.embedder), self.mailbox, now)

    def verdicts(self, now) -> list[str]:
        return self.db.intel_alert.find_one({'created_at': now})['verdicts']

    def text(self) -> str:
        return self.mailbox.call_args.args[1]

    def told_in_a_report(self, *sections: Section, at=NOW - 9 * HOUR, day='2026-12-08', **fields) -> None:
        text = render('收盘日报', '08:30–18:24', sections, 'brief:close').text
        insert_new(self.db, [Brief(kind='close', day=day, created_at=at, subject='s', text=text)])
        self.mailed(at, AlertKind.BRIEF, f'close:{day}', **fields)


@mock.patch.dict(os.environ, {'INTEL_MAIL_RECEIVERS': ME})
class WhenTest(DigestTestCase):
    def sent_at(self, now: datetime, *authors: str) -> bool:
        self.news('降息', *authors, at=now - MINUTE)
        return self.run_round(now=now).saved == 1

    def at(self, day: int, hhmm: str) -> datetime:
        return datetime.fromisoformat(f'2026-12-{day:02} {hhmm}') + 5 * HOUR

    def test_a_mail_an_hour_by_day_but_none_in_the_hour_of_a_report(self):
        for day, hhmm, expected in (
                (9, '05:59', False), (9, '06:00', True), (9, '07:59', True), (9, '08:00', False), (9, '08:59', False),
                (9, '10:00', True), (9, '19:59', True), (9, '20:00', False), (9, '20:59', False), (9, '21:00', True),
                (9, '22:00', False), (9, '23:00', False), (12, '08:30', True), (12, '20:45', True),
                (12, '22:59', False), (12, '23:00', False), (25, '08:00', True), (25, '22:00', False)):
            self.db.intel_alert.delete_many({})
            self.assertEqual(self.sent_at(self.at(day, hhmm)), expected, (day, hhmm))

    def test_a_report_takes_the_place_of_the_mail_of_its_hour(self):
        for hhmm, reported_at, ref, fields, expected in (
                ('22:00', '20:45', 'close:2026-12-09', {}, True), ('22:00', '20:45', 'close:2026-12-08', {}, False),
                ('22:00', '20:45', 'close:2026-12-09', {'status': 'failed', 'mailed_to': []}, False),
                ('21:30', '21:05', 'close:2026-12-09', {}, False), ('22:00', '21:05', 'close:2026-12-09', {}, True),
                ('09:30', '09:00', 'premarket:2026-12-09', {}, False)):
            self.db.intel_alert.delete_many({})
            self.mailed(self.at(9, reported_at), AlertKind.BRIEF, ref, **fields)
            self.assertEqual(self.sent_at(self.at(9, hhmm)), expected, (hhmm, ref, fields))

    def test_no_mail_goes_out_while_a_report_can_still_be_tried_again(self):
        for hhmm, kind, reported_at, expected in (
                ('09:00', 'premarket', None, False), ('09:59', 'premarket', None, False), ('10:00', 'premarket', None, True),
                ('09:00', 'premarket', '08:30', True), ('23:15', 'close', None, False), ('23:15', 'close', '22:15', True),
                ('00:00', 'close', None, True)):
            self.db.intel_alert.delete_many({})
            if reported_at:
                self.mailed(self.at(9, reported_at), AlertKind.BRIEF, f'{kind}:2026-12-09')
            self.assertEqual(self.sent_at(self.at(9, hhmm), 'a', 'b', 'c'), expected, (hhmm, reported_at))

    def test_the_first_round_of_each_clock_hour_sends(self):
        sent = [self.sent_at(NOW + minutes * MINUTE) for minutes in (0, 15, 59, 60, 119, 170, 180)]
        self.assertEqual(sent, [True, False, False, True, False, True, True])

    def test_without_trading_a_mail_goes_out_every_two_hours_by_day(self):
        self.assertEqual([self.sent_at(self.at(12, hhmm), 'a', 'b', 'c') for hhmm in ('02:00', '03:00')], [True, True])
        for day in (12, 25):
            sent = [hhmm for hhmm in ('06:00', '07:00', '07:59', '08:00', '09:45', '10:15', '11:59', '19:00', '20:00', '21:59')
                    if self.sent_at(self.at(day, hhmm), 'a', 'b', 'c')]
            self.assertEqual(sent, ['06:00', '08:00', '10:15', '19:00', '20:00'])

    def test_the_summary_of_a_day_without_trading_takes_the_place_of_the_mail(self):
        for hhmm, reported_at, expected in (('22:30', None, False), ('23:15', None, False), ('23:15', '22:00', True)):
            self.db.intel_alert.delete_many({})
            if reported_at:
                self.mailed(self.at(12, reported_at), AlertKind.BRIEF, 'close:2026-12-12')
            self.assertEqual(self.sent_at(self.at(12, hhmm), 'a', 'b', 'c'), expected, (hhmm, reported_at))

    def test_at_night_only_a_hot_event_sends_a_mail(self):
        night, client = self.at(9, '03:00'), llm()
        self.news('降息', 'a', 'b', at=night - MINUTE)
        self.assertEqual((self.run_round(client, night).saved, client.requests), (0, []))
        self.assertEqual([self.sent_at(night + n * MINUTE, 'a', 'b', 'c') for n in (15, 30)], [True, False])

    def test_at_night_late_news_waits_for_the_morning(self):
        night, morning = self.at(9, '03:00'), self.at(9, '06:00')
        self.mailed(night - 4 * HOUR)
        self.late_news('降息', *'abcd', hours=23, now=night)
        self.assertEqual([self.run_round(now=now).saved for now in (night, morning)], [0, 1])
        self.assertIn('【迟到的消息 1】', self.text())

    def test_at_night_no_mail_repeats_a_hot_event(self):
        night, client = self.at(9, '03:00'), llm(line('降息', 1, news='已说过'), line('油价', 2))
        self.news('降息', 'a', 'b', 'c', at=night - MINUTE)
        self.news('油价', at=night - MINUTE)
        self.assertEqual([self.run_round(client, night + n * MINUTE).saved for n in (0, 15, 60)], [0, 0, 0])
        self.assertEqual(len(client.requests), 2)

    def test_the_hour_that_the_clock_repeats_has_two_mails(self):
        first = datetime(2026, 11, 1, 5, 30)
        self.assertEqual([self.sent_at(first + n * HOUR, 'a', 'b', 'c') for n in (0, 1)], [True, True])

    def test_without_news_nothing_is_asked_or_sent(self):
        self.mailed()
        client = llm()
        self.assertEqual((self.run_round(client).ok, client.requests, self.mailbox.call_count), (True, [], 0))

    def test_a_digest_that_could_not_go_out_is_tried_again_after_a_while(self):
        for name, client, asked, mailbox, note, error, stored in (
                ('refused', llm(refuse=['digest']), 1, [], [NO_TEXT_NOTE], [], NO_TEXT_NOTE),
                ('over budget', llm(over_budget=['digest']), 0, [], [NO_TEXT_NOTE], [], NO_TEXT_NOTE),
                ('an answer without a valid number', llm(line('无此条', 9)), 2, [], [NO_TEXT_NOTE], [], NO_TEXT_NOTE),
                ('mail server down', llm(), 2, [False], [], [SEND_FAILED], 'send failed')):
            with self.subTest(name):
                self.db.intel_alert.delete_many({})
                self.mailed()
                self.news('降息')
                self.mailbox.side_effect = [*mailbox, True]
                result = self.run_round(client)
                self.assertEqual((result.skipped, result.errors, result.saved), (note, error, 0))
                digest = get(self.db, Alert, alert_id=f'digest:{NOW.isoformat()}')
                self.assertEqual((digest.status, digest.last_error), ('failed', stored))
                self.assertEqual([self.run_round(client, NOW + n * MINUTE).saved for n in (3, 9)], [0, 0])
                self.assertEqual([purpose for purpose, _ in client.requests].count('digest'), asked)
                self.assertEqual(self.run_round(now=NOW + 15 * MINUTE).saved, 1)
                self.assertIn('13:00–14:15', self.text())

    def test_when_everything_was_told_before_the_next_hour_asks_again(self):
        self.mailed()
        self.news('降息')
        client = llm(line('降息', 1, news='已说过'))
        self.assertEqual([self.run_round(client, NOW + n * MINUTE).saved for n in (0, 15, 45, 60)], [0] * 4)
        self.assertEqual(len(client.requests), 2)
        self.assertEqual(get(self.db, Alert, alert_id=f'digest:{NOW.isoformat()}').last_error, NOTHING)

    def test_a_round_that_was_killed_is_not_repeated_at_once(self):
        self.mailed()
        self.news('降息')
        killed = mock.Mock(generate=mock.Mock(side_effect=KeyboardInterrupt))
        with self.assertRaises(KeyboardInterrupt):
            self.run_round(killed)
        self.assertEqual([self.run_round(now=NOW + n * MINUTE).saved for n in (9, 15)], [0, 1])

    @mock.patch.dict(os.environ, {'INTEL_MAIL_RECEIVERS': ''})
    def test_without_receivers_a_digest_goes_to_the_log_once_an_hour(self):
        self.assertEqual([self.sent_at(NOW + n * MINUTE) for n in (0, 30, 60)], [True, False, True])
        self.mailbox.assert_not_called()

    @mock.patch.dict(os.environ, {'INTEL_MAIL_RECEIVERS': f'{ME},{OTHER}'})
    def test_a_refused_receiver_does_not_hold_back_the_others(self):
        self.mailbox.side_effect = lambda _subject, _text, _html, to: to == [ME]
        for hour in range(3):
            now = NOW + hour * HOUR
            self.news('降息', at=now - MINUTE)
            self.assertEqual(self.run_round(now=now).errors, [SEND_FAILED])
            self.assertEqual(self.run_round(now=now + 20 * MINUTE).errors, [])
        self.assertEqual([call.args[3] for call in self.mailbox.call_args_list], [[ME], [OTHER]] * 3)


@mock.patch.dict(os.environ, {'INTEL_MAIL_RECEIVERS': ME})
class WhatTest(DigestTestCase):
    def test_the_mail(self):
        self.mailed()
        insert_new(self.db, [XAuthor(username=who, display_name=name, updated_at=NOW)
                             for who, name in zip('abcd', ('彭博', '路透', '华尔街日报', 'CNBC'))])
        self.news('甲', *'abcde', tickers=['USO', 'XOM'], url='https://x.example.com/1')
        self.news('乙', 'b', at=NOW - 39 * MINUTE, story_id=self.news('乙', 'a', at=NOW - 40 * MINUTE))
        self.news('丙', 'c', at=NOW - 40 * MINUTE, url='https://x.example.com/3')
        self.news('丁', 'd', at=NOW - 9 * MINUTE)
        self.news('戊', 'a', 'b')
        self.news('己', 'd', at=NOW - 45 * MINUTE)
        client = llm(line('涨跌互现', 4, category='公司', news='新进展'), line('不涨', 5, category='宏观'),
                     line('布油涨4%', 1, text_zh='霍尔木兹海峡遭封锁。', tickers=['$XOM', 'NVDA', 'XOM'], points=[point('', *(f'1-{n}' for n in range(1, 6)))]),
                     line('旧闻', 2, news='补充细节'), line('琐事', 6, news='已说过'),
                     line('会谈', 3, points=[point('达成协议', '3-2'), point('开始', '3-1')], category='地缘'))
        self.assertEqual(self.run_round(client).saved, 1)
        self.assertEqual(self.text().splitlines(), [
            '新闻速递 · 12月9日 周三 14:00', '13:00–14:00（美东时间） · 4 个事件 · 5 家来源', '',
            '【热门 1】1 小时 4 家以上，或 30 分钟 3 家以上', '- 布油涨4%', '  霍尔木兹海峡遭封锁。', '  $XOM',
            '  商品 · 首发 13:55 · 1 小时 5 家 · 24 小时 5 家 · ' + ' · '.join(
                f'{name} https://x.example.com/1' for name in ('彭博', '路透', '华尔街日报', 'CNBC')) + ' · 等', '',
            '【升温 1】1 小时 2–3 家', '- 会谈', '  地缘 · 首发 13:20 · 1 小时 2 家 · 24 小时 2 家 · 彭博 · 路透',
            '  - 13:20 开始', '  - 13:21 达成协议', '',
            '【其他新闻 2】一小时内只有 1 家报道，按类别', '宏观', '- 13:20 不涨 · 华尔街日报 https://x.example.com/3', '公司',
            '- 13:51 涨跌互现 · CNBC', '',
            '【持续发酵 1】已报过，仍有 2 家以上在报道', '升温', '- 13:55 旧闻 · 1 小时 2 家 · 路透', '',
            '【今日总结】12月9日 00:00–14:00（美东时间）', '- 宏观', '  - 美联储紧急降息50基点',
            '  - 十年期美债跌至4%', '- 芯片', '  - 英伟达下跌', '',
            '已报过、暂无新进展：琐事', '', 'Miner 情报 · digest:2026-12-09 14:00 · 只发给本人，请勿转发'])
        alert = get(self.db, Alert, alert_id='digest:2026-12-09T19:00:00')
        self.assertEqual((alert.status, alert.sent_at, alert.body.splitlines()), ('sent', NOW, [
            '布油涨4% $XOM\t霍尔木兹海峡遭封锁。', '旧闻', '会谈\t13:20 开始；13:21 达成协议', '涨跌互现', '不涨']))

    def test_the_cards_stand_in_order_of_heat(self):
        self.mailed()
        self.news('加息', *'abc')
        self.news('停火', *'abcd')
        self.run_round(llm(line('加息', 2, category='宏观'), line('停火', 1)))
        self.assertEqual(re.findall('^- (加息|停火)$', self.text(), re.M), ['停火', '加息'])

    def test_news_that_was_read_late_has_a_place_of_its_own(self):
        self.mailed()
        story = self.news('刚发生', 'early', at=NOW - 50 * MINUTE)
        self.late_news('早已知道', hours=3, story_id=story)
        self.news('又说了', 'early', story_id=story, url='https://x.example.com/1')
        self.late_news('停电', 'a', 'b', hours=5, tickers=['XOM'], url='https://x.example.com/2')
        self.late_news('夜里又说。', hours=18, url='https://x.example.com/3', story_id=self.late_news('昨晚', hours=20))
        self.late_news('听过', hours=6)
        self.run_round(llm(line('刚发生的事', 2, text_zh='早有传闻。', points=[point('', '2-1', '2-2', '2-3')]), line('大停电', 1, text_zh='已经恢复。', points=[point('', '1-1', '1-2')], tickers=['XOM'], category='公司'),
                           line('昨晚的事', 4, category='宏观'), line('听过的事', 3, news='已说过')))
        listed = self.text().split('按类别\n', 1)[1]
        self.assertEqual(listed.split('【今日总结】')[0].splitlines(), [
            '商品', '- 13:55 刚发生的事：早有传闻。 · X 用户 https://x.example.com/1 · X 用户', '',
            '【迟到的消息 2】发布两小时以后才读到，按类别', '宏观', '- 12-08 18:00 昨晚的事 · X 用户', '  · 12-08 18:00 昨晚', '  · 12-08 20:00 夜里又说',
            '公司', '- 09:00 大停电：已经恢复。 $XOM · 1 小时 2 家 · X 用户 https://x.example.com/2'
            ' · X 用户 https://x.example.com/2', ''])
        self.assertIn('暂无新进展：听过的事', self.text())
        self.assertIn(' · 3 个事件 · ', self.text())

    def test_after_an_outage_everything_since_the_last_mail_is_told(self):
        add_lists(self.db, _1='news', _2='traders')
        self.mailed(NOW - 48 * HOUR)
        self.mailed(NOW - 2 * HOUR, ref='failed', status='failed', mailed_to=[], channels=[])
        self.late_news('停电前后', hours=37, now=NOW - 3 * HOUR, list_ids=['1'])
        self.late_news('昨晚', hours=20, list_ids=['1'])
        self.news('看多铜', 'trader', at=NOW - 40 * HOUR, list_ids=['2'])
        client = llm()
        self.assertEqual([news.split()[-1] for news in self.read(client)[1]], ['昨晚', '停电前后'])
        self.assertIn('views', [purpose for purpose, _ in client.requests])
        self.late_news('才处理到', hours=60, now=NOW + HOUR, list_ids=['1'])
        self.run_round(now=NOW + HOUR)
        self.assertIn('【迟到的消息 1】', self.text())

    def test_likes_reposts_and_views_are_shown_when_known(self):
        self.mailed()
        self.news('降息', 'a', 'b')
        self.news('停火', at=NOW - 6 * MINUTE)
        self.news('加息', kind='rss')
        insert_new(self.db, [
            Reach(item_id=f'x:{n}', read_at=NOW, likes=likes, reposts=reposts, replies=1, quotes=1, views=views)
            for n, likes, reposts, views in ((1, 9000, 321, 1_200_000), (2, 3400, 0, 34_567), (3, 0, 7, 0))])
        self.run_round(llm(line('降息', 1), line('停火', 2), line('加息', 3)))
        for shown in ('24 小时 2 家 · 赞 1.2万 · 转 321 · 浏览 123.5万 · X 用户', '- 13:54 停火 · 转 7 · X 用户',
                      '- 13:55 加息 · who'):
            self.assertIn(shown, self.text())
        self.assertIn('转 7', self.mailbox.call_args.args[2])

    def test_the_level_comes_from_the_outlets_of_the_joined_events(self):
        self.mailed()
        for said, authors in (('古巴甲', ['business', 'b']), ('古巴乙', ['bloomberg.com', 'c'])):
            self.news(said, *authors)
        self.run_round(llm(line('打击古巴', 2, 1, 2, 77), line('又一次', 1)))
        self.assertIn('【热门 1】', self.text())
        self.assertIn('1 小时 3 家 · 24 小时 3 家', self.text())
        self.assertNotIn('又一次', self.text())

    def test_a_hot_event_called_repeated_is_listed_with_its_headline_and_latest_report(self):
        self.mailed()
        self.news('地震', 'a', 'b')
        breach = self.news('谷歌数据外泄', 'a', 'b', at=NOW - 9 * MINUTE)
        self.news('降雨', at=NOW - 8 * MINUTE)
        self.news('谷歌两款模型代码被盗。或影响股价。', 'c', at=NOW - 7 * MINUTE, story_id=breach, tickers=['GOOGL'],
                  url='https://x.example.com/2')
        self.news('库存', at=NOW - 9 * MINUTE)
        self.news('停火', at=NOW - 10 * MINUTE)
        self.news('会谈', at=NOW - 11 * MINUTE)
        self.news('天然气', at=NOW - 12 * MINUTE)
        insert_new(self.db, [Reach(item_id='x:3', read_at=NOW, likes=9, reposts=8, replies=1, quotes=1, views=7)])
        self.run_round(llm(line('两款模型代码被盗', 1, news='补充细节', tickers=['GOOGL'], text_zh='涉及两款'),
                           line('地震了', 2, news='已说过', text_zh='地震'), line('下雨', 3, text_zh='大雨'),
                           line('油库存增加', 4, news='补充细节', text_zh='汽油减少'), line('停火', 5, news='补充细节'),
                           line('会谈', 6, news='补充细节', category='地缘', text_zh='在多哈'),
                           line('气价', 7, news='补充细节', text_zh='跌两成')))
        listed = self.text().split('【持续发酵 2】')[1].split('\n\n')[0]
        self.assertEqual(listed.splitlines()[1:], [
            '热门', '- 13:53 两款模型代码被盗：涉及两款 $GOOGL · 1 小时 3 家 · 赞 9 · 转 8 · 浏览 7'
            ' · X 用户 https://x.example.com/2',
            '升温', '- 13:55 地震了 · 1 小时 2 家 · X 用户'])
        self.assertIn('【补充细节 3】已报过，只多了细节\n地缘\n- 13:49 会谈：在多哈 · X 用户\n商品\n- 13:51 油库存增加：汽油减少'
                      ' · X 用户\n- 13:48 气价：跌两成 · X 用户\n\n', self.text())
        self.assertIn('暂无新进展：停火\n', self.text())
        self.assertIn(' · 1 个事件 · ', self.text())
        self.assertEqual(get(self.db, Alert, alert_id='digest:2026-12-09T19:00:00').body.splitlines(),
                         ['两款模型代码被盗 $GOOGL\t涉及两款', '地震了', '下雨\t大雨', '油库存增加\t汽油减少',
                          '会谈\t在多哈', '气价\t跌两成'])
        self.assertIn('下雨：大雨 ·', self.text())

    def test_an_event_that_the_answer_leaves_out_is_added(self):
        self.mailed()
        for n, (said, kind, tickers) in enumerate((('降息。影响全市场。', 'central_bank', list('ABCDE')),
                                                   ('金价跌', 'other', []), ('停火', 'geopolitics', list('ABCD')))):
            self.news(said, at=NOW - n * MINUTE, ann={'event_type': kind}, tickers=tickers)
        self.run_round(llm(line('金价大跌', 2)))
        listed = self.text().split('按类别\n')[1].split('\n\n')[0]
        self.assertEqual(listed.splitlines(), ['宏观', '- 14:00 降息 · X 用户', '地缘', '- 13:58 停火 $A $B $C $D · X 用户', '商品',
                                               '- 13:59 金价大跌 · X 用户'])

    def test_an_event_left_out_has_its_newest_report_and_the_codes_its_reports_share(self):
        story = self.news('先说', at=NOW - 9 * MINUTE, tickers=['XOM', 'FUL'])
        self.news('后说', 'b', story_id=story, tickers=['XOM'])
        for n, author in enumerate(('c', 'd', 'e'), 6):
            self.news('也说', author, at=NOW - n * MINUTE, story_id=story, tickers=['XOM'])
        self.news('金价跌')
        self.run_round(llm(line('金价大跌', 2)))
        self.assertIn('- 后说\n  $XOM\n', self.text())

    def test_every_event_of_a_busy_hour_fits_into_the_mail(self):
        self.mailed()
        for hot in range(8):
            self.news('长' * 280, *'abcde', url='https://example.com/' + 'a' * 100, tickers=['NVDA', 'AVGO'])
        for low in range(80):
            self.news('长' * 280, url='https://example.com/' + 'a' * 100)
        client = llm(*(line(f'第{n}号' + '长' * 50, n - MAX_ASKED) for n in range(MAX_ASKED + 1, 89)))
        client.generations['digest'].insert(0, {'match': f'\n{MAX_ASKED}. ', 'output': {'same': [], 'events': [
            *(line(f'第{n}号' + '长' * 50, n, points=[point('长' * 200, f'{n}-{m}') for m in range(1, 6)]) for n in range(1, 9)),
            *(line(f'第{n}号' + '长' * 50, n) for n in range(9, MAX_ASKED + 1))]}})
        self.run_round(client)
        html = self.mailbox.call_args.args[2]
        self.assertLess(len(html.encode()), GMAIL_CLIPS_ABOVE_BYTES)
        self.assertEqual([n for n in range(1, 89) if f'第{n}号' not in html], [])

    def test_the_biggest_request_is_thought_over_and_has_room_to_double(self):
        self.assertNotEqual(EFFORT['digest'], 'low')
        self.assertGreaterEqual(TIMEOUT_S['digest'], 2 * SECONDS_AN_EVENT * MAX_ASKED)
        self.assertGreaterEqual(DEFAULTS.llm.daily_usd_caps.digest, 2 * BUSY_DAY_USD_ESTIMATED)
        self.assertGreaterEqual(MAX_TOKENS['digest'], 2 * TOKENS_AN_EVENT * MAX_ASKED)

    def test_more_events_than_fit_in_one_request_are_asked_in_several(self):
        self.mailed()
        for n in range(MAX_ASKED + 5):
            self.news(f'第{n}号', at=NOW - n * timedelta(seconds=1))
        client = llm(line('改写过', 1), line('没问过', MAX_ASKED + 1))
        self.run_round(client)
        prompts = [prompt for purpose, prompt in client.requests if purpose == 'digest']
        self.assertEqual([len(re.findall(r'^\d+\. ', p, re.MULTILINE)) for p in prompts], [MAX_ASKED, MAX_ASKED - 1, 5, 4])
        self.assertEqual(['改写过' in prompt for prompt in prompts], [False, False, True, True])
        self.assertNotIn('没问过', self.text())
        self.assertIn(f'【其他新闻 {MAX_ASKED + 5}】', self.text())
        self.assertEqual([n for n in range(MAX_ASKED + 5) if f'第{n}号' not in self.text()], [0, MAX_ASKED])

    def test_of_too_much_told_text_the_latest_stays(self):
        for n in (2, 1):
            self.mailed(NOW - n * HOUR, ref=f'd{n}', body=f'速递{n}' + '长' * (TOLD_CHARS - 100))
        self.told_in_a_report(Section(HOT_EVENTS, (Block('日报'),)))
        self.news('降息')
        self.embedder.fail = RuntimeError('no vectors')
        client = llm(line('央行降息', 1, told_line=2, news='新进展'))
        self.run_round(client)
        told = client.requests[0][1]
        self.assertEqual([part in told for part in ('日报', '#77 13:00 速递1', '速递2')], [True, True, False])
        self.assertIn('\t速递1', max(find(self.db, Alert, {}), key=lambda a: a.created_at).verdicts[0])

    def test_only_the_news_of_a_report_counts_as_told(self):
        self.told_in_a_report(
            Section(DAY_SUMMARY, (Block('能源', points=('油价跌',)),), boxed=True),
            Section(f'{TOP_NEWS} 1 条', (Block('停火', why='风险下降'),), boxed=True),
            Section(HOT_EVENTS, (Block('地震', tickers=('TSM', 'BRK-B'), sources=(Link('甲', 'https://a.example/1'),)),
                                 Block('$TSM 大涨')), numbered=True),
            Section('活跃主题', (Block('商业航天', cells=('主流',)),), columns=('主题', '阶段')),
            Section('视频观点', (Block('台积电便宜', url='https://v.example/1'),)))
        self.told_in_a_report(Section(HOT_EVENTS, (Block('洪水'),)), at=NOW - 20 * HOUR, day='2026-12-07')
        self.news('降息')
        self.embedder.fail = RuntimeError('all lines are listed')
        with self.assertLogs('intel.deliver.hourly', 'ERROR'):
            told = self.read()[0]
        self.assertEqual(told.splitlines(), [
            '#76 12-08 18:00 洪水', '#77 05:00 油价跌', '#78 05:00 停火', '#79 05:00 风险下降', '#80 05:00 地震',
            '#81 05:00 $TSM 大涨'])

    def read(self, client=None, now=NOW) -> tuple[str, list[str]]:
        client = client or llm()
        self.run_round(client, now)
        lines = client.requests[0][1].splitlines()
        return ('\n'.join(text.strip() for text in lines if text.lstrip().startswith('#')),
                [text for text in lines if re.match(r'\d+\. ', text)])

    def test_the_model_reads_every_new_report_the_hottest_event_first(self):
        self.mailed()
        story = self.news('最早', at=SINCE - 9 * MINUTE)
        for n, said in enumerate(('更早', '已经知道', '也知道'), 1):
            self.news(said, at=SINCE - (3 - n) * MINUTE, story_id=story, tickers=['OLD'])
        self.news('有了进展', 'b', at=NOW - 9 * MINUTE, story_id=story, tickers=['XOM', 'CVX'])
        read_now = self.news('刚读到', at=SINCE - 2 * MINUTE, clustered_at=NOW - MINUTE)
        for story, said, hours in ((read_now, '前天说过', 26), (self.late_news('迟到', 'c', hours=50), '当天说过', 51)):
            self.news(said, at=NOW - hours * HOUR, story_id=story)
        self.news('油价涨', 'a', 'b', at=NOW - 3 * MINUTE)
        self.assertEqual(self.read()[1], [
            '1. 2 家：', '2. 2 家 $CVX $XOM：13:51 有了进展。之前：13:00 也知道；12:59 已经知道；12:58 更早',
            '3. 1 家：12-07 12:00 迟到。之前：12-07 11:00 当天说过', '4. 1 家：12:58 刚读到'])

    def test_the_model_reads_the_longest_summary_to_its_end(self):
        self.news('长' * 278 + '结论')
        self.assertIn('长结论', self.read()[1][0])

    def test_under_each_event_stand_the_lines_most_like_it(self):
        told = ['停火 谈判 $XOM\t双方 会面', '油价 大涨', *(f'别的 {n}' for n in range(MAX_ALIKE))]
        self.mailed(body='\n'.join(told))
        self.news('油价 再涨。影响 有限', at=NOW - MINUTE, tickers=['XOM'])
        self.news('破裂 停火', at=NOW - 3 * MINUTE, story_id=self.news('谈判 停火', 'b', at=NOW - 4 * MINUTE))
        client = llm()
        self.run_round(client)
        head, *events = re.split(r'^(?=\d+\. )', client.requests[0][1], flags=re.M)
        self.assertEqual(head, LIST + '\n')
        told = [[text for text in e.splitlines() if text.startswith('   #')] for e in events]
        self.assertEqual([len(lines) for lines in told], [MAX_ALIKE] * 2)
        self.assertEqual({lines[0] for lines in told}, {'   #76 13:00 停火 谈判 $XOM：双方 会面', '   #77 13:00 油价 大涨'})
        self.assertIn('油价 再涨', self.embedder.calls[0])
        self.assertIn('停火 谈判 $XOM', self.embedder.calls[0])

    def test_every_new_report_of_an_event_is_compared(self):
        self.mailed(body='\n'.join(['停火 谈判', *(f'破裂 {n}' for n in range(MAX_ALIKE))]))
        whole_sentence = '破裂 1 2 3 ' + '长' * 100
        self.news(whole_sentence, story_id=self.news('停火 谈判', 'b', at=NOW - 9 * MINUTE))
        self.assertIn('#76 13:00 停火 谈判', self.read()[0])
        self.assertIn(whole_sentence, self.embedder.calls[0])

    def test_a_mail_goes_out_when_the_headlines_cannot_be_compared(self):
        self.mailed(body='停火\n' + '\n'.join(f'别的 {n}' for n in range(MAX_ALIKE)))
        self.news('降息')
        self.embedder.fail = RuntimeError('no model')
        client = llm(line('停火破裂', 1, told_line=1, news='新进展'))
        with self.assertLogs('intel.deliver.hourly', 'ERROR'):
            self.run_round(client)
        told, news = client.requests[0][1].split(LIST)
        self.assertEqual((told.count('#'), news.strip()), (1 + MAX_ALIKE, '1. 1 家：13:55 降息'))
        self.assertEqual((self.mailbox.call_count, self.verdicts(NOW)), (1, ['新进展\t停火破裂\t停火']))

    def test_events_alike_in_meaning_stand_together_behind_the_hottest(self):
        self.mailed()
        self.news('停火 谈判', 'a', 'b', at=NOW - 3 * MINUTE)
        self.news('油价 大涨', at=NOW - 4 * MINUTE)
        self.news('停火 谈判 破裂', 'c', at=NOW - 5 * MINUTE)
        self.news('央行 降息', at=NOW - 6 * MINUTE)
        client = llm(line('停火谈判破裂', 1, 2), line('布油涨4%', 3))
        self.run_round(client)
        self.assertEqual(client.requests[0][1].split(LIST)[1], '\n'.join([
            '', '以下 2 个意思接近：', '1. 2 家：', '   1-1 13:57 停火 谈判', '   1-2 13:57 停火 谈判', '2. 1 家：13:55 停火 谈判 破裂', '',
            '3. 1 家：13:56 油价 大涨', '4. 1 家：13:54 央行 降息']))
        self.assertRegex(self.text(), r'【热门 1】.*\n- 停火谈判破裂\n(?s:.*)【其他新闻 2】(?s:.*)- 13:56 布油涨4%')

    def test_each_event_of_a_group_has_the_told_lines_nearest_to_itself(self):
        self.mailed(body='\n'.join([*(f'停火 谈判 {n}' for n in range(MAX_ALIKE)), '谈判 破裂']))
        for minutes, text in enumerate(('停火 谈判', '停火 谈判 破裂'), 1):
            self.news(text, at=NOW - minutes * MINUTE)
        client = llm()
        self.run_round(client)
        first, second = client.requests[0][1].split('\n2. ')
        self.assertEqual(['谈判 破裂' in part for part in (first, second.split('\n', 1)[1])], [False, True])

    def test_an_event_without_a_line_is_asked_about_again_and_then_shown_in_its_own_words(self):
        self.mailed()
        for minutes, text in enumerate(('停火 谈判', '油价 大涨', '停火 谈判 破裂', '央行 降息'), 1):
            self.news(text, at=NOW - minutes * MINUTE)
        client = llm(line('利率下调', 4), line('问过了', 1))
        client.generations['digest'].insert(0, {'match': '谈判', 'output': {'same': [], 'events': [line('会谈', 1), line('会谈告吹', 2)]}})
        self.run_round(client)
        self.assertEqual(sorted(re.findall(r'- (13:5\d \S+)', self.text())),
                         ['13:56 利率下调', '13:57 会谈告吹', '13:58 油价', '13:59 会谈'])
        self.assertEqual([purpose for purpose, _ in client.requests].count('digest'), 2)

    def test_what_is_new_in_events_named_as_the_same_is_never_held_back(self):
        self.mailed(body='停火 谈判')
        for minutes, text in enumerate(('停火 谈判', '停火 谈判 破裂'), 1):
            self.news(text, at=NOW - minutes * MINUTE)
        for n, (news, told_line) in enumerate((('已说过', 1), ('补充细节', 1), ('已说过', 99))):
            now = NOW + n * MINUTE
            self.run_round(llm(line('停火谈判继续', 1, told_line=told_line, news=news),
                               line('停火谈判破裂', 2, told_line=1, news='新进展'), same=[[1, 2]]), now)
            self.assertEqual(self.verdicts(now), ['新进展\t停火谈判破裂\t停火 谈判'], news)
            self.db.intel_alert.delete_many({'created_at': now})

    def test_a_new_event_is_none_only_by_a_told_line_the_model_read(self):
        self.mailed(body='停火 谈判')
        for minutes, text in enumerate(('停火 谈判', '停火 谈判 破裂'), 1):
            self.news(text, at=NOW - minutes * MINUTE)
        self.run_round(llm(line('停火谈判继续', 1, told_line=1, news='已说过'), line('停火谈判破裂', 2, told_line=99), same=[[1, 2]]))
        self.assertEqual(self.verdicts(NOW), ['新事件\t停火谈判破裂\t'])

    def test_a_joined_line_has_the_time_and_address_of_the_report_it_tells(self):
        self.mailed()
        insert_new(self.db, [XAuthor(username=f'account{n}', display_name=f'账号{n}', updated_at=NOW)
                             for n in (1, 2, 3)])
        for minutes, text in enumerate(('停火 谈判', '停火 谈判 破裂', '停火 谈判 结束'), 1):
            self.news(text, f'account{minutes}', at=NOW - minutes * MINUTE, url=f'https://x.example/{minutes}')
        with mock.patch.dict(PUBLISHER_OF, {f'account{n}': 'one publisher' for n in (1, 2, 3)}):
            self.run_round(llm(line('停火谈判继续', 1, news='已说过'), line('', 3, 2, news='新进展'), same=[[1, 2]]))
        self.assertIn('- 13:58 停火 谈判 破裂 · 账号2', self.text())
        self.assertEqual(re.findall(r'https://x.example/\d', self.mailbox.call_args.args[2]), ['https://x.example/2'])

    def test_lists_of_the_same_that_share_an_event_are_one(self):
        self.mailed()
        for minutes, text in enumerate(('停火 谈判', '停火 谈判 破裂', '停火 谈判 结束', '央行 降息'), 1):
            self.news(text, at=NOW - minutes * MINUTE)
        self.run_round(llm(*(line(f'第{n}条', n) for n in (1, 2, 3, 4)), same=[[1, 2, 9], [3, 2], [4, 9]]))
        self.assertEqual(re.findall(r'- (13:5\d \S+)', self.text()), ['13:59 第1条', '13:56 第4条'])

    def test_codes_with_a_hyphen_or_a_digit_are_read_from_a_told_line(self):
        block = block_of('伯克希尔回购，$TSM. 上涨 $BRK-B $X2 $SPY-7%')
        self.assertEqual((block.title.rstrip(), block.tickers), ('伯克希尔回购，. 上涨   -7%', ('TSM', 'BRK-B', 'X2', 'SPY')))

    def test_events_named_as_the_same_are_one_line_even_when_each_has_its_own(self):
        self.mailed()
        for minutes, text in enumerate(('停火 谈判', '停火 谈判 破裂', '央行 降息', '油价 大涨'), 1):
            self.news(text, at=NOW - minutes * MINUTE)
        self.run_round(llm(line('停火谈判破裂', 2), line('停火谈判', 1), line('降息', 3), line('布油涨4%', 4), same=[[1, 2], [4, 9]]))
        self.assertRegex(self.text(), r'3 个事件(?s:.*)- 13:58 停火谈判破裂 ·.*\n  · 13:59 停火谈判\n- 13:57 降息 ·.*\n- 13:56 布油涨4% ·')

    def test_a_told_line_counts_only_when_the_model_read_it(self):
        self.mailed(body='\n'.join([*(f'油价 大涨 {n}' for n in range(MAX_ALIKE)), '停火']))
        for minutes, (said, before) in enumerate((('油价', ''), ('停火', '停火')), 1):
            self.news(said, at=NOW - minutes * MINUTE)
            self.run_round(llm(line('布油涨4%', 1, told_line=MAX_ALIKE + 1, news='新进展')))
            mail = self.db.intel_alert.find_one_and_delete({'created_at': NOW})
            self.assertEqual(mail['verdicts'][0], f'新进展\t布油涨4%\t{before}')

    def test_only_what_the_model_calls_told_is_not_told_again(self):
        self.mailed(body='OPEC 增产\n油价 大涨')
        for n, (told_line, news, before, status) in enumerate((
                (0, '新事件', '', 'sent'), (99, '新事件', '', 'sent'), (-1, '新事件', '', 'sent'),
                (2, '新进展', '油价 大涨', 'sent'), (2, '新事件', '油价 大涨', 'sent'), (2, '已说过', '油价 大涨', 'failed'))):
            now = NOW + n * HOUR
            self.news(f'布油 {n}', at=now - MINUTE)
            self.run_round(llm(line(f'布油涨{n}%', 1, told_line=told_line, news=news)), now)
            mail = max(find(self.db, Alert, {}), key=lambda a: a.created_at)
            self.assertEqual((mail.status, mail.verdicts), (status, [f'{news}\t布油涨{n}%\t{before}']), told_line)
        self.assertEqual(mail.last_error, NOTHING)

    def points(self, *points: dict, oil=None, **fields) -> str:
        self.db.intel_alert.delete_many({'created_at': NOW})
        self.run_round(llm(line('空袭', 1, points=points, **fields), line('油价涨', 2, **(oil or {})), same=[[1, 2]] if oil else ()))
        return self.db.intel_alert.find_one({'created_at': NOW})['body'].removesuffix('\n油价涨')

    def test_the_reports_of_one_fact_are_one_point_with_the_time_of_the_first(self):
        self.mailed()
        story = self.news('早已知道', at=SINCE - MINUTE)
        for minutes, said in ((40, '开始空袭。'), (30, '还击。或影响油价。'), (20, '空袭开始。'), (10, '停火。')):
            self.news(said, f'a{minutes}', at=NOW - minutes * MINUTE, story_id=story)
        self.news('油价')
        struck, hit_back, ceased = point('开始空袭', '1-3', '1-1'), point('对方还击', '1-2'), point('停火', '1-4')
        for points, fields, body in (
                ([ceased, hit_back, struck], {}, '空袭\t13:20 开始空袭；13:30 对方还击；13:50 停火'),
                ([struck, point('谈判', '2-1', '9-9')], {}, '空袭\t13:20 开始空袭；13:30 还击；13:50 停火；13:55 谈判'),
                ([struck, hit_back, ceased], {'oil': {'text_zh': ''}}, '空袭\t13:20 开始空袭；13:30 对方还击；13:50 停火；13:55 油价涨'),
                ([struck, hit_back, ceased], {'oil': {'news': '补充细节', 'text_zh': '布油 90'}}, '空袭\t13:20 开始空袭；13:30 对方还击；13:50 停火；13:55 布油 90'),
                ([struck, hit_back, ceased], {'oil': {'news': '已说过'}}, '空袭\t13:20 开始空袭；13:30 对方还击；13:50 停火'),
                ([struck, point('没有编号', '9-9'), point(' ', '1-2', '1-4')], {}, '空袭\t13:20 开始空袭'),
                ([point('', '1-1', '1-3', '1-2'), ceased], {'news': '新进展'}, '空袭\t13:50 停火'),
                ([struck, point('停火', '1-2'), ceased], {}, '空袭\t13:20 开始空袭；13:30 停火'),
                ([point('两轮', *(f'1-{n}' for n in range(1, 5)))], {}, '空袭\t13:20 两轮'),
                ([point('空袭。', *(f'1-{n}' for n in range(1, 5)))], {'text_zh': '共三轮'}, '空袭\t共三轮'),
                ([struck, ceased], {'news': '补充细节'}, '空袭\t13:20 开始空袭；13:30 还击；13:50 停火')):
            self.assertEqual(self.points(*points, **fields), body)

    def test_an_event_of_one_report_is_no_point_under_its_own_headline(self):
        self.mailed(body='停火 谈判')
        for minutes, text in enumerate(('停火 谈判', '停火 谈判 破裂'), 1):
            self.news(text, at=NOW - minutes * MINUTE)
        for news, body in (('已说过', '谈判破裂'), ('新事件', '谈判继续\t13:58 谈判破裂')):
            self.run_round(llm(line('谈判继续', 1, news=news, told_line=1), line('谈判破裂', 2, news='新进展', told_line=1), same=[[2, 1]]))
            self.assertEqual(self.db.intel_alert.find_one_and_delete({'created_at': NOW})['body'], body)

    def test_every_line_of_events_named_as_the_same_is_told(self):
        self.mailed()
        story = self.news('收益率升', at=NOW - 20 * MINUTE)
        self.news('美债跌', at=NOW - 10 * MINUTE, story_id=story)
        for minutes, said in enumerate(('美股跌', '油价涨'), 1):
            self.news(said, 'a', 'b', 'c', at=NOW - minutes * MINUTE)
        bonds = line('收益率升至5.2%', 3, text_zh='三年最高', points=[point('', '3-1', '3-2')])
        stocks, oil = (line(said, n, points=[point('', *(f'{n}-{m}' for m in (1, 2, 3)))]) for n, said in enumerate(('美股收跌', '油价大涨'), 1))
        detail, told = bonds | {'news': '补充细节'}, [x | {'news': '已说过'} for x in (oil, stocks)]
        for lines, body, verdict in (((stocks, oil, bonds), '美股收跌\t13:40 收益率升至5.2%；13:40 三年最高；13:58 油价大涨', '新事件\t美股收跌\t'),
                                     ((told[0], detail, stocks), '美股收跌\t13:40 三年最高', '新事件\t美股收跌\t'),
                                     ((*told, detail), '', '补充细节\t收益率升至5.2%\t')):
            self.run_round(llm(*lines, same=[[1, 2, 3]]))
            mail = self.db.intel_alert.find_one_and_delete({'created_at': NOW})
            self.assertEqual((mail['body'], mail['verdicts']), (body, [verdict]))

    def test_the_model_reads_every_report_of_a_big_event(self):
        story = self.news('第0条' + '长' * 200)
        for n in range(1, 60):
            self.news(f'第{n}条' + '长' * 200, at=NOW - 5 * MINUTE + n * timedelta(seconds=1), story_id=story)
        client = llm()
        self.run_round(client)
        self.assertEqual(re.findall(r'^   (1-\d+) 13:5\d 第(\d+)条', client.requests[0][1], re.M), [(f'1-{n + 1}', str(n)) for n in range(60)])

    def test_what_the_model_judged_is_kept_with_the_mail(self):
        self.mailed(body='停火 $XOM\t双方会面')
        for n, said in enumerate(('破裂', '降息', '地震')):
            self.news(said, at=NOW - n * MINUTE)
        self.run_round(llm(line('停火破裂', 1, told_line=1, news='新进展'), line('央行降息', 2)))
        self.assertEqual(max(find(self.db, Alert, {}), key=lambda a: a.created_at).verdicts,
                         ['新进展\t停火破裂\t停火 $XOM', '新事件\t央行降息\t', '\t地震\t'])

    def test_the_end_of_the_time_of_a_task_is_no_missing_comparison(self):
        self.mailed(body='停火')
        self.news('降息')
        self.embedder.fail = SoftTimeLimitExceeded()
        with self.assertRaises(SoftTimeLimitExceeded):
            self.run_round()
        self.assertEqual(self.mailbox.call_count, 0)

    def test_the_codes_most_reports_name_are_shown_first(self):
        story = self.news('芯片股跌', tickers=[f'A{letter}' for letter in 'ABCDEFGHIJKLM'])
        self.news('英伟达领跌', 'b', at=NOW - 4 * MINUTE, story_id=story, tickers=['ZS', 'NVDA'])
        self.news('英伟达跌', 'c', at=NOW - 3 * MINUTE, story_id=story, tickers=['NVDA'])
        client = llm(line('英伟达领跌', 1, tickers=['NVDA', 'AM']))
        self.run_round(client)
        self.assertIn('1. 3 家 $NVDA ', client.requests[0][1])
        self.assertIn('$NVDA $AM', self.text())

    def test_a_brief_does_not_hide_the_news_of_its_hour(self):
        self.mailed(NOW - 3 * HOUR)
        self.mailed(NOW - 90 * MINUTE, AlertKind.BRIEF, 'premarket:2026-12-09')
        self.news('驱逐舰被击中', at=NOW - 2 * HOUR)
        self.assertEqual(self.read()[1], ['1. 1 家：12:00 驱逐舰被击中'])
        self.assertIn('11:00–14:00', self.text())

    def test_after_the_night_a_time_of_yesterday_has_its_date(self):
        now = datetime(2026, 12, 9, 11)
        self.mailed(now - 12 * HOUR)
        self.news('降息', at=now - 11 * HOUR)
        self.run_round(now=now)
        self.assertIn('12月8日 周二 18:00 至今天 06:00（美东时间）', self.text())
        self.assertIn('- 12-08 19:00 布油涨4%', self.text())

    def test_an_event_is_compared_with_the_nearest_lines_of_the_day_and_of_the_week_before(self):
        self.mailed(body='\n'.join(f'油价 {n}' for n in range(MAX_ALIKE + 1)))
        self.told_in_a_report(Section(HOT_EVENTS, (Block('央行 降息'),)), at=NOW - 71 * HOUR)
        for hours, said in ((26, '央行 降息 五十点'), (160, '央行 降息 预期'), (170, '央行 降息 太早'), *((n, f'停电 {n}') for n in range(30, 33))):
            self.mailed(NOW - hours * HOUR, ref=said, body=said)
        self.mailed(NOW - 30 * HOUR, ref='failed', body='央行 降息 没有发出', status='failed', mailed_to=[], channels=[])
        self.news('央行 降息')
        told = [line.split(' ', 1)[1] for line in self.read()[0].splitlines()]
        self.assertEqual((len(told), sorted(told[MAX_ALIKE:])),
                         (MAX_ALIKE + MAX_OLDER, ['12-02 22:00 央行 降息 预期', '12-06 15:00 央行 降息', '12-08 12:00 央行 降息 五十点']))
        self.assertEqual({line[:8] for line in told[:MAX_ALIKE]}, {'13:00 油价'})

    def test_the_hot_spots_count_from_the_last_hourly_mail(self):
        add_lists(self.db, _1='news', _2='traders')
        self.mailed()
        self.news('降息', list_ids=['1'])
        for author, minutes in (('a', 5), ('b', 5), ('c', 90)):
            self.news('订单', author, at=NOW - minutes * MINUTE, list_ids=['2'], tickers=['NVDA'])
        self.run_round()
        self.assertIn('3 人 NVDA $NVDA · 本时段 2 人', self.text())

    def test_the_model_knows_what_was_mailed_within_a_week(self):
        self.mailed()
        for n, at in enumerate((NOW - 168 * HOUR + MINUTE, NOW - 168 * HOUR - MINUTE, NOW - 3 * HOUR)):
            failed = {'status': 'failed', 'mailed_to': []} if n == 2 else {}
            self.mailed(at, AlertKind.BREAKING, f'st_{n}', body=f'突发{n}', **failed)
            self.mailed(at, AlertKind.DIGEST, f'd{n}', body=f'速递{n}', **failed)
            day = f'2026-12-0{3 - n}'
            self.told_in_a_report(Section(HOT_EVENTS, (Block(f'日报{n}'),)), at=at, day=day, **failed)
        self.news('降息')
        told = self.read()[0]
        self.assertEqual([part for part in ('突发', '速递', '日报') for n in range(3) if f'{part}{n}' in told and n], [])
        self.assertEqual([part in told for part in ('突发0', '速递0', '日报0')], [True] * 3)

    def test_the_views_since_the_last_mail_of_any_kind_stand_before_the_summary(self):
        add_lists(self.db, _1='news', _2='traders')
        self.mailed(NOW - 4 * HOUR, ref='a', views={'traders': ['金价 看空']})
        self.mailed(NOW - 2 * HOUR, AlertKind.BRIEF, 'premarket:2026-12-09', views={'traders': ['英伟达 看多']})
        self.mailed(NOW - 30 * MINUTE, ref='b', status='failed', channels=[], mailed_to=[], views={'traders': ['没发出']})
        for minutes, author, lists in ((125, 'early', '2'), (115, 'trader', '2'), (5, 'wire', '1')):
            self.news('NVDA 突破', author, at=NOW - minutes * MINUTE, list_ids=[lists])
        client = llm()
        client.generations['views'] = [{'output': {'left_out': [], 'subjects': [{'subject_zh': '英伟达', 'ticker': '', 'note_zh': '', 'views': [
            {'posts': [1], 'stance': 'bullish', 'text_zh': '站上 180', 'points_zh': []}]}]}}]
        self.assertEqual(self.run_round(client).skipped, [])
        self.assertEqual([prompt for purpose, prompt in client.requests if purpose == 'views'],
                         ['已经发过的：英伟达 看多；金价 看空\n1. 12:05 X 用户：text'])
        self.assertEqual(re.findall('【(.*?)】', self.text()), ['其他新闻 1', '交易员看法', '今日总结'])
        self.assertEqual(get(self.db, Alert, created_at=NOW).views,
                         {'traders': ['英伟达 看多（X 用户）站上 180'], 'macro': [], 'influencers': []})

    def test_views_alone_wait_for_the_next_mail_with_news(self):
        add_lists(self.db, _2='traders')
        self.news('NVDA 突破', list_ids=['2'])
        client = llm()
        self.assertEqual((self.run_round(client).saved, client.requests), (0, []))

    def test_a_digest_goes_out_without_the_summary_of_the_day(self):
        self.mailed()
        self.news('降息')
        self.assertEqual(self.run_round(llm(summary={})).skipped, [f'{NO_SUMMARY_NOTE}: failed: fixture does not fit schema: 1 errors'])
        self.assertIn('【其他新闻 1】', self.text())
        self.assertNotIn('今日总结', self.text())

    def test_the_first_digest_ever_covers_three_days(self):
        self.news('降息')
        self.assertEqual(self.run_round().saved, 1)
        self.assertIn('12月6日 周日 14:00 至今天 14:00', self.text())
