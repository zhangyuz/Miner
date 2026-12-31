from __future__ import annotations

import re
import unittest
from dataclasses import replace
from unittest import mock

from intel.deliver import render
from intel.deliver import templates as tpl
from intel.deliver.render import NOTHING, SHORTENED, Block, Link, Section, cut, safe_url, section_text

EVIL = '<script>alert(1)</script>"><img src=x onerror=alert(2)>&'


class RenderTest(unittest.TestCase):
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

    def test_cards_show_their_level_and_lines_their_group(self):
        def entry(title, **fields):
            return Block(title, tickers=('XOM',), sources=(Link('CNN', 'https://a.example.com/1'),), **fields)
        page = render.render('h', 'm', [
            *(Section(level, (entry(f'{level}卡', why='一句话', meta='宏观', points=('要点',)),), cards=level)
              for level in ('热门', '升温')),
            Section('其他', (entry('一', label='10:32', group='宏观', why='零'), entry('二', label='10:31', group='宏观'),
                           entry('三', label='10:30', group='公司')), lines=True)], 'ref').html
        shown = [page.index(part) for part in (
            tpl.CARDS['热门'], '热门卡', '>XOM<', '一句话', '要点', '宏观', '>CNN<', tpl.CARDS['升温'], '升温卡', '其他',
            '10:32', '<b>一</b> ', ' 零 ', '10:31', '二 ', '公司', '10:30', '三 ')]
        self.assertEqual(shown, sorted(shown))
        self.assertEqual((page.count('>宏观<'), page.count('>公司<'), page.count('>CNN<')), (3, 1, 5))

    def test_a_line_shows_its_side_in_colour_and_its_reason_below(self):
        block = Block('站上 180', '看多', meta='09:55', sources=(Link('Ann', 'https://x.com/1'),), points=('依据：订单 <1>',),
                      group='英伟达 · 3 人 · 看多 2 · 看空 1')
        spot = Block('美光', '5 人', '财报', '本时段 2 人 · 看空 3')
        section = Section('看法', (block, spot), lines=True)
        self.assertEqual(section_text(section), ['【看法】', '英伟达 · 3 人 · 看多 2 · 看空 1', '- 看多 站上 180 · 09:55 · Ann https://x.com/1',
                                                 '  · 依据：订单 <1>', '- 5 人 美光：财报 · 本时段 2 人 · 看空 3'])
        page = render.render('h', 'm', [section], 'ref').html
        for part in ('英伟达 · 3 人 · <span class="up">看多 2</span> · <span class="down">看空 1</span>',
                     '<td class="time"><span class="up">看多</span></td>', '<div class="more">· 依据：订单 &lt;1&gt;</div>',
                     '<br><small>本时段 2 人 · <span class="down">看空 3</span></small>', ' <small>09:55 · <a href="https://x.com/1">Ann</a></small>'):
            self.assertIn(part, page)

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
                      (Link(EVIL, 'javascript:alert(4)'), link), (EVIL,), group=EVIL)
        page = render.render(EVIL, EVIL, [Section(EVIL, (block,), note=EVIL, **kind) for kind in (
            {}, {'boxed': True}, {'numbered': True}, {'columns': (EVIL, EVIL)}, {'cards': '热门'}, {'lines': True})], EVIL,
            note=EVIL).html
        for tag in ('<script', '<img', 'javascript:'):
            self.assertNotIn(tag, page)
        self.assertEqual((page.count('href='), page.count('href="https://ok.example.com/a?b=&quot;&gt;&lt;script&gt;"')),
                         (6, 6))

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

    def test_a_point_says_nothing_new_when_four_fifths_of_it_were_said(self):
        for text, said, old in (('a b c d e', 'a b c d', True), ('a b c d', 'a b c', False), ('a b c d 5', 'a b c d', False),
                                ('a b c d 1.5', 'a b c d 5.1', False), ('a b c d 1.5', 'd c b a 1.5 x', True)):
            with self.subTest(text, said=said):
                self.assertEqual(render.says_nothing_new(text, ['x', said]), old)

    def test_only_plain_web_addresses_become_links(self):
        self.assertEqual(safe_url(' https://a.example.com/x '), 'https://a.example.com/x')
        for bad in ('JaVaScRiPt:x', 'data:text/html,x', 'ftp://a.example.com', '//a.example.com/x', 'https://', '',
                    'https://a.example.com/a b', 'https://a\n.com', 'https://a.example.com/\u202ex', 'https://[bad'):
            self.assertEqual(safe_url(bad), '', bad)

    def test_a_long_mail_loses_its_points_before_its_entries(self):
        sections = [Section('s', tuple(Block(f'标题{n:03}', points=('细节' * 100,) * 8) for n in range(60)), columns=('主题',))]
        for limit, points in ((60_000, True), (15_000, False), (6_000, False)):
            with self.subTest(limit=limit), mock.patch.object(render, 'GMAIL_CLIPS_ABOVE_BYTES', limit):
                page = render.render('h', 'm', sections, 'ref').html
                self.assertLessEqual(len(page.encode()), limit)
                self.assertIn(SHORTENED, page)
                self.assertEqual(('细节' in page, page.count('标题') == 60), (points, limit > 6_000))

    def test_cards_and_lines_lose_details_but_never_an_entry(self):
        cards, lines = (tuple(Block(f'{name}{n}', sources=(Link('彭博', f'https://{name}.example.com/{n}'),), points=(f'{name}要点',) * 2)
                              for n in range(9)) for name in ('card', 'line'))
        sections = [Section('热门', cards, cards='热门'), Section('其他', lines, lines=True), Section('总结', (Block('盒'),), boxed=True)]
        for limit, kept in ((99_000, (9, 9, 9, 9, 18, 18, 1)), (7_600, (9, 9, 9, 0, 18, 18, 1)), (6_000, (9, 9, 0, 0, 0, 18, 1))):
            with self.subTest(limit=limit), mock.patch.object(render, 'GMAIL_CLIPS_ABOVE_BYTES', limit):
                text = render.render('h', 'm', sections, 'ref').text
                self.assertEqual(tuple(len(re.findall(part, text)) for part in (
                    r'card\d', r'line\d', 'https://card', 'https://line', 'card要点', 'line要点', '盒')), kept)

    def test_a_long_report_loses_links_and_rows_of_tables_but_no_event_no_view_and_no_video(self):
        def section(name, **kind):
            return Section(name, tuple(Block(f'{name}{n}', sources=(Link('彭博', f'https://{name}.example.com/{n}'),)) for n in range(8)), **kind)
        sections = [section('event', numbered=True), section('view', lines=True), replace(section('theme', columns=('主题',)), left_out=2), section('appendix')]
        for limit, kept, left_out in ((99_000, (8, 8, 8, 8, 8), '2'), (11_200, (8, 8, 0, 8, 8), '2'), (9_800, (8, 8, 0, 4, 8), '6'),
                                      (8_800, (8, 8, 0, 1, 8), '9'), (8_000, (8, 8, 8, 8, 8), '2')):
            with self.subTest(limit=limit), mock.patch.object(render, 'GMAIL_CLIPS_ABOVE_BYTES', limit):
                text = render.render('h', 'm', sections, 'ref').text
                self.assertEqual(tuple(len(re.findall(part, text)) for part in (r'event\d', r'view\d', 'https://view', r'theme\d', r'appendix\d')), kept)
                self.assertEqual(re.findall('另有 (.) 条未列出', text), [*left_out])

    def test_a_mail_that_is_too_long_even_when_shortened_goes_out_whole(self):
        entries = tuple(Block(f'看法{n}', points=('依据',)) for n in range(40))
        for kind in ({'lines': True}, {'cards': '热门'}, {'numbered': True}):
            sections = [Section('看法', entries, **kind), Section('主题', tuple(Block(f'主题{n}') for n in range(4)), columns=('主题',))]
            whole = render.render('h', 'm', sections, 'ref')
            with self.subTest(kind), mock.patch.object(render, 'GMAIL_CLIPS_ABOVE_BYTES', 3_000):
                self.assertEqual(render.render('h', 'm', sections, 'ref'), whole)
                self.assertNotIn(SHORTENED, whole.text)

    def test_the_links_of_the_last_lines_go_first(self):
        sections = [Section(name, tuple(Block(f'{name}{n}', sources=(Link('彭博', f'https://{name}.example.com/{n}'),))
                                        for n in range(9)), lines=True) for name in ('one', 'two')]
        for limit, kept in ((99_000, (9, 9)), (3_500, (9, 0)), (3_100, (0, 0))):
            with self.subTest(limit=limit), mock.patch.object(render, 'GMAIL_CLIPS_ABOVE_BYTES', limit):
                text = render.render('h', 'm', sections, 'ref').text
                self.assertEqual((text.count('https://one'), text.count('https://two')), kept)

    def test_a_long_mail_loses_what_matters_least_first(self):
        def blocks(name, points=0):
            return tuple(Block(f'{name}{n}', points=(f'{name}要点' + '长' * 200,) * points) for n in range(4))
        sections = [Section('先看', blocks('盒'), boxed=True), Section('突发', blocks('事件', 2), numbered=True),
                    Section('主题', blocks('主题', 8), columns=('主题',)), Section('附', blocks('视频', 8))]
        for limit, kept in ((60_000, (4, 4, 8, 4, 32, 32)), (37_000, (4, 4, 8, 4, 32, 8)),
                            (32_000, (4, 4, 8, 4, 32, 0)), (25_000, (4, 4, 8, 4, 16, 0)),
                            (11_000, (4, 4, 8, 4, 0, 0)), (8_000, (4, 4, 4, 1, 0, 0)), (5_000, (4, 4, 0, 1, 0, 0))):
            with self.subTest(limit=limit), mock.patch.object(render, 'GMAIL_CLIPS_ABOVE_BYTES', limit):
                text = render.render('h', 'm', sections, 'ref').text
                self.assertEqual(tuple(len(re.findall(part, text)) for part in (
                    r'盒\d', r'事件\d', '事件要点', r'主题\d', '主题要点', '视频要点')), kept)


if __name__ == '__main__':
    unittest.main()
