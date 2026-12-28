from __future__ import annotations

import os
import re
import unittest
from dataclasses import replace
from datetime import date, datetime, timedelta
from unittest import mock

from intel.config import DEFAULTS
from intel.contracts import (Alert, AlertKind, AlertUpdate, Annotation, Brief, Item, Story, XAuthor, YoutubeVideo,
                             alert_id)
from intel.deliver import brief, render
from intel.deliver.brief import collect
from intel.deliver.email import (NARRATIVE_NOTE, OUTSIDE_WINDOW_NOTE, EmailSender, render_breaking, run_brief,
                                 window_start)
from intel.deliver.mailing import CLAIM_EXPIRES, NO_RECEIVERS_NOTE, SEND_FAILED
from intel.deliver.narrative import MAX_TOP, PROMPT_CHARS, retell
from intel.deliver.render import NOTHING, SHORTENED, Block, Link, Section, cut, safe_url, section_text
from intel.mail import receiver_mark
from intel.process.breaking import BreakingPayload
from intel.scoring.daily import mark_scored
from intel.store import find, get, insert_new, save_items, upsert

from _fake_llm import FakeLLM
from _intel_testdb import IntelDbTestCase

ME, OTHER = 'me@example.com', 'second@example.com'
OPEN = datetime(2026, 12, 9, 13, 30)
CLOSE = datetime(2026, 12, 9, 22, 30)
T = datetime(2026, 12, 9, 15)
EVIL = '<script>alert(1)</script>"><img src=x onerror=alert(2)>&'


def receivers(*addresses):
    return mock.patch.dict(os.environ, {'INTEL_MAIL_RECEIVERS': ', '.join(addresses)})


def annotation(summary: str) -> Annotation:
    return Annotation(lang='en', market_relevant=True, event_type='other', stance='neutral', is_fact=True,
                      breaking_candidate=False, summary_zh=summary, model='fake', annotated_at=T)


def item(item_id: str, story: str | None = None, author='a', at=T, *, summary='', text='text', **fields) -> Item:
    kind, source = {'x': ('tweet', 'xlist:1'), 'yt': ('video', 'yt:c'),
                    'rss': ('news', 'rss:feed')}[item_id.split(':')[0]]
    return Item(item_id=item_id, kind=kind, source_key=source, author=author, published_at=at, text=text,
                story_id=story and f'st_{story:0>12}', ann=annotation(summary) if summary else None,
                **{'fetched_at': at, 'clustered_at': at, **fields})


def story(n: str, authors: int, first=T, last=T, **fields) -> Story:
    return Story(**{'story_id': f'st_{n:0>12}', 'first_seen': first, 'last_seen': last, 'item_count': authors,
                    'author_count': authors, 'source_kinds': ['x_account'], **fields})


def breaking(n: str, at=T, since=None) -> Alert:
    ref = f'st_{n:0>12}'
    return Alert(alert_id=alert_id(AlertKind.BREAKING, ref), kind=AlertKind.BREAKING, ref_id=ref, created_at=at,
                 since=since or at)


def payload(items=(), **fields) -> BreakingPayload:
    subject = story('b1', 4, OPEN, title_zh='紧急降息', breaking_what='降息50基点', breaking_reason='影响全市场',
                    breaking_confirmed_at=OPEN, **fields) if not fields else story('b1', 4, OPEN, **fields)
    return BreakingPayload(f'breaking:{subject.story_id}', subject, tuple(items),
                           {i.item_id: i.author or 'Flash Wire' for i in items}, 'authors',
                           OPEN + timedelta(minutes=5))


class Mailbox:
    def __init__(self, *refused: str):
        self.refused, self.sent = refused, []

    def __call__(self, subject, text, html, to):
        self.sent.append((to, subject, text, html))
        return not set(to) & set(self.refused)

    def to(self) -> list[str]:
        return [address for to, *_ in self.sent for address in to]


def brief_llm(**kwargs) -> FakeLLM:
    told = {'top': [{'headline_zh': '核电升温', 'effect_zh': '利好电力股'}],
            'entries': [{'number': 1, 'headline_zh': '短标题', 'line_zh': '为何重要'}]}
    return FakeLLM({'generate': {'brief': [{'match': '', 'output': told}]}}, **kwargs)


