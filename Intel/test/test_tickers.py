"""WP2.2 ticker linker: name cleaning, matching rules, item linking, precision/recall."""
import json
import unittest
from unittest import mock
from pathlib import Path
from intel.config import DEFAULTS, load_settings, save_overrides
from datetime import datetime

from celery.exceptions import SoftTimeLimitExceeded
from intel.contracts import Item
from intel.process import ticker_data, tickers
from intel.process.tickers import audit, build_dictionary, link_items, name_forms
from intel.store import find, get, save_items

from _intel_testdb import IntelDbTestCase

FIXTURES = Path(__file__).resolve().parent / 'fixtures' / 'wp2.2'
CFG = DEFAULTS.tickers


def universe_rows() -> list[dict]:
    return json.loads((FIXTURES / 'universe.json').read_text())['rows']


def snapshot_rows() -> list[dict]:
    """The 2026-12-13 ticker collection: public symbol/name pairs."""
    return [{'ticker': t, 'name': n}
            for t, n in json.loads((FIXTURES / 'universe_snapshot.json').read_text())['rows']]


class ConfigTest(IntelDbTestCase):
    def test_defaults_section(self):
        self.assertEqual(CFG.universe_collection, 'ticker')
        self.assertIn('tickers', type(DEFAULTS).model_fields)  # order is an integration detail
        save_overrides(self.db, {'tickers': {'min_alias_len': 4}})
        self.assertEqual(load_settings(self.db).tickers.min_alias_len, 4)


