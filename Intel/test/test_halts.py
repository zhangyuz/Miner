import unittest
from datetime import datetime

from intel.contracts import Source
from intel.ingest import news
from intel.ingest.entries import entry_id

NOW = datetime(2026, 12, 24, 23, 0)
COLUMNS = 'Halt Date,Halt Time,Symbol,Name,Exchange,Reason,Resume Date,NYSE Resume Time'


def halt(symbol='VRNS', name='"""Varonis Systems, Inc."""', reason='News Pending', date='2026-12-24', time='16:50:00',
         exchange='Nasdaq', resumed=',') -> str:
    return f'{date},{time},{symbol},{name},{exchange},{reason},{resumed}'


def table(*halts: str, columns=COLUMNS):
    return news.parse_feed('\r\n'.join([columns, *halts]).encode())


def halt_items(*halts: str):
    source = Source(key='rss:nyse_halts', kind='rss', name='NYSE Trade Halts', added_at=NOW)
    return news.entries_to_items(table(*halts), source, NOW)


class HaltTest(unittest.TestCase):
    def test_a_halt_names_the_company_the_reason_and_the_time(self):
        [item] = halt_items(halt())
        self.assertEqual(item.title, 'Trading halt: Varonis Systems, Inc. ($VRNS), news pending')
        self.assertEqual(item.text, 'Trading in Varonis Systems, Inc. ($VRNS, Nasdaq) was halted at 16:50 ET on 2026-12-24: news pending.')
        self.assertEqual(item.published_at, datetime(2026, 12, 24, 21, 50))
        self.assertEqual((item.author, item.lang, item.date_estimated), ('nyse.com', 'en', False))
        self.assertTrue(item.url.startswith('https://www.nyse.com/'))

    def test_only_halts_about_a_company_are_told(self):
        others = ('LULD Pause', 'LULD pause', 'Corporate Action', 'Merger Effective', 'New Security Offering', 'ETF Component Prices', '')
        told = ('News pending', 'News Released', 'News dissemination', 'Regulatory Concern')
        items = halt_items(*(halt(symbol=f'S{n}', reason=reason) for n, reason in enumerate((*others, *told))))
        self.assertEqual(sorted(item.title.split('), ')[1] for item in items),
                         ['news dissemination', 'news pending', 'news released', 'regulatory concern'])

    def test_one_item_and_one_original_per_halt_whatever_happens_to_it_later(self):
        changes = (halt(), halt(reason='News Released', resumed='2026-12-24,17:30:00'), halt(date='2026-12-23'), halt(symbol='SMTI'),
                   halt(time='17:45:00'))
        halted, resumed, day_before, other, again = (halt_items(change)[0].item_id for change in changes)
        self.assertEqual(halted, resumed)
        self.assertEqual(len({halted, day_before, other, again}), 4)
        self.assertEqual([entry_id(e) for e in table(*changes).entries], [halted, resumed, day_before, other, again])

    def test_a_halt_of_long_ago_is_no_news(self):
        self.assertEqual(halt_items(halt(date='2025-12-04'), halt(reason='LULD Pause')), [])

    def test_a_broken_halt_does_not_hide_the_others(self):
        for broken in (halt(time='soon'), '2026-12-24,16:50:00,VRNS'):
            with self.subTest(broken), self.assertLogs(news.__name__, level='WARNING'):
                [item] = halt_items(broken, halt(symbol='SMTI', name='Sanara MedTech Inc.'))
                self.assertIn('$SMTI', item.title)

    def test_a_letter_that_cannot_be_read_does_not_hide_the_table(self):
        [entry] = news.parse_feed(f'{COLUMNS}\r\n{halt(name="Nestlé")}'.encode('latin-1')).entries
        self.assertEqual((entry['Symbol'], entry['Name']), ('VRNS', 'Nestl\ufffd'))

    def test_a_changed_table_fails_the_feed(self):
        for changed in (halt(date='12/24/2026'), halt(time='4:50 PM')):
            with self.subTest(changed), self.assertLogs(news.__name__, level='WARNING'), \
                    self.assertRaisesRegex(ValueError, 'can be read'):
                halt_items(halt(reason='LULD Pause', date='12/24/2026'), changed)
        with self.assertRaisesRegex(ValueError, 'not a feed'):
            table(halt(), columns=COLUMNS.replace('Halt Date', 'Date'))


if __name__ == '__main__':
    unittest.main()
