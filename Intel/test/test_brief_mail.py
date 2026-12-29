from __future__ import annotations

import unittest
from datetime import date, datetime, timedelta
from unittest import mock

from intel.config import DEFAULTS
from intel.contracts import Alert, AlertKind, AlertUpdate, Brief, XAuthor, YoutubeVideo
from intel.deliver import brief
from intel.deliver.brief import collect
from intel.deliver.brief_mail import NARRATIVE_NOTE, OUTSIDE_WINDOW_NOTE, run_brief, window_start
from intel.deliver.mailing import CLAIM_EXPIRES, NO_RECEIVERS_NOTE, SEND_FAILED
from intel.deliver.narrative import MAX_TOP, retell
from intel.deliver.render import Block, Link, Section
from intel.llm.ask import PROMPT_CHARS
from intel.scoring.daily import mark_scored
from intel.store import find, get, insert_new, save_items

from _fake_llm import FakeLLM
from _intel_testdb import IntelDbTestCase
from _mail_kit import ME, OPEN, OTHER, Mailbox, T, annotation, breaking, item, mailed, receivers, story

CLOSE = datetime(2026, 12, 9, 22, 30)


def brief_llm(**kwargs) -> FakeLLM:
    told = {'top': [{'headline_zh': '核电升温', 'effect_zh': '利好电力股'}],
            'entries': [{'number': 1, 'headline_zh': '短标题', 'line_zh': '为何重要'}]}
    return FakeLLM({'generate': {'brief': [{'match': '', 'output': told}]}}, **kwargs)


