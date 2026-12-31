from __future__ import annotations

import re
import unittest
from datetime import date, timedelta
from unittest import mock

from intel.contracts import Alert, RoundResult, XAuthor
from intel.deliver.render import Block, Link, section_text
from intel.deliver.views import DESKS, LATE_BY, LONG_POST_CHARS, NOT_TOLD_NOTE, last_told, tell_views, views_in
from intel.store import insert_new, save_items, upsert

from _fake_llm import FakeLLM
from _intel_testdb import IntelDbTestCase
from _mail_kit import T, add_lists, annotation, item, mailed
from _scoring_kit import insert_bars, weekdays

HOUR, MINUTE = timedelta(hours=1), timedelta(minutes=1)
START, NOW = T - HOUR, T
LISTS = {'news': '1', 'traders': '2', 'macro': '3', 'influencers': '4'}


def view(*posts: int, text='回踩 10 日线后转强', stance='bullish', basis='') -> dict:
    return {'posts': [*posts], 'stance': stance, 'text_zh': text, 'basis_zh': basis}


def subject(name: str, *views: dict, ticker='', note='') -> dict:
    return {'subject_zh': name, 'ticker': ticker, 'views': [*(views or [view(1)])], 'note_zh': note}


def llm(*subjects: dict, **options) -> FakeLLM:
    return FakeLLM({'generate': {'views': [{'match': '', 'output': {'subjects': [*subjects]}}]}}, **options)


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

    def tell(self, client: FakeLLM, told=None, most=4):
        return tell_views(self.db, client, dict.fromkeys(DESKS, START), NOW, told or {}, most, self.result)


class PostsTest(ViewsTestCase):
    def read(self, **told) -> str:
        client = llm()
        self.tell(client, told)
        return '\n'.join(prompt for _, prompt in client.requests)

    def test_new_posts_of_members_about_the_market_are_read(self):
        self.post(1, 'first', minutes=59)
        self.post(2, 'late but new', late=LATE_BY + 55 * MINUTE)
        self.post(22, 'just annotated', minutes=0)
        for n, (left_out, fields) in enumerate((
                ('told before', {'minutes': 60}), ('annotated later', {'minutes': -1, 'late': HOUR}), ('an old post', {'late': LATE_BY + HOUR}),
                ('no market', {'ann': {'market_relevant': False}}), ('a repost', {'retweeted_id': 'x:1'}),
                ('also in a list of news', {'list_ids': ['1', '2']}), ('news', {'desk': 'news'})), 3):
            self.post(n, left_out, **fields)
        self.post(20, 'by a stranger', author='guest')
        self.post(21, 'so true', quoted_id='x:20')
        self.assertEqual(self.read().splitlines(), [
            '1. 10:00 Ann：just annotated', '2. 09:55 Ann：so true', '  引用 X 用户：by a stranger', '3. 09:01 Ann：first',
            '4. 12-08 21:00 Ann：late but new'])

    def test_a_post_others_refer_to_is_a_view_of_the_list_its_author_is_in(self):
        self.post(1, 'earlier', author='bob', minutes=9 * 24 * 60)
        self.post(2, 'earlier', desk='macro', minutes=9 * 24 * 60)
        for n, (text, reference) in enumerate((('reposted', 'retweeted_id'), ('quoted', 'quoted_id'),
                                               ('answered', 'reply_to_id')), 3):
            self.post(n, text, author='bob', minutes=n, list_ids=['2', '3'])
            self.post(n + 20, 'no comment', minutes=90, **{reference: f'x:{n}'})
            self.post(n + 10, 'agreed', desk='macro', minutes=30, **{reference: f'x:{n}'})
        client = llm()
        self.tell(client)
        traders, macro = sorted((prompt for _, prompt in client.requests), key=lambda prompt: 'agreed' in prompt)
        self.assertEqual(re.findall('：(.*)', traders), ['reposted', 'quoted', 'answered'])
        self.assertEqual(re.findall('(?m)^.*(Bob|Ann)：(.*)', macro), [('Ann', 'agreed'), ('Bob', 'quoted'), ('Ann', 'agreed')])

    def test_a_fact_the_media_tell_is_left_out_unless_it_comes_with_a_chart(self):
        for n, (text, story, fields) in enumerate((
                ('fact', 'a', {'ann': {'is_fact': True}}), ('opinion', 'a', {}), ('own news', 'b', {'ann': {'is_fact': True}}),
                ('chart', 'a', {'ann': {'is_fact': True}, 'chart_zh': '日线突破\n 180'})), 1):
            self.post(n, text, story=story, **fields)
        save_items(self.db, [item('rss:1', 'a', 'wire.example', summary='同一件事')])
        self.assertEqual([line.split('：')[-1] for line in self.read().splitlines()],
                         ['opinion', 'own news', 'chart', '日线突破 180'])

    def test_long_posts_are_marked_and_what_was_told_comes_first(self):
        self.post(1, 'w' * LONG_POST_CHARS)
        self.post(2, 'w' * (LONG_POST_CHARS - 1), author='bob')
        told, long, short = self.read(traders=['英伟达 旧', '英伟达 新'], macro=['利率']).splitlines()
        self.assertEqual((told, long[:20], short[:13]),
                         ('已经发过的：英伟达 新；英伟达 旧', '1. 09:55 Ann（长文）：www', '2. 09:55 Bob：'))


