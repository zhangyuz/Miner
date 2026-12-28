import json
import unittest
from unittest import mock
from pathlib import Path
from intel.config import DEFAULTS
from datetime import datetime

from celery.exceptions import SoftTimeLimitExceeded
from intel.contracts import Item
from intel.process import ticker_data, tickers
from intel.process.tickers import audit, build_dictionary, link_items
from intel.store import find, get, save_items

from _intel_testdb import IntelDbTestCase

FIXTURES = Path(__file__).resolve().parent / 'fixtures' / 'wp2.2'
CFG = DEFAULTS.tickers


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
        cls.linker = build_dictionary(universe_rows(), CFG)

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
        everything = build_dictionary(snapshot_rows(), CFG)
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
        linker = build_dictionary(universe_rows() + [{'ticker': t, 'name': n} for t, n in extra.items()],
                                  CFG)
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
        cls.linker = build_dictionary(snapshot_rows(), CFG)

    def check(self, cases: dict[str, list[str]]):
        for text, expected in cases.items():
            with self.subTest(text=text):
                self.assertEqual(symbols(self.linker, text), expected)

    def test_cashtag_code_and_short_lowercase(self):
        self.check({'const $var = 5; echo $PATH; $HOME/bin; ${TOTAL}': [], 'see $PATH/to/file': [],
                    'export X=$PATH': [], 'TICKER=$TSLA python run.py': [], '$u and $f': [], '$F and $C rally': ['F', 'C'],
                    '$PATH up 5% on earnings': ['PATH'], '$tsla squeeze': ['TSLA'], '$hd': [], '$HD': ['HD'],
                    'export X=1; $TSLA': [], 'const price = 3; $TSLA': []})

    def test_a_named_exchange_or_country_after_a_cashtag_is_another_listing(self):
        self.check({'$SHOP.TSX up 5%': [], '$SHOP:CA up 5%': [], '$SHOP:TSX, $BAC': ['BAC'], '$BAC.LON': [],
                    '$SHOP:CA lags $SHOP': ['SHOP'], '$SHOP:US': ['SHOP'], '$SHOP:CAD exposure': ['SHOP'],
                    '$SHOP.TSXV': [], '$BP.LSE and BAC': ['BAC']})

    def test_a_loss_in_brackets_is_not_code(self):
        self.check({'$BAC EPS $(1.08) vs $(.95) est, $TSLA next': ['BAC', 'TSLA'], 'X=$(date) $TSLA': [],
                    'EPS $(1.08); run $(ls) $TSLA': []})


class AuditTest(unittest.TestCase):
    def test_audit(self):
        linker = build_dictionary(universe_rows(), CFG)
        words = {'apple', 'oracle', 'target', 'ford', 'lucid', 'zzz', 'snow', 'hood'}
        report = audit(linker, words, acronyms={'IBM', 'CEO'})
        self.assertEqual(report['single_word_names'], [('Apple', 'AAPL'), ('Lucid', 'LCID'),
                                                       ('Oracle', 'ORCL')])
        self.assertEqual(report['bare_symbols'], ['HOOD', 'IBM', 'SNOW'])
        self.assertIn(('Lockheed', 'LMT'), report['curated_missing'])
        self.assertNotIn(('Google', 'GOOGL'), report['curated_missing'])
        multi = audit(linker, {'bank', 'of', 'america', 'home', 'depot', 'morgan', 'stanley'})
        self.assertIn(('Bank of America', 'BAC'), multi['multi_word_names'])
        self.assertIn(('Home Depot', 'HD'), multi['multi_word_names'])
        self.assertNotIn(('Morgan Stanley', 'MS'), multi['multi_word_names'])


SMALL = DEFAULTS.model_copy(update={'tickers': CFG.model_copy(update={'min_universe': 50})})
T0 = datetime(2026, 12, 13, 15, 0)


def item(n: int, text: str, title: str = '', tickers: list[str] | None = None) -> Item:
    return Item(item_id=f'x:{n}', kind='tweet', source_key='x:someone', published_at=T0,
                fetched_at=T0, text=text, title=title, tickers=tickers or [])