class CollectTest(IntelDbTestCase):
    def setUp(self):
        super().setUp()
        insert_new(self.db, [XAuthor(username=who, display_name=who.title(), updated_at=T)
                             for who in ('alice', 'carol', 'erin', 'eve', 'dan', 'flash', 'wire')])

    def sections(self, start=OPEN, end=CLOSE) -> dict[str, tuple[Block, ...]]:
        return {s.heading: s.blocks for s in collect(self.db, DEFAULTS, start, end)}

    def titles(self, heading: str, **window) -> list[str]:
        return [b.title for b in self.sections(**window)[heading]]

    def test_the_stories_of_the_window_by_authors_with_one_post_per_author(self):
        insert_new(self.db, [story('a', 5, title_zh='标题甲'), story('b', 3), story('c', 1), story('e', 9),
                             story('d', 9, title_zh='旧事', first=T - timedelta(days=1))])
        save_items(self.db, [
            item('x:1', 'a', 'alice', summary='甲摘要', url='https://x.com/alice/status/1'),
            item('x:2', 'a', 'alice', T + timedelta(minutes=1), summary='同作者'),
            item('x:3', 'a', 'bob', T + timedelta(minutes=2), retweeted_id='x:1'),
            item('x:4', 'a', 'carol', T + timedelta(minutes=3), url='javascript:alert(1)', text='carol text'),
            item('x:5', 'a', 'erin', T + timedelta(minutes=4), summary='第三人的说法'),
            item('x:30', 'a', 'gil', T + timedelta(minutes=5), summary='甲摘要'),
            item('x:70', 'b', 'eve', T - timedelta(minutes=1), text='not annotated yet'),
            item('x:6', 'b', 'dan', summary='美联储降息', url='https://x.com/dan/status/6'),
            item('rss:7', 'b', '', T + timedelta(minutes=1), summary='黄金大涨'),
            *(item(f'x:7{n}', 'b', 'dan', T + timedelta(minutes=n), summary='美联储降息') for n in range(1, 5)),
            item('x:8', 'c', 'gus', summary='只有一人'),
            *(item(f'x:9{n}', 'd', f'old{n}', T - timedelta(days=1), summary='昨天报过') for n in range(5)),
            item('x:99', 'd', 'old0', T, summary='余波'),
            *(item(f'x:5{n}', 'e', f'late{n}', T - timedelta(days=9), summary='补抓的旧文', clustered_at=T)
              for n in range(9))])
        self.assertEqual([s.heading for s in collect(self.db, DEFAULTS, OPEN, CLOSE) if s.numbered],
                         ['热门事件', '视频观点'])
        first, second = self.sections()['热门事件']
        self.assertEqual((first.title, first.meta, second.title), ('标题甲', '4 位作者', '美联储降息'))
        self.assertEqual(first.sources, (Link('Alice', 'https://x.com/alice/status/1'), Link('Carol'), Link('Erin')))
        self.assertEqual(first.points, ('甲摘要', 'carol text', '第三人的说法'))
        self.assertEqual([s.name for s in second.sources], ['Eve', 'Dan', 'feed'])
        self.assertEqual(second.points, ('not annotated yet', '黄金大涨'))
        self.assertEqual(self.titles('热门事件', start=OPEN - timedelta(hours=1), end=OPEN), [])

    def test_a_story_is_told_once_however_many_say_it(self):
        insert_new(self.db, [story('a', 4)])
        save_items(self.db, [item(f'x:{n}', 'a', f'who{n}', T + timedelta(minutes=n), summary=text) for n, text in enumerate([
            '特朗普宣布不会签署芯片出口法案，称其严重损害美中关系。', '特朗普表示不会签署芯片出口法案，因为损害美中关系。',
            '中方回应：将采取坚决反制措施。', '中方称将采取坚决的反制措施作为回应。'])])
        block, = self.sections()['热门事件']
        self.assertEqual(block.points, ('中方回应：将采取坚决反制措施。',))

    def test_a_story_names_the_tickers_that_a_quarter_of_its_authors_name(self):
        insert_new(self.db, [story('a', 8, title_zh='芯片走私')])
        save_items(self.db, [item(f'x:{n}', 'a', f'who{n % 8}', T + timedelta(minutes=n), tickers=tickers)
                             for n, tickers in enumerate([['SMCI', 'NVDA']] * 2 + [['NVDA']] * 5 + [[], ['ABNB'], ['ABNB']])])
        block, = self.sections()['热门事件']
        self.assertEqual(block.tickers, ('NVDA', 'ABNB', 'SMCI'))
        self.db.intel_item.update_one({'item_id': 'x:9'}, {'$set': {'tickers': []}})
        self.assertEqual(self.sections()['热门事件'][0].tickers, ('NVDA', 'SMCI'))

    def test_a_post_that_got_its_story_after_the_brief_is_in_the_next_one(self):
        insert_new(self.db, [story('a', 3, title_zh='事件')])
        save_items(self.db, [item(f'x:{n}', 'a', f'who{n}', CLOSE - timedelta(minutes=5),
                                  clustered_at=CLOSE + timedelta(minutes=1)) for n in range(2)])
        later = {'start': CLOSE, 'end': CLOSE + timedelta(hours=15)}
        self.assertEqual([self.titles('热门事件', **window) for window in ({}, later)], [[], ['事件']])

    def test_what_has_nothing_to_do_with_the_market_and_videos_are_no_top_story(self):
        insert_new(self.db, [story('a', 3), story('b', 2)])
        greeting = annotation('圣诞快乐').model_copy(update={'market_relevant': False})
        save_items(self.db, [
            *(item(f'x:{n}', 'a', f'who{n}').model_copy(update={'ann': greeting}) for n in range(3)),
            item('x:8', 'b', 'dan', summary='新闻'), item('yt:v', 'b', '频道', title='视频', summary='视频摘要')])
        self.assertEqual(self.titles('热门事件'), [])

    def hot(self, *titles: str) -> None:
        insert_new(self.db, [story(str(n), 3, title_zh=title) for n, title in enumerate(titles, 1)])
        save_items(self.db, [item(f'x:{n}{who}', str(n), f'who{who}')
                             for n in range(1, len(titles) + 1) for who in range(3)])

    def test_an_event_that_was_mailed_is_no_top_story(self):
        self.hot('降息', '金价', '原油')
        insert_new(self.db, [story('9', 0, merged_into='st_000000000001')])
        for name, alert, listed in (
                ('mailed since the last report', breaking('1'), ['金价', '原油']),
                ('mailed the day before', breaking('1', OPEN - timedelta(hours=40)), ['金价', '原油']),
                ('merged since', breaking('9'), ['金价', '原油']),
                ('only logged, as nobody gets mails', breaking('1', mailed_to=[], channels=['log']), ['金价', '原油']),
                ('never sent', breaking('1', mailed_to=[], status='failed'), ['降息', '金价', '原油']),
                ('only on Discord', breaking('1', mailed_to=[], channels=['discord']), ['降息', '金价', '原油'])):
            with self.subTest(name):
                self.db.intel_alert.delete_many({})
                insert_new(self.db, [alert])
                self.assertCountEqual(self.titles('热门事件'), listed)

    def test_an_event_that_a_digest_told_is_no_top_story(self):
        self.hot('特朗普称几乎所有芯片产自台湾', '布伦特原油收于90美元')
        told = '芯片言论：19:27 特朗普称几乎所有芯片都产自台湾，台湾外交部批评。\n比特币：18:47 比特币升破4.9万美元。'
        for fields, listed in (({'body': told}, ['布伦特原油收于90美元']),
                               ({'body': told, 'mailed_to': [], 'status': 'failed'},
                                ['布伦特原油收于90美元', '特朗普称几乎所有芯片产自台湾'])):
            self.db.intel_alert.delete_many({})
            insert_new(self.db, [mailed('d', kind=AlertKind.DIGEST, **fields)])
            self.assertCountEqual(self.titles('热门事件'), listed)

    def test_words_from_several_lines_of_a_digest_make_no_told_event(self):
        self.hot('苹果股息')
        insert_new(self.db, [mailed('d', kind=AlertKind.DIGEST, body='手机：苹果下调指引\n软件：微软上调股息')])
        self.assertEqual(self.titles('热门事件'), ['苹果股息'])

    def test_an_event_that_an_earlier_brief_listed_is_no_top_story(self):
        self.hot('核电', '', '原油')
        insert_new(self.db, [story('8', 0, merged_into='st_000000000001'), story('9', 2),
                             mailed('close:2026-12-08', OPEN, AlertKind.BRIEF),
                             Brief(kind='close', day='2026-12-08', created_at=OPEN, subject='s', text='t',
                                   story_ids=['st_000000000008', 'st_000000000009'])])
        save_items(self.db, [item('x:9', '9', 'wire', T - timedelta(days=1), summary='美联储宣布紧急降息50基点'),
                             item('x:29', '2', 'who0', T - timedelta(minutes=1), summary='美联储宣布降息50基点')])
        self.assertEqual(self.titles('热门事件'), ['原油'])

    def test_a_mailed_event_without_known_words_in_its_title_is_no_top_story_too(self):
        insert_new(self.db, [story('1', 3, title_zh='🔥'), breaking('1')])
        save_items(self.db, [item(f'x:{n}', '1', f'who{n}') for n in range(3)])
        self.assertEqual(self.titles('热门事件'), [])

    def test_an_event_that_fell_into_two_stories_is_listed_once(self):
        insert_new(self.db, [story('1', 3, title_zh='美国对古巴发动精确打击'), breaking('1'),
                             *(story(n, 3) for n in 'abcd')])
        save_items(self.db, [item(f'x:{k}{n}', s, f'who{n}', summary=text) for k, (s, text) in enumerate((
            ('a', '星座能源宣布核电供电大单'), ('b', '星座能源宣布与云厂商签订核电供电协议'), ('c', '美国对古巴发动精确打击'),
            ('d', '星座能源股价大跌'))) for n in range(5 - k)])
        self.assertEqual(self.titles('热门事件'), ['星座能源宣布核电供电大单', '星座能源股价大跌'])

    def test_breaking_events_take_no_place_of_the_top_stories(self):
        insert_new(self.db, [*(story(f'c{n}', 20 + n) for n in range(3)), *(breaking(f'c{n}') for n in range(3)),
                             *(story(f'a{n}', 9 - n, title_zh=title) for n, title in enumerate(('金价', '原油', '美元')))])
        save_items(self.db, [item(f'x:{k}{n}{m}', f'{k}{n}', f'who{m}') for k in 'ca' for n in range(3)
                             for m in range(9 if k == 'c' else 5 - n)])
        with mock.patch.object(brief, 'MAX_TOP_STORIES', 2):
            self.assertEqual(self.titles('热门事件'), ['金价', '原油'])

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
        full, short = self.sections()['附：视频要点全文']
        self.assertEqual((full.title, full.label, full.why, full.rows, full.points),
                         ('视频甲', '频道 · 12-09', '长摘要', (), said))
        self.assertEqual((short.title, short.why, short.points), ('视频乙', '注释摘要', ()))


    def test_of_too_many_the_newest_are_shown_and_of_equal_stories_the_one_with_more_posts(self):
        later = T + timedelta(hours=1)
        insert_new(self.db, [
            story('3', 3, title_zh='少'), story('4', 3, title_zh='多'),
            *(YoutubeVideo(video_id=name, channel_id='UCx', title=name, published_at=at, summarized_at=later,
                           url=f'https://www.youtube.com/watch?v={name}', summary_zh='摘要')
              for name, at in (('old', T), ('new', later)))])
        newest = annotation('注释').model_copy(update={'annotated_at': later + timedelta(hours=1)})
        save_items(self.db, [item('yt:short', title='short').model_copy(update={'ann': newest}),
                             *(item(f'x:{s}{n}', s, f'who{n % 3}') for s, posts in (('3', 3), ('4', 9)) for n in range(posts))])
        with mock.patch.object(brief, 'MAX_TOP_STORIES', 1):
            self.assertEqual(self.titles('热门事件'), ['多'])
        for limit in (3, 1):
            self.assertEqual(list(brief.recent_videos(self.db, OPEN, CLOSE, limit)),
                             ['short', 'new:full', 'old:full'][:limit])