class NameFormsTest(unittest.TestCase):
    def test_name_forms(self):
        cases = {
            'Apple Inc.': (('Apple Inc.', 'Apple'), ()),
            'Goldman Sachs Group, Inc. (The)': (('Goldman Sachs Group', 'Goldman Sachs'), ()),
            'Knight-Swift Transportation Hol': (('Knight-Swift Transportation',), ('Knight-Swift',)),
            'Liberty Media Corporation - Ser': (('Liberty Media Corporation', 'Liberty Media'),
                                                ('Liberty',)),
            'Apartment Investment and': (('Apartment Investment',), ()),
            'Palantir Technologies Inc.': (('Palantir Technologies Inc.', 'Palantir Technologies'),
                                           ('Palantir',)),
            'Trump Media & Technology Group ': (
                ('Trump Media & Technology Group', 'Trump Media & Technology'),
                ('Trump Media', 'Trump')),
            'ASML Holding N.V. - New York Re': (('ASML Holding N.V.', 'ASML Holding', 'ASML'), ()),
            'Booking Holdings Inc. Common St': (
                ('Booking Holdings Inc. Common', 'Booking Holdings Inc.', 'Booking Holdings',
                 'Booking'), ()),
            'Duke Energy Corporation (Holdin': (('Duke Energy Corporation', 'Duke Energy'), ()),
            'The Bank of New York Mellon Cor': (('Bank of New York Mellon',), ()),
            'Berkshire Hathaway Inc. New': (('Berkshire Hathaway Inc. New', 'Berkshire Hathaway Inc.',
                                             'Berkshire Hathaway'), ()),
            'lululemon athletica inc.': (('lululemon athletica inc.', 'lululemon athletica'), ()),
            'N/A': ((), ()),
            None: ((), ()),
            '12747': ((), ()),
        }
        for raw, expected in cases.items():
            with self.subTest(raw=raw):
                self.assertEqual(name_forms(raw, CFG), expected)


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
            'ALL IN NOW ON NVDA': [],                    # stoplisted symbols count as shouting
        })
        self.assertEqual([m.source for m in self.linker.link('NVDA up')], ['symbol'])
        self.assertEqual([(m.symbol, m.source) for m in self.linker.link('Nvidia, NVDA, then $NVDA')],
                         [('NVDA', 'cashtag')])
        self.assertEqual([m.source for m in self.linker.link('Nvidia, then NVDA')], ['symbol'])

    def test_acronym_and_word_symbols(self):
        extra = 'III DEA DEI ADP CCC ASIC RES DTI EXP KIDS MAPS DOCS FIVE CARS FLEX PAYS SUI SEI'
        linker = build_dictionary(universe_rows() + [{'ticker': t, 'name': f'{t.title()} Widgets Inc.'}
                                                     for t in extra.split()], CFG)
        for text in ('Phase III trial meets endpoint', 'DEA moves to reschedule', 'DEI programs cut',
                     'ADP private payrolls beat', 'Bonds rated CCC widened', 'Bitcoin ASIC miners',
                     'RES at 6000 on ES', 'DTI ratios rising', 'CRM adoption in SMBs',
                     'EXP date is Friday', 'KIDS menu prices', 'Google MAPS update', 'DOCS: read here',
                     'FIVE reasons why', 'CARS and trucks', 'FLEX your gains', 'PAYS dividend',
                     'SUI and SEI lead', 'COST of living'):
            with self.subTest(text=text):
                self.assertLessEqual(set(symbols(linker, text)), {'GOOGL'})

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

    def test_chinese_substrings_and_guards(self):
        self.check({
            '美联储可能提高通胀目标': [], '中美光伏贸易摩擦升级': [], '欧美银行股普跌，美国银行业危机再起': [],
            '东数西算：西部数据中心建设加速': [], '反思科技泡沫': [], '今年苹果价格上涨，果农增收': [],
            '新型应用材料研究获突破': [], '他带着礼来拜年': [],
            '高通股价大涨': ['QCOM'], '美光财报超预期': ['MU'], '苹果跌了2%': ['AAPL'],
            '苹果手机销量下滑，但AAPL股价新高': ['AAPL'], '应用材料公司发布财报': ['AMAT'],
            '西部数据涨停': ['WDC'], '思科裁员': ['CSCO'], '礼来减肥药': ['LLY'],
            '美国银行和富国银行': ['BAC', 'WFC'], '特斯拉和苹果今天都跌了': ['TSLA', 'AAPL'],
            '美光和闪迪继续创新高': ['MU', 'SNDK'],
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

    def test_warrants_and_class_names(self):
        linker = build_dictionary(universe_rows() + [
            {'ticker': 'CLSK', 'name': 'CleanSpark, Inc.'},
            {'ticker': 'CLSKW', 'name': 'CleanSpark Inc'},          # warrant: name not used
            {'ticker': 'GEF', 'name': 'Greif, Inc.'},
            {'ticker': 'GEF.B', 'name': 'Greif, Inc. Corporation'}], CFG)
        self.assertEqual(symbols(linker, 'CleanSpark and Greif'), ['CLSK', 'GEF'])
        self.assertEqual(symbols(linker, '$CLSKW'), ['CLSKW'])

    def test_acronym_aliases(self):
        linker = build_dictionary(universe_rows() + [
            {'ticker': 'TTMI', 'name': 'TTM Technologies, Inc.'},
            {'ticker': 'SBAC', 'name': 'SBA Communications Corporation'},
            {'ticker': 'RPM', 'name': 'RPM International Inc.'},
            {'ticker': 'AES', 'name': 'The AES Corporation'},
            {'ticker': 'PRO', 'name': 'PROS Holdings, Inc.'},
            {'ticker': 'RES', 'name': 'RPC, Inc.'},
            {'ticker': 'CRAI', 'name': 'CRA International, Inc.'},
            {'ticker': 'SPRY', 'name': 'ARS Pharmaceuticals, Inc.'}], CFG)
        for text, expected in {
                'Trading at 40x TTM earnings': [], 'SBA loans rose': [], 'Engine at 3000 RPM': [],
                'AES encryption': [], 'PROS and CONS': [], 'The RPC call failed': [],
                'CRA rules eased': [], 'ARS deposits jump': [],
                'TTM Technologies beats': ['TTMI'], 'SBA Communications raises': ['SBAC'],
                'RPM International earnings': ['RPM']}.items():
            with self.subTest(text=text):
                self.assertEqual(symbols(linker, text), expected)

    def test_shouting_disables_case_dependent_names(self):
        self.check({'BREAKING: APPLE TO ACQUIRE PERPLEXITY': [],
                    'BREAKING: NVDA AND AMD HALTED AFTER HEADLINE': [],
                    '英伟达 BREAKING NEWS ALERT TODAY': ['NVDA'],
                    'Apple and AMD rally today': ['AAPL', 'AMD'],
                    "NVIDIA's H200, AMD's MI300X; TSMC's N3": ['NVDA', 'AMD']})

    def test_longest_match(self):
        self.check({'Bank of America cuts': ['BAC'],
                    'American Airlines and American Express': ['AAL', 'AXP']})

    def test_link_dedup_priority(self):
        mentions = self.linker.link('Tesla is up. $TSLA. Tesla again, then Apple')
        self.assertEqual([(m.symbol, m.source) for m in mentions],
                         [('TSLA', 'cashtag'), ('AAPL', 'name')])

    def test_lookup_name_and_canonical(self):
        self.assertEqual(self.linker.lookup_name('nvidia'), 'NVDA')
        self.assertEqual(self.linker.lookup_name('英伟达'), 'NVDA')
        self.assertEqual(self.linker.lookup_name('Google'), 'GOOGL')
        self.assertIsNone(self.linker.lookup_name('Target'))
        self.assertIsNone(self.linker.lookup_name('Nonexistent Corp'))
        self.assertEqual(self.linker.canonical('$brk-b'), 'BRK.B')
        self.assertEqual(self.linker.canonical('tsla'), 'TSLA')
        self.assertIsNone(self.linker.canonical('FAKE'))
        self.assertIsNone(self.linker.canonical('ZZNONAME'))
        self.assertNotIn('ZZNONAME', self.linker.symbols)
        for name, expected in {'Tesla, Inc.': 'TSLA', 'NVIDIA Corp': 'NVDA',
                               'Meta Platforms, Inc.': 'META', 'The Goldman Sachs Group': 'GS',
                               'Palantir Technologies': 'PLTR', 'Visa Inc.': 'V'}.items():
            with self.subTest(name=name):
                self.assertEqual(self.linker.lookup_name(name), expected)
        self.assertIsNone(self.linker.lookup_name('Target'))
        self.assertEqual(self.linker.lookup_name('Target', ignore_stoplist=True), 'TGT')
        self.assertEqual(self.linker.lookup_name('Progressive', ignore_stoplist=True), 'PGR')
        self.assertIsNone(self.linker.lookup_name('Oracle of Omaha', ignore_stoplist=True))

    def test_unicode_and_spacing(self):
        self.check({'Ｎｖｉｄｉａ beats': ['NVDA'],
                    'Bank  of\n\nAmerica cuts': ['BAC'],
                    'ﬁnancial Apple': ['AAPL'],
                    '苹果（AAPL）和特斯拉（TSLA）': ['AAPL', 'TSLA']})
        text = 'x Ｎｖｉｄｉａ and Bank  of America'
        self.assertEqual([text[m.start:m.end] for m in self.linker.find(text)],
                         ['Ｎｖｉｄｉａ', 'Bank  of America'])

    def test_find_positions(self):
        text = 'Buy $NVDA and Apple'
        found = [(m.symbol, m.kind, text[m.start:m.end]) for m in self.linker.find(text)]
        self.assertEqual(found, [('NVDA', 'cashtag', '$NVDA'), ('AAPL', 'name', 'Apple')])


class SnapshotLinkerTest(unittest.TestCase):
    """Rules that need the full universe (generic Title-Case names live there)."""

    @classmethod
    def setUpClass(cls):
        cls.linker = build_dictionary(snapshot_rows(), CFG)

    def check(self, cases: dict[str, list[str]]):
        for text, expected in cases.items():
            with self.subTest(text=text):
                self.assertEqual(symbols(self.linker, text), expected)

    def test_block_phrases(self):
        self.check({
            'Oracle of Omaha Buffett buys': [], 'Meta-analysis shows lags': [],
            'Henry Ford would be proud. Mr Ford said hi': [],
            "Ford Foundation grants; Ford's CEO Farley": ['F'],
            'Amazon rainforest fires; Amazon River drought': [], 'Arm wrestling between': [],
            'Lucid dreams of a soft landing': [], 'Zoom in on the chart': [],
            "Dell'Oro Group report": [], 'Phase III trial; World War III fears': [],
            'Super Group stage of the World Cup': [], 'Best Buy now, pay later': [],
            'Five Below zero temperatures': [], 'Vows to Expand Energy Production': [],
            'Lucid and Zoom and Arm rally': ['LCID', 'ZM', 'ARM'],
        })

    def test_share_classes_fold_to_primary(self):
        canon = self.linker.canonical
        for raw, expected in {'GOOG': 'GOOGL', '$goog': 'GOOGL', 'FOX': 'FOXA', 'NWS': 'NWSA',
                              'LEN.B': 'LEN', 'LEN-B': 'LEN', 'BRKB': 'BRK.B', 'BRK-B': 'BRK.B',
                              'BFB': 'BF.B', 'BF-A': 'BF.B', 'HEIA': 'HEI', 'GEFB': 'GEF',
                              'MOGA': 'MOG.A', 'FWONA': 'FWONK', 'UA': 'UAA', 'MPW': 'MPW',
                              'MPT': 'MPT', 'AAPL': 'AAPL'}.items():
            with self.subTest(raw=raw):
                self.assertEqual(canon(raw), expected)
        self.assertNotIn('GOOG', self.linker.symbols)
        self.check({'MSFT vs GOOG vs AMZN': ['MSFT', 'GOOGL', 'AMZN'], '$FOX and $LEN.B': ['FOXA', 'LEN']})

    def test_cashtag_code_and_short_lowercase(self):
        self.check({'const $var = 5; echo $PATH; $HOME/bin; ${TOTAL}': [], 'see $PATH/to/file': [],
                    'export X=$PATH': [], 'TICKER=$TSLA python run.py': [], '$u and $f': [], '$F and $C rally': ['F', 'C'],
                    '$PATH up 5% on earnings': ['PATH'], '$tsla squeeze': ['TSLA'], '$hd': [], '$HD': ['HD'],
                    'export X=1; $TSLA': [], 'const price = 3; $TSLA': []})

    def test_a_us_qualifier_or_the_next_sentence_after_a_cashtag_leaves_its_company(self):
        self.check({'$AMD.I think it runs': ['AMD'], "$AMD.I'm long": ['AMD'], '$GME.WS up 9%': ['GME'],
                    '$BAC-PL yields 6%': ['BAC'], '$bac-pl': ['BAC'], '$AAPL.O beats, $BAC.N lags': ['AAPL', 'BAC'],
                    '$AAPL.OQ': ['AAPL'], '$AAPL.Great quarter': ['AAPL'], '$NVDA:AI demand': ['NVDA'],
                    '$AAPL: buy': ['AAPL'], '$AAPL.PA and $BAC.PL': [], '$AAPL-PLUS': ['AAPL']})

    def test_a_named_exchange_or_country_after_a_cashtag_is_another_listing(self):
        self.check({'$SHOP.TSX up 5%': [], '$SHOP:CA up 5%': [], '$SHOP:TSX, $BAC': ['BAC'], '$BAC.LON': [],
                    '$SHOP:CA lags $SHOP': ['SHOP'], '$SHOP:US': ['SHOP'], '$SHOP:CAD exposure': ['SHOP'],
                    '$SHOP.TSXV': [], '$BP.LSE and BAC': ['BAC']})

    def test_a_loss_in_brackets_is_not_code(self):
        self.check({'$BAC EPS $(1.08) vs $(.95) est, $TSLA next': ['BAC', 'TSLA'], 'X=$(date) $TSLA': [],
                    'EPS $(1.08); run $(ls) $TSLA': []})

    def test_export_controls_are_news_not_code(self):
        self.check({'New export controls hit $NVDA and $TSLA': ['NVDA', 'TSLA'],
                    'US to export chips; $NVDA up': ['NVDA'], 'a const reminder: $TSLA': ['TSLA']})

    def test_curated_recall_aliases(self):
        self.check({
            'Lockheed and Raytheon win; Northrop lags': ['LMT', 'RTX', 'NOC'],
            'Amex and T-Mobile beat': ['AXP', 'TMUS'], 'Bristol Myers and Bristol-Myers Squibb': ['BMY'],
            'Walgreens, Colgate and Emerson': ['WBA', 'CL', 'EMR'], 'Booking.com bookings': ['BKNG'],
            'Equity Residential and AvalonBay': ['EQR', 'AVB'], 'Las Vegas Sands and Wynn': ['LVS', 'WYNN'],
            'Pepsi; General Electric': ['PEP', 'GE'],
            'raised $3M; 3M users; Colgate University': [],   # 3M stays $MMM only: '$3M' is money
        })

    def test_generic_title_case_names(self):
        self.check({name: [] for name in (
            'Rules for Financial Institutions', 'Critical Metals Supply', 'Public Service Announcement',
            'Oil States Push Back', 'Community Health Centers', 'Power Solutions for AI',
            'Information Services Sector', 'Diversified Energy Sources', 'Citizens Rally',
            'Holiday Travelers', 'Diodes and Transistors', 'Global Payments Volume Hits Record',
            'Green Dot on the chart', 'New York Times reports Fed split')})
        self.check({'Community Health Systems cuts': ['CYH'], 'Travelers Companies beats': ['TRV'],
                    'Oil States International': ['OIS'], 'New York Times Company subscribers': ['NYT']})


class AuditTest(unittest.TestCase):
    def test_audit(self):
        linker = build_dictionary(universe_rows(), CFG)
        words = {'apple', 'oracle', 'target', 'ford', 'lucid', 'zzz', 'snow', 'hood'}
        report = audit(linker, words, acronyms={'IBM', 'CEO'})
        # Target is stoplisted, Ford is a curated alias (a deliberate choice): neither is reported.
        self.assertEqual(report['single_word_names'], [('Apple', 'AAPL'), ('Lucid', 'LCID'),
                                                       ('Oracle', 'ORCL')])
        self.assertEqual(report['bare_symbols'], ['HOOD', 'IBM', 'SNOW'])
        self.assertIn(('Lockheed', 'LMT'), report['curated_missing'])   # LMT not in the fixture
        self.assertNotIn(('Google', 'GOOGL'), report['curated_missing'])
        multi = audit(linker, {'bank', 'of', 'america', 'home', 'depot', 'morgan', 'stanley'})
        self.assertIn(('Bank of America', 'BAC'), multi['multi_word_names'])
        self.assertIn(('Home Depot', 'HD'), multi['multi_word_names'])
        self.assertNotIn(('Morgan Stanley', 'MS'), multi['multi_word_names'])   # curated


class DictionaryCacheTest(IntelDbTestCase):
    def test_cache_by_universe_hash(self):
        rows = universe_rows()
        first = build_dictionary(rows, CFG)
        self.assertIs(build_dictionary(list(rows), CFG), first)
        changed = build_dictionary(rows + [{'ticker': 'NEWCO', 'name': 'Newco Widgets Inc.'}], CFG)
        self.assertIsNot(changed, first)
        self.assertNotEqual(changed.universe_hash, first.universe_hash)
        self.assertEqual(symbols(changed, 'Newco Widgets jumps'), ['NEWCO'])

    def test_from_database(self):
        self.db['ticker'].insert_many([dict(r) for r in universe_rows()])
        linker = build_dictionary(self.db, CFG)
        self.assertEqual(linker.universe_hash, build_dictionary(universe_rows(), CFG).universe_hash)
        self.assertEqual(symbols(linker, '$AAPL'), ['AAPL'])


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
        self.assertIsNotNone(get(self.db, Item, item_id='x:2').linked_at)   # not retried forever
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
        result = link_items(self.db, DEFAULTS)            # 160 symbols < min_universe 500
        self.assertFalse(result.ok)
        self.assertIn('universe', result.errors[0])
        self.assertEqual(result.saved, 0)
        self.assertIsNone(get(self.db, Item, item_id='x:1').linked_at)


class PrecisionRecallTest(unittest.TestCase):
    """Micro precision/recall over the hand-labelled sample (labels fixed before tuning)."""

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
    """The real precision gate: the full 2026-12-13 universe snapshot against adversarial lines
    (review corpora: macro, crypto, code, Chinese, Title-Case, acronym traps), labelled before the
    fixes. Each class has an FP budget; the budgets are today's residue, named in FP_ACCEPTED."""

    # Accepted residue: 'Red Cat Signals Bearish Reversal' (RCAT, a real Title-Case name),
    # 'Intel: the Fed is about to pivot' (INTC), 'APP of the day' (APP kept bare for AppLovin).
    FP_BUDGET = {'titlecase': 2, 'bare_traps': 1}
    MIN_TP = 130                       # of 139 labelled mentions; today 133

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
