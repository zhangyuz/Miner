import unittest
from datetime import datetime

from intel.config import DEFAULTS
from intel.contracts import Source
from intel.ingest import news

NOW = datetime(2026, 12, 24, 23, 0)


def halt(symbol='VRNS', name='Varonis Systems Inc', code='T12', date='12/24/2026', time='16:50:00.000',
         market='NASDAQ') -> str:
    return (f'<item><title>{symbol}</title><pubDate>Thu, 24 Dec 2026 05:00:00 GMT</pubDate>'
            f'<ndaq:HaltDate>{date}</ndaq:HaltDate><ndaq:HaltTime>{time}</ndaq:HaltTime>'
            f'<ndaq:IssueSymbol>{symbol}</ndaq:IssueSymbol><ndaq:IssueName>{name}</ndaq:IssueName>'
            f'<ndaq:Market>{market}</ndaq:Market><ndaq:ReasonCode>{code}</ndaq:ReasonCode><ndaq:ResumptionDate />'
            '<description><![CDATA[<table><tr><td>VRNS</td></tr></table>]]></description></item>')


def halt_items(*halts: str, now=NOW):
    body = ('<?xml version="1.0"?><rss version="2.0" xmlns:ndaq="http://www.nasdaqtrader.com/"><channel>'
            f'<title>NASDAQTrader.com</title>{"".join(halts)}</channel></rss>').encode()
    source = Source(key='rss:nasdaq_halts', kind='rss', name='Nasdaq Trade Halts', added_at=NOW,
                    url='https://www.nasdaqtrader.com/rss.aspx?feed=tradehalts')
    return news.entries_to_items(news.parse_feed(body), source, DEFAULTS.news, now)


class HaltTest(unittest.TestCase):
    def test_a_halt_names_the_company_the_reason_and_the_time(self):
        [item] = halt_items(halt())
        self.assertEqual(item.title, 'Trading halt: Varonis Systems Inc ($VRNS), additional information requested '
                                     'by the exchange')
        self.assertEqual(item.text, 'Trading in Varonis Systems Inc ($VRNS, NASDAQ) was halted at 16:50 ET on '
                                    '2026-12-24: additional information requested by the exchange (code T12).')
        self.assertEqual(item.published_at, datetime(2026, 12, 24, 21, 50))
        self.assertEqual((item.author, item.lang, item.date_estimated), ('nasdaqtrader.com', 'en', False))
        self.assertTrue(item.url.startswith('https://www.nasdaqtrader.com/'))

    def test_pauses_for_volatility_and_new_issues_are_left_out(self):
        others = ('LUDP', 'LUDS', 'M', 'T5', 'IPO1', 'MWC1', 'D', '')
        self.assertEqual(halt_items(*(halt(code=code) for code in others)), [])

    def test_one_item_per_halt_whatever_happens_to_it_later(self):
        first, news_out, next_day, other = (item.item_id for item in (
            *halt_items(halt(code='T1')), *halt_items(halt(code='T2')),
            *halt_items(halt(date='12/23/2026')), *halt_items(halt(symbol='SMTI'))))
        self.assertEqual(first, news_out)
        self.assertEqual(len({first, next_day, other}), 3)

    def test_a_broken_halt_does_not_hide_the_others(self):
        without_market = halt().replace('<ndaq:Market>NASDAQ</ndaq:Market>', '')
        for broken in (halt(time='soon'), without_market):
            with self.subTest(broken), self.assertLogs(news.__name__, level='WARNING'):
                got = halt_items(broken, halt(symbol='SMTI', name='Sanara MedTech Inc.'))
                self.assertEqual(len(got), 1)
                self.assertIn('$SMTI', got[0].title)

    def test_a_changed_format_fails_the_feed(self):
        for changed in (halt(date='2026-12-24'), halt(time='4:50 PM'), halt().replace('ndaq:ReasonCode', 'ndaq:Code')):
            with self.subTest(changed), self.assertLogs(news.__name__, level='WARNING'), \
                    self.assertRaisesRegex(ValueError, 'can be read'):
                halt_items(halt(code='LUDP'), changed)


if __name__ == '__main__':
    unittest.main()
