from __future__ import annotations

import os
import unittest
from datetime import datetime, timedelta
from unittest import mock

from intel.config import DEFAULTS
from intel.contracts import Annotation, Item, Story
from intel.deliver.breaking_mail import EmailSender
from intel.deliver.brief_mail import run_brief
from intel.deliver.render import Section
from intel.deliver.summary import MAX_TOPICS, NO_SUMMARY_NOTE, STORY_CHARS, day_summary
from intel.process.breaking import run_breaking_round
from intel.scoring.daily import mark_scored
from intel.store import insert_new, save_items

from _fake_llm import FakeLLM
from _intel_testdb import IntelDbTestCase

MIDNIGHT = datetime(2026, 12, 9, 5)
NOW = datetime(2026, 12, 9, 22, 30)
SUMMARY = {'topics': [{'topic_zh': '宏观', 'text_zh': '美联储紧急降息50基点。'},
                      {'topic_zh': '芯片', 'text_zh': '英伟达下跌。'}]}
CONFIRMED = {'new_event': True, 'market_relevant': True, 'title_zh': '紧急降息', 'what_zh': '降息50基点。',
             'why_zh': '影响全市场。', 'duplicate_of': None}
BRIEF = {'top': [{'headline_zh': '核电升温', 'effect_zh': '利好电力股'}], 'entries': []}
KINDS = {'x': 'tweet', 'rss': 'news', 'yt': 'video'}


def llm(summary=SUMMARY, **kwargs) -> FakeLLM:
    answers = {'day_summary': summary, 'breaking_confirm': CONFIRMED, 'brief': BRIEF}
    return FakeLLM({'generate': {purpose: [{'match': '', 'output': answer}] for purpose, answer in answers.items()}},
                   **kwargs)


class NewsTestCase(IntelDbTestCase):
    def setUp(self):
        super().setUp()
        self.count = 0

    def news(self, said: str, *authors: str, at=NOW - timedelta(minutes=5), kind='x', title='', ann=None, **fields):
        story_id = f'st_{self.count:0>12}'
        fields = {'story_id': story_id, **fields}
        for author in authors or ['who']:
            self.count += 1
            annotation = Annotation.model_validate({
                'lang': 'en', 'market_relevant': True, 'event_type': 'other', 'stance': 'neutral', 'is_fact': True,
                'breaking_candidate': False, 'summary_zh': said, 'model': 'fake', 'annotated_at': at, **(ann or {})})
            save_items(self.db, [Item(item_id=f'{kind}:{self.count}', kind=KINDS[kind], source_key=f'{kind}:feed',
                                      author=author, published_at=at, fetched_at=at, clustered_at=at, text='text',
                                      ann=annotation, **fields)])
        insert_new(self.db, [Story(story_id=story_id, first_seen=at, last_seen=at, item_count=len(authors) or 1,
                                   author_count=len(authors) or 1, source_kinds=['x_account'], title_zh=title)])
        return story_id


class CollectTest(NewsTestCase):
    def told(self, now=NOW) -> str:
        client = llm()
        day_summary(self.db, client, now)
        return client.requests[0][1] if client.requests else ''

    def test_the_model_reads_the_factual_news_since_midnight_in_new_york(self):
        self.news('刚过零点', at=MIDNIGHT)
        self.news('正好发信', kind='rss', at=NOW)
        second = timedelta(seconds=1)
        for left_out, fields in (('昨天', {'at': MIDNIGHT - second}), ('之后', {'at': NOW + second}),
                                 ('观点', {'ann': {'is_fact': False}}), ('无关', {'ann': {'market_relevant': False}}),
                                 ('转发', {'retweeted_id': 'x:1'}), ('视频', {'kind': 'yt'})):
            self.news(left_out, **fields)
        self.assertEqual(self.told().splitlines(), ['1 位作者：17:30 正好发信', '1 位作者：00:00 刚过零点'])

    def test_in_summer_the_day_begins_an_hour_earlier_in_utc(self):
        for said, at in (('昨天', datetime(2026, 7, 9, 3, 59)), ('今天', datetime(2026, 7, 9, 4))):
            self.news(said, at=at)
        self.assertEqual(self.told(datetime(2026, 7, 9, 20)), '1 位作者：00:00 今天')

    def test_a_story_is_one_line_and_the_most_reported_comes_first(self):
        self.news('单条')
        self.news('原油涨4%', 'a', 'b', 'a')
        for said in ('快讯', '公告'):
            self.news(said, story_id=None)
        most, *others = self.told().splitlines()
        self.assertEqual(most, '2 位作者：' + '；'.join(['17:25 原油涨4%'] * 3))
        self.assertEqual(others, [f'1 位作者：17:25 {said}' for said in ('单条', '快讯', '公告')])

    def test_what_happened_after_the_alert_is_told_with_its_time(self):
        closed = '霍尔木兹海峡遭封锁，布油涨4%'
        story = self.news(closed, at=NOW - timedelta(hours=6), title=closed)
        self.news('布油涨幅扩大至11%\n报103美元', 'b', at=NOW - timedelta(minutes=40), story_id=story)
        self.news('霍尔木兹海峡恢复通航，布油回吐全部涨幅', 'c', at=NOW - timedelta(minutes=10), story_id=story)
        self.assertEqual(self.told(), '3 位作者：17:20 霍尔木兹海峡恢复通航，布油回吐全部涨幅；'
                                      f'16:50 布油涨幅扩大至11% 报103美元；11:30 {closed}')

    def test_a_very_long_day_drops_its_least_reported_news(self):
        for authors in 'a', 'abc', 'ab':
            self.news('降息', *authors)
        whole = self.told().splitlines()
        with mock.patch('intel.llm.ask.PROMPT_CHARS', len('\n'.join(whole)) - 1):
            self.assertEqual(self.told().splitlines(), whole[:2])


    def test_an_endless_story_leaves_room_for_the_others(self):
        endless = self.news('长' * 280, *map(str, range(300)))
        self.news('最新进展', 'last', at=NOW, story_id=endless)
        self.news('降息', 'a', 'b')
        most, other = self.told().splitlines()
        self.assertIn('301 位作者：17:30 最新进展；', most)
        self.assertEqual((len(most), other), (STORY_CHARS, '2 位作者：17:25 降息；17:25 降息'))

    def test_a_cut_day_is_logged(self):
        self.news('降息', 'a', 'b')
        self.news('加息')
        with mock.patch('intel.llm.ask.PROMPT_CHARS', 30), self.assertLogs('intel.llm.ask', 'WARNING') as logged:
            self.told()
        self.assertIn('day_summary: only the first 30 of', logged.output[0])


