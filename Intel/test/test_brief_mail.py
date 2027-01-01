from __future__ import annotations

import re
import unittest
from collections.abc import Sequence
from dataclasses import replace
from datetime import date, datetime, timedelta
from unittest import mock

from intel.config import DEFAULTS
from intel.contracts import Alert, AlertKind, AlertUpdate, Brief, RoundResult, XAuthor, YoutubeVideo
from intel.deliver.brief import collect, told_before
from intel.deliver.brief_mail import NARRATIVE_NOTE, OUTSIDE_WINDOW_NOTE, run_brief, window_start
from intel.deliver.mailing import CLAIM_EXPIRES, NO_RECEIVERS_NOTE, SEND_FAILED
from intel.deliver.narrative import MAX_TOP, TOLD_CHARS, retell
from intel.deliver.render import Block, Link, Section
from intel.deliver.told import line_of
from intel.llm.ask import PROMPT_CHARS
from intel.scoring.daily import mark_scored
from intel.store import find, get, insert_new, save_items

from _fake_llm import FakeLLM
from _intel_testdb import IntelDbTestCase
from _mail_kit import ME, OPEN, OTHER, Mailbox, T, add_lists, annotation, item, mailed, receivers, story

CLOSE, LAST_TRY = datetime(2026, 12, 9, 22, 30), datetime(2026, 12, 10, 0, 0)
HOUR = timedelta(hours=1)


def entry(number: int, headline: str, line: str = 'x', news: str = '新事件', tickers: Sequence[str] = ()) -> dict:
    return {'number': number, 'headline_zh': headline, 'line_zh': line, 'news': news, 'tickers': tickers}


def top_line(headline: str, effect: str = 'x', news: str = '新事件') -> dict:
    return {'headline_zh': headline, 'effect_zh': effect, 'news': news}


def brief_llm(**kwargs) -> FakeLLM:
    told = {'top': [top_line('核电升温', '利好电力股')],
            'entries': [entry(1, '短标题', '为何重要')]}
    return FakeLLM({'generate': {'brief': [{'match': '', 'output': told}]}}, **kwargs)