class LinkItemsTest(IntelDbTestCase):
    def setUp(self):
        super().setUp()
        self.db['ticker'].insert_many([dict(r) for r in universe_rows()])

    def test_link_items_merges_and_marks(self):
        save_items(self.db, [item(1, '$NVDA and Apple', tickers=['MSFT']),
                             item(2, 'nothing to see'),
                             item(3, '英伟达大涨', title='Tesla news')])
        result = link_items(self.db, SMALL)
        self.assertTrue(result.ok, result.errors)
        self.assertEqual(result.saved, 3)
        self.assertEqual(get(self.db, Item, item_id='x:1').tickers, ['MSFT', 'NVDA', 'AAPL'])
        self.assertEqual(get(self.db, Item, item_id='x:2').tickers, [])
        self.assertEqual(get(self.db, Item, item_id='x:3').tickers, ['TSLA', 'NVDA'])
        self.assertEqual(find(self.db, Item, {'linked_at': None}), [])
        self.assertEqual([(m.symbol, m.source) for m in result.mentions['x:1']],
                         [('NVDA', 'cashtag'), ('AAPL', 'name')])
        self.assertEqual(result.mentions['x:2'], [])
        self.assertEqual([m.symbol for m in result.mentions['x:3']], ['TSLA', 'NVDA'])

    def test_second_round_links_nothing(self):
        save_items(self.db, [item(1, '$NVDA')])
        link_items(self.db, SMALL)
        first = get(self.db, Item, item_id='x:1')
        again = link_items(self.db, SMALL)
        self.assertEqual((again.ok, again.saved, again.mentions), (True, 0, {}))
        self.assertEqual(get(self.db, Item, item_id='x:1'), first)

    def test_batches_until_done(self):
        save_items(self.db, [item(n, f'$AAPL {n}') for n in range(7)])
        cfg = SMALL.tickers.model_copy(update={'batch_size': 2, 'max_batches': 3})
        result = link_items(self.db, SMALL.model_copy(update={'tickers': cfg}))
        self.assertEqual(result.saved, 6)
        self.assertEqual(len(find(self.db, Item, {'linked_at': None})), 1)

    def test_poison_item_is_stamped_once(self):
        save_items(self.db, [item(1, '$NVDA'), item(2, 'poison'), item(3, '$AAPL')])
        linker = build_dictionary(self.db, SMALL.tickers)
        real = linker.link

        def link(text):
            if 'poison' in text:
                raise ValueError('bad text')
            return real(text)

        with mock.patch.object(linker, 'link', side_effect=link):
            first = link_items(self.db, SMALL, linker)
        self.assertFalse(first.ok)
        self.assertIn('x:2', first.errors[0])
        self.assertEqual(first.saved, 2)
        self.assertIsNotNone(get(self.db, Item, item_id='x:2').linked_at)
        self.assertEqual(get(self.db, Item, item_id='x:3').tickers, ['AAPL'])
        again = link_items(self.db, SMALL)
        self.assertEqual((again.ok, again.saved), (True, 0))

    def test_a_time_limit_stops_the_round_and_leaves_the_item_pending(self):
        save_items(self.db, [item(1, '$NVDA')])
        linker = build_dictionary(self.db, SMALL.tickers)
        with mock.patch.object(linker, 'link', side_effect=SoftTimeLimitExceeded()):
            with self.assertRaises(SoftTimeLimitExceeded):
                link_items(self.db, SMALL, linker)
        self.assertIsNone(get(self.db, Item, item_id='x:1').linked_at)

    def test_write_failure_leaves_item_for_retry(self):
        save_items(self.db, [item(1, '$NVDA')])
        with mock.patch('intel.process.tickers.set_fields', side_effect=RuntimeError('mongo down')):
            failed = link_items(self.db, SMALL)
        self.assertFalse(failed.ok)
        self.assertIsNone(get(self.db, Item, item_id='x:1').linked_at)
        self.assertEqual(link_items(self.db, SMALL).saved, 1)

    def test_small_universe_fails_without_marking(self):
        save_items(self.db, [item(1, '$NVDA')])
        result = link_items(self.db, DEFAULTS)
        self.assertFalse(result.ok)
        self.assertIn('universe', result.errors[0])
        self.assertEqual(result.saved, 0)
        self.assertIsNone(get(self.db, Item, item_id='x:1').linked_at)


