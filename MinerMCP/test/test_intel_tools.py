"""intel_* tools end to end: real HTTP server + official MCP client, synthetic intel data in a disposable
MongoDB (never port 27017)."""
import importlib.util
import os
import sys
from datetime import timezone
from pathlib import Path
from unittest import TestCase, mock, skipUnless

from pymongo.errors import ExecutionTimeout, ServerSelectionTimeoutError

REPO = Path(__file__).resolve().parents[2]
# dataminer connects at import time: point that connection at the test server before importing it.
os.environ.update({'RUNTIME_ENV': 'TEST', 'MONGO_HOST': '127.0.0.1', 'MONGO_PORT': '27028',
                   'MONGO_DB': 'minermcp_test_import_only'})
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(REPO / 'DataMiner' / 'test'))
from market_data._mongo import TestDatabase, available  # noqa: E402

from dataminer.market_data import MarketDataService  # noqa: E402
from minermcp import create_app  # noqa: E402
from test_server import ServerThread, call, settings  # noqa: E402

_spec = importlib.util.spec_from_file_location(
    'intel_seed_wp73', REPO / 'Intel' / 'test' / 'fixtures' / 'wp7.3' / 'intel_seed.py')
S = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(S)
INTEL_TOOLS = {'intel_search', 'intel_themes', 'intel_theme', 'intel_ticker', 'intel_calls'}


@skipUnless(available(), 'test MongoDB not running (see DataMiner/test/market_data/_mongo.py)')
class IntelToolsTest(TestCase):
    @classmethod
    def setUpClass(cls):
        cls._ctx = TestDatabase()
        cls.db = cls._ctx.__enter__()
        S.insert_raw(cls.db)
        service = MarketDataService(lambda: cls.db)
        cls._server = ServerThread(create_app(settings(), service, clock=lambda: S.NOW.replace(tzinfo=timezone.utc),
                                              intel_db=lambda: cls.db))
        cls.base = cls._server.__enter__()

    @classmethod
    def tearDownClass(cls):
        cls._server.__exit__(None, None, None)
        cls._ctx.__exit__(None, None, None)

    def tool(self, name, **args):
        return call(self.base, name, args)

    def ok(self, name, **args):
        result = self.tool(name, **args)
        self.assertFalse(result.is_error, result.content)
        return result.structured_content

    def test_tools_are_listed_read_only_and_closed(self):
        tools = {t.name: t for t in call(self.base, '__list__', None).tools if t.name in INTEL_TOOLS}
        self.assertEqual(set(tools), INTEL_TOOLS)
        for tool in tools.values():
            self.assertTrue(tool.annotations.read_only_hint)
            self.assertFalse(tool.annotations.destructive_hint)
            self.assertFalse(tool.input_schema.get('additionalProperties', True))
            self.assertIsNotNone(tool.output_schema)

    def test_search(self):
        found = self.ok('intel_search', query='datacenter')
        self.assertEqual(found['mode'], 'keyword')
        self.assertEqual([i['item_id'] for i in found['items']], ['yt:vid0001', 'x:1001'])    # x:1003 too old
        self.assertEqual([t['theme_id'] for t in found['themes']], [S.TH_AI])
        self.assertEqual(found['items'][1]['published_at'], '2026-12-10T14:00:00Z')

    def test_themes_and_theme(self):
        self.assertEqual([t['theme_id'] for t in self.ok('intel_themes')['themes']], [S.TH_AI, S.TH_INS])
        self.assertEqual([t['theme_id'] for t in self.ok('intel_themes', status='merged')['themes']], [S.TH_OLD])
        detail = self.ok('intel_theme', theme_id=S.TH_AI, metrics=1)
        self.assertEqual((detail['theme']['name_en'], len(detail['metrics'])), ('AI compute', 1))
        self.assertEqual(detail['metrics'][0]['contributions'], {'attn_accel': 0.3, 'rs_change': 0.2})
        missing = self.tool('intel_theme', theme_id='th_ffffffffffff')
        self.assertTrue(missing.is_error)
        self.assertEqual(missing.structured_content['error']['code'], 'data_not_found')

    def test_ticker(self):
        view = self.ok('intel_ticker', symbol='$nvda')
        self.assertEqual(view['symbol'], 'NVDA')
        self.assertEqual([i['item_id'] for i in view['items']], ['x:1002', 'x:1001'])
        recent = self.ok('intel_ticker', symbol='NVDA', days=1)     # now = BASE + 6 h: both inside
        self.assertEqual(len(recent['items']), 2)
        bad = self.tool('intel_ticker', symbol='not a symbol')
        self.assertEqual((bad.structured_content['error']['code'], bad.structured_content['error']['field']),
                         ('invalid_argument', 'symbol'))

    def test_calls(self):
        calls = self.ok('intel_calls', theme_id=S.TH_AI, since_date='2026-12-05')['calls']
        self.assertEqual([(c['trade_date'], c['direction'], c['excess_5d']) for c in calls],
                         [('20261209', 'rise', 0.031)])
        self.assertEqual(len(self.ok('intel_calls')['calls']), 3)
        self.assertTrue(self.tool('intel_calls', direction='up').is_error)
        impossible = self.tool('intel_calls', since_date='2026-02-30')
        self.assertEqual((impossible.structured_content['error']['code'], impossible.structured_content['error']['field']),
                         ('invalid_argument', 'since_date'))

    def test_capabilities_describe_intel(self):
        intel = self.ok('get_capabilities')['data']['intel']
        self.assertEqual(set(intel['tools']), INTEL_TOOLS)
        self.assertEqual(intel['search']['mode'], 'keyword')
        self.assertIn('UTC', intel['timestamps'])
        self.assertEqual(intel['limits']['max_rows'], 200)
        self.assertIn('intel_search', self.ok('get_capabilities')['data']['rate_limits_per_minute'])

    def test_defaults_match_the_api(self):
        tools = {t.name: t for t in call(self.base, '__list__', None).tools}
        self.assertEqual(tools['intel_theme'].input_schema['properties']['metrics']['default'], 60)
        self.assertEqual(tools['intel_themes'].input_schema['properties']['limit']['default'], 100)