class CollectTest(IntelDbTestCase):
    def setUp(self):
        super().setUp()
        insert_new(self.db, [XAuthor(username=who, display_name=who.title(), updated_at=T)
                             for who in ('alice', 'carol', 'erin', 'eve', 'dan')])

    def sections(self, start=OPEN, end=CLOSE) -> dict[str, tuple[Block, ...]]:
        return {s.heading: s.blocks for s in collect(self.db, DEFAULTS, told_before(self.db, start, end), start, end)}

    def titles(self, heading: str, start=OPEN, end=CLOSE) -> list[str]:
        told = told_before(self.db, start, end)
        sections, _ = retell('h', collect(self.db, DEFAULTS, told, start, end), told.headlines, brief_llm(available=False))
        return [b.title for s in sections if s.heading == heading for b in s.blocks]

    def test_the_events_of_the_window_by_their_heat_with_one_post_per_author(self):
        save_items(self.db, [
            item('x:1', 'a', 'alice', summary='甲摘要', url='https://x.com/alice/status/1'),
            item('x:2', 'a', 'alice', T + timedelta(minutes=1), summary='同作者'),
            item('x:3', 'a', 'bob', T + timedelta(minutes=2), retweeted_id='x:1'),
            item('x:4', 'a', 'carol', T + timedelta(minutes=3), url='javascript:alert(1)', text='carol text'),
            item('x:5', 'a', 'erin', T + timedelta(minutes=4), summary='第三人的说法'),
            item('x:30', 'a', 'gil', T + timedelta(minutes=5), summary='甲摘要'),
            item('x:70', 'b', 'eve', T - timedelta(minutes=1), text='never annotated'),
            item('x:6', 'b', 'dan', summary='美联储降息', url='https://x.com/dan/status/6'),
            item('rss:7', 'b', '', T + timedelta(minutes=1), summary='黄金大涨'),
            *(item(f'x:7{n}', 'b', 'dan', T + timedelta(minutes=n), summary='美联储降息') for n in range(1, 5)),
            item('x:8', 'c', 'gus', summary='只有一家'), item('x:80', 'c', 'gus', summary='还是这一家'),
            *(item(f'x:9{n}', 'd', f'old{n}', T - timedelta(days=1), summary='昨天报过') for n in range(5)),
            item('x:99', 'd', 'old0', T, summary='余波'),
            *(item(f'x:5{n}', 'e', f'late{n}', T - timedelta(days=9), summary='补抓的旧文', fetched_at=T, clustered_at=T)
              for n in range(9)),
            *(item(f'x:6{n}', 'f', f'far{n}', T + n * timedelta(hours=2), summary='两小时一家') for n in range(3))])
        first, second, third = self.sections()['热门事件']
        self.assertEqual([(b.title, b.meta) for b in (first, second, third)],
                         [('甲摘要', '4 家报道 · 首发 10:00'), ('美联储降息', '3 家报道 · 首发 09:59'),
                          ('两小时一家', '3 家报道 · 首发 10:00')])
        self.assertEqual(first.sources, (Link('Alice', 'https://x.com/alice/status/1'), Link('Carol'), Link('Erin')))
        self.assertEqual(first.points, ('同作者', 'carol text', '第三人的说法'))
        self.assertEqual([s.name for s in second.sources], ['Eve', 'Dan', 'feed'])
        self.assertEqual(second.points, ('never annotated', '黄金大涨'))
        self.assertEqual(self.titles('热门事件', start=OPEN - timedelta(hours=1), end=OPEN), [])

    def test_a_story_is_told_once_however_many_say_it(self):
        save_items(self.db, [item(f'x:{n}', 'a', f'who{n}', T + timedelta(minutes=n), summary=text) for n, text in enumerate([
            '特朗普宣布不会签署芯片出口法案，称其严重损害美中关系。', '特朗普表示不会签署芯片出口法案，因为损害美中关系。',
            '中方回应：将采取坚决反制措施。', '中方称将采取坚决的反制措施作为回应。'])])
        block, = self.sections()['热门事件']
        self.assertEqual(block.points, ('中方回应：将采取坚决反制措施。',))

    def test_a_story_names_the_tickers_that_a_quarter_of_its_authors_name(self):
        save_items(self.db, [item(f'x:{n}', 'a', f'who{n % 8}', T + timedelta(minutes=n), tickers=tickers)
                             for n, tickers in enumerate([['SMCI', 'NVDA']] * 2 + [['NVDA']] * 5 + [[], ['ABNB'], ['ABNB']])])
        block, = self.sections()['热门事件']
        self.assertEqual(block.tickers, ('NVDA', 'ABNB', 'SMCI'))
        self.db.intel_item.update_one({'item_id': 'x:9'}, {'$set': {'tickers': []}})
        self.assertEqual(self.sections()['热门事件'][0].tickers, ('NVDA', 'SMCI'))

    def test_a_post_that_got_its_story_after_the_brief_is_in_the_next_one(self):
        save_items(self.db, [item(f'x:{n}', 'a', f'who{n}', CLOSE - timedelta(minutes=5), summary='事件',
                                  clustered_at=CLOSE + timedelta(minutes=1)) for n in range(2)])
        later = {'start': CLOSE, 'end': CLOSE + timedelta(hours=15)}
        self.assertEqual([self.titles('热门事件', **window) for window in ({}, later)], [[], ['事件']])

    def hot(self, *titles: str) -> None:
        save_items(self.db, [item(f'x:{n}{who}', str(n), f'who{who}', summary=title, tickers=title.split('$')[1:])
                             for n, title in enumerate(titles, 1) for who in range(3)])

    def test_an_event_that_was_mailed_is_no_top_story(self):
        told = {'body': '芯片言论：19:27 特朗普称几乎所有芯片都产自台湾，台湾外交部批评。\n比特币升破4.9万美元 $MSTR：创新高'}
        self.hot('特朗普称几乎所有芯片产自台湾', '布伦特原油收于90美元', '比特币升破4.9万美元')
        for name, at, kind, fields, listed in (
                ('since the last report', T - HOUR, AlertKind.DIGEST, {}, 1),
                ('the day before', OPEN - 40 * HOUR, AlertKind.DIGEST, {}, 1),
                ('as breaking news', T, AlertKind.BREAKING, {}, 1), ('in a health mail', T, AlertKind.HEALTH, {}, 3),
                ('too long ago', OPEN - 49 * HOUR, AlertKind.DIGEST, {}, 3),
                ('only logged, as nobody gets mails', T - HOUR, AlertKind.DIGEST, {'mailed_to': [], 'channels': ['log']}, 1),
                ('never sent', T, AlertKind.DIGEST, {'mailed_to': [], 'status': 'failed'}, 3)):
            with self.subTest(name):
                self.db.intel_alert.delete_many({})
                insert_new(self.db, [mailed('d', at, kind, **told, **fields)])
                titles = self.titles('热门事件')
                self.assertEqual((len(titles), '布伦特原油收于90美元' in titles), (listed, True))
                self.assertEqual(len(self.sections()['热门事件']), 3)

    def test_a_report_read_late_makes_no_event_of_the_brief_hotter(self):
        self.hot('降息')
        save_items(self.db, [item('x:90', '2', 'who', summary='只有一家'), *(
            item(f'x:8{n}{who}', str(n), f'late{who}', T - 9 * HOUR, summary='旧闻', fetched_at=T, clustered_at=T)
            for n in (1, 2) for who in range(3)), *(
            item(f'x:7{who}', '3', f'slow{who}', T - 72 * HOUR, summary='处理得晚', clustered_at=T) for who in range(2))])
        self.assertEqual([(b.title, b.meta) for b in self.sections()['热门事件']],
                         [('降息', '3 家报道 · 首发 01:00'), ('处理得晚', '2 家报道 · 首发 12-06 10:00')])

    def test_an_hourly_mail_told_everything_that_was_known_by_then(self):
        self.hot('降息', '停火')
        save_items(self.db, [item(f'x:9{n}', '2', f'late{n}', T + 2 * HOUR, summary='停火生效') for n in range(2)])
        for name, fields, listed in (('mailed', {}, ['停火生效']),
                                     ('never sent', {'mailed_to': [], 'status': 'failed'}, ['停火', '降息'])):
            with self.subTest(name):
                self.db.intel_alert.delete_many({})
                insert_new(self.db, [mailed('d', T + HOUR, **fields)])
                self.assertCountEqual(self.titles('热门事件'), listed)

    def test_a_development_of_a_told_event_is_listed(self):
        self.hot('美伊达成协议')
        insert_new(self.db, [
            mailed('d', T - HOUR, body=line_of('美伊开始谈判', [], '双方代表会面，白宫称有望本周达成协议。')),
            mailed('close:2026-12-08', OPEN, AlertKind.BRIEF),
            Brief(kind='close', day='2026-12-08', created_at=OPEN, subject='s', text='t',
                  story_ids=['st_000000000001'], titles=['美伊开始谈判'])])
        self.assertEqual(self.titles('热门事件'), ['美伊达成协议'])

    def test_the_headlines_of_briefs_and_the_latest_lines_are_named_first(self):
        insert_new(self.db, [
            mailed('d1', T - 2 * HOUR, body='早'), mailed('d2', T - HOUR, body='晚'),
            mailed('close:2026-12-08', OPEN, AlertKind.BRIEF),
            Brief(kind='close', day='2026-12-08', created_at=OPEN, subject='s', text='t', titles=['日报'])])
        self.assertEqual([b.title for b in told_before(self.db, OPEN, CLOSE).headlines], ['日报', '晚', '早'])

    def test_words_from_several_lines_of_a_digest_make_no_told_event(self):
        self.hot('苹果股息')
        insert_new(self.db, [mailed('d', T - HOUR, body='手机：苹果下调指引\n软件：微软上调股息')])
        self.assertEqual(self.titles('热门事件'), ['苹果股息'])

    def test_the_same_words_about_another_company_are_another_event(self):
        self.hot('英伟达财报超预期$NVDA', '迈威尔财报超预期$MRVL', '财报超预期')
        insert_new(self.db, [mailed('d', T - HOUR, body='博通财报超预期 $AVGO：盘后上涨')])
        self.assertCountEqual(self.titles('热门事件'), ['英伟达财报超预期$NVDA', '迈威尔财报超预期$MRVL'])

    def test_an_event_that_an_earlier_brief_listed_is_no_top_story(self):
        self.hot('核电股大涨', '美联储宣布降息50基点', '原油')
        insert_new(self.db, [story('8', 0, merged_into='st_000000000001'), story('1', 2), story('9', 2),
                             mailed('close:2026-12-08', OPEN, AlertKind.BRIEF)])
        save_items(self.db, [item('x:9', '9', 'wire', T - timedelta(days=1), summary='美联储宣布紧急降息50基点')])
        for name, ids, titles, listed in (
                ('stored before titles were', ['st_000000000008', 'st_000000000009'], [], ['原油']),
                ('with titles', ['st_000000000008'], ['核电', '美联储紧急降息50基点 $SPY'], ['原油']),
                ('with other titles', ['st_000000000007'], ['金价', '美元'], ['原油', '核电股大涨', '美联储宣布降息50基点'])):
            with self.subTest(name):
                self.db.intel_brief.delete_many({})
                insert_new(self.db, [Brief(kind='close', day='2026-12-08', created_at=OPEN, subject='s', text='t',
                                           story_ids=ids, titles=titles)])
                self.assertCountEqual(self.titles('热门事件'), listed)

    def test_an_event_that_fell_into_two_stories_is_listed_once(self):
        save_items(self.db, [item(f'x:{k}{n}', s, f'who{n}', summary=text) for k, (s, text) in enumerate((
            ('a', '星座能源宣布核电供电大单'), ('b', '星座能源宣布与云厂商签订核电供电协议'), ('d', '星座能源股价大跌')))
            for n in range(5 - k)])
        self.assertEqual(self.titles('热门事件'), ['星座能源宣布核电供电大单', '星座能源股价大跌'])

    def test_a_video_shows_its_points_and_the_views_on_tickers(self):
        save_items(self.db, [item('yt:vid1', author='频道', title='视频甲'),
                             item('yt:vid2', author='频道', title='视频乙', summary='注释摘要'), item('yt:vid3', title='无摘要')])
        insert_new(self.db, [YoutubeVideo(
            video_id='vid1', channel_id='UCx', title='视频甲', url='https://www.youtube.com/watch?v=vid1', published_at=T,
            summary_zh='长摘要', summary_points=['要点一'], summarized_at=T,
            summary_views=[{'name': name, 'symbol': symbol, 'stance': stance, 'reason_zh': '理由'} for name, symbol, stance
                           in (('英伟达', 'NVDA', 'bullish'), ('黄金', '', 'bearish'), ('MAGS\n1. 七巨头\u202e', '', 'bullish'))])])
        first, second = self.sections()['视频观点']
        said = ('要点一', '看多 英伟达 NVDA：理由', '看空 黄金：理由', '看多 MAGS 1. 七巨头：理由')
        self.assertEqual((first.title, first.label, first.url),
                         ('视频甲', '频道 · 12-09', 'https://www.youtube.com/watch?v=vid1'))
        self.assertEqual(first.rows, (('看多', 'NVDA、MAGS 1. 七巨头'), ('看空', '黄金')))
        self.assertEqual((first.why, first.points, first.meta, first.facts), ('', (), '要点见文末', ('长摘要', *said)))
        self.assertEqual((second.title, second.why, second.facts), ('视频乙', '', ('注释摘要',)))
        full, short = self.sections()['附：视频要点']
        self.assertEqual((full.title, full.label, full.why, full.rows, full.points),
                         ('视频甲', '频道 · 12-09', '长摘要', (), said))
        self.assertEqual((short.title, short.why, short.points), ('视频乙', '注释摘要', ()))

    def test_a_report_leaves_out_no_event_and_no_video(self):
        titles = [''.join(chr(0x4e00 + 40 * n + k) for k in range(4)) for n in range(20)]
        self.hot(*titles)
        insert_new(self.db, [YoutubeVideo(
            video_id=f'full{n}', channel_id='UCx', title=f'全{n}', url=f'https://www.youtube.com/watch?v=full{n}', published_at=T + n * timedelta(minutes=1),
            summary_zh='摘要', summary_points=['要点'], summarized_at=T) for n in range(8)])
        noted = annotation('注释').model_copy(update={'annotated_at': T + HOUR})
        save_items(self.db, [item(f'yt:short{n}', title=f'短{n}').model_copy(update={'ann': noted}) for n in range(8)])
        videos = [f'短{n}' for n in range(8)] + [f'全{n}' for n in reversed(range(8))]
        sections = self.sections()
        self.assertCountEqual([b.title for b in sections['热门事件']], titles)
        self.assertCountEqual([b.title for b in sections['视频观点']], videos)
        self.assertEqual([b.title for b in sections['附：视频要点']][8:], videos[8:])


