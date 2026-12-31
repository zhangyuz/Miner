from __future__ import annotations

import os
import re
import signal
import threading
import unittest
from datetime import date, timedelta
from unittest import mock

from celery.exceptions import SoftTimeLimitExceeded

from intel.contracts import Alert, AlertUpdate, RoundResult, XAuthor
from intel.deliver.desks import DESKS
from intel.deliver.lists import LATE_BY, NO_VIEWS_NOTE, REQUESTS_AT_ONCE, last_told, tell_lists, views_in
from intel.deliver.reading import LONG_POST_CHARS, PART_CHARS, POSTS_A_REQUEST
from intel.deliver.render import Block, Link, section_text
from intel.llm.ask import PROMPT_CHARS
from intel.store import insert_new, save_items, upsert

from _fake_llm import FakeLLM
from _intel_testdb import IntelDbTestCase
from _mail_kit import T, add_lists, annotation, item, mailed
from _scoring_kit import insert_bars, weekdays

HOUR, MINUTE = timedelta(hours=1), timedelta(minutes=1)
START, NOW = T - HOUR, T
LISTS = {'news': '1', 'traders': '2', 'macro': '3', 'influencers': '4'}


def view(*posts: int, text='回踩 10 日线后转强', stance='bullish', points=()) -> dict:
    return {'posts': [*posts], 'stance': stance, 'text_zh': text, 'points_zh': [*points]}


def subject(name: str, *views: dict, ticker='', note='') -> dict:
    return {'subject_zh': name, 'ticker': ticker, 'views': [*(views or [view(1)])], 'note_zh': note}


def answer(*subjects: dict, left_out=(), match='') -> dict:
    return {'match': match, 'output': {'subjects': [*subjects], 'left_out': [*left_out]}}


def llm(*subjects: dict, left_out=(), **options) -> FakeLLM:
    return FakeLLM({'generate': {'views': [answer(*subjects, left_out=left_out)]}}, **options)


class ViewsTestCase(IntelDbTestCase):
    def setUp(self):
        super().setUp()
        add_lists(self.db, **{f'_{ident}': desk for desk, ident in LISTS.items()})
        insert_new(self.db, [XAuthor(username=who, display_name=who.title(), updated_at=T) for who in ('ann', 'bob')])
        self.result = RoundResult()

    def post(self, n: int, text='text', author='ann', desk='traders', minutes=5, late=timedelta(), ann=None, **fields):
        at = NOW - minutes * MINUTE
        judged = annotation('摘要').model_copy(update={'is_fact': False, 'annotated_at': at, **(ann or {})})
        save_items(self.db, [item(f'x:{n}', author=author, at=at - late, text=text, url=f'https://x.com/{n}', **{
            'list_ids': [LISTS[desk]], **fields}).model_copy(update={'ann': judged})])

    def tell(self, client: FakeLLM, told=None, since=None):
        return tell_lists(self.db, client, START, dict.fromkeys(DESKS, START) | (since or {}), NOW, told or {}, self.result)


