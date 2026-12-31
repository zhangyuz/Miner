from __future__ import annotations

import json
import unittest
from collections import Counter
from datetime import datetime
from pathlib import Path
from unittest import mock

from celery.exceptions import SoftTimeLimitExceeded

from intel.contracts import Item, Listing
from intel.process import ticker_data, tickers
from intel.process.tickers import build_dictionary, link_items, name_forms
from intel.store import get, save_items

from _intel_testdb import IntelDbTestCase

FIXTURES = Path(__file__).resolve().parent / 'fixtures' / 'wp2.2'


def universe_rows() -> list[dict]:
    return json.loads((FIXTURES / 'universe.json').read_text())['rows']


def snapshot_rows() -> list[dict]:
    return [{'ticker': t, 'name': n}
            for t, n in json.loads((FIXTURES / 'universe_snapshot.json').read_text())['rows']]


def symbols(linker, text: str) -> list[str]:
    return [m.symbol for m in linker.link(text)]


class LinkerTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.linker = build_dictionary(universe_rows())

    def check(self, cases: dict[str, list[str]]):
        for text, expected in cases.items():
            with self.subTest(text=text):
                self.assertEqual(symbols(self.linker, text), expected)

    def test_cashtags(self):
        self.check({
            '$TSLA to the moon': ['TSLA'],
            'long $tsla': ['TSLA'],
            '$BRK-B and $BRK.B': ['BRK.B'],
            "$AAPL's buyback": ['AAPL'],
            'paid $5 for it': [],
            'costs US$100': [],
            '$ES_F red': [],
            '$FAKE squeeze': [],
            '$NVDA.': ['NVDA'],
        })
        self.assertEqual([m.source for m in self.linker.link('$TSLA')], ['cashtag'])

    def test_which_symbols_can_mean_something_else(self):
        linker = build_dictionary(snapshot_rows())
        for text, expected in (('$ES holds 7350, $CL falls, $NVDA leads', {'ES', 'CL'}), ('Colgate $CL beats', set()),
                               ('$ZS and $PL run', set()), ('PANW runs, $CRWD too', {'PANW'}), ('$PANW and PANW', set())):
            with self.subTest(text=text):
                self.assertEqual(linker.guessed(text), expected)

    def test_a_code_that_only_the_exchanges_list_is_known_by_its_cashtag(self):
        linker = build_dictionary([{'ticker': 'AAPL', 'name': 'Apple Inc.'}], [
            Listing(symbol=symbol, name=name, etf=etf) for symbol, name, etf in (
                ('TSM', 'Taiwan Semiconductor', False), ('SONY', 'Sony Group', False), ('GLD', 'SPDR Gold', True),
                ('BTC', 'Bitcoin Mini Trust', True), ('DJIA', 'Covered Call', True), ('AAPL', 'Another name', False),
                ('SNAP', 'Snap', False), ('STRK', 'Strategy Inc', False), ('DAX', 'Germany ETF', True),
                ('ASX', 'ASE Technology', False))])
        for text, expected in {'$SONY beats, $GLD falls': ['SONY', 'GLD'], 'SONY beats, GLD falls': [],
                               'Sony Group beats': [], '台积电涨 3%': ['TSM'], 'TSM and TSMC': ['TSM'],
                               'SNAP fraud': [], 'Snapchat settles': ['SNAP'], 'Snap Inc. settles': ['SNAP'],
                               '$STRK airdrop': [], '$DAX falls': [], '$ASX packages chips': ['ASX'],
                               '$BTC and $DJIA at a record': [], '$AAPL': ['AAPL']}.items():
            with self.subTest(text):
                self.assertEqual(symbols(linker, text), expected)
        self.assertEqual((linker.symbols, linker.funds), ({'AAPL'}, {'GLD'}))
        self.assertEqual([linker.company_of[s] for s in ('AAPL', 'SONY')], ['Apple Inc.', 'Sony Group'])

    def test_a_cashtag_of_another_exchange_is_not_the_us_listing(self):
        self.check({
            '$SHOP.TO up 5%': [],
            'long $shop.to': [],
            '$SAP.DE beats': [],
            '$AAPL-L and $TSLA': ['TSLA'],
            '$SHOP.TO lags $SHOP': ['SHOP'],
            '$AAPL.US and $tsla.us': ['AAPL', 'TSLA'],
            '$AAPL.It rocks': ['AAPL'],
        })
        everything = build_dictionary(snapshot_rows())
        for text, expected in {'$GEF.A': ['GEF'], '$BF.A': ['BF.B'], '$GEF.L': []}.items():
            with self.subTest(text=text):
                self.assertEqual(symbols(everything, text), expected)

    def test_names_case_and_boundary(self):
        self.check({
            'Apple beats': ['AAPL'],
            'APPLE BEATS': ['AAPL'],
            "Apple's margins": ['AAPL'],
            '#Nvidia earnings': ['NVDA'],
            'Nvidia and NVIDIA': ['NVDA'],
            'apple pie': [],
            'Pineapple prices': [],
            'metadata leak': [],
            '@Apple_Support help': [],
            'Teslas everywhere': [],
            'eBay and Ebay': ['EBAY'],
            'ebay listing': [],
            'Coca-Cola raises prices': ['KO'],
            'McDonalds and McDonald’s': ['MCD'],
        })
        self.assertEqual([m.source for m in self.linker.link('Apple')], ['name'])

    def test_stoplist(self):
        self.check({
            'Target raised its price target': [],
            'Visa fees jump': [],
            'the Dow fell, Nasdaq down': [],
            'John Williams said': [],
            'Trump says tariffs': [],
            'Powell speaks': [],
            '$TGT beat': ['TGT'],
            'Match Group CEO': ['MTCH'],
            'Trump Media slides': ['DJT'],
        })

    def test_bare_symbols(self):
        self.check({
            'NVDA up 5%': ['NVDA'],
            'PLTR, SOUN and IONQ rip': ['PLTR', 'SOUN', 'IONQ'],
            'ALL IN on semis': [],
            'the CEO said': [],
            'AI capex': [],
            'buy LOW sell high': [],
            'LNG exports': [],
            'BREAKING: NVDA HALTED AFTER HEADLINE': [],
            'ALL IN NOW ON NVDA': [],
        })
        self.assertEqual([m.source for m in self.linker.link('NVDA up')], ['symbol'])
        self.assertEqual([(m.symbol, m.source) for m in self.linker.link('Nvidia, NVDA, then $NVDA')],
                         [('NVDA', 'cashtag')])
        self.assertEqual([m.source for m in self.linker.link('Nvidia, then NVDA')], ['symbol'])

    def test_crypto_collisions(self):
        extra = {'LTC': 'LTC Properties, Inc.', 'SUI': 'Sun Communities, Inc.', 'SEI': 'Solaris Energy',
                 'FET': 'Forum Energy Technologies', 'ATOM': 'Atomera Incorporated',
                 'DASH': 'DoorDash, Inc.', 'SNX': 'TD SYNNEX Corporation', 'ENS': 'EnerSys',
                 'PUMP': 'ProPetro Holding Corp.', 'COMP': 'Compass, Inc.', 'NEO': 'NeoGenomics, Inc.',
                 'AXS': 'AXIS Capital Holdings Limited'}
        linker = build_dictionary(universe_rows() + [{'ticker': t, 'name': n} for t, n in extra.items()])
        for text, expected in {
                '$BTC $ETH $SOL $SUI $SEI $FET all pumping today': [],
                'Alt season: $LTC $DASH $ATOM $STX $SNX $ENS': [],
                '$PUMP token unlock tomorrow, $COMP governance vote': [],
                '$NEO and $AXS airdrop': [],
                '$STX and $WDC rally on storage demand': ['STX', 'WDC'],
                '$LTC raises its dividend': ['LTC'], '$DASH beats on orders': ['DASH'],
                '$BTC up, $COIN and $MSTR follow': ['COIN', 'MSTR']}.items():
            with self.subTest(text=text):
                self.assertEqual(symbols(linker, text), expected)

    def test_chinese(self):
        self.check({
            '英伟达大涨': ['NVDA'],
            '特斯拉NVDA': ['TSLA', 'NVDA'],
            '伯克希尔减持美国银行': ['BRK.B', 'BAC'],
            '苹果很好吃': [],
            '苹果财报': ['AAPL'],
            '苹果和英伟达': ['AAPL', 'NVDA'],
        })

    def test_share_classes_and_aliases(self):
        self.check({
            'Alphabet and Google': ['GOOGL'],
            'Facebook parent': ['META'],
            'Constellation shares': [],
            'Constellation Energy and Constellation Brands': ['CEG', 'STZ'],
            'Fox Corporation': ['FOXA'],
            'BNY Mellon': ['BNY'],
        })

    def test_the_listings_of_one_company_are_one_symbol(self):
        linker = build_dictionary([{'ticker': t, 'name': n} for t, n in (
            ('ABC.B', 'Abacus Corp'), ('ABC-B', ''), ('ABCB', ''), ('DEF.A', 'Defoe Inc'), ('DEFA', 'N/A'),
            ('GHI.A', 'Ghibli Inc'), ('GHIA', 'Ghia Motors'), ('JKLA', 'Jackal Group'), ('JKLK', 'Jackal Group'),
            ('MNO', 'Minnow Holdings'), ('MNOW', 'Minnow Holdings'), ('PQR', 'Piquer Ltd'), ('XYZ', 'Piquer Ltd'))])
        expected = {'ABC-B': 'ABCB', 'ABC.B': 'ABCB', 'DEF.A': 'DEFA', 'GHI.A': 'GHI.A', 'GHIA': 'GHIA', 'JKLK': 'JKLA',
                    'MNOW': 'MNOW', 'XYZ': 'XYZ'}
        self.assertEqual({symbol: linker.canonical(symbol) for symbol in expected}, expected)
        self.assertEqual([linker.lookup_name(n) for n in ('Abacus Corporation', 'Minnow', 'Nobody')],
                         ['ABCB', 'MNO', None])

    def test_a_name_cut_off_by_the_data_source_loses_its_last_word(self):
        for raw, expected in (('Consolidated Water Desalinatio Pla', 'Consolidated Water Desalinatio'),
                              ('Consolidated Water Desalination, In', 'Consolidated Water Desalination'),
                              ('The Consolidated Water', 'Consolidated Water')):
            with self.subTest(raw):
                self.assertEqual(name_forms(raw)[0][0], expected)

    def test_the_company_of_a_code_is_known_when_it_has_a_name(self):
        linker = build_dictionary([{'ticker': 'GOOG', 'name': 'Alphabet Inc.'}, {'ticker': 'GOOGL', 'name': 'Alphabet Inc.'},
                                   {'ticker': 'AAA', 'name': 'N/A'}])
        self.assertEqual(linker.company_of, {'GOOGL': 'Alphabet Inc.'})

    def test_a_word_that_is_also_a_company_needs_more_than_its_capitals(self):
        linker = build_dictionary(universe_rows() + [{'ticker': 'TTRX', 'name': 'Turn Therapeutics Inc.'},
                                                     {'ticker': 'HAS', 'name': 'Hasbro, Inc.'}])
        for text, expected in {'European Gas Prices Rise as Weather Set to Turn Colder': [],
                               'FRAUD HAS NO TIME LIMIT!\nThe finished report is still classified.': [],
                               'Turn Therapeutics files': ['TTRX'], 'Hasbro beats': ['HAS'],
                               '$TTRX and $HAS rally': ['TTRX', 'HAS']}.items():
            with self.subTest(text=text):
                self.assertEqual(symbols(linker, text), expected)

    def test_shouting_disables_case_dependent_names(self):
        self.check({'BREAKING: APPLE TO ACQUIRE PERPLEXITY': [],
                    'BREAKING: NVDA AND AMD HALTED AFTER HEADLINE': [],
                    '英伟达 BREAKING NEWS ALERT TODAY': ['NVDA'],
                    'Apple and AMD rally today': ['AAPL', 'AMD'],
                    "NVIDIA's H200, AMD's MI300X; TSMC's N3": ['NVDA', 'AMD']})

    def test_unicode_and_spacing(self):
        self.check({'Ｎｖｉｄｉａ beats': ['NVDA'],
                    'Bank  of\n\nAmerica cuts': ['BAC'],
                    'ﬁnancial Apple': ['AAPL'],
                    '苹果（AAPL）和特斯拉（TSLA）': ['AAPL', 'TSLA']})
        text = 'x Ｎｖｉｄｉａ and Bank  of America'
        self.assertEqual([text[m.start:m.end] for m in self.linker.find(text)],
                         ['Ｎｖｉｄｉａ', 'Bank  of America'])


class SnapshotLinkerTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.linker = build_dictionary(snapshot_rows())

    def check(self, cases: dict[str, list[str]]):
        for text, expected in cases.items():
            with self.subTest(text=text):
                self.assertEqual(symbols(self.linker, text), expected)

    def test_cashtag_code_and_short_lowercase(self):
        self.check({'const $var = 5; echo $PATH; $HOME/bin; ${TOTAL}': [], 'see $PATH/to/file': [],
                    'export X=$PATH': [], 'TICKER=$TSLA python run.py': [], '$u and $f': [],
                    '$F and $C rally': ['F', 'C'],
                    '$PATH up 5% on earnings': ['PATH'], '$tsla squeeze': ['TSLA'], '$hd': [], '$HD': ['HD'],
                    'export X=1; $TSLA': [], 'const price = 3; $TSLA': []})

    def test_a_named_exchange_or_country_after_a_cashtag_is_another_listing(self):
        self.check({'$SHOP.TSX up 5%': [], '$SHOP:CA up 5%': [], '$SHOP:TSX, $BAC': ['BAC'], '$BAC.LON': [],
                    '$SHOP:CA lags $SHOP': ['SHOP'], '$SHOP:US': ['SHOP'], '$SHOP:CAD exposure': ['SHOP'],
                    '$SHOP.TSXV': [], '$BP.LSE and BAC': ['BAC']})

    def test_a_loss_in_brackets_is_not_code(self):
        self.check({'$BAC EPS $(1.08) vs $(.95) est, $TSLA next': ['BAC', 'TSLA'], 'X=$(date) $TSLA': [],
                    'EPS $(1.08); run $(ls) $TSLA': []})


