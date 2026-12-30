"""/api/v1/intel/* on synthetic intel documents in a disposable test MongoDB (never port 27017)."""
import importlib.util
import os
import sys
from pathlib import Path
from unittest import TestCase, mock, skipUnless

from pymongo.errors import ExecutionTimeout, ServerSelectionTimeoutError

REPO = Path(__file__).resolve().parents[2]
# dataminer connects at import time: point that connection at the test server before importing it.
os.environ.update({'RUNTIME_ENV': 'TEST', 'MONGO_HOST': '127.0.0.1', 'MONGO_PORT': '27028',
                   'MONGO_DB': 'minerservice_test_import_only'})
sys.path.insert(0, str(REPO / 'DataMiner' / 'test'))
from market_data._mongo import TestDatabase, available  # noqa: E402

from fastapi import FastAPI, HTTPException  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from minerservice.api.v1 import api_v1_router  # noqa: E402
from minerservice.api.v1 import intel as intel_api  # noqa: E402
from minerservice.api.v1._own_pages import exposure_tripwire  # noqa: E402

LOCAL = 'http://localhost'
_spec = importlib.util.spec_from_file_location(
    'intel_seed_wp73', REPO / 'Intel' / 'test' / 'fixtures' / 'wp7.3' / 'intel_seed.py')
S = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(S)


class IntelRouterRegistrationTest(TestCase):
    def test_paths_registered_under_api_v1(self):
        app = FastAPI()
        app.include_router(api_v1_router)
        paths = {p: ops for p, ops in app.openapi()['paths'].items() if p.startswith('/api/v1/intel')}
        expected = {f'/api/v1/intel{p}' for p in ('/items', '/stories', '/stories/{story_id}', '/themes',
                                                  '/themes/{theme_id}', '/ticker/{symbol}', '/calls', '/search')}
        self.assertEqual(set(paths), expected)
        self.assertEqual(set().union(*(set(ops) for ops in paths.values())), {'get'})
        params = {(p, q['name']): q for p, ops in paths.items() for q in ops['get'].get('parameters', [])}
        for key in (('/api/v1/intel/themes/{theme_id}', 'theme_id'), ('/api/v1/intel/stories/{story_id}', 'story_id')):
            pattern = params[key]['schema']['pattern']
            self.assertTrue(pattern.startswith('^') and pattern.endswith('$'), pattern)
        self.assertEqual(params[('/api/v1/intel/themes/{theme_id}', 'metrics')]['schema']['default'], 60)
        self.assertEqual(params[('/api/v1/intel/themes', 'limit')]['schema']['default'], 100)
        self.assertEqual(params[('/api/v1/intel/calls', 'since_date')]['schema']['anyOf'][0]['format'], 'date')