class PostsTest(ViewsTestCase):
    def read(self, **told) -> str:
        client = llm(left_out=range(1, 99))
        self.tell(client, told)
        return '\n'.join(prompt for _, prompt in client.requests)

    def test_new_posts_of_members_are_read(self):
        self.post(1, 'first', minutes=59)
        self.post(2, 'late but new', late=LATE_BY + 55 * MINUTE)
        self.post(22, 'just annotated', minutes=0)
        for n, (left_out, fields) in enumerate((
                ('told before', {'minutes': 60}), ('annotated later', {'minutes': -1, 'late': HOUR}), ('an old post', {'late': LATE_BY + HOUR}),
                ('https://t.co/a @bob', {}), ('a repost', {'retweeted_id': 'x:1'}),
                ('also in a list of news', {'list_ids': ['1', '2']}), ('news', {'desk': 'news'})), 3):
            self.post(n, left_out, **fields)
        self.post(20, 'by a stranger', author='guest')
        self.post(21, 'https://t.co/b', quoted_id='x:20')
        self.assertEqual(self.read().splitlines(), [
            '1. 10:00 Ann：just annotated', '2. 09:55 Ann：https://t.co/b', '  引用 X 用户：by a stranger', '3. 09:01 Ann：first',
            '4. 12-08 21:00 Ann：late but new'])

    def test_a_post_is_read_whole_and_of_a_quote_the_beginning(self):
        self.post(1, 'w' * 15_000, quoted_id='x:2', chart_zh='图' * 15_000)
        self.post(2, 'q' * 1_500, author='guest')
        self.post(3, 'v' * 17_000)
        read = self.read()
        self.assertEqual([read.count(letter) for letter in 'w图qv'], [15_000, 15_001, 999, 15_999])

    def test_a_post_others_refer_to_is_a_view_of_the_list_its_author_is_in(self):
        self.post(1, 'earlier', author='bob', minutes=9 * 24 * 60)
        self.post(2, 'earlier', desk='macro', minutes=9 * 24 * 60)
        for n, (text, reference) in enumerate((('reposted', 'retweeted_id'), ('quoted', 'quoted_id'),
                                               ('answered', 'reply_to_id')), 3):
            self.post(n, text, author='bob', minutes=n, list_ids=['2', '3'])
            self.post(n + 20, 'no comment', minutes=90, **{reference: f'x:{n}'})
            self.post(n + 10, 'agreed', desk='macro', minutes=30, **{reference: f'x:{n}'})
        client = llm(left_out=range(1, 9))
        self.tell(client)
        traders, macro = sorted((prompt for _, prompt in client.requests), key=lambda prompt: 'agreed' in prompt)
        self.assertEqual(re.findall('：(.*)', traders), ['reposted', 'quoted', 'answered'])
        self.assertEqual(re.findall('(?m)^.*(Bob|Ann)：(.*)', macro), [('Ann', 'agreed'), ('Bob', 'quoted'), ('Ann', 'agreed')])

    def test_a_short_fact_the_news_tell_is_left_to_them(self):
        long = 'w' * LONG_POST_CHARS
        rest = ['opinion', 'own news', '@chart', '日线突破 180', 'no stock', long]
        save_items(self.db, [item('rss:1', 'a', 'wire.example', summary='同一件事')])
        for desk, expected in (('macro', ['fact', *rest]), ('traders', rest), ('influencers', rest)):
            with self.subTest(desk=desk):
                self.db.intel_item.delete_many({'kind': 'tweet'})
                for n, (text, story, fields) in enumerate((
                        ('fact', 'a', {'ann': {'is_fact': True}}), ('opinion', 'a', {}), ('own news', 'b', {'ann': {'is_fact': True}}),
                        ('@chart', 'a', {'ann': {'is_fact': True}, 'chart_zh': '日线突破\n 180'}),
                        ('no stock', None, {'ann': {'market_relevant': False}}), (long, 'a', {'ann': {'is_fact': True}})), 1):
                    self.post(n, text, story=story, desk=desk, **fields)
                self.assertEqual([line.split('：')[-1] for line in self.read().splitlines()], expected)

    def test_long_posts_are_marked_and_what_was_told_comes_first(self):
        self.post(1, 'w' * LONG_POST_CHARS)
        self.post(2, 'w' * (LONG_POST_CHARS - 1), author='bob')
        told, long, short = self.read(traders=['英伟达 旧', '英伟达 新'], macro=['利率']).splitlines()
        self.assertEqual((told, long[:20], short[:13]),
                         ('已经发过的：英伟达 新；英伟达 旧', '1. 09:55 Ann（长文）：www', '2. 09:55 Bob：'))