class SectionTest(ViewsTestCase):
    def lines(self, *subjects: dict, **options) -> list[str]:
        section, = self.tell(llm(*subjects), **options).sections
        return section_text(section)

    def test_the_views_of_a_stock_with_who_said_it_and_when(self):
        self.post(1, '$NVDA breaks out')
        self.post(2, 'w' * LONG_POST_CHARS, author='bob', minutes=7)
        self.post(3, 'NVDA is weak', author='bob', minutes=9)
        views = self.tell(llm(subject('英伟达', view(1, 2, 1, 9, basis='订单'), view(3, text='跌破 170', stance='bearish', basis='短文'),
                                      view(3, text='等财报', stance='neutral'), view(2, text='第四条'), ticker='$nvda', note='x')))
        group = '英伟达 $NVDA · 看多 2 · 看空 1'
        self.assertEqual(views.sections[0].blocks, (
            Block('看多：回踩 10 日线后转强', '09:55', sources=(Link('Ann', 'https://x.com/1'), Link('Bob', 'https://x.com/2')),
                  group=group),
            Block('订单', '依据', group=group),
            Block('看空：跌破 170', '09:51', sources=(Link('Bob', 'https://x.com/3'),), group=group),
            Block('等财报', '09:51', sources=(Link('Bob', 'https://x.com/3'),), group=group)))
        self.assertEqual(views.told, {'macro': [], 'influencers': [], 'traders': [
            '英伟达 $NVDA 看多（Ann、Bob）回踩 10 日线后转强', '英伟达 $NVDA 看空（Bob）跌破 170', '英伟达 $NVDA 中性（Bob）等财报']})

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
            '【交易员看法】', '$BBB', '- 09:55 看多：回踩 10 日线后转强 · Ann https://x.com/1',
            '- 数据 12-08 收盘 99.00，低于 10 日线 99.82 和 20 日线 99.90 · 自选股',
            '甲 $AAA · 看多 2', '- 09:55 看多：回踩 10 日线后转强 · Ann https://x.com/1 · Bob https://x.com/2',
            '- 数据 12-08 收盘 110.00，高于 10 日线 101.82 和 20 日线 100.95 · 12-04 Wedge Pop'])

    def test_a_code_the_post_only_looks_like_has_no_signal_of_ours(self):
        for ticker in ('ES', 'SPY'):
            insert_bars(self.db, ticker, weekdays(date(2026, 9, 21), 57), [100.0] * 57)
        self.post(1, 'ES holds 6800, SPY follows')
        self.assertEqual([line[:4] for line in self.lines(subject('甲', ticker='ES'), subject('乙', ticker='SPY'))],
                         ['【交易员', '甲 $E', '- 09', '乙 $S', '- 09', '- 数据'])

    def test_a_price_between_its_averages(self):
        insert_bars(self.db, 'AAA', weekdays(date(2026, 9, 21), 57), [100.0] * 47 + [80.0] * 9 + [86.0])
        self.post(1, late=LATE_BY, tickers=['AAA'])
        *_, said, own = self.lines(subject('甲', ticker='AAA'))
        self.assertTrue(said.startswith('- 12-08 看多'), said)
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
                         subject('丁', view(0, 2)), subject('戊', view(1, text=' ')), subject(' ', ticker='CHIP'), subject(' '), most=9)
        self.assertEqual([line for line in got if not line.startswith('- 09:55')],
                         ['【大V看法】', '甲 $TSM', '乙 $SMH', '- 变化 转多', '丙'])

    def test_only_so_many_subjects_are_told(self):
        for n, author in enumerate(('ann', 'bob'), 1):
            self.post(n, author=author)
        views = self.tell(llm(subject('甲'), subject('乙'), subject('丙', view(1, 2))), most=2)
        self.assertEqual([b.group for b in views.sections[0].blocks], ['丙 · 看多 2', '甲'])
        self.assertEqual(len(views.told['traders']), 2)


class ToldTest(ViewsTestCase):
    def test_a_desk_without_an_answer_is_noted_and_left_to_the_next_mail(self):
        for n, desk in enumerate(('traders', 'influencers'), 1):
            self.post(n, f'by {desk}', author=desk, desk=desk)
        views = self.tell(llm(subject('甲'), lost=['by traders']))
        self.assertEqual(([s.heading for s in views.sections], [*views.told]), (['大V看法'], ['macro', 'influencers']))
        self.assertEqual(self.result.skipped, [f'{NOT_TOLD_NOTE}: no_answer: fake: no answer'])
        mails = [mailed('a', T - 3 * HOUR, views={'traders': ['旧'], 'macro': []}), mailed('b', T - HOUR, views=views.told)]
        upsert(self.db, mails[0])
        self.assertEqual(last_told(iter(mails), T - 24 * HOUR), {'traders': T - 3 * HOUR, 'macro': T - HOUR, 'influencers': T - HOUR})
        self.assertEqual(last_told([], START), dict.fromkeys(DESKS, START))
        self.assertEqual(views_in(mails), {'traders': ['旧'], 'macro': [], 'influencers': views.told['influencers']})
        self.assertEqual(Alert.model_validate(mails[0].model_dump()).views, mails[0].views)

    def test_nothing_to_tell_is_no_section_and_no_request(self):
        client = llm()
        views = self.tell(client)
        self.assertEqual((views.sections, views.told, client.requests), ([], dict.fromkeys(DESKS, []), []))

    def test_posts_without_a_view_worth_telling_are_no_section(self):
        self.post(1)
        for answer in ([], [subject('甲', view(9))]):
            views = self.tell(llm(*answer))
            self.assertEqual((views.sections, views.told['traders'], self.result.skipped), ([], [], []))

    def test_a_failure_does_not_stop_the_mail(self):
        self.post(1)
        with mock.patch('intel.deliver.views.signals', side_effect=ValueError('bad bar')), \
                self.assertLogs('intel.deliver.views', 'ERROR'):
            views = self.tell(llm(subject('甲')))
        self.assertEqual((views.sections, views.told, len(self.result.skipped)), ([], {}, 1))


if __name__ == '__main__':
    unittest.main()
