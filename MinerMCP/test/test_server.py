"""End-to-end: real HTTP server + official MCP client, data in a disposable MongoDB."""
import asyncio
import base64
import os
import socket
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from unittest import TestCase, skipUnless

import httpx2
import uvicorn
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from minermcp import Settings, create_app
from minermcp.cursor import decode_cursor, encode_cursor
from minermcp.settings import RateLimit

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'DataMiner' / 'test'))
from market_data._mongo import TestDatabase, available  # noqa: E402
from market_data.test_md_pure import SCHEDULE  # noqa: E402
from market_data.test_md_service_integration import seed_5m, seed_daily  # noqa: E402

from dataminer.market_data import MarketDataService  # noqa: E402

TOKEN = 't' * 40
SECRET = os.urandom(32)
NOW = datetime(2026, 12, 2, 12, tzinfo=timezone.utc)


def settings(**overrides):
    base = dict(cursor_secret=SECRET, auth_token=TOKEN)
    base.update(overrides)
    return Settings(**base)


class ServerThread:
    def __init__(self, app):
        sock = socket.socket()
        sock.bind(('127.0.0.1', 0))
        self.port = sock.getsockname()[1]
        sock.close()
        self.server = uvicorn.Server(uvicorn.Config(app, host='127.0.0.1', port=self.port, log_level='warning'))
        self.thread = threading.Thread(target=self.server.run, daemon=True)

    def __enter__(self):
        self.thread.start()
        deadline = time.time() + 10
        while not self.server.started and time.time() < deadline:
            time.sleep(0.05)
        return f'http://127.0.0.1:{self.port}'

    def __exit__(self, *exc):
        self.server.should_exit = True
        self.thread.join(5)


def call(base, tool, args, token=TOKEN):
    async def go():
        async with httpx2.AsyncClient(headers={'Authorization': f'Bearer {token}'}, timeout=30) as http:
            async with Client(streamable_http_client(f'{base}/mcp', http_client=http)) as client:
                if tool == '__list__':
                    return await client.list_tools()
                if tool == '__resource__':
                    return await client.read_resource('market://capabilities')
                return await client.call_tool(tool, args)
    return asyncio.run(go())


class SettingsAndCursorTest(TestCase):
    def test_settings_validation(self):
        secret = base64.urlsafe_b64encode(os.urandom(32)).rstrip(b'=').decode()
        ok = Settings.from_env({'MCP_AUTH_TOKEN': TOKEN, 'MCP_CURSOR_HMAC_SECRET': secret,
                                'MCP_ALLOWED_HOSTS': 'miner-mcp:8000, localhost:*'})
        self.assertEqual(ok.allowed_hosts, ('miner-mcp:8000', 'localhost:*'))
        self.assertNotIn(TOKEN, repr(ok))
        for env in ({'MCP_AUTH_TOKEN': 'short', 'MCP_CURSOR_HMAC_SECRET': secret},
                    {'MCP_AUTH_TOKEN': TOKEN, 'MCP_CURSOR_HMAC_SECRET': 'abc'},
                    {'MCP_AUTH_TOKEN': TOKEN}):
            with self.subTest(env=list(env)), self.assertRaises(ValueError):
                Settings.from_env(env)

    def test_cursor_roundtrip_tamper_expiry(self):
        from minermcp.cursor import CursorError
        token = encode_cursor({'fp': 'x', 'exp': 100}, SECRET)
        self.assertEqual(decode_cursor(token, SECRET, 50)['fp'], 'x')
        with self.assertRaises(CursorError):
            decode_cursor(token, SECRET, 101)
        with self.assertRaises(CursorError):
            decode_cursor(token, os.urandom(32), 50)
        body, sig = token.split('.')
        with self.assertRaises(CursorError):
            decode_cursor(body[:-2] + 'AA.' + sig, SECRET, 50)