class CompleteTest(ViewsTestCase):
    def told(self, client: FakeLLM) -> list[str]:
        return self.tell(client).told['traders']

    def test_every_subject_and_view_is_told(self):
        for n in range(1, 31):
            self.post(n, f'post {n}')
        many = [view(n, text=f'看法 {n}') for n in range(1, 31)]
        self.assertEqual(len(self.told(llm(*(subject(f'标的{n}', v) for n, v in enumerate(many))))), 30)
        self.assertEqual(len(self.told(llm(subject('英伟达', *many)))), 30)

    def test_a_post_the_answer_forgets_is_asked_about_again_and_then_told_as_annotated(self):
        for n, (text, fields) in enumerate((('first', {}), ('second', {}), ('third', {'tickers': ['AAPL']}), ('fourth', {}),
                                            ('chat', {'ann': {'market_relevant': False}}), ('an advert', {})), 1):
            self.post(n, text, minutes=n, **fields)
        client = FakeLLM({'generate': {'views': [answer(subject('甲', view(2)), left_out=[6], match='first'),
                                                 answer(subject('乙', view(2, 9), view(3, text=' ')), match='second')]}})
        self.assertEqual(self.told(client), ['甲 看多（Ann）回踩 10 日线后转强', '乙 看多（Ann）回踩 10 日线后转强',
                                             '$AAPL 中性（Ann）摘要', '中性（Ann）摘要'])
        self.assertEqual([re.findall(r'(?m)^(\d+)\..*：(.*)', prompt) for _, prompt in client.requests], [
            [('1', 'third'), ('2', 'first'), ('3', 'second'), ('4', 'fourth'), ('5', 'chat'), ('6', 'an advert')],
            [('1', 'third'), ('2', 'second'), ('3', 'fourth'), ('4', 'chat')]])

    def test_many_posts_are_asked_about_in_parts_and_a_stock_stays_one_subject(self):
        many = POSTS_A_REQUEST[0]
        for n in range(101, many + 102):
            self.post(n, f'post {n}', tickers=['NVDA'])
        first, last = subject('英伟达', view(*range(1, many + 1)), ticker='NVDA'), subject('NVIDIA', view(1, text='看 200'), ticker='NVDA')
        client = FakeLLM({'generate': {'views': [answer(last, match=f'1. 09:55 Ann：post {many + 101}'), answer(first)]}})
        self.assertEqual(self.told(client), ['英伟达 $NVDA 看多（Ann）回踩 10 日线后转强', '英伟达 $NVDA 看多（Ann）看 200'])

    def test_posts_about_one_stock_are_asked_about_together(self):
        for n, ticker in enumerate(('NVDA', 'AAPL', 'MU', 'NVDA', 'MU', 'NVDA'), 1):
            self.post(n, f'about {ticker}', minutes=n, tickers=[ticker] if ticker != 'AAPL' else [])
        client = llm(left_out=range(1, 9))
        self.told(client)
        self.assertEqual(re.findall('about (.*)', client.requests[0][1]), ['NVDA', 'NVDA', 'NVDA', 'MU', 'MU', 'AAPL'])

    def test_long_posts_are_asked_about_in_parts_that_fit(self):
        for n in range(1, 21):
            self.post(n, f'{n} ' + 'w' * 3000)
        client = llm(left_out=range(1, 21))
        self.told(client)
        self.assertEqual((len(client.requests), all(len(prompt) < PROMPT_CHARS for _, prompt in client.requests)), (10, True))

    def test_the_posts_of_a_lost_answer_are_told_as_annotated_and_not_asked_about_again(self):
        many = POSTS_A_REQUEST[0]
        for n in range(1, many + 2):
            self.post(n, f'post {n}.', minutes=n, ann={'market_relevant': False})
        client = llm(left_out=range(1, 99), lost=[f'post {many + 1}.'])
        self.assertEqual((len(self.told(client)), len(client.requests)), (1, 2))

    def test_of_posts_the_answers_forget_only_those_about_the_market_or_with_a_chart_are_told(self):
        for n, fields in enumerate(({'market_relevant': True}, {'market_relevant': False}, {'market_relevant': False}), 1):
            self.post(n, f'post {n}', ann=fields | {'summary_zh': f'摘要 {n}'}, chart_zh='支撑 170' if n == 3 else '')
        self.assertEqual(sorted(self.told(llm(left_out=[]))), ['中性（Ann）摘要 1', '中性（Ann）摘要 3'])

    def test_posts_no_answer_could_be_read_about_are_told_and_not_called_chatter(self):
        first, second = POSTS_A_REQUEST
        for n in range(1, first + 3):
            self.post(n, f'post {n}.', minutes=n, ann={'market_relevant': False})
        client = FakeLLM({'generate': {'views': [{'match': 'post 1.', 'output': {}}, answer()]}})
        self.assertEqual(len(self.told(client)), second)
        self.assertEqual([len(re.findall(r'(?m)^\d+\.', prompt)) for _, prompt in client.requests], [12, 2, 6, 6, 2])

    def test_one_lost_request_does_not_take_a_list_out_of_the_mail(self):
        self.post(1)
        client = llm(subject('甲'), lost_first=1)
        self.assertEqual((self.told(client), len(client.requests)), (['甲 看多（Ann）回踩 10 日线后转强'], 2))

    def test_an_outage_costs_two_requests_a_list(self):
        for n in range(1, 3 * POSTS_A_REQUEST[0]):
            self.post(n, f'post {n}')
        client = llm(lost=['post'])
        with self.assertLogs('intel.deliver.optional', 'ERROR'):
            views = self.tell(client)
        self.assertEqual((len(client.requests), 'traders' in views.told), (2, False))

    def test_posts_the_model_refuses_to_read_are_told_as_annotated(self):
        self.post(1)
        self.assertEqual(self.told(llm(refuse=['views'])), ['中性（Ann）摘要'])

    def test_the_section_says_how_much_it_sums_up(self):
        for n, author in enumerate(('ann', 'bob', 'bob'), 1):
            self.post(n, f'post {n}', author)

        def note(*told: int) -> str:
            return self.tell(llm(subject('甲', view(*told)), left_out=range(1, 9))).sections[0].note
        self.assertEqual((note(1, 2), note(1, 2, 3)), ('2 人 · 2 条帖子，略去闲聊、广告等 1 条', '2 人 · 3 条帖子'))
        save_items(self.db, [item('rss:1', 'a', 'wire.example')])
        self.post(4, 'a fact', story='a', ann={'is_fact': True})
        self.assertEqual(note(1, 2, 3), '2 人 · 3 条帖子，另 1 条已见新闻')
        self.post(5, 'https://t.co/a')
        self.assertEqual(note(1, 2, 3), '2 人 · 3 条帖子，略去闲聊、广告等 1 条，另 1 条已见新闻')