class SectionTest(NewsTestCase):
    def test_the_section_names_the_time_it_covers(self):
        self.news('降息')
        self.assertEqual(day_summary(self.db, llm(), NOW), Section(
            '今日总结', note='12月9日 00:00–17:30（美东时间）', boxed=True,
            rows=(('宏观', '美联储紧急降息50基点。'), ('芯片', '英伟达下跌。'))))

    def test_the_answer_is_cut_to_a_readable_size(self):
        self.news('降息')
        topics = [{'topic_zh': ' ', 'text_zh': 'x'}, {'topic_zh': 'x', 'text_zh': ' '},
                  *[{'topic_zh': '长' * 90, 'text_zh': '长' * 900}] * 20]
        rows = day_summary(self.db, llm({'topics': topics}), NOW).rows
        self.assertEqual(len(rows), MAX_TOPICS)
        self.assertLess(max(len(topic) + len(text) for topic, text in rows), 320)

    def test_without_news_or_without_an_answer_there_is_no_section(self):
        client = llm()
        self.assertIsNone(day_summary(self.db, client, NOW))
        self.assertEqual(client.requests, [])
        self.news('降息')
        broken = mock.Mock(generate=mock.Mock(side_effect=RuntimeError('sdk bug')))
        for client in (llm(available=False), llm(refuse=['day_summary']), llm({'topics': []}), broken):
            self.assertIsNone(day_summary(self.db, client, NOW))


@mock.patch.dict(os.environ, {'INTEL_MAIL_RECEIVERS': 'me@example.com'})
class MailTest(NewsTestCase):
    def breaking(self, client) -> list[str]:
        for said in ('降息', '停牌'):
            self.news(said, ann={'breaking_candidate': True})
        mailbox = mock.Mock(return_value=True)
        run_breaking_round(self.db, DEFAULTS, client, [EmailSender(self.db, client, mailbox)], now=NOW)
        return [call.args[1] for call in mailbox.call_args_list]

    def test_the_breaking_mails_of_a_round_share_one_summary_below_their_news(self):
        client = llm()
        texts = self.breaking(client)
        self.assertEqual([p for p, _ in client.requests].count('day_summary'), 1)
        for text in texts:
            self.assertLess(text.index('【来源】'), text.index('【今日总结】12月9日 00:00–17:30（美东时间）'))
            self.assertIn('- 宏观：美联储紧急降息50基点。', text)
        self.assertEqual(len(texts), 2)

    def test_a_breaking_mail_is_sent_without_a_summary_when_the_model_fails(self):
        client = llm(refuse=['day_summary'])
        texts = self.breaking(client)
        self.assertEqual((len(texts), [t for t in texts if '今日总结' in t]), (2, []))
        self.assertEqual([p for p, _ in client.requests].count('day_summary'), 1)

    def test_a_breaking_mail_is_sent_without_a_summary_when_the_news_cannot_be_read(self):
        with mock.patch('intel.deliver.summary.find', side_effect=ValueError('bad item')):
            self.assertEqual(len(self.breaking(llm())), 2)

    def brief(self, kind: str, client, now=NOW) -> str:
        self.news('降息50基点', 'a', 'b', 'c', title='紧急降息', at=now - timedelta(minutes=5))
        mark_scored(self.db, '20261209')
        mailbox = mock.Mock(return_value=True)
        self.skipped = run_brief(kind, self.db, DEFAULTS, client, mailbox, now).skipped
        return mailbox.call_args.args[1]

    def test_the_close_report_opens_with_the_summary_instead_of_its_first_lines(self):
        text = self.brief('close', llm())
        self.assertEqual(text.splitlines()[3], '【今日总结】12月9日 00:00–17:30（美东时间）')
        self.assertNotIn('先看这', text)
        self.assertIn('热门事件', text)

    def test_the_close_report_keeps_its_first_lines_without_a_summary(self):
        self.assertEqual(self.brief('close', llm(refuse=['day_summary'])).splitlines()[3], '【先看这 1 条】')
        self.assertEqual(self.skipped, [NO_SUMMARY_NOTE])

    def test_the_premarket_brief_has_no_summary(self):
        client = llm()
        self.brief('premarket', client, datetime(2026, 12, 10, 13, 30))
        self.assertNotIn('day_summary', [p for p, _ in client.requests])
        self.assertEqual(self.skipped, [])


if __name__ == '__main__':
    unittest.main()
