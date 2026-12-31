from __future__ import annotations

import unittest
from datetime import timedelta

from intel.contracts import Source
from intel.deliver.hotspots import HEADING, SHOWN
from intel.deliver.lists import NO_SPOTS_NOTE
from intel.deliver.render import section_text
from intel.store import set_fields

from _fake_llm import FakeLLM
from _mail_kit import T
from test_views import START, ViewsTestCase

DAY = 24 * 60
PEOPLE = 'abcdefghij'


def spots(stocks=(), themes=(), **options) -> FakeLLM:
    return FakeLLM({'generate': {
        'views': [{'output': {'subjects': [], 'left_out': [*range(1, 99)]}}],
        'hot_spots': [{'output': {'stocks': [{'ticker': t, 'name_zh': name, 'talk_zh': talk} for t, name, talk in stocks],
                                  'themes': [{'theme_zh': name, 'talk_zh': talk, 'posts': [*posts]}
                                             for name, talk, posts in themes]}}]}}, **options)


class HotSpotsTest(ViewsTestCase):
    def setUp(self):
        super().setUp()
        self.db.intel_source.update_many({}, {'$set': {'added_at': T - timedelta(days=3)}})
        self.number = 0

    def say(self, people: str, ticker='', minutes=5, desk='traders', stance='neutral', of_ticker='', **fields):
        for author in people:
            self.number += 1
            mentions = [{'symbol': ticker, 'source': 'llm', 'stance': of_ticker or stance}] if ticker else []
            self.post(self.number, f'post {self.number}', author, desk, minutes, tickers=[ticker] if ticker else [],
                      ann={'summary_zh': f'摘要 {self.number}', 'tickers': mentions, 'stance': stance}, **fields)

    def lines(self, client: FakeLLM) -> list[str]:
        return [line for s in self.tell(client).sections if s.heading == HEADING for line in section_text(s)[1:]]

    def test_people_are_counted_and_not_posts(self):
        self.say('abc', 'NVDA', stance='bullish')
        self.say('aa', 'NVDA', minutes=90, stance='bearish')
        self.say('d', 'NVDA', minutes=DAY - 1, desk='macro', stance='bearish')
        self.say('ae', 'NVDA', minutes=DAY + 1, desk='influencers')
        self.say('fghi', 'NVDA', minutes=2 * DAY + 1)
        self.say('ab', 'TSLA')
        self.assertEqual(self.lines(spots([('NVDA', '英伟达', '订单和 170 支撑'), ('TSLA', '特斯拉', '交付')])), [
            '- 4 人 英伟达：订单和 170 支撑 $NVDA · 前一天 2 人 · 本时段 3 人 · 看多 3 · 看空 1'])

    def test_this_period_is_the_one_of_the_mail_also_when_a_list_was_not_told_in_the_last_one(self):
        self.say('abc', 'NVDA')
        self.say('d', 'NVDA', minutes=90)
        got = self.tell(spots(), since={'macro': START - 3 * timedelta(hours=1)}).sections
        self.assertIn('本时段 3 人', section_text(got[0])[1])

    def test_the_side_is_the_one_on_the_stock_and_not_on_the_market(self):
        self.say('abc', 'NVDA', stance='bearish', of_ticker='bullish')
        self.assertEqual(self.lines(spots()), ['- 3 人 NVDA $NVDA · 前一天 0 人 · 本时段 3 人 · 看多 3'])
        self.assertEqual(self.lines(spots(themes=[('芯片', '新品', (1, 2, 3))]))[1:], ['- 3 人 芯片：新品 · 前一天 0 人 · 本时段 3 人 · 看空 3'])

    def test_of_two_with_as_many_people_the_one_of_this_period_comes_first(self):
        self.say('ab', 'AAPL', minutes=90)
        self.say('c', 'AAPL')
        self.say('def', 'MU')
        self.assertEqual([line.split()[3] for line in self.lines(spots())], ['MU', 'AAPL'])

    def test_a_theme_is_counted_by_the_posts_the_model_names(self):
        self.say('abc', desk='macro')
        self.say('dh', minutes=DAY + 5, desk='macro')
        self.say('efg', minutes=70, desk='macro')
        self.assertEqual(self.lines(spots(themes=[
            ('降息', '3 月还是 6 月', (1, 2, 3, 4, 7, 9, 0)), ('油价', '供应', (1, 2)), ('银行', '拨备', (4, 5, 6))])), [
            '- 4 人 降息：3 月还是 6 月 · 前一天 1 人 · 本时段 3 人'])

    def test_what_most_talk_about_comes_first_and_the_list_is_short(self):
        for n in range(SHOWN + 1):
            self.say(PEOPLE[:3 + n % 4], f'S{chr(65 + n)}')
        lines = self.lines(spots())
        self.assertEqual((len(lines), [int(line.split()[1]) for line in lines]), (SHOWN, sorted([3, 4, 5, 6] * 2, reverse=True)))

    def test_without_an_answer_the_stocks_are_still_counted(self):
        self.say('abc', 'NVDA')
        self.db.ticker.insert_one({'ticker': 'NVDA', 'name': 'NVIDIA Corporation'})
        for client in (spots(refuse=['hot_spots']), spots([('NVDA', ' ', ' '), ('AAPL', '苹果', '新机')])):
            self.assertEqual(self.lines(client), ['- 3 人 NVDA $NVDA · 前一天 0 人 · 本时段 3 人'])
        self.assertEqual(self.result.skipped, [f'{NO_SPOTS_NOTE}: refused: fake refusal'])

    def test_the_day_before_is_left_out_while_a_list_is_new(self):
        self.say('abc', 'NVDA')
        set_fields(self.db, Source, {'key': 'xlist:2'}, added_at=T - timedelta(hours=47))
        self.assertEqual(self.lines(spots()), ['- 3 人 NVDA $NVDA · 本时段 3 人'])

    def test_a_few_people_or_none_in_the_period_are_no_hot_spot_and_no_request(self):
        for people, minutes, asked in (('abab', 5, ['views']), ('cdef', 61, [])):
            self.db.intel_item.delete_many({})
            self.say(people, 'NVDA', minutes=minutes)
            client = spots()
            self.assertEqual((self.lines(client), [purpose for purpose, _ in client.requests]), ([], asked))

    def test_the_question_has_the_posts_about_the_market_of_two_days(self):
        self.say('abc', 'NVDA')
        self.say('d', minutes=DAY + 5)
        self.say('e', minutes=DAY + 5, retweeted_id='x:99')
        self.post(20, 'chat', ann={'market_relevant': False})
        self.db.ticker.insert_many([{'ticker': 'NVDA', 'name': 'NVIDIA Corporation'}, {'ticker': 'MU', 'name': 'Micron'}])
        self.say('g', minutes=2 * DAY + 5)
        client = spots()
        self.tell(client)
        self.assertEqual([prompt.splitlines() for purpose, prompt in client.requests if purpose == 'hot_spots'], [[
            '股票：NVDA（NVIDIA Corporation）', '最近 24 小时：', '1. 摘要 1', '2. 摘要 2', '3. 摘要 3', '再前一天：', '4. 摘要 4']])


if __name__ == '__main__':
    unittest.main()