@skipUnless(available(), 'test MongoDB not running (see DataMiner/test/market_data/_mongo.py)')
class McpEndToEndTest(TestCase):
    @classmethod
    def setUpClass(cls):
        cls._ctx = TestDatabase()
        cls.db = cls._ctx.__enter__()
        seed_daily(cls.db)
        seed_5m(cls.db)
        cls.db.index_tickers.insert_many([
            {'index_name': 'ndx', 'as_of_date': '20260129', 'tickers': ['AAPL', 'MSFT']},
            {'index_name': 'ndx', 'as_of_date': '20261130', 'tickers': ['AAPL', 'MSFT', 'BRK-B']}])
        cls.service = MarketDataService(lambda: cls.db, schedule_provider=lambda _now: SCHEDULE)

    @classmethod
    def tearDownClass(cls):
        cls._ctx.__exit__(None, None, None)

    def serve(self, **overrides):
        return ServerThread(create_app(settings(**overrides), self.service, clock=lambda: NOW,
                                       intel_db=lambda: self.db))

    def args(self, **kw):
        return {'ticker': 'aapl', 'start': '2025-01-01', 'end': '2026-12-01', 'interval': '1d',
                'indicators': [{'name': 'ema', 'periods': [10, 144]},
                               {'name': 'macd', 'configs': [{'fast': 12, 'slow': 26, 'signal': 9}]}], **kw}

    def test_auth_host_and_health(self):
        with self.serve() as base:
            self.assertEqual(httpx2.get(f'{base}/healthz').status_code, 200)
            self.assertEqual(httpx2.get(f'{base}/readyz').json(), {'status': 'ready'})
            self.assertEqual(httpx2.post(f'{base}/mcp', json={}).status_code, 401)
            self.assertEqual(httpx2.post(f'{base}/mcp', json={}, headers={'Authorization': 'Bearer wrong'}).status_code, 401)
            bad_host = httpx2.post(f'{base}/mcp', json={}, headers={'Authorization': f'Bearer {TOKEN}', 'Host': 'evil.example'})
            self.assertEqual(bad_host.status_code, 421)

    def test_tool_listing_is_read_only_and_closed(self):
        with self.serve() as base:
            tools = {t.name: t for t in call(base, '__list__', None).tools}
        self.assertEqual(set(tools), {'get_index_constituents', 'get_market_data', 'get_capabilities',
                                      'intel_search', 'intel_themes', 'intel_theme', 'intel_ticker', 'intel_calls'})
        for tool in tools.values():
            self.assertTrue(tool.annotations.read_only_hint)
            self.assertFalse(tool.input_schema.get('additionalProperties', True))
            self.assertIsNotNone(tool.output_schema)

    def test_market_data_pages_and_formats(self):
        with self.serve() as base:
            single = call(base, 'get_market_data', self.args(page_size=2000)).structured_content
            rows, cursor = [], None
            while True:
                result = call(base, 'get_market_data', self.args(page_size=97, cursor=cursor))
                self.assertFalse(result.is_error, result.content)
                rows += result.structured_content['rows']
                cursor = result.structured_content['next_cursor']
                if not cursor:
                    break
            objects = call(base, 'get_market_data', self.args(output_format='objects', page_size=3)).structured_content
        self.assertEqual(rows, single['rows'])
        self.assertEqual(single['columns'][:8], ['timestamp', 'session_date', 'open', 'high', 'low', 'close',
                                                 'volume', 'amount_estimate'])
        self.assertEqual(single['columns'][8:], ['ema:10', 'ema:144', 'macd:12/26/9.line', 'macd:12/26/9.signal',
                                                 'macd:12/26/9.histogram'])
        self.assertEqual(single['metadata']['ticker'], 'AAPL')
        self.assertEqual(objects['bars'][0]['session_date'], single['rows'][0][1])
        self.assertIsNone(objects['rows'])

    def test_errors_are_structured(self):
        with self.serve() as base:
            cases = {
                'data_not_found': self.args(ticker='ZZZZ'),
                'invalid_argument': self.args(start='2026-12-01', end='2026-01-01'),
                'cursor_invalid': self.args(cursor='abc.def'),
            }
            first = call(base, 'get_market_data', self.args(page_size=5)).structured_content
            cases['cursor_invalid '] = self.args(page_size=6, cursor=first['next_cursor'])  # args changed
            for code, args in cases.items():
                with self.subTest(code=code):
                    result = call(base, 'get_market_data', args)
                    self.assertTrue(result.is_error)
                    self.assertEqual(result.structured_content['error']['code'], code.strip())
                    self.assertTrue(result.structured_content['error']['correlation_id'])
            unknown = call(base, 'get_market_data', {**self.args(), 'bogus': 1})
            self.assertTrue(unknown.is_error)
            self.assertEqual(unknown.structured_content['error']['field'], 'bogus')
            self.db.ticker_daily_info.update_one({'trade_date': '2025,06,02,00,00,00,000000'},
                                                 {'$mul': {'close': 2}})
            try:
                stale = call(base, 'get_market_data', self.args(page_size=5, cursor=first['next_cursor']))
            finally:
                self.db.ticker_daily_info.update_one({'trade_date': '2025,06,02,00,00,00,000000'},
                                                     {'$mul': {'close': 0.5}})
            self.assertEqual(stale.structured_content['error']['code'], 'cursor_stale')

    def test_rate_limit(self):
        tight = {'get_index_constituents': RateLimit(1, 1), 'get_market_data': RateLimit(1, 1),
                 'get_capabilities': RateLimit(1, 1)}
        with self.serve(client_limits=tight) as base:
            self.assertFalse(call(base, 'get_index_constituents', {'index': 'ndx'}).is_error)
            limited = call(base, 'get_index_constituents', {'index': 'ndx'})
        self.assertEqual(limited.structured_content['error']['code'], 'rate_limited')
        self.assertGreater(limited.structured_content['error']['retry_after_ms'], 0)

    def test_constituents_and_capabilities(self):
        with self.serve() as base:
            latest = call(base, 'get_index_constituents', {'index': 'ndx'}).structured_content
            caps = call(base, 'get_capabilities', {}).structured_content
            resource = call(base, '__resource__', None)
        self.assertEqual(latest['tickers'], ['AAPL', 'MSFT', 'BRK.B'])
        self.assertEqual(latest['history_mode'], 'observed_valid_through')
        self.assertEqual(caps['data']['index_coverage'][0]['index'], 'ndx')
        self.assertIn('65m', caps['data']['intervals'])
        self.assertIn('"service":"miner-market-data"', resource.contents[0].text)