class IntelToolErrorsTest(TestCase):
    """Database failures are structured, retryable tool errors; bad input is invalid_argument."""

    def serve(self, provider):
        service = MarketDataService(lambda: mock.MagicMock())
        return ServerThread(create_app(settings(), service, clock=lambda: S.NOW.replace(tzinfo=timezone.utc),
                                       intel_db=provider))

    @staticmethod
    def failing_db(error):
        db = mock.MagicMock()
        db.__getitem__.return_value.find.side_effect = error
        return lambda: db

    def error(self, base, tool, **args):
        result = call(base, tool, args)
        self.assertTrue(result.is_error)
        return result.structured_content['error']

    def test_deadline_and_unavailable(self):
        with self.serve(self.failing_db(ExecutionTimeout('operation exceeded time limit'))) as base:
            err = self.error(base, 'intel_themes')
        self.assertEqual((err['code'], err['retryable']), ('deadline_exceeded', True))
        with self.serve(self.failing_db(ServerSelectionTimeoutError('no servers'))) as base:
            err = self.error(base, 'intel_search', query='x')
        self.assertEqual((err['code'], err['retryable']), ('dependency_unavailable', True))

        def no_db():
            raise ServerSelectionTimeoutError('no servers')
        with self.serve(no_db) as base:
            err = self.error(base, 'intel_calls')
        self.assertEqual((err['code'], err['retryable']), ('dependency_unavailable', True))

    def test_control_characters_are_invalid(self):
        with self.serve(lambda: mock.MagicMock()) as base:
            err = self.error(base, 'intel_search', query='a\x00b')
        self.assertEqual((err['code'], err['field']), ('invalid_argument', 'query'))