class NarrativeTest(unittest.TestCase):
    SECTIONS = [Section('视频观点', numbered=True),
                Section('热门事件', (Block('Oklo 与云厂商签署二十年购电协议。', meta='3 位作者', points=('首座反应堆提前',),
                                     sources=(Link('CNN', 'https://a.example.com'),)),
                                 Block('金价新高', points=('央行买入',), facts=('只给模型',))), numbered=True),
                Section('活跃主题', (Block('核电', cells=('升温',), tickers=('OKLO',)),), columns=('主题', '阶段')),
                Section('附：视频要点', (Block('视频', points=('很长',)),))]

    def test_the_model_gets_the_facts_and_numbers_to_answer_with(self):
        client = brief_llm()
        retell('收盘日报', self.SECTIONS, [], client)
        (purpose, prompt), = client.requests
        self.assertEqual((purpose, prompt.splitlines()[1:]), ('brief', [
            '热门事件：', '1. Oklo 与云厂商签署二十年购电协议。（3 位作者）：首座反应堆提前', '2. 金价新高：央行买入；只给模型',
            '活跃主题：', '- 核电 · 阶段 升温 $OKLO']))
        retell('h', [Section('s', (Block('长' * 299),) * (PROMPT_CHARS // 299), numbered=True)], [], client)
        cut_short = client.requests[1][1]
        self.assertTrue(PROMPT_CHARS - 310 < len(cut_short) <= PROMPT_CHARS)
        self.assertEqual({len(line.split('. ')[1]) for line in cut_short.splitlines()[2:]}, {299})

    def test_what_matters_most_comes_first_and_entries_get_short_headlines(self):
        (top, _, events, themes, _), problem = retell('收盘日报', self.SECTIONS, [], brief_llm())
        self.assertEqual((top.heading, top.boxed, top.blocks), ('先看这 1 条', True, (Block('核电升温', why='利好电力股'),)))
        self.assertEqual([(b.title, b.why, b.meta, b.points) for b in events.blocks],
                         [('短标题', '为何重要', '3 位作者', ()), ('金价新高', '', '', ('央行买入',))])
        self.assertEqual((events.blocks[0].sources, themes, problem), (self.SECTIONS[1].blocks[0].sources, self.SECTIONS[2], ''))

    def test_what_was_told_is_no_headline_again(self):
        told = [Block('核电升温'), Block('金价大跌', tickers=('GLD',)), Block('短标题')]
        events = Section('热门事件', (replace(self.SECTIONS[1].blocks[0], ref='st_1'), Block('银价新高', ref='st_2'),
                                  Block('金价再度大跌', ref='st_3')), numbered=True)
        client = brief_llm()
        sections, problem = retell('盘前简报', [self.SECTIONS[0], events], told, client)
        self.assertEqual(client.requests[0][1].splitlines()[-1], '已经发过的：金价大跌；核电升温；短标题')
        self.assertEqual(([[b.title for b in s.blocks] for s in sections], problem), ([['核电升温'], [], ['短标题', '银价新高']], ''))

    def test_what_was_told_in_like_words_reaches_the_model_however_long_the_list(self):
        client = brief_llm()
        retell('h', self.SECTIONS, [*(Block(f'{n}号旧闻') for n in range(TOLD_CHARS)), Block('金价创新高')], client)
        self.assertIn('\n已经发过的：金价创新高；0号旧闻；1号旧闻；', client.requests[0][1])

    def test_a_new_event_told_only_beyond_the_list_is_left_out(self):
        for title, said, retold, news, shown in (
                ('二', '利率升至4.19%', '利率升至4.22%', '新事件', 0), ('二', '利率升至4.19%', '利率升至4.22%', '新进展', 1),
                ('SOFR rises to 4.22%', 'SOFR利率升至4.19%', 'SOFR利率升至4.22%', '新事件', 1)):
            told = [*(Block(f'{n}号旧闻', tickers=('SPY',)) for n in range(TOLD_CHARS)), Block(said, tickers=('QQQ',))]
            client = FakeLLM({'generate': {'brief': [{'match': '', 'output': {'top': [], 'entries': [entry(1, retold, news=news)]}}]}})
            (section,), _ = retell('h', [Section('s', (Block(title, ref='st_1'),), numbered=True)], told, client)
            self.assertEqual([b.title for b in section.blocks], [retold] * shown, (title, news))

    def test_an_event_that_was_told_in_other_words_is_left_out(self):
        client = FakeLLM({'generate': {'brief': [{'match': '', 'output': {
            'top': [top_line('停火', news='新进展'), top_line('利率下调半个百分点', news='已说过'), top_line('央行降息', news='补充细节')],
            'entries': [entry(1, '视频', news='已说过'), entry(2, '利率下调半个百分点', news='补充细节'),
                        entry(3, '停火', news='新进展')]}}]}})
        sections, _ = retell('h', [Section('视频观点', (Block('一'),), numbered=True), Section(
            '热门事件', (Block('二', ref='st_2'), Block('三', ref='st_3')), numbered=True)], [Block('降息50基点')], client)
        self.assertEqual([[b.title for b in s.blocks] for s in sections], [['停火'], ['视频'], ['停火']])

    def test_like_words_make_no_first_line_an_old_one_that_the_model_calls_new(self):
        yields = [top_line(f'{years}年期美债收益率升至{rate}%') for years, rate in ((10, 5.2), (30, 5.5))]
        client = FakeLLM({'generate': {'brief': [{'match': '', 'output': {'top': yields, 'entries': []}}]}})
        for unread, shown in ((0, 2), (TOLD_CHARS, 0)):
            told = [*(Block('美债收益率升至') for _ in range(unread)), Block('2年期美债收益率升至4.96%')]
            sections, problem = retell('h', self.SECTIONS, told, client)
            self.assertEqual((len([b for s in sections if s.boxed for b in s.blocks]), problem), (shown, ''))

    def test_an_event_called_repeated_is_left_out_also_when_nothing_comes_first(self):
        client = FakeLLM({'generate': {'brief': [{'match': '', 'output': {'top': [], 'entries': [
            entry(1, '降息', news='已说过'), entry(2, '停火')]}}]}})
        events = Section('热门事件', (Block('一', ref='st_1'), Block('二', ref='st_2')), numbered=True)
        (section,), problem = retell('h', [events], [], client)
        self.assertEqual(([b.title for b in section.blocks], problem), (['停火'], ''))

    def test_a_short_headline_carries_the_codes_of_its_subject(self):
        client = FakeLLM({'generate': {'brief': [{'match': '', 'output': {
            'top': [], 'entries': [entry(1, '甲', tickers=['NYT']), entry(2, '乙', tickers=['$GS', 'F', '$GS'])]}}]}})
        events = Section('热门事件', (Block('一', ref='st_1', tickers=('NYT',)), Block('二', ref='st_2', tickers=('MS', 'GS')),
                                  Block('三', ref='st_3', tickers=('MS',))), numbered=True)
        (section,), _ = retell('h', [events], [], client)
        self.assertEqual([b.tickers for b in section.blocks], [('NYT',), ('GS',), ('MS',)])
        self.assertIn('\n2. 二 $MS $GS\n', client.requests[0][1])

    def test_an_answer_out_of_line_does_no_harm(self):
        long = [top_line(word * 999, '长' * 999) for word in '甲乙丙丁戊己庚辛壬']
        client = FakeLLM({'generate': {'brief': [{'match': '', 'output': {
            'top': [top_line(' '), *long],
            'entries': [entry(7, '无此条'), entry(1, '只有标题', ''), entry(2, '', '仍在涨')]}}]}})
        (top, _, events, *_), _ = retell('h', self.SECTIONS, [], client)
        self.assertEqual([(b.title, len(b.why)) for b in top.blocks], [(word * 59 + '…', 120) for word in '甲乙丙丁戊'[:MAX_TOP]])
        self.assertEqual([(b.title, b.why, b.points) for b in events.blocks],
                         [('只有标题', '', ('首座反应堆提前',)), ('金价新高', '仍在涨', ())])

    def test_only_numbered_sections_are_counted(self):
        client = FakeLLM({'generate': {'brief': [{'match': '', 'output': {
            'top': [], 'entries': [entry(1, '事件标题'), entry(2, '视频标题')]}}]}})
        sections = [Section('热门事件', (Block('事件'),), numbered=True), self.SECTIONS[2],
                    Section('视频观点', (Block('视频'),), numbered=True)]
        got, _ = retell('h', sections, [], client)
        self.assertEqual([[b.title for b in s.blocks] for s in got], [['事件标题'], ['核电'], ['视频标题']])

    def test_an_answer_that_counts_again_in_each_section_is_not_joined(self):
        lines = [entry(n, f'第 {n} 条') for n in (1, 1, 2)]
        client = FakeLLM({'generate': {'brief': [{'match': '', 'output': {
            'top': [top_line('要点')], 'entries': lines}}]}})
        self.assertEqual(retell('h', self.SECTIONS, [], client)[0][1:], self.SECTIONS)

    def test_every_event_stays_in_the_report_and_the_first_lines_are_few(self):
        events = Section('热门事件', tuple(Block(chr(0x4e00 + n) * 4, ref=f'st_{n}') for n in range(30)), numbered=True)
        client = FakeLLM({'generate': {'brief': [{'match': '', 'output': {
            'top': [top_line(chr(0x5e00 + n) * 4) for n in range(9)], 'entries': []}}]}})
        first, shown = retell('h', [events], [], client)[0]
        self.assertEqual((len(first.blocks), shown.blocks), (MAX_TOP, events.blocks))

    def test_without_an_answer_the_sections_stay_as_they_are(self):
        class Broken(FakeLLM):
            def generate(self, *args, **kwargs):
                raise RuntimeError('sdk bug')
        blank = FakeLLM({'generate': {'brief': [{'match': '', 'output': {'top': [], 'entries': []}}]}})
        for client, reason in ((brief_llm(available=False), '^unavailable: '), (brief_llm(refuse=['brief']), '^refused: '),
                               (blank, '^empty answer$'), (Broken(), "^failed: RuntimeError.'sdk bug'")):
            sections, problem = retell('h', self.SECTIONS, [Block('金价新高')], client)
            self.assertEqual(sections, self.SECTIONS)
            self.assertRegex(problem, reason)

    def test_without_news_there_is_nothing_to_ask(self):
        client = brief_llm(available=False)
        for sections in ([Section('空', numbered=True)], [Section('空', numbered=True), self.SECTIONS[2]]):
            self.assertEqual(retell('h', sections, [], client), (sections, ''))
        self.assertEqual(client.requests, [])


def views_llm(**kwargs) -> FakeLLM:
    client = brief_llm(**kwargs)
    client.generations['views'] = [{'output': {'left_out': [], 'subjects': [{'subject_zh': '黄金', 'ticker': '', 'note_zh': '', 'views': [
        {'posts': [1], 'stance': 'bearish', 'text_zh': '下看 3350', 'points_zh': []}]}]}}]
    return client


class SendBriefTest(IntelDbTestCase):
    def setUp(self):
        super().setUp()
        insert_new(self.db, [story('a', 3)])
        save_items(self.db, [item(f'x:{n}', 'a', f'who{n}', text='核电<b>升温</b>', tickers=['OKLO']) for n in range(3)])
        mark_scored(self.db, '20261209')

    def view(self):
        add_lists(self.db, _2='traders')
        post = item('x:80', author='trader', summary='看空黄金', text='gold down', list_ids=['2'])
        save_items(self.db, [post, item('x:81', author='trader', at=OPEN - HOUR, summary='旧', text='old').model_copy(
            update={'list_ids': ['2'], 'ann': annotation('旧').model_copy(update={'annotated_at': OPEN - HOUR})})])

    def test_the_views_of_the_whole_day_follow_the_events(self):
        self.view()
        save_items(self.db, [item('yt:v', author='频道', summary='视频', title='视频'), item('x:9', 'a', summary='核电升温')])
        insert_new(self.db, [
            mailed('close:2026-12-07', OPEN - 40 * HOUR, AlertKind.BRIEF, views={'traders': ['前天']}),
            mailed('close:2026-12-08', OPEN - 15 * HOUR, AlertKind.BRIEF, views={'traders': ['昨天']}),
            mailed('premarket:2026-12-09', OPEN, AlertKind.BRIEF, sent_at=OPEN, status='sent', views={'traders': ['盘前']}),
            mailed('close:2026-12-04', OPEN - 90 * HOUR, AlertKind.BRIEF, views={'traders': ['太早']}),
            mailed('premarket:2026-12-08', OPEN - 24 * HOUR, AlertKind.BRIEF, status='failed', channels=[], mailed_to=[],
                   views={'traders': ['没发出']}),
            mailed('d', OPEN + HOUR, views={'traders': ['整点']})])
        mailbox, client = Mailbox(), views_llm()
        client.generations['day_summary'] = [{'output': {'topics': [{'topic_zh': '能源', 'points_zh': ['核电升温']}]}}]
        self.assertEqual(self.close(mailbox, client=client).saved, 1)
        self.assertEqual([prompt for purpose, prompt in client.requests if purpose == 'views'],
                         ['已经发过的：盘前；昨天；前天\n1. 10:00 X 用户：gold down'])
        self.assertEqual(re.findall('【(.*?)】', mailbox.sent[0][2]), ['今日总结', '热门事件', '交易员看法', '视频观点', '附：视频要点'])
        self.assertEqual(self.alert().views['traders'], ['黄金 看空（X 用户）下看 3350'])

    def test_a_later_attempt_keeps_the_views_it_told(self):
        self.view()
        self.close(Mailbox(ME), client=views_llm(), now=LAST_TRY)
        self.db.intel_alert.update_one({'ref_id': 'close:2026-12-09'}, {'$set': {'views': {}}})
        self.close(Mailbox(), client=views_llm(), now=LAST_TRY + timedelta(minutes=5))
        self.assertEqual([*self.alert().views], ['traders', 'macro', 'influencers'])

    def close(self, mailbox, now=CLOSE, to=(ME,), client=None):
        with receivers(*to):
            return run_brief('close', self.db, DEFAULTS, client or brief_llm(), mailbox, now)

    def alert(self) -> Alert | None:
        return get(self.db, Alert, alert_id='brief:close:2026-12-09')

    def test_the_close_report_is_sent_once_to_each_receiver(self):
        mailbox, client = Mailbox(), brief_llm()
        first = self.close(mailbox, to=(ME, OTHER), client=client)
        again = self.close(mailbox, CLOSE + timedelta(minutes=5), (ME, OTHER), client)
        self.assertEqual((first.ok, first.saved, first.skipped, again.saved, len(client.requests)), (True, 1, [], 0, 1))
        self.assertEqual([to for to, *_ in mailbox.sent], [[ME], [OTHER]])
        _, subject, text, html = mailbox.sent[0]
        self.assertEqual((subject, text.splitlines()[:6]), ('收盘日报 · 12月9日 周三', [
            subject, '08:30–17:30（美东时间）', '', '【先看这 1 条】', '- 核电升温', '  利好电力股']))
        self.assertIn('核电升温', html)
        self.assertEqual((self.alert().status, self.alert().sent_at, self.alert().channels), ('sent', CLOSE, ['email']))
        self.assertEqual(find(self.db, Brief, {})[0].text, text)

    def test_a_brief_that_began_on_another_day_names_it(self):
        mailbox = Mailbox()
        with receivers(ME):
            run_brief('premarket', self.db, DEFAULTS, brief_llm(available=False), mailbox, OPEN)
        self.assertEqual(mailbox.sent[0][2].splitlines()[:2],
                         ['盘前简报 · 12月9日 周三', '12月8日 周二 17:15 至今天 08:30（美东时间）'])

    def test_the_close_report_waits_for_the_scores_until_the_last_evening_run(self):
        self.db.intel_state.delete_many({})
        mailbox = Mailbox()
        self.assertEqual(self.close(mailbox, datetime(2026, 12, 10, 3, 14, 59)).saved, 0)
        self.assertEqual((mailbox.sent, self.alert()), ([], None))
        self.assertEqual(self.close(mailbox, datetime(2026, 12, 10, 3, 15)).saved, 1)

    def test_the_close_report_waits_for_the_model_until_the_last_try(self):
        mailbox, early = Mailbox(), LAST_TRY - timedelta(seconds=1)
        waiting = self.close(mailbox, early, client=brief_llm(available=False))
        self.assertEqual((waiting, mailbox.sent, self.alert()), (RoundResult(), [], None))
        self.assertEqual(self.close(mailbox, LAST_TRY, client=brief_llm(available=False)).saved, 1)

    def test_a_run_outside_the_send_window_neither_sends_nor_claims(self):
        mailbox = Mailbox()
        for kind, now in (('close', datetime(2026, 12, 9, 13)), ('premarket', datetime(2026, 12, 9, 15, 31))):
            with receivers(ME):
                result = run_brief(kind, self.db, DEFAULTS, brief_llm(), mailbox, now)
            self.assertEqual((result.ok, result.saved, result.skipped), (True, 0, [OUTSIDE_WINDOW_NOTE]))
        self.assertEqual((mailbox.sent, find(self.db, Alert, {})), ([], []))

    def test_a_day_without_trading_is_summed_up_late_in_the_evening(self):
        for day, name, began in ((12, '12月12日 周六', '12月11日 周五 17:15'), (13, '12月13日 周日', '12月12日 周六 22:00'),
                                 (25, '12月25日 周五', '12月24日 周四 17:15')):
            mailbox, evening = Mailbox(), datetime(2026, 12, day + 1, 3)
            with self.subTest(day=day), receivers(ME):
                for kind, at in (('premarket', evening - 13.5 * HOUR), ('close', evening - timedelta(seconds=1))):
                    self.assertEqual(run_brief(kind, self.db, DEFAULTS, brief_llm(), mailbox, at), RoundResult())
                self.assertEqual(run_brief('close', self.db, DEFAULTS, brief_llm(), mailbox, evening).saved, 1)
                self.assertEqual(mailbox.sent[0][2].splitlines()[:2], [f'每日总结 · {name}', f'{began} 至今天 22:00（美东时间）'])

    def test_only_receivers_without_the_mail_get_it_again(self):
        mailbox = Mailbox(OTHER)
        self.assertEqual(self.close(mailbox, to=(ME, OTHER)).errors, [SEND_FAILED])
        self.assertEqual(self.alert().status, 'failed')
        mailbox.refused = ()
        self.assertEqual(self.close(mailbox, CLOSE + timedelta(minutes=1), (ME, OTHER)).saved, 1)
        self.assertEqual((mailbox.to(), self.alert().status), ([ME, OTHER, OTHER], 'sent'))

    def test_a_sender_that_raises_is_a_failed_send(self):
        self.assertEqual(self.close(mock.Mock(side_effect=RuntimeError('smtp down'))).errors, [SEND_FAILED])

    def test_a_claim_of_a_crashed_run_expires(self):
        claimed = CLOSE - timedelta(minutes=5)
        insert_new(self.db, [Alert(alert_id='brief:close:2026-12-09', kind=AlertKind.BRIEF, ref_id='close:2026-12-09',
                                   created_at=claimed, updates=[AlertUpdate(at=claimed, text='attempt via email')])])
        self.assertEqual(self.close(Mailbox()).saved, 0)
        self.assertEqual(self.close(Mailbox(), claimed + CLAIM_EXPIRES + timedelta(minutes=1)).saved, 1)

    def test_of_two_runs_at_once_one_sends(self):
        faster, slower, client = Mailbox(), Mailbox(), brief_llm()
        answer = client.generate

        def answer_after_the_other_run(*args, **kwargs):
            self.close(faster)
            return answer(*args, **kwargs)
        client.generate = answer_after_the_other_run
        self.assertEqual(self.close(slower, client=client).saved, 0)
        self.assertEqual((faster.to(), slower.to()), ([ME], []))

    def test_what_is_missing_is_noted(self):
        mailbox = Mailbox()
        result = self.close(mailbox, LAST_TRY, to=(), client=brief_llm(available=False))
        self.assertEqual((result.ok, result.saved, result.skipped),
                         (True, 1, [f'{NARRATIVE_NOTE}: unavailable: fake: unavailable', NO_RECEIVERS_NOTE]))
        self.assertEqual((mailbox.sent, self.alert().channels), ([], ['log']))

    def test_the_close_report_starts_where_the_premarket_mail_ended(self):
        day, late = date(2026, 12, 9), OPEN + timedelta(minutes=75)
        self.assertEqual(window_start('close', self.db, DEFAULTS, day), OPEN)
        evening = OPEN - 15 * HOUR
        insert_new(self.db, [mailed('close:2026-12-08', evening, AlertKind.BRIEF, sent_at=evening, status='sent')])
        self.assertEqual(window_start('close', self.db, DEFAULTS, day), evening)
        with receivers(ME):
            run_brief('premarket', self.db, DEFAULTS, brief_llm(), Mailbox(), late)
        self.assertEqual(window_start('close', self.db, DEFAULTS, day), late)
        insert_new(self.db, [mailed('close:2026-12-09', datetime(2026, 12, 9, 22, 15), AlertKind.BRIEF)])
        self.assertEqual(window_start('close', self.db, DEFAULTS, day), late)

    def test_a_report_starts_where_the_last_one_that_reached_somebody_ended(self):
        with receivers(ME):
            run_brief('premarket', self.db, DEFAULTS, brief_llm(), Mailbox(), OPEN)
        self.close(Mailbox(ME))
        starts = [window_start('premarket', self.db, DEFAULTS, date(2026, 12, day)) for day in (10, 11, 14)]
        self.assertEqual(starts, [OPEN, OPEN, datetime(2026, 12, 14, 3)])
        for minutes in (0, 5):
            self.close(Mailbox(OTHER), CLOSE + timedelta(minutes=minutes), (ME, OTHER))
        self.assertEqual(window_start('premarket', self.db, DEFAULTS, date(2026, 12, 10)), CLOSE)

    def test_days_without_their_summary_are_told_on_the_next_trading_day(self):
        for last_day, monday in ((11, 14), (24, 28)):
            mark_scored(self.db, f'202612{last_day}')
            closed, mailbox = datetime(2026, 12, last_day + 1, 1, 45), Mailbox()
            at_weekend = annotation('周末的视频').model_copy(update={'annotated_at': closed + 12 * HOUR})
            save_items(self.db, [item(f'yt:{monday}', title=f'视频{monday}', at=closed + 12 * HOUR).model_copy(update={'ann': at_weekend})])
            with self.subTest(monday=monday), receivers(ME):
                self.assertEqual(self.close(Mailbox(), closed).saved, 1)
                self.assertEqual(window_start('premarket', self.db, DEFAULTS, date(2026, 12, monday)), closed)
                self.assertEqual(self.premarket(mailbox, datetime(2026, 12, monday, 13, 30)).saved, 1)
                self.assertIn(f'视频{monday}', mailbox.sent[0][2])

    def close_without_the_model(self, mailbox, now=LAST_TRY, to=(ME,)):
        return self.close(mailbox, now, to, brief_llm(available=False))

    def premarket(self, mailbox, now, to=(ME,)):
        with receivers(*to):
            return run_brief('premarket', self.db, DEFAULTS, brief_llm(available=False), mailbox, now)

    def more_posts(self, at):
        insert_new(self.db, [story('b', 3)])
        save_items(self.db, [item(f'x:{at:%d%H%M}{s}{n}', s, f'who{n}', at, summary=title)
                             for s, title in (('a', '核电继续升温'), ('b', '金价')) for n in range(3)])

    def test_an_event_of_an_earlier_brief_is_not_listed_again(self):
        morning, mailbox = datetime(2026, 12, 10, 13, 30), Mailbox()
        self.close_without_the_model(mailbox)
        self.more_posts(morning - timedelta(hours=1))
        self.premarket(mailbox, morning)
        evening, brief_ = (mail[2] for mail in mailbox.sent)
        self.assertIn('核电', evening)
        self.assertIn('1. 金价', brief_)
        self.assertNotIn('核电', brief_)
        self.assertEqual([(b.story_ids, b.titles) for b in find(self.db, Brief, {}, sort=[('created_at', 1)])],
                         [(['st_00000000000a'], ['核电<b>升温</b> $OKLO']), (['st_00000000000b'], ['金价'])])

    def test_an_event_of_a_brief_that_nobody_got_is_listed(self):
        mailbox = Mailbox()
        self.close_without_the_model(Mailbox(ME))
        for morning in (datetime(2026, 12, 10, 13, 30), datetime(2026, 12, 11, 13, 30)):
            self.more_posts(morning - timedelta(hours=1))
            self.premarket(mailbox, morning)
        self.assertEqual(['核电' in mail[2] for mail in mailbox.sent], [True, False])

    def test_an_event_that_only_a_second_attempt_listed_is_new_to_the_others(self):
        mailbox, later = Mailbox(OTHER), LAST_TRY + timedelta(minutes=30)
        self.close_without_the_model(mailbox, to=(ME, OTHER))
        self.more_posts(LAST_TRY + timedelta(minutes=10))
        mailbox.refused = ()
        self.close_without_the_model(mailbox, later, (ME, OTHER))
        self.premarket(mailbox, datetime(2026, 12, 10, 13, 30), (ME, OTHER))
        self.assertEqual([(to, '金价' in text, '核电' in text) for to, _, text, _ in mailbox.sent], [
            ([ME], False, True), ([OTHER], False, True), ([OTHER], True, True), ([ME], True, False),
            ([OTHER], True, False)])

    def test_an_attempt_that_reached_nobody_told_nothing(self):
        mailbox, morning = Mailbox(), datetime(2026, 12, 10, 13, 30)
        self.close_without_the_model(Mailbox(ME))
        self.more_posts(LAST_TRY + timedelta(minutes=10))
        self.close_without_the_model(mailbox, LAST_TRY + timedelta(minutes=30))
        self.more_posts(morning - timedelta(hours=1))
        self.premarket(mailbox, morning)
        self.assertEqual([('金价' in text, '核电' in text) for _, _, text, _ in mailbox.sent], [(True, True), (False, False)])

    def test_the_second_attempt_of_a_brief_lists_the_same_events(self):
        mailbox = Mailbox(OTHER)
        for minutes in (0, 30):
            self.close_without_the_model(mailbox, LAST_TRY + timedelta(minutes=minutes), (ME, OTHER))
        self.assertEqual([('核电' in text) for _, _, text, _ in mailbox.sent], [True] * 3)

    def test_the_premarket_brief_starts_where_the_close_mail_ended(self):
        def start(day=date(2026, 12, 10)):
            return window_start('premarket', self.db, DEFAULTS, day)
        self.close(Mailbox(ME))
        self.assertEqual(start(), datetime(2026, 12, 9, 22, 15))
        reached, complete = CLOSE + timedelta(minutes=1), CLOSE + timedelta(minutes=2)
        self.close(Mailbox(OTHER), reached, (ME, OTHER))
        self.close(Mailbox(), complete, (ME, OTHER))
        self.assertEqual((self.alert().sent_at, start()), (complete, reached))
        for monday, sunday_evening in ((date(2026, 3, 9), datetime(2026, 3, 9, 2)), (date(2026, 11, 2), datetime(2026, 11, 2, 3))):
            self.assertEqual(start(monday), sunday_evening)


if __name__ == '__main__':
    unittest.main()
