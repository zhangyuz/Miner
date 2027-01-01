from __future__ import annotations

import os
import unittest
from datetime import datetime, timedelta
from unittest import mock

from intel.config import DEFAULTS
from intel.contracts import Annotation, Item, RoundResult, Story
from intel.deliver.brief_mail import run_brief
from intel.deliver.render import Block, Section
from intel.deliver.summary import MAX_POINTS, MAX_TOPICS, NO_SUMMARY_NOTE, POINT_CHARS, STORY_CHARS, day_summary
from intel.scoring.daily import mark_scored
from intel.store import insert_new, save_items

from _fake_llm import FakeLLM
from _intel_testdb import IntelDbTestCase
from _mail_kit import add_lists

MIDNIGHT = datetime(2026, 12, 9, 5)
NOW, LAST_TRY = datetime(2026, 12, 9, 22, 30), datetime(2026, 12, 10, 0, 0)
SUMMARY = {'topics': [{'topic_zh': '宏观', 'points_zh': ['美联储紧急降息50基点', '十年期美债跌至4%']},
                      {'topic_zh': '芯片', 'points_zh': ['英伟达下跌']}]}
BRIEF = {'top': [{'headline_zh': '核电升温', 'effect_zh': '利好电力股', 'news': '新事件'}], 'entries': []}
KINDS = {'x': 'tweet', 'rss': 'news', 'yt': 'video'}


def llm(summary=SUMMARY, **kwargs) -> FakeLLM:
    answers = {'day_summary': summary, 'brief': BRIEF}
    return FakeLLM({'generate': {purpose: [{'match': '', 'output': answer}] for purpose, answer in answers.items()}},
                   **kwargs)


class NewsTestCase(IntelDbTestCase):
    def setUp(self):
        super().setUp()
        self.count = 0

    def news(self, said: str, *authors: str, at=NOW - timedelta(minutes=5), kind='x', title='', ann=None, **fields):
        story_id = f'st_{self.count:0>12}'
        fields = {'story_id': story_id, 'fetched_at': at, 'clustered_at': at, **fields}
        for author in authors or ['who']:
            self.count += 1
            annotation = Annotation.model_validate({
                'lang': 'en', 'market_relevant': True, 'event_type': 'other', 'stance': 'neutral', 'is_fact': True,
                'breaking_candidate': False, 'summary_zh': said, 'model': 'fake', 'annotated_at': at, **(ann or {})})
            save_items(self.db, [Item(item_id=f'{kind}:{self.count}', kind=KINDS[kind], source_key=f'{kind}:feed',
                                      author=author, published_at=at, text='text', ann=annotation, **fields)])
        insert_new(self.db, [Story(story_id=story_id, first_seen=at, last_seen=at, item_count=len(authors) or 1,
                                   author_count=len(authors) or 1, source_kinds=['x_account'], title_zh=title)])
        return fields['story_id']


