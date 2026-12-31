from __future__ import annotations

import re
import unittest

from intel.deliver import render, same_news
from intel.deliver import templates as tpl
from intel.deliver.render import NOTHING, Block, Link, Section, cut, safe_url, section_text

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

    def test_only_a_side_of_its_own_is_coloured(self):
        for text, coloured in (('分歧', ['mix']), ('美联储内部分歧 · 2 人 · 看多 1', ['up']), ('看空 2 · 3 人', ['down']),
                               ('多空博弈 · 2 人', []), ('看多期权 · 2 人', [])):
            with self.subTest(text):
                page = render.render('h', 'm', [Section('看法', (Block('正文', group=text),), lines=True)], 'r').html
                self.assertEqual(re.findall('<span class="([a-z]+)">', page), coloured)

    def test_a_table_names_its_columns(self):
        table = Section('判断记录', (Block('核电', cells=('升温', '0.60')),), columns=('主题', '阶段', '分数'))
        self.assertEqual(section_text(table), ['【判断记录】', '- 核电 · 阶段 升温 · 分数 0.60'])
        page = render.render('h', 'm', [table], 'ref').html
        self.assertEqual(page.count('<th '), 3)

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
                self.assertEqual(same_news.repeats(text, ['', said]), repeated)

    def test_a_point_says_nothing_new_when_four_fifths_of_it_were_said(self):
        for text, said, old in (('a b c d e', 'a b c d', True), ('a b c d', 'a b c', False), ('a b c d 5', 'a b c d', False),
                                ('a b c d 1.5', 'a b c d 5.1', False), ('a b c d 1.5', 'd c b a 1.5 x', True)):
            with self.subTest(text, said=said):
                self.assertEqual(same_news.says_nothing_new(text, ['x', said]), old)

    def test_only_plain_web_addresses_become_links(self):
        self.assertEqual(safe_url(' https://a.example.com/x '), 'https://a.example.com/x')
        for bad in ('JaVaScRiPt:x', 'data:text/html,x', 'ftp://a.example.com', '//a.example.com/x', 'https://', '',
                    'https://a.example.com/a b', 'https://a\n.com', 'https://a.example.com/\u202ex', 'https://[bad'):
            self.assertEqual(safe_url(bad), '', bad)

    def test_a_long_mail_goes_out_whole(self):
        def section(name, **kind):
            return Section(name, tuple(Block(f'{name}{n}', sources=(Link('彭博', f'https://{name}.example.com/{n}'),),
                                             points=(f'{name}要点' + '长' * 200,) * 4) for n in range(60)), **kind)
        sections = [section('event', cards='热门'), section('view', lines=True), section('theme', columns=('主题',)), section('video')]
        page = render.render('h', 'm', sections, 'ref')
        for text in (page.text, page.html):
            for name in ('event', 'view', 'theme', 'video'):
                self.assertEqual((len(re.findall(rf'{name}\d', text)), text.count(f'{name}要点')), (60, 240))
            self.assertEqual(text.count('https://event'), 60)


if __name__ == '__main__':
    unittest.main()