@skipUnless(available(), 'test MongoDB not running (see DataMiner/test/market_data/_mongo.py)')
class IntelApiTest(TestCase):
    @classmethod
    def setUpClass(cls):
        cls._ctx = TestDatabase()
        cls.db = cls._ctx.__enter__()
        S.insert_raw(cls.db)
        app = FastAPI()
        app.include_router(api_v1_router)
        app.dependency_overrides[intel_api.miner_db] = lambda: cls.db
        cls.client = TestClient(app, base_url=LOCAL)

    @classmethod
    def tearDownClass(cls):
        cls._ctx.__exit__(None, None, None)

    def get(self, path, **params):
        return self.client.get(f'/api/v1/intel{path}', params=params)

    def test_items(self):
        body = self.get('/items', limit=2).json()
        self.assertEqual([i['item_id'] for i in body['items']], ['yt:vid0001', 'rss:feed-a:abc'])
        self.assertTrue(body['items'][0]['text_truncated'])
        self.assertEqual(body['next_cursor'], {'at': '2026-12-10T15:00:00Z', 'item_id': 'rss:feed-a:abc'})
        older = self.get('/items', before=body['next_cursor']['at'], before_id=body['next_cursor']['item_id'],
                         kind='tweet').json()
        self.assertEqual([i['item_id'] for i in older['items']], ['x:1002', 'x:1001', 'x:1003'])
        self.assertNotIn('ann_error', older['items'][1])
        self.assertEqual([i['item_id'] for i in self.get('/items', ticker='$nvda').json()['items']],
                         ['x:1002', 'x:1001'])
        since = self.get('/items', since='2026-12-10T10:30:00-05:00').json()      # = 15:30 UTC
        self.assertEqual([i['item_id'] for i in since['items']], ['yt:vid0001'])

    def test_items_polling_by_fetch_time(self):
        first = self.get('/items', fetched_since='2026-12-10T14:00:00Z', limit=2).json()
        self.assertEqual((first['order'], [i['item_id'] for i in first['items']]),
                         ('fetched_asc', ['x:1001', 'x:1002']))
        cursor = first['next_cursor']
        rest = self.get('/items', fetched_since=cursor['at'], fetched_since_id=cursor['item_id']).json()
        self.assertEqual([i['item_id'] for i in rest['items']], ['rss:feed-a:abc', 'yt:vid0001'])
        mixed = self.get('/items', fetched_since='2026-12-10T14:00:00Z', before='2026-12-11T00:00:00Z')
        self.assertEqual((mixed.status_code, mixed.json()['detail']['field']), (422, 'fetched_since'))

    def test_stories(self):
        stories = self.get('/stories', ticker='AMD').json()['stories']
        self.assertEqual([s['story_id'] for s in stories], [S.ST_AI])
        detail = self.get(f'/stories/{S.ST_AI}').json()
        self.assertEqual([i['item_id'] for i in detail['items']], ['x:1001', 'x:1002', 'yt:vid0001'])
        self.assertEqual(self.get('/stories/st_ffffffffffff').status_code, 404)
        self.assertEqual(self.get('/stories/not-an-id').status_code, 422)
        self.assertEqual(self.get('/stories/xst_111111111111').status_code, 422)

    def test_themes(self):
        self.assertEqual([t['theme_id'] for t in self.get('/themes').json()['themes']], [S.TH_AI, S.TH_INS])
        self.assertEqual(len(self.get('/themes', status='all').json()['themes']), 4)
        detail = self.get(f'/themes/{S.TH_AI}', metrics=2).json()
        self.assertEqual([m['ts'] for m in detail['metrics']], ['2026-12-10T00:00:00Z', '2026-12-09T00:00:00Z'])
        self.assertEqual(detail['metrics'][0]['rise_score'], 0.72)
        self.assertEqual(detail['lineage'][0]['other_id'], S.TH_OLD)
        self.assertEqual([c['trade_date'] for c in detail['calls']], ['20261209', '20261201'])
        self.assertEqual(self.get(f'/themes/{S.TH_OLD}').json()['theme']['merged_into'], S.TH_AI)
        self.assertEqual(self.get('/themes/th_ffffffffffff').status_code, 404)
        bad = self.get(f'/themes/{S.TH_AI}', period='week')
        self.assertEqual((bad.status_code, bad.json()['detail']['field']), (422, 'period'))
        self.assertEqual(self.get('/themes', status='gone').status_code, 422)

    def test_ticker_calls_search(self):
        view = self.get('/ticker/brk-b').json()
        self.assertEqual((view['symbol'], [t['theme_id'] for t in view['themes']]), ('BRK.B', [S.TH_INS]))
        self.assertEqual(self.get('/ticker/not a symbol').status_code, 422)
        calls = self.get('/calls', direction='fade').json()['calls']
        self.assertEqual([c['theme_id'] for c in calls], [S.TH_INS, S.TH_AI])
        self.assertEqual([c['trade_date'] for c in self.get('/calls', since_date='2026-12-09').json()['calls']],
                         ['20261210', '20261209'])
        for bad in ('20261201', '2026-02-30'):
            self.assertEqual(self.get('/calls', since_date=bad).status_code, 422, bad)
        found = self.get('/search', q='伯克希尔', days=365).json()
        self.assertEqual((found['mode'], [i['item_id'] for i in found['items']]), ('keyword', ['rss:feed-a:abc']))
        self.assertEqual([s['story_id'] for s in found['stories']], [S.ST_INS])
        self.assertEqual(self.get('/search', q='').status_code, 422)
        self.assertEqual(self.get('/search', q='a b c d e f').status_code, 422)

    def test_exposure_tripwire_pins_header_presence_only(self):
        # A tunnelled request (Cloudflare adds cf-connecting-ip) without the Access header trips the wire.
        tunnelled = self.client.get('/api/v1/intel/themes', headers={'cf-connecting-ip': '203.0.113.9'})
        self.assertEqual(tunnelled.status_code, 403)
        # Any value passes: the tripwire is NOT authentication (the JWT is not validated; see docs/TODO.md).
        any_header = self.client.get('/api/v1/intel/themes', headers={'cf-connecting-ip': '203.0.113.9',
                                                                      'cf-access-jwt-assertion': 'x'})
        self.assertEqual(any_header.status_code, 200)
        self.assertIs(intel_api.router.dependencies[0].dependency, exposure_tripwire)