class SectionTest(ViewsTestCase):
    def lines(self, *subjects: dict, **options) -> list[str]:
        section, = self.tell(llm(*subjects, left_out=range(1, 9)), **options).sections
        return [f"【{section.heading}】", *section_text(section)[1:]]

    def test_the_views_of_a_stock_with_who_said_it_and_when(self):
        self.post(1, '$NVDA breaks out')
        self.post(2, 'w' * LONG_POST_CHARS, author='bob', minutes=7)
        self.post(3, 'NVDA is weak', author='bob', minutes=9)
        views = self.tell(llm(subject('英伟达', view(1, 2, 1, 9, points=['订单增三成。', ' ', '止损 165']), view(3, text='跌破 170', stance='bearish'),
                                      view(3, text='等财报', stance='neutral'), ticker='$nvda', note='x')))
        group = '英伟达 $NVDA · 2 人 · 看多 2 · 看空 1'
        self.assertEqual(views.sections[0].blocks, (
            Block('回踩 10 日线后转强', '看多', meta='09:55', sources=(Link('Ann', 'https://x.com/1'), Link('Bob', 'https://x.com/2')),
                  points=('订单增三成', '止损 165'), group=group),
            Block('跌破 170', '看空', meta='09:51', sources=(Link('Bob', 'https://x.com/3'),), group=group),
            Block('等财报', meta='09:51', sources=(Link('Bob', 'https://x.com/3'),), group=group)))
        self.assertEqual(views.told, {'macro': [], 'influencers': [], 'traders': [
            '英伟达 $NVDA 看多（Ann、Bob）回踩 10 日线后转强', '英伟达 $NVDA 看空（Bob）跌破 170', '英伟达 $NVDA 中性（Bob）等财报']})

    def test_a_point_is_told_once(self):
        for n in (1, 2):
            self.post(n)
        lines = self.lines(subject('甲', view(1, text='看 200', points=['订单增长三成', '订单增长三成，明年一季度交付']),
                                   view(2, text='看 300', points=['订单增长三成', '毛利率 72%，订单创新高'])),
                           subject('乙', view(1, text='毛利率升至七成', points=['毛利率升至七成']), view(2, text='看 90', points=['存货积压'])))
        self.assertEqual([line for line in lines if line.startswith('  ')],
                         ['  · 订单增长三成', '  · 订单增长三成，明年一季度交付', '  · 毛利率 72%，订单创新高', '  · 存货积压'])

    def test_a_point_with_a_number_of_its_own_is_told(self):
        self.post(1)
        points = ['CPI 同比 2.9%，预期 3.0%，前值 3.0%', '核心 CPI 同比 3.2%，预期 3.3%，前值 3.3%', 'CPI 同比 2.9%，前值 3.0%']
        lines = self.lines(subject('甲', *(view(1, text=f'看 {n}00', points=[point]) for n, point in enumerate(points, 2))))
        self.assertEqual([line for line in lines if line.startswith('  ')], [f'  · {point}' for point in points[:2]])

    def test_what_one_person_said_once_stands_under_other_by_side(self):
        self.post(1)
        self.post(2, author='bob', minutes=7)
        self.assertEqual(self.lines(subject('铜', view(1, text='关税推高库存。', points=['订单'], stance='neutral')), subject('美光', ticker='MU'),
                                    subject('原油', view(1, text='见 90'), view(2, text='见 60', stance='bearish')),
                                    subject('黄金', view(1, text='先跌'), view(1, text='后涨')),
                                    subject('锌', view(1, text='探底', stance='mixed')), subject('镍', view(1, text='过剩', stance='bearish'))), [
            '【交易员看法】', '原油 · 2 人 · 看多 1 · 看空 1', '- 看多 见 90 · 09:55 · Ann https://x.com/1', '- 看空 见 60 · 09:53 · Bob https://x.com/2',
            '黄金', '- 看多 先跌 · 09:55 · Ann https://x.com/1', '- 看多 后涨 · 09:55 · Ann https://x.com/1',
            '其他', '- 看多 美光：回踩 10 日线后转强 · 09:55 · Ann https://x.com/1', '- 看空 镍：过剩 · 09:55 · Ann https://x.com/1',
            '- 分歧 锌：探底 · 09:55 · Ann https://x.com/1', '- 铜：关税推高库存 · 09:55 · Ann https://x.com/1', '  · 订单'])

    def test_a_subject_is_one_however_it_is_written(self):
        self.post(1, 'SPY')
        self.post(2, 'SPY', author='bob', minutes=7)
        self.assertEqual(self.lines(subject('标普500', view(1, text='见顶')), subject('标普 500', view(2, text='见底'), ticker='SPY'))[1],
                         '标普500 $SPY · 2 人 · 看多 2')

    def test_the_note_of_a_subject_in_two_parts_is_kept(self):
        self.post(1, 'inflation', desk='macro')
        for notes in (('', '油价'), ('油价', '')):
            self.assertEqual(self.lines(*(subject('通胀', note=note) for note in notes))[-1], '- 分歧 油价')

    def test_one_remark_about_several_stocks_is_one_line(self):
        for n in (1, 2):
            self.post(n, 'MU and V')
        self.assertEqual(self.lines(subject('美光', view(1, text='强势'), ticker='MU'), subject('维萨', view(1, text='强势'), ticker='V'),
                                    subject('铜', view(1, text='弱势')), subject('锌', view(2, text='强势')))[1:], [
            '其他', '- 看多 美光 $MU、维萨 $V：强势 · 09:55 · Ann https://x.com/1', '- 看多 铜：弱势 · 09:55 · Ann https://x.com/1',
            '- 看多 锌：强势 · 09:55 · Ann https://x.com/2'])
        levels = (subject(name, view(1, text='突破', points=[f'止损 {stop}'])) for name, stop in (('镍', 170), ('铝', 148)))
        self.assertEqual(self.lines(*levels)[2:], [
            '- 看多 镍：突破 · 09:55 · Ann https://x.com/1', '  · 止损 170', '- 看多 铝：突破 · 09:55 · Ann https://x.com/1', '  · 止损 148'])

    def test_our_own_signal_stands_beside_a_stock_and_the_watchlist_comes_first(self):
        days = weekdays(date(2026, 9, 21), 57)
        for ticker, last in (('AAA', 110.0), ('BBB', 99.0)):
            insert_bars(self.db, ticker, days, [100.0] * 56 + [last])
        self.db.ticker_daily_info.update_one({'ticker': 'AAA', 'trade_date': {'$regex': '^2026,12,04'}},
                                             {'$set': {'wedge_status': 'pop'}})
        self.db.watchlist.insert_one({'_id': 'BBB'})
        for n, author in enumerate(('ann', 'bob'), 1):
            self.post(n, 'two stocks', author, tickers=['AAA', 'BBB'])
        self.assertEqual(self.lines(subject('甲', view(1, 2), ticker='AAA'), subject('BBB', ticker='BBB')), [
            '【交易员看法】', '$BBB', '- 看多 回踩 10 日线后转强 · 09:55 · Ann https://x.com/1',
            '- 数据 12-08 收盘 99.00，低于 10 日线 99.82 和 20 日线 99.90 · 自选股',
            '甲 $AAA · 2 人 · 看多 2', '- 看多 回踩 10 日线后转强 · 09:55 · Ann https://x.com/1 · Bob https://x.com/2',
            '- 数据 12-08 收盘 110.00，高于 10 日线 101.82 和 20 日线 100.95 · 12-04 Wedge Pop'])

    def test_a_code_the_post_only_looks_like_has_no_signal_of_ours(self):
        for ticker in ('ES', 'SPY'):
            insert_bars(self.db, ticker, weekdays(date(2026, 9, 21), 57), [100.0] * 57)
        self.post(1, 'ES holds 6800, SPY follows')
        self.assertEqual([line[:9] for line in self.lines(subject('甲', ticker='ES'), subject('乙', ticker='SPY'))],
                         ['【交易员看法】', '乙 $SPY', '- 看多 回踩 1', '- 数据 12-0', '其他', '- 看多 甲 $E'])

    def test_a_price_between_its_averages(self):
        insert_bars(self.db, 'AAA', weekdays(date(2026, 9, 21), 57), [100.0] * 47 + [80.0] * 9 + [86.0])
        self.post(1, late=LATE_BY, tickers=['AAA'])
        *_, said, own = self.lines(subject('甲', ticker='AAA'))
        self.assertIn(' · 12-08 · Ann', said)
        self.assertRegex(own, r'收盘 86.00，高于 10 日线 8\d.\d\d，低于 20 日线 8\d.\d\d$')

    def test_strategists_take_no_sides_and_their_disagreement_is_named(self):
        for n, author in enumerate(('ann', 'bob'), 1):
            self.post(n, author=author, desk='macro')
        self.assertEqual(self.lines(subject('通胀', view(1, text='见顶'), view(2, text='再起', stance='bearish'), note='油价')), [
            '【宏观看法】', '通胀 · 2 人', '- 09:55 见顶 · Ann https://x.com/1', '- 09:55 再起 · Bob https://x.com/2',
            '- 分歧 油价'])

    def test_what_the_answer_makes_up_is_left_out(self):
        self.post(1, 'chips', desk='influencers', chart_zh='SMH 日线', tickers=['TSM'])
        got = self.lines(subject('甲', ticker='TSM'), subject('乙', ticker='SMH', note='转多'), subject('丙', ticker='CHIP'),
                         subject('丁', view(0, 2)), subject('戊', view(1, text=' ')), subject(' ', ticker='CHIP'), subject(' '))
        self.assertEqual([line.split('：')[0] for line in got],
                         ['【大V看法】', '乙 $SMH', '- 看多 回踩 10 日线后转强 · 09:55 · Ann https://x.com/1', '- 变化 转多', '其他', '- 看多 甲 $TSM、丙'])

    def test_a_post_told_as_annotated_needs_no_name(self):
        for n in (1, 2):
            self.post(n, ann={'summary_zh': f'摘要 {n}'}, minutes=n)
        views = self.tell(llm())
        self.assertEqual(section_text(views.sections[0])[1:], ['其他', '- 摘要 1 · 09:59 · Ann https://x.com/1', '- 摘要 2 · 09:58 · Ann https://x.com/2'])
        self.assertEqual(views.told['traders'], ['中性（Ann）摘要 1', '中性（Ann）摘要 2'])

    def test_what_most_people_talk_about_comes_first(self):
        for n, author in enumerate(('ann', 'bob'), 1):
            self.post(n, author=author)
        views = self.tell(llm(subject('甲'), subject('乙'), subject('丙', view(1, 2))))
        self.assertEqual([b.group for b in views.sections[0].blocks], ['丙 · 2 人 · 看多 2', '其他'])