class RenderTest(unittest.TestCase):
    def test_a_breaking_mail_says_what_happened_why_it_matters_and_who_reports_it(self):
        news = item('rss:1', author='', title='Fed cuts', text='The Federal Reserve', tickers=['JPM'],
                    url='https://wire.example.com/1')
        mail = render_breaking(payload(items=[news, item('x:9', author='Alice', text='Cut now')]))
        self.assertEqual(mail.subject, '【突发】紧急降息')
        self.assertEqual(mail.text.splitlines(), [
            '紧急降息', '突发 · 已确认 · 12-09 08:35 ET', '',
            '- 发生什么：降息50基点', '- 为何重要：影响全市场', '- 相关股票：$JPM', '',
            '【来源】', '- Flash Wire · 12-09 10:00 ET：Fed cuts https://wire.example.com/1',
            '- Alice · 12-09 10:00 ET：Cut now', '',
            '首次 12-09 08:30 ET · 4 位作者 · 由多位作者触发', '',
            'Miner 情报 · st_0000000000b1 · 只发给本人，请勿转发'])
        unsure = render_breaking(payload(title_zh='传闻'))
        self.assertEqual((unsure.subject, unsure.text.splitlines()[1]),
                         ('【突发·未确认】传闻', '突发 · 未确认 · 12-09 08:35 ET'))
        self.assertNotIn('发生什么', unsure.text)

    def test_a_breaking_mail_says_when_only_one_author_reports_it(self):
        for authors, badge in ((['Alice', 'Alice'], '单一来源'), (['Alice', 'Bob'], '已确认')):
            posts = [item(f'x:{n}', author=who, text=f'post {n}') for n, who in enumerate(authors)]
            sent = replace(payload(items=posts, title_zh='传闻', breaking_confirmed_at=OPEN), trigger='flash')
            lines = render_breaking(sent).text.splitlines()
            self.assertEqual((lines[1], lines[-3]), (f'突发 · {badge} · 12-09 08:35 ET',
                                                     '首次 12-09 08:30 ET · 4 位作者 · 由单条快讯触发'))

    def test_a_breaking_mail_does_not_repeat_what_another_source_says(self):
        posts = [item(f'x:{n}', author=who, text=text) for n, (who, text) in enumerate([
            ('wire', 'BREAKING: Trump will not sign the chip export bill https://t.co/a1'),
            ('echo', 'Trump: I will not sign chip export bill https://t.co/b2'),
            ('other', 'Nvidia rises 3% after hours https://t.co/c3' + '。长文' * 99)])]
        mail = render_breaking(payload(items=posts)).text
        self.assertEqual([who in mail for who in ('wire', 'echo', 'other')], [True, False, True])
        self.assertLess(max(map(len, mail.splitlines())), 160)

    def test_an_entry_reads_from_headline_to_sources(self):
        entry = Block('标题', label='频道 · 12-09', why='一句话', meta='9 位作者', url='https://a.example.com/v',
                      tickers=('LMT', 'CVX'), rows=(('看多', '原油'),), sources=(Link('CNN', 'https://a.example.com/1'),
                                                                          Link('外汇交易员')), points=('要点',))
        self.assertEqual(section_text(Section('热门事件', (entry, Block('二')), note='按讨论人数', numbered=True)), [
            '【热门事件】按讨论人数', '1. 频道 · 12-09：标题 https://a.example.com/v', '  一句话', '  $LMT $CVX',
            '  看多：原油', '  9 位作者 · CNN https://a.example.com/1 · 外汇交易员', '  - 要点', '2. 二'])
        page = render.render('h', 'm', [Section('s', (entry,), numbered=True)], 'ref').html
        self.assertRegex(page, r'<td [^>]*>1</td>')
        shown = [page.index(part) for part in ('频道 · 12-09', '>标题<', '一句话', 'LMT', '看多', '9 位作者', '>CNN<', '要点')]
        self.assertEqual(shown, sorted(shown))

    def test_a_table_names_its_columns(self):
        table = Section('判断记录', (Block('核电', cells=('升温', '0.60')),), columns=('主题', '阶段', '分数'), left_out=2)
        self.assertEqual(section_text(table), ['【判断记录】', '- 核电 · 阶段 升温 · 分数 0.60', '  另有 2 条未列出'])
        page = render.render('h', 'm', [table], 'ref').html
        self.assertEqual((page.count('<th '), page.count('另有 2 条未列出')), (3, 1))

    def test_a_section_without_entries_is_left_out_of_the_mail(self):
        page = render.render('h', 'm', [Section('空'), Section('满', (Block('a'),))], 'ref')
        self.assertEqual(('空' in page.html + page.text, NOTHING in page.html + page.text), (False, False))
        empty = render.render('h', 'm', [Section('空')], 'ref')
        self.assertEqual((NOTHING in empty.html, NOTHING in empty.text), (True, True))

    def test_text_from_the_web_cannot_add_markup_links_or_headers(self):
        link = Link(EVIL, 'https://ok.example.com/a?b="><script>')
        block = Block(EVIL, EVIL, EVIL, EVIL, 'javascript:alert(3)', (EVIL,), ((EVIL, EVIL),), (EVIL,),
                      (Link(EVIL, 'javascript:alert(4)'), link), (EVIL,))
        page = render.render(EVIL, EVIL, [Section(EVIL, (block,), note=EVIL, rows=((EVIL, EVIL),), **kind) for kind in (
            {}, {'boxed': True}, {'numbered': True}, {'columns': (EVIL, EVIL)})], EVIL, badge=EVIL, note=EVIL).html
        for tag in ('<script', '<img', 'javascript:'):
            self.assertNotIn(tag, page)
        self.assertEqual((page.count('href='), page.count('href="https://ok.example.com/a?b=&quot;&gt;&lt;script&gt;"')),
                         (4, 4))
        subject = render_breaking(payload(title_zh='第一行\r\nBcc: x@example.com' + '长' * 200)).subject
        self.assertNotRegex(subject, r'[\r\n]')
        self.assertLessEqual(len(subject), render.TITLE_CHARS)

    def test_invisible_characters_are_removed(self):
        hidden = map(chr, [*range(0x202a, 0x202f), *range(0x2066, 0x206a), *range(0x200b, 0x2010), 0xfeff,
                           *range(0x80, 0xa0)])
        self.assertEqual(cut(f'a{"".join(hidden)}b', 50), 'ab')

    def test_a_text_repeats_another_when_a_quarter_of_the_shorter_one_is_the_same(self):
        for said, text, repeated in (
                ('fed cuts rates today', 'gold and fed up traders in a long text', True),
                ('fed cuts rates again today', 'gold and fed up traders in a long text', False),
                ('gold and fed up traders in a long text', 'Fed cuts rates today', True),
                ('see https://a.example/fed', 'https://a.example/fed again', False),
                ('🔥🔥', 'fed cuts rates', False), ('fed cuts rates', '🔥🔥', False)):
            with self.subTest(said=said, text=text):
                self.assertEqual(render.repeats(text, ['', said]), repeated)

    def test_only_plain_web_addresses_become_links(self):
        self.assertEqual(safe_url(' https://a.example.com/x '), 'https://a.example.com/x')
        for bad in ('JaVaScRiPt:x', 'data:text/html,x', 'ftp://a.example.com', '//a.example.com/x', 'https://', '',
                    'https://a.example.com/a b', 'https://a\n.com', 'https://a.example.com/\u202ex', 'https://[bad'):
            self.assertEqual(safe_url(bad), '', bad)

    def test_a_long_mail_loses_its_points_before_its_entries(self):
        sections = [Section('s', tuple(Block(f'标题{n:03}', points=('细节' * 100,) * 8) for n in range(60)))]
        for limit, points in ((60_000, True), (15_000, False), (6_000, False)):
            with self.subTest(limit=limit), mock.patch.object(render, 'GMAIL_CLIPS_ABOVE_BYTES', limit):
                page = render.render('h', 'm', sections, 'ref').html
                self.assertLessEqual(len(page.encode()), limit)
                self.assertIn(SHORTENED, page)
                self.assertEqual(('细节' in page, page.count('标题') == 60), (points, limit > 6_000))

    def test_a_long_mail_loses_what_matters_least_first(self):
        def blocks(name, points=0):
            return tuple(Block(f'{name}{n}', points=(f'{name}要点' + '长' * 200,) * points) for n in range(4))
        sections = [Section('先看', blocks('盒'), boxed=True), Section('突发', blocks('事件', 2), numbered=True),
                    Section('主题', blocks('主题', 8), columns=('主题',)), Section('附', blocks('视频', 8))]
        for limit, kept in ((60_000, (4, 4, 8, 4, 32, 32)), (40_000, (4, 4, 8, 4, 32, 8)),
                            (32_000, (4, 4, 8, 4, 32, 0)), (25_000, (4, 4, 8, 4, 16, 0)),
                            (8_000, (4, 4, 8, 0, 0, 0)), (6_000, (4, 4, 4, 0, 0, 0)), (4_000, (4, 4, 0, 0, 0, 0))):
            with self.subTest(limit=limit), mock.patch.object(render, 'GMAIL_CLIPS_ABOVE_BYTES', limit):
                text = render.render('h', 'm', sections, 'ref').text
                self.assertEqual(tuple(len(re.findall(part, text)) for part in (
                    r'盒\d', r'事件\d', '事件要点', r'主题\d', '主题要点', '视频要点')), kept)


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
                         ['突发', '热门事件', '视频观点'])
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

    def test_a_breaking_event_is_listed_once_from_its_burst_on(self):
        burst = T + timedelta(hours=3)
        insert_new(self.db, [
            story('1', 9, T - timedelta(days=2), burst, title_zh='降息'),
            story('2', 0, burst, burst, merged_into='st_000000000001'), story('3', 2, title_zh='未确认'),
            breaking('2', burst + timedelta(minutes=5), burst), breaking('1', burst + timedelta(minutes=9)), breaking('3')])
        save_items(self.db, [item(f'x:8{n}', '1', who, at, text=text) for n, (who, at, text) in enumerate([
            ('chat1', T, 'gold'), ('chat2', T + timedelta(hours=1), 'oil'), ('flash', burst, 'rate cut'),
            ('wire', burst + timedelta(minutes=1), 'dollar falls')])])
        greeting = annotation('圣诞快乐').model_copy(update={'market_relevant': False})
        save_items(self.db, [item('x:90', '1', 'joker', burst).model_copy(update={'ann': greeting}),
                             item('x:91', '1', 'echo', burst, text='yen soars', retweeted_id='x:82')])
        early, cut_ = self.sections()['突发']
        self.assertEqual((early.title, cut_.title), ('未确认', '降息'))
        self.assertEqual([s.name for s in cut_.sources], ['Flash', 'Wire'])
        self.assertEqual(self.titles('热门事件'), [])

    def test_a_breaking_event_never_stands_without_a_source(self):
        noise = annotation('降息').model_copy(update={'market_relevant': False})
        for name, post in (('older than the burst', item('rss:1', '1', '', T - timedelta(minutes=1), summary='降息')),
                           ('found irrelevant later', item('rss:1', '1', '').model_copy(update={'ann': noise}))):
            with self.subTest(name):
                self.db.intel_story.delete_many({})
                self.db.intel_item.delete_many({})
                self.db.intel_alert.delete_many({})
                insert_new(self.db, [story('1', 1), breaking('1')])
                save_items(self.db, [post.model_copy(update={'url': 'https://wire.example.com/1'})])
                block, = self.sections()['突发']
                self.assertEqual((block.title, block.meta, block.sources),
                                 ('降息', '1 位作者', (Link('feed', 'https://wire.example.com/1'),)))

    def test_a_breaking_event_without_known_words_in_its_title_is_no_top_story_too(self):
        insert_new(self.db, [story('1', 3, title_zh='🔥'), breaking('1')])
        save_items(self.db, [item(f'x:{n}', '1', f'who{n}') for n in range(3)])
        self.assertEqual((self.titles('突发'), self.titles('热门事件')), (['🔥'], []))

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

    def test_of_many_alerts_a_merged_event_costs_no_other_its_place(self):
        insert_new(self.db, [story('1', 3, title_zh='甲'), story('2', 3, title_zh='乙'),
                             story('3', 0, merged_into='st_000000000002'), breaking('1', T),
                             *(breaking(n, T + timedelta(minutes=int(n))) for n in '23')])
        with mock.patch.object(brief, 'MAX_BREAKING', 2):
            self.assertEqual(self.titles('突发'), ['甲', '乙'])


    def test_of_too_many_the_newest_are_shown_and_of_equal_stories_the_one_with_more_posts(self):
        later = T + timedelta(hours=1)
        insert_new(self.db, [
            story('1', 3, title_zh='早'), breaking('1'), story('2', 3, title_zh='晚'), breaking('2', later),
            story('3', 3, title_zh='少'), story('4', 3, title_zh='多'),
            *(YoutubeVideo(video_id=name, channel_id='UCx', title=name, published_at=at, summarized_at=later,
                           url=f'https://www.youtube.com/watch?v={name}', summary_zh='摘要')
              for name, at in (('old', T), ('new', later)))])
        newest = annotation('注释').model_copy(update={'annotated_at': later + timedelta(hours=1)})
        save_items(self.db, [item('yt:short', title='short').model_copy(update={'ann': newest}),
                             *(item(f'x:{s}{n}', s, f'who{n % 3}') for s, posts in (('3', 3), ('4', 9)) for n in range(posts))])
        with mock.patch.multiple(brief, MAX_BREAKING=1, MAX_TOP_STORIES=1):
            self.assertEqual((self.titles('突发'), self.titles('热门事件')), (['晚'], ['多']))
        for limit in (3, 1):
            self.assertEqual(list(brief.recent_videos(self.db, OPEN, CLOSE, limit)),
                             ['short', 'new:full', 'old:full'][:limit])