class IntelApiErrorTest(TestCase):
    """Failures become 4xx/5xx with a JSON body, never an unhandled 500."""

    def client_with(self, provider):
        app = FastAPI()
        app.include_router(api_v1_router)
        app.dependency_overrides[intel_api.miner_db] = provider
        return TestClient(app, base_url=LOCAL, raise_server_exceptions=False)

    @staticmethod
    def failing_db(error):
        db = mock.MagicMock()
        db.__getitem__.return_value.find.side_effect = error
        return lambda: db

    def test_mongo_errors(self):
        slow = self.client_with(self.failing_db(ExecutionTimeout('operation exceeded time limit')))
        self.assertEqual(slow.get('/api/v1/intel/themes').status_code, 504)
        down = self.client_with(self.failing_db(ServerSelectionTimeoutError('no servers')))
        for path in ('/api/v1/intel/items', f'/api/v1/intel/themes/{S.TH_AI}', '/api/v1/intel/search?q=x'):
            self.assertEqual(down.get(path).status_code, 503, path)

    def test_db_provider_failure_is_503(self):
        app = FastAPI()
        app.include_router(api_v1_router)
        client = TestClient(app, base_url=LOCAL, raise_server_exceptions=False)
        with mock.patch('minerservice.api.v1._database.make_db_connection', side_effect=ServerSelectionTimeoutError('down')):
            self.assertEqual(client.get('/api/v1/intel/themes').status_code, 503)

    def test_bad_inputs_are_422(self):
        client = self.client_with(lambda: mock.MagicMock())
        self.assertEqual(client.get('/api/v1/intel/search', params={'q': 'a\x00b'}).status_code, 422)
        far = client.get('/api/v1/intel/items', params={'since': '0001-01-01T00:00:00+05:00'})
        self.assertEqual((far.status_code, far.json()['detail']['field']), (422, 'since'))


def _db_down():
    raise HTTPException(status_code=503, detail='test: no database')


class IntelPrivacyTest(TestCase):
    """A web page on another origin must not read the private intel API (review_C I1)."""
    EVIL = {'Origin': 'http://evil.example'}
    PREFLIGHT = {**EVIL, 'Access-Control-Request-Method': 'GET'}

    @classmethod
    def setUpClass(cls):
        from minerservice import main  # pylint: disable=import-outside-toplevel
        cls.app = main.app

    def setUp(self):
        self.app.dependency_overrides[intel_api.miner_db] = _db_down
        self.addCleanup(self.app.dependency_overrides.pop, intel_api.miner_db, None)
        self.client = TestClient(self.app, base_url=LOCAL, raise_server_exceptions=False)

    def test_intel_answers_carry_no_cors_header(self):
        got = self.client.get('/api/v1/intel/themes', headers=self.EVIL)
        self.assertEqual(got.status_code, 503)
        self.assertNotIn('access-control-allow-origin', got.headers)
        preflight = self.client.options('/api/v1/intel/themes', headers=self.PREFLIGHT)
        self.assertNotIn('access-control-allow-origin', preflight.headers)

    def test_other_endpoints_keep_the_wildcard(self):
        got = self.client.get('/api/v1/no-such-endpoint', headers=self.EVIL)
        self.assertEqual(got.headers.get('access-control-allow-origin'), '*')
        preflight = self.client.options('/api/v1/market-data/realtime/quote/SPY', headers=self.PREFLIGHT)
        self.assertEqual(preflight.headers.get('access-control-allow-origin'), '*')

    def test_intel_refuses_unknown_hosts(self):
        for host in ('evil.example', 'attacker.test:80', '127.0.0.1.nip.io'):
            with self.subTest(host=host):
                self.assertEqual(self.client.get('/api/v1/intel/themes', headers={'Host': host}).status_code, 400)
        for host in ('localhost', '127.0.0.1:3080', 'localhost:80', 'miner', 'miner:80', '[::1]:3080'):
            with self.subTest(host=host):
                self.assertEqual(self.client.get('/api/v1/intel/themes', headers={'Host': host}).status_code, 503)
        self.assertEqual(self.client.get('/api/v1/no-such-endpoint', headers={'Host': 'evil.example'}).status_code,
                         404)

    def test_allowed_hosts_are_configurable(self):
        with mock.patch.dict(os.environ, {'INTEL_ALLOWED_HOSTS': 'intel.example.com, localhost'}):
            self.assertEqual(self.client.get('/api/v1/intel/themes', headers={'Host': 'intel.example.com'}).status_code,
                             503)
            self.assertEqual(self.client.get('/api/v1/intel/themes', headers={'Host': 'miner'}).status_code, 400)
        with mock.patch.dict(os.environ, {'INTEL_ALLOWED_HOSTS': ' '}):
            self.assertEqual(self.client.get('/api/v1/intel/themes', headers={'Host': 'miner'}).status_code, 503)


class NginxIntelLocationTest(TestCase):
    """The miner nginx proxies /api/v1/intel/ without its wildcard CORS headers."""

    @staticmethod
    def location(conf: str, prefix: str) -> str:
        start = conf.index(f'location {prefix} {{')
        depth, end = 0, start
        for end, char in enumerate(conf[start:], start):
            depth += {'{': 1, '}': -1}.get(char, 0)
            if char == '}' and depth == 0:
                break
        return conf[start:end + 1]

    def test_intel_location_proxies_without_cors(self):
        conf = (REPO / 'Deploy' / 'miner' / 'nginx.conf').read_text(encoding='utf-8')
        intel = self.location(conf, '/api/v1/intel/')
        self.assertIn('proxy_pass http://uvicorn;', intel)
        self.assertIn('proxy_set_header Host $http_host;', intel)
        self.assertNotIn('Access-Control', intel)
        self.assertIn("add_header 'Access-Control-Allow-Origin' '*' always;", self.location(conf, '/'))