class ToldTest(ViewsTestCase):
    def test_a_desk_without_an_answer_is_noted_and_left_to_the_next_mail(self):
        for n, desk in enumerate(('traders', 'influencers'), 1):
            self.post(n, f'by {desk}', author=desk, desk=desk)
        with self.assertLogs('intel.deliver.optional', 'ERROR'):
            views = self.tell(llm(subject('甲'), lost=['by traders']))
        self.assertEqual(([s.heading for s in views.sections], [*views.told]), (['大V看法'], ['macro', 'influencers']))
        self.assertEqual(self.result.skipped, [f'{NO_VIEWS_NOTE}: no_answer: fake: no answer'])
        mails = [mailed('a', T - 3 * HOUR, views={'traders': ['旧'], 'macro': []}), mailed('b', T - HOUR, views=views.told)]
        upsert(self.db, mails[0])
        self.assertEqual(last_told(iter(mails), T - 24 * HOUR), {'traders': T - 3 * HOUR, 'macro': T - HOUR, 'influencers': T - HOUR})
        self.assertEqual(last_told([], START), dict.fromkeys(DESKS, START))
        again = mailed('c', T - HOUR, views={'traders': ['新']}, updates=[
            AlertUpdate(at=T - HOUR, text='attempt via email'), AlertUpdate(at=T - 40 * MINUTE, text='attempt via email')])
        self.assertEqual(last_told([again], START)['traders'], T - 40 * MINUTE)
        self.assertEqual(views_in(mails), {'traders': ['旧'], 'macro': [], 'influencers': views.told['influencers']})
        self.assertEqual(Alert.model_validate(mails[0].model_dump()).views, mails[0].views)

    def test_nothing_to_tell_is_no_section_and_no_request(self):
        client = llm()
        views = self.tell(client)
        self.assertEqual((views.sections, views.told, client.requests), ([], dict.fromkeys(DESKS, []), []))

    def test_posts_left_out_are_no_section(self):
        self.post(1)
        views = self.tell(llm(left_out=[1]))
        self.assertEqual((views.sections, views.told['traders'], self.result.skipped), ([], [], []))

    def test_a_failure_drops_one_section_and_not_the_others(self):
        self.post(1)
        self.post(2, desk='macro')
        with mock.patch('intel.deliver.views.signals', side_effect=ValueError('bad bar')), \
                self.assertLogs('intel.deliver.optional', 'ERROR'):
            views = self.tell(llm(subject('甲')))
        self.assertEqual(([s.heading for s in views.sections], sorted(views.told), self.result.skipped),
                         (['宏观看法'], ['influencers', 'macro'], [f'{NO_VIEWS_NOTE}: bad bar']))

    def test_a_database_that_fails_does_not_stop_the_mail(self):
        with mock.patch('intel.deliver.lists.posts_of_lists', side_effect=ValueError('down')), \
                self.assertLogs('intel.deliver.optional', 'ERROR'):
            views = self.tell(llm())
        self.assertEqual((views.sections, views.told, len(self.result.skipped)), ([], {}, 1))

    def test_the_end_of_the_time_of_the_task_stops_the_requests(self):
        for n in range(1, 21):
            self.post(n, f'{n} ' + 'w' * PART_CHARS)
        client, released, first = llm(left_out=[1]), threading.Event(), iter([True])
        generate, tests = client.generate, set(threading.enumerate())

        def slow(*args, **kwargs):
            if len(client.requests) and next(first, False):
                os.kill(os.getpid(), signal.SIGUSR1)
            got = generate(*args, **kwargs)
            return got if len(client.requests) == 1 or released.wait(60) else None

        def time_is_up(*_):
            raise SoftTimeLimitExceeded()
        self.addCleanup(signal.signal, signal.SIGUSR1, signal.signal(signal.SIGUSR1, time_is_up))
        with mock.patch.object(client, 'generate', slow), mock.patch('intel.deliver.optional.log'):
            with self.assertRaises(SoftTimeLimitExceeded):
                self.tell(client)
            released.set()
            for thread in set(threading.enumerate()) - tests:
                thread.join(60)
        self.assertLessEqual(len(client.requests), 1 + REQUESTS_AT_ONCE)


if __name__ == '__main__':
    unittest.main()