class CollectTest(NewsTestCase):
    def told(self, now=NOW) -> str:
        client = llm()
        day_summary(self.db, client, now, RoundResult())
        return client.requests[0][1] if client.requests else ''

    def test_the_model_reads_the_factual_news_since_midnight_in_new_york(self):
        self.news('刚过零点', at=MIDNIGHT)
        self.news('正好发信', kind='rss', at=NOW)
        second = timedelta(seconds=1)
        add_lists(self.db, _2='macro')
        for left_out, fields in (('看法列表', {'list_ids': ['2']}), ('昨天', {'at': MIDNIGHT - second}), ('之后', {'at': NOW + second}),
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
        self.assertEqual(day_summary(self.db, llm(), NOW, RoundResult()), Section(
            '今日总结', (Block('宏观', points=('美联储紧急降息50基点', '十年期美债跌至4%')),
                     Block('芯片', points=('英伟达下跌',))),
            '12月9日 00:00–17:30（美东时间）', boxed=True))

    def test_the_answer_is_cut_to_a_readable_size(self):
        self.news('降息')
        topics = [{'topic_zh': ' ', 'points_zh': ['x']}, {'topic_zh': 'x', 'points_zh': [' ']},
                  *[{'topic_zh': '长' * 90, 'points_zh': [' ', *['长' * 900] * 9]}] * 20]
        blocks = day_summary(self.db, llm({'topics': topics}), NOW, RoundResult()).blocks
        self.assertEqual([len(b.points) for b in blocks], [MAX_POINTS] * MAX_TOPICS)
        self.assertEqual({(len(b.title), *map(len, b.points)) for b in blocks}, {(12, *[POINT_CHARS] * MAX_POINTS)})

    def test_facts_joined_by_a_semicolon_become_points_of_their_own(self):
        self.news('降息')
        joined = {'topic_zh': '地缘', 'points_zh': ['停火；换俘。', '总统称“结束了。不再打”']}
        self.assertEqual(day_summary(self.db, llm({'topics': [joined]}), NOW, RoundResult()).blocks,
                         (Block('地缘', points=('停火', '换俘', '总统称“结束了。不再打”')),))

    def test_without_news_or_without_an_answer_there_is_no_section(self):
        client = llm()
        self.assertIsNone(day_summary(self.db, client, NOW, RoundResult()))
        self.assertEqual(client.requests, [])
        self.news('降息')
        broken = mock.Mock(generate=mock.Mock(side_effect=RuntimeError('sdk bug')))
        for client in (llm(available=False), llm(refuse=['day_summary']), llm({'topics': []}), broken):
            self.assertIsNone(day_summary(self.db, client, NOW, RoundResult()))


@mock.patch.dict(os.environ, {'INTEL_MAIL_RECEIVERS': 'me@example.com'})
class MailTest(NewsTestCase):
    def brief(self, kind: str, client, now=NOW) -> str:
        self.news('降息50基点', 'a', 'b', 'c', title='紧急降息', at=now - timedelta(minutes=5))
        mark_scored(self.db, '20261209')
        mailbox = mock.Mock(return_value=True)
        self.skipped = run_brief(kind, self.db, DEFAULTS, client, mailbox, now).skipped
        return mailbox.call_args.args[1] if mailbox.called else ''

    def test_a_report_that_waits_for_one_part_does_not_ask_for_the_next(self):
        for missing, asked in (('day_summary', ['day_summary']), ('brief', ['day_summary', 'brief'])):
            client = llm(refuse=[missing])
            self.assertEqual((self.brief('close', client), self.skipped), ('', []))
            self.assertEqual([purpose for purpose, _ in client.requests], asked)

    def test_the_close_report_opens_with_the_summary_instead_of_its_first_lines(self):
        text = self.brief('close', llm())
        self.assertEqual(text.splitlines()[3], '【今日总结】12月9日 00:00–17:30（美东时间）')
        self.assertNotIn('先看这', text)
        self.assertIn('热门事件', text)

    def test_the_close_report_keeps_its_first_lines_without_a_summary(self):
        text = self.brief('close', llm(refuse=['day_summary']), LAST_TRY)
        self.assertEqual(text.splitlines()[3], '【先看这 1 条】')
        self.assertEqual(self.skipped, [f'{NO_SUMMARY_NOTE}: refused: fake refusal'])

    def test_the_close_report_is_sent_when_the_news_of_the_day_cannot_be_read(self):
        with mock.patch('intel.deliver.summary.find', side_effect=ValueError('bad item')):
            self.assertIn('热门事件', self.brief('close', llm(), LAST_TRY))

    def test_the_premarket_brief_has_no_summary(self):
        client = llm()
        self.brief('premarket', client, datetime(2026, 12, 10, 13, 30))
        self.assertNotIn('day_summary', [p for p, _ in client.requests])
        self.assertEqual(self.skipped, [])


if __name__ == '__main__':
    unittest.main()