class PrecisionRecallTest(unittest.TestCase):
    def test_precision_recall(self):
        linker = build_dictionary(universe_rows(), CFG)
        samples = json.loads((FIXTURES / 'labeled_sample.json').read_text())['samples']
        tp = fp = fn = 0
        for sample in samples:
            got = set(symbols(linker, sample['text']))
            expected = set(sample['expected'])
            tp, fp, fn = tp + len(got & expected), fp + len(got - expected), fn + len(expected - got)
        precision, recall = tp / (tp + fp), tp / (tp + fn)
        print(f'\nWP2.2 sample: n={len(samples)} tp={tp} fp={fp} fn={fn} '
              f'precision={precision:.3f} recall={recall:.3f}')
        self.assertGreaterEqual(precision, 0.95)
        self.assertGreaterEqual(recall, 0.90)


class PrecisionGateTest(unittest.TestCase):
    FP_BUDGET = {'titlecase': 2, 'bare_traps': 1}
    MIN_TP = 130

    def setUp(self):
        tickers._cache.clear()
        self.addCleanup(tickers._cache.clear)

    def evaluate(self) -> tuple[dict[str, int], int, dict[str, int]]:
        linker = build_dictionary(snapshot_rows(), CFG)
        fp: dict[str, int] = {}
        tp = 0
        for sample in json.loads((FIXTURES / 'adversarial.json').read_text())['samples']:
            got = {m.symbol for m in linker.link(sample['text'])}
            expected = set(sample['expected'])
            fp[sample['class']] = fp.get(sample['class'], 0) + len(got - expected)
            tp += len(got & expected)
        sample_fp = 0
        for sample in json.loads((FIXTURES / 'labeled_sample.json').read_text())['samples']:
            sample_fp += len({m.symbol for m in linker.link(sample['text'])} - set(sample['expected']))
        return fp, tp, {'labeled_sample': sample_fp}

    def failures(self) -> list[str]:
        fp, tp, sample = self.evaluate()
        out = [f'{c}: fp {n} > {self.FP_BUDGET.get(c, 0)}' for c, n in sorted(fp.items())
               if n > self.FP_BUDGET.get(c, 0)]
        out += [f'labeled_sample on snapshot: fp {sample["labeled_sample"]} > 0'] * bool(
            sample['labeled_sample'])
        if tp < self.MIN_TP:
            out.append(f'tp {tp} < {self.MIN_TP}')
        return out

    def test_gate(self):
        fp, tp, sample = self.evaluate()
        print(f'\nWP2.2 gate: tp={tp} fp={sum(fp.values())} {fp} sample_fp={sample}')
        self.assertEqual(self.failures(), [])

    def test_mutations_fail_the_gate(self):
        mutations = {
            'empty SYMBOL_STOPLIST': mock.patch.object(ticker_data, 'SYMBOL_STOPLIST', frozenset()),
            'empty NAME_STOPLIST': mock.patch.object(ticker_data, 'NAME_STOPLIST', frozenset()),
            'no case rule': mock.patch.object(tickers, '_case_ok', lambda *a: True),
            'no word boundary': mock.patch.object(tickers, '_is_word_char', lambda c: False),
            'no shouting rule': mock.patch.object(tickers.Linker, '_shouting', lambda self, t: False),
            'no block phrases': mock.patch.object(ticker_data, 'BLOCK_PHRASES', frozenset()),
            'no crypto rule': mock.patch.object(ticker_data, 'CRYPTO_COLLISIONS', frozenset()),
        }
        for name, patch in mutations.items():
            with self.subTest(mutation=name), patch:
                tickers._cache.clear()
                self.assertNotEqual(self.failures(), [], f'{name} passed the gate')


if __name__ == '__main__':
    unittest.main()