class NarrativeTest(unittest.TestCase):
    SECTIONS = [Section('视频观点', numbered=True),
                Section('热门事件', (Block('Oklo 与云厂商签署二十年购电协议。', meta='3 位作者', points=('首座反应堆提前',),
                                     sources=(Link('CNN', 'https://a.example.com'),)),
                                 Block('金价新高', points=('央行买入',), facts=('只给模型',))), numbered=True),
                Section('活跃主题', (Block('核电', cells=('升温',), tickers=('OKLO',)),), columns=('主题', '阶段')),
                Section('附：视频要点全文', (Block('视频', points=('很长',)),))]

    def test_the_model_gets_the_facts_and_numbers_to_answer_with(self):
        client = brief_llm()
        retell('收盘日报', self.SECTIONS, client)
        (purpose, prompt), = client.requests
        self.assertEqual((purpose, prompt.splitlines()[1:]), ('brief', [
            '热门事件：', '1. Oklo 与云厂商签署二十年购电协议。（3 位作者）：首座反应堆提前', '2. 金价新高：央行买入；只给模型',
            '活跃主题：', '- 核电 · 阶段 升温 $OKLO']))
        retell('h', [Section('s', (Block('长' * 299),) * (PROMPT_CHARS // 299), numbered=True)], client)
        cut_short = client.requests[1][1]
        self.assertTrue(PROMPT_CHARS - 310 < len(cut_short) <= PROMPT_CHARS)
        self.assertEqual({len(line.split('. ')[1]) for line in cut_short.splitlines()[2:]}, {299})

    def test_what_matters_most_comes_first_and_entries_get_short_headlines(self):
        (top, _, events, themes, _), written = retell('收盘日报', self.SECTIONS, brief_llm())
        self.assertEqual((top.heading, top.boxed, top.blocks), ('先看这 1 条', True, (Block('核电升温', why='利好电力股'),)))
        self.assertEqual([(b.title, b.why, b.meta, b.points) for b in events.blocks],
                         [('短标题', '为何重要', '3 位作者', ()), ('金价新高', '', '', ('央行买入',))])
        self.assertEqual((events.blocks[0].sources, themes, written), (self.SECTIONS[1].blocks[0].sources, self.SECTIONS[2], True))

    def test_an_answer_out_of_line_does_no_harm(self):
        long = {'headline_zh': '长' * 999, 'effect_zh': '长' * 999}
        client = FakeLLM({'generate': {'brief': [{'match': '', 'output': {
            'top': [{'headline_zh': ' ', 'effect_zh': 'x'}, *[long] * 9],
            'entries': [{'number': n, 'headline_zh': title, 'line_zh': line} for n, title, line in (
                (7, '无此条', 'x'), (1, '只有标题', ''), (2, '', '仍在涨'))]}}]}})
        (top, _, events, *_), _ = retell('h', self.SECTIONS, client)
        self.assertEqual(len(top.blocks), MAX_TOP)
        self.assertLess(len(top.blocks[0].title + top.blocks[0].why), 200)
        self.assertEqual([(b.title, b.why, b.points) for b in events.blocks],
                         [('只有标题', '', ('首座反应堆提前',)), ('金价新高', '仍在涨', ())])

    def test_an_answer_that_counts_again_in_each_section_is_not_joined(self):
        lines = [{'number': n, 'headline_zh': f'第 {n} 条', 'line_zh': 'x'} for n in (1, 1, 2)]
        client = FakeLLM({'generate': {'brief': [{'match': '', 'output': {
            'top': [{'headline_zh': '要点', 'effect_zh': 'x'}], 'entries': lines}}]}})
        self.assertEqual(retell('h', self.SECTIONS, client)[0][1:], self.SECTIONS)

    def test_without_an_answer_the_sections_stay_as_they_are(self):
        class Broken(FakeLLM):
            def generate(self, *args, **kwargs):
                raise RuntimeError('sdk bug')
        blank = FakeLLM({'generate': {'brief': [{'match': '', 'output': {'top': [], 'entries': []}}]}})
        for client in (brief_llm(available=False), brief_llm(refuse=['brief']), blank, Broken()):
            self.assertEqual(retell('h', self.SECTIONS, client), (self.SECTIONS, False))
        self.assertEqual(retell('h', [Section('空')], Broken()), ([Section('空')], True))


class SendBriefTest(IntelDbTestCase):
    def setUp(self):
        super().setUp()
        insert_new(self.db, [story('a', 3, title_zh='核电<b>升温</b>')])
        save_items(self.db, [item(f'x:{n}', 'a', f'who{n}') for n in range(3)])
        mark_scored(self.db, '20261209')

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
            subject, '今天 08:30 至今天 17:30（美东时间）', '', '【先看这 1 条】', '- 核电升温', '  利好电力股']))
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

    def test_a_run_outside_the_send_window_neither_sends_nor_claims(self):
        mailbox = Mailbox()
        for kind, now in (('close', datetime(2026, 12, 9, 13)), ('premarket', datetime(2026, 12, 12, 13, 30)),
                          ('premarket', datetime(2026, 12, 9, 23))):
            with receivers(ME):
                result = run_brief(kind, self.db, DEFAULTS, brief_llm(), mailbox, now)
            self.assertEqual((result.ok, result.saved, result.skipped), (True, 0, [OUTSIDE_WINDOW_NOTE]))
        self.assertEqual((mailbox.sent, find(self.db, Alert, {})), ([], []))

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
        result = self.close(mailbox, to=(), client=brief_llm(available=False))
        self.assertEqual((result.ok, result.saved, result.skipped), (True, 1, [NARRATIVE_NOTE, NO_RECEIVERS_NOTE]))
        self.assertEqual((mailbox.sent, self.alert().channels), ([], ['log']))

    def test_the_close_report_starts_where_the_premarket_mail_ended(self):
        day, late = date(2026, 12, 9), OPEN + timedelta(minutes=75)
        self.assertEqual(window_start('close', self.db, DEFAULTS, day), OPEN)
        with receivers(ME):
            run_brief('premarket', self.db, DEFAULTS, brief_llm(), Mailbox(), late)
        self.assertEqual(window_start('close', self.db, DEFAULTS, day), late)

    def premarket(self, mailbox, now, to=(ME,)):
        with receivers(*to):
            return run_brief('premarket', self.db, DEFAULTS, brief_llm(available=False), mailbox, now)

    def more_posts(self, at):
        insert_new(self.db, [story('b', 3, title_zh='金价')])
        save_items(self.db, [item(f'x:{at:%d%H%M}{s}{n}', s, f'who{n}', at) for s in 'ab' for n in range(3)])

    def test_an_event_of_an_earlier_brief_is_not_listed_again(self):
        morning, mailbox = datetime(2026, 12, 10, 13, 30), Mailbox()
        self.close(mailbox, client=brief_llm(available=False))
        self.more_posts(morning - timedelta(hours=1))
        self.premarket(mailbox, morning)
        evening, brief_ = (mail[2] for mail in mailbox.sent)
        self.assertIn('核电', evening)
        self.assertIn('1. 金价', brief_)
        self.assertNotIn('核电', brief_)
        self.assertEqual([b.story_ids for b in find(self.db, Brief, {}, sort=[('created_at', 1)])],
                         [['st_00000000000a'], ['st_00000000000b']])

    def test_an_event_of_a_brief_that_nobody_got_is_listed(self):
        mailbox = Mailbox()
        self.close(Mailbox(ME), client=brief_llm(available=False))
        for morning in (datetime(2026, 12, 10, 13, 30), datetime(2026, 12, 11, 13, 30)):
            self.more_posts(morning - timedelta(hours=1))
            self.premarket(mailbox, morning)
        self.assertEqual(['核电' in mail[2] for mail in mailbox.sent], [True, False])

    def test_an_event_that_only_a_second_attempt_listed_is_new_to_the_others(self):
        mailbox, later = Mailbox(OTHER), CLOSE + timedelta(minutes=30)
        self.close(mailbox, to=(ME, OTHER), client=brief_llm(available=False))
        self.more_posts(CLOSE + timedelta(minutes=10))
        mailbox.refused = ()
        self.close(mailbox, later, (ME, OTHER), brief_llm(available=False))
        self.premarket(mailbox, datetime(2026, 12, 10, 13, 30), (ME, OTHER))
        self.assertEqual([(to, '金价' in text, '核电' in text) for to, _, text, _ in mailbox.sent], [
            ([ME], False, True), ([OTHER], False, True), ([OTHER], True, True), ([ME], True, False),
            ([OTHER], True, False)])

    def test_an_attempt_that_reached_nobody_told_nothing(self):
        mailbox, morning = Mailbox(), datetime(2026, 12, 10, 13, 30)
        self.close(Mailbox(ME), client=brief_llm(available=False))
        self.more_posts(CLOSE + timedelta(minutes=10))
        self.close(mailbox, CLOSE + timedelta(minutes=30), client=brief_llm(available=False))
        self.more_posts(morning - timedelta(hours=1))
        self.premarket(mailbox, morning)
        self.assertEqual([('金价' in text, '核电' in text) for _, _, text, _ in mailbox.sent], [(True, True), (False, False)])

    def test_the_second_attempt_of_a_brief_lists_the_same_events(self):
        mailbox = Mailbox(OTHER)
        for minutes in (0, 30):
            self.close(mailbox, CLOSE + timedelta(minutes=minutes), (ME, OTHER), brief_llm(available=False))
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
        for monday, after_friday in ((date(2026, 3, 9), datetime(2026, 3, 6, 22, 15)),
                                     (date(2026, 11, 2), datetime(2026, 10, 30, 21, 15))):
            self.assertEqual(start(monday), after_friday)


if __name__ == '__main__':
    unittest.main()