T0 = datetime(2026, 12, 13, 15, 0)


def item(n: int, text: str, title: str = '', tickers: list[str] | None = None) -> Item:
    return Item(item_id=f'x:{n}', kind='tweet', source_key='x:someone', published_at=T0,
                fetched_at=T0, text=text, title=title, tickers=tickers or [])


class LinkItemsTest(IntelDbTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.linker = build_dictionary(snapshot_rows())

    def get(self, n: int) -> Item:
        return get(self.db, Item, item_id=f'x:{n}')

    def test_each_item_is_linked_once(self):
        save_items(self.db, [item(1, '$NVDA and Apple', tickers=['MSFT']), item(2, 'nothing to see'),
                             item(3, '英伟达大涨', title='Tesla news')])
        self.assertEqual([link_items(self.db, self.linker).saved for _ in range(2)], [3, 0])
        self.assertEqual([self.get(n).tickers for n in (1, 2, 3)], [['MSFT', 'NVDA', 'AAPL'], [], ['TSLA', 'NVDA']])

    def test_an_item_that_breaks_the_linker_is_not_tried_again(self):
        save_items(self.db, [item(1, 'poison'), item(2, '$AAPL')])
        real = self.linker.link
        with mock.patch.object(self.linker, 'link', side_effect=lambda t: 1 / 0 if 'poison' in t else real(t)):
            result = link_items(self.db, self.linker)
        self.assertEqual((result.saved, result.errors), (1, ['x:1: link: ZeroDivisionError; stamped unlinked']))
        self.assertEqual((link_items(self.db, self.linker).saved, self.get(2).tickers), (0, ['AAPL']))

    def test_what_stops_a_round_leaves_the_item_for_the_next(self):
        save_items(self.db, [item(1, '$NVDA')])
        for error, name in ((SoftTimeLimitExceeded(), 'Linker.link'), (RuntimeError('mongo down'), 'set_fields')):
            with mock.patch(f'intel.process.tickers.{name}', side_effect=error), self.assertRaises(type(error)):
                link_items(self.db, self.linker)
        self.assertIn('universe', link_items(self.db, build_dictionary([])).errors[0])
        self.assertIsNone(self.get(1).linked_at)


class LabelledPostsTest(unittest.TestCase):
    ALLOWED_FALSE = {'titlecase': 2, 'bare_traps': 1}
    MIN_FOUND = 130

    @staticmethod
    def counts(rows, name: str) -> tuple[Counter, int, int]:
        linker, false, found, missed = build_dictionary(rows), Counter(), 0, 0
        for sample in json.loads((FIXTURES / name).read_text())['samples']:
            got, expected = set(symbols(linker, sample['text'])), set(sample['expected'])
            false[sample.get('class', '')] += len(got - expected)
            found += len(got & expected)
            missed += len(expected - got)
        return false, found, missed

    def problems(self) -> list[str]:
        false, found, _ = self.counts(snapshot_rows(), 'adversarial.json')
        everyday, _, _ = self.counts(snapshot_rows(), 'labeled_sample.json')
        return [*(k for k, n in false.items() if n > self.ALLOWED_FALSE.get(k, 0)),
                *(['everyday posts'] if everyday.total() else []), *(['found too few'] if found < self.MIN_FOUND
                                                                     else [])]

    def test_everyday_posts(self):
        false, found, missed = self.counts(universe_rows(), 'labeled_sample.json')
        self.assertGreaterEqual(found / (found + false.total()), 0.95)
        self.assertGreaterEqual(found / (found + missed), 0.90)

    def test_adversarial_posts(self):
        self.assertEqual(self.problems(), [])

    def test_each_rule_is_needed(self):
        without = {
            'symbol stoplist': mock.patch.object(ticker_data, 'SYMBOL_STOPLIST', frozenset()),
            'name stoplist': mock.patch.object(ticker_data, 'NAME_STOPLIST', frozenset()),
            'case rule': mock.patch.object(tickers, '_case_ok', lambda *a: True),
            'word boundary': mock.patch.object(tickers, '_is_word_char', lambda c: False),
            'shouting rule': mock.patch.object(tickers.Linker, '_shouting', lambda self, t: False),
            'block phrases': mock.patch.object(ticker_data, 'BLOCK_PHRASES', frozenset()),
            'crypto rule': mock.patch.object(ticker_data, 'CRYPTO_COLLISIONS', frozenset()),
        }
        for name, patch in without.items():
            with self.subTest(name), patch:
                self.assertNotEqual(self.problems(), [])


if __name__ == '__main__':
    unittest.main()