class NarrativeTest(unittest.TestCase):
    SECTIONS = [Section('突发', numbered=True),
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
        self.assertEqual(retell('h', [Section('突发')], Broken()), ([Section('突发')], True))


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


class EmailSenderTest(IntelDbTestCase):
    def send(self, mailbox, given, *to) -> bool:
        with receivers(*to):
            return EmailSender(self.db, FakeLLM(), mailbox).send(given)

    def test_a_refused_receiver_is_tried_again_alone(self):
        alert = payload()
        insert_new(self.db,
                   [Alert(alert_id=alert.alert_id, kind=AlertKind.BREAKING, ref_id=alert.story.story_id, created_at=T)])
        mailbox = Mailbox(OTHER)
        for mailed in ([ME, OTHER], [OTHER]):
            mailbox.sent.clear()
            self.assertEqual((self.send(mailbox, alert, ME, OTHER), mailbox.to()), (False, mailed))
        mailbox.refused = ()
        self.assertTrue(self.send(mailbox, alert, ME, OTHER))
        self.assertEqual(get(self.db, Alert, alert_id=alert.alert_id).mailed_to,
                         [receiver_mark(ME), receiver_mark(OTHER)])

    def test_an_alert_that_was_mailed_is_not_mailed_to_a_new_receiver(self):
        alert, mailbox = payload(), Mailbox()
        upsert(self.db,
               Alert(alert_id=alert.alert_id, kind=AlertKind.BREAKING, ref_id=alert.story.story_id, created_at=T,
                     channels=['email']))
        self.assertTrue(self.send(mailbox, alert, ME))
        self.assertEqual(mailbox.sent, [])

    def test_without_receivers_the_alert_goes_to_the_log(self):
        with receivers():
            sender = EmailSender(self.db, FakeLLM(), mock.Mock(side_effect=AssertionError))
        self.assertEqual((sender.channel, sender.send(payload())), ('log', True))


if __name__ == '__main__':
    unittest.main()
