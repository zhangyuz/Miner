"""The live quotes as the web page sees them; Redis and BarsManager are stood in for."""
import asyncio
import json
import logging
import time
import unittest
from unittest import mock

import pandas as pd
from dataminer import BarsManager
from fastapi import WebSocketDisconnect
from fastapi.testclient import TestClient
from minerservice import main
from minerservice.services import redis_subscription_service
from minerservice.services.redis_subscription_service import RETRY_S
from minerservice.ws import connection_manager, session
from redis.exceptions import ConnectionError

QUOTE = {'price': 101, 'change': 2, 'change_percent': 2.02, 'day_volume': '1300', 'time': '1798477200000'}
BAR = {'timestamp': 1798477200000, 'open': 1, 'high': 3, 'low': 1, 'close': 2, 'volume': 5}
HISTORY = pd.DataFrame({'Open': [1.0], 'High': [2.0], 'Low': [.5], 'Close': [1.5], 'Volume': [10]},
                       index=pd.DatetimeIndex(['2026-12-28T14:30:00Z']))
UTC_TEXT = r'^\d{4}-\d\d-\d\dT[\d:.]+\+00:00$'


class StandInRedis:
    def __init__(self):
        self.away, self.reading, self.read_while_closed = 0, False, []
        self.info = mock.AsyncMock(return_value={
            'connected_clients': 2, 'used_memory_human': '1M', 'uptime_in_seconds': 60})
        self.pubsub = lambda: self

    async def psubscribe(self, **handlers):
        if self.away:
            self.away -= 1
            raise ConnectionError('away')
        self.handlers = handlers

    async def aclose(self):
        self.read_while_closed.append(self.reading)

    async def run(self, exception_handler):
        self.exception_handler, self.reading = exception_handler, True
        try:
            await asyncio.Event().wait()
        finally:
            self.reading = False

    async def publish(self, channel, content):
        await self.handlers[f'{channel.split(":")[0]}:*']({'channel': channel, 'data': json.dumps(content)})


class LiveQuotesTest(unittest.TestCase):
    def setUp(self):
        logging.disable(logging.CRITICAL)
        self.addCleanup(logging.disable, logging.NOTSET)
        self.source = mock.create_autospec(BarsManager, instance=True)
        self.source.supported_intervals, self.source.subscribed_tickers = ['1m', '5m'], set()
        self.source.subscribe.side_effect = self.source.subscribed_tickers.add
        known = {'NVDA': QUOTE, 'FLAT': {'id': 'FLAT'}}
        self.source.get_latest_quote.side_effect = lambda ticker: known.get(ticker, {})
        self.source.get_bars.return_value = HISTORY
        self.redis = StandInRedis()
        for patcher in (mock.patch.object(connection_manager.redis, 'Redis', return_value=self.redis),
                        mock.patch.object(BarsManager, 'get_instance', return_value=self.source),
                        mock.patch.object(main, 'is_prod', return_value=False)):
            self.enterContext(patcher)
        connection_manager.get_websocket_manager.cache_clear()
        self.addCleanup(connection_manager.get_websocket_manager.cache_clear)
        self.manager = connection_manager.get_websocket_manager()

    def start(self) -> TestClient:
        self.client = self.enterContext(TestClient(main.app, base_url='http://localhost:3080'))
        return self.client

    def open(self, client_id: str):
        return self.client.websocket_connect(f'ws://localhost:3080/ws/{client_id}')

    def page(self, client_id: str, *messages: dict):
        page = self.enterContext(self.open(client_id))
        self.tell(page, *messages)
        return page

    def tell(self, page, *messages: dict) -> list[dict]:
        """All the page got up to the answer to a ping."""
        for message in (*messages, {'type': 'ping'}):
            page.send_json(message)
        heard = []
        while (answer := page.receive_json())['type'] != 'pong':
            self.assertRegex(answer.pop('timestamp', '2026-01-01T0+00:00'), UTC_TEXT)
            heard.append(answer)
        return heard

    def publish(self, channel: str, content: dict) -> None:
        self.client.portal.call(self.redis.publish, channel, content)

    def asked(self) -> list[tuple]:
        """What was asked of the source of the quotes since the last call."""
        calls = [(name, *args) for name, args, _ in self.source.method_calls if 'subscribe' in name]
        self.source.reset_mock()
        return calls

    def get(self, path: str) -> dict:
        return self.client.get(f'/api/v1/websocket{path}').json()

    def post(self, path: str, **params) -> dict:
        return self.client.post(f'/api/v1/websocket{path}', params=params).json()


WATCH, LEAVE = {'type': 'subscribe', 'symbol': 'NVDA'}, {'type': 'unsubscribe', 'symbol': 'NVDA'}
WATCH_BARS = {'type': 'subscribe_bars', 'symbol': 'nvda', 'interval': '5m'}
LIVE = {'type': 'quote', 'data': {'symbol': 'NVDA', 'price': 101, 'change': 2, 'changePercent': 2.02, 'volume': '1300',
                                  'timestamp': '2026-12-28T17:00:00+00:00'}}


class PageTest(LiveQuotesTest):
    def setUp(self):
        super().setUp()
        self.start()

    def test_a_page_gets_the_last_quote_and_then_each_new_one(self):
        with self.open('A') as page:
            self.assertEqual((page.receive_json()['type'], self.tell(page)), ('connected', []))
            subscribed, last = self.tell(page, {**WATCH, 'symbol': ' nvda '})
            self.assertEqual(subscribed, {'type': 'subscribed', 'symbol': 'NVDA', 'room_id': 'quotes:NVDA'})
            self.assertEqual(last, {'type': 'quote_update', 'data': {**LIVE['data'], 'volume': 1300}})
            self.publish('quotes:NVDA', QUOTE)
            self.publish('quotes:AAPL', QUOTE)
            self.assertEqual(self.tell(page), [LIVE])

    def test_a_page_gets_all_bars_and_then_each_new_one(self):
        page = self.page('A')
        subscribed, history = self.tell(page, WATCH_BARS)
        self.assertEqual(subscribed, {'type': 'bars_subscribed', 'symbol': 'NVDA', 'interval': '5m',
                                      'room_id': 'bars:NVDA:5m'})
        self.assertEqual(history, {'type': 'bars', 'data': {
            'symbol': 'NVDA', 'interval': '5m', 'is_snapshot': True,
            'bars': [{'timestamp': 1798468200000, 'open': 1, 'high': 2, 'low': .5, 'close': 1.5, 'volume': 10}]}})
        self.publish('bars:NVDA:5m', BAR)
        self.publish('bars:NVDA:1m', BAR)
        self.assertEqual(self.tell(page), [{'type': 'bars', 'data': {
            'symbol': 'NVDA', 'interval': '5m', 'is_snapshot': False, 'bars': [BAR]}}])
        self.assertEqual(self.tell(page, {**WATCH_BARS, 'type': 'unsubscribe_bars'}),
                         [{'type': 'bars_unsubscribed', 'symbol': 'NVDA', 'interval': '5m'}])
        self.assertEqual(self.asked(), [('subscribe_intraday', 'NVDA', '5m'), ('unsubscribe_intraday', 'NVDA', '5m')])

    def test_daily_bars_have_no_live_source(self):
        page = self.page('A', {**WATCH_BARS, 'interval': '1d'})
        self.assertEqual(self.get('/clients/A/rooms')['rooms'], ['bars:NVDA:1d'])
        self.tell(page, {**WATCH_BARS, 'type': 'unsubscribe_bars', 'interval': '1d'})
        self.assertEqual(self.asked(), [])

    def test_a_page_that_leaves_does_not_cut_off_the_others(self):
        first, second = self.page('A', WATCH), self.page('B', WATCH)
        self.assertEqual(self.tell(first, LEAVE, LEAVE), [{'type': 'unsubscribed', 'symbol': 'NVDA'}] * 2)
        self.publish('quotes:NVDA', QUOTE)
        self.assertEqual((self.tell(first), self.tell(second)), ([], [LIVE]))
        self.assertEqual(self.asked(), [('subscribe', 'NVDA')])
        self.tell(second, LEAVE)
        self.assertEqual(self.asked(), [('unsubscribe', 'NVDA')])

    def test_nothing_is_kept_of_a_closed_page(self):
        with self.open('A') as page:
            self.tell(page, WATCH, WATCH_BARS)
            self.asked()
        self.assertCountEqual(self.asked(), [('unsubscribe', 'NVDA'), ('unsubscribe_intraday', 'NVDA', '5m')])
        self.assertEqual((self.manager.connections, self.manager.rooms), ({}, {}))

    def test_a_page_that_reconnected_keeps_its_quotes_when_the_former_connection_ends(self):
        with self.open('A') as former:
            self.tell(former, WATCH)
            page = self.page('A', WATCH)
        self.publish('quotes:NVDA', QUOTE)
        self.assertEqual(self.tell(page), [LIVE])

    def test_a_page_that_cannot_be_reached_is_dropped_and_the_others_are_served(self):
        lost, page = self.page('A', WATCH), self.page('B', WATCH)
        with mock.patch.object(self.manager.connections['A'].websocket, 'send_text', side_effect=RuntimeError):
            self.publish('quotes:NVDA', QUOTE)
        self.assertEqual((self.tell(page), list(self.manager.connections)), ([LIVE], ['B']))
        self.page('C')
        with mock.patch.object(self.manager.connections['B'].websocket, 'send_text', side_effect=RuntimeError):
            self.assertIn('to 1 clients', self.post('/broadcast', message='x')['message'])
        self.assertEqual(self.get('/rooms')['rooms'], [])
        with self.assertRaises(WebSocketDisconnect):
            lost.receive_json()

    def test_a_page_that_stops_reading_is_dropped_and_the_others_are_served(self):
        async def never(*_):
            await asyncio.Event().wait()
        self.page('A', WATCH)
        page, stuck = self.page('B', WATCH), self.manager.connections['A'].websocket
        with mock.patch.multiple(connection_manager, SEND_S=.05, CLOSE_S=.05), \
                mock.patch.multiple(stuck, send_text=never, close=never):
            self.publish('quotes:NVDA', QUOTE)
            self.assertEqual((self.tell(page), list(self.manager.connections)), ([LIVE], ['B']))

    def test_a_page_that_closes_slowly_has_its_own_time_for_it(self):
        async def never(*_):
            await asyncio.Event().wait()

        async def slowly(*_):
            await asyncio.sleep(.2)
            closed.append(True)
        closed, stuck = [], self.page('A', WATCH) and self.manager.connections['A'].websocket
        with mock.patch.multiple(connection_manager, SEND_S=.05, CLOSE_S=30), \
                mock.patch.multiple(stuck, send_text=never, close=slowly):
            self.publish('quotes:NVDA', QUOTE)
        self.assertEqual((closed, list(self.manager.connections)), ([True], []))

    def test_a_code_is_used_as_the_page_wrote_it(self):
        page = self.page('A')
        for code in ('0700.HK', 'DX-Y.NYB', 'BRK-B', '^SPX'):
            with self.subTest(code):
                subscribed, history = self.tell(page, {**WATCH_BARS, 'symbol': code})
                self.assertEqual((subscribed['symbol'], history['data']['symbol']), (code, code))
                self.tell(page, {**WATCH, 'symbol': code}, {**LEAVE, 'symbol': code})
                self.assertEqual(self.asked(), [('subscribe_intraday', code, '5m'), ('subscribe', code),
                                                ('unsubscribe', code)])

    def test_a_ticker_without_a_quote_yet_is_only_confirmed(self):
        self.assertEqual([m['type'] for m in self.tell(self.page('A'), {**WATCH, 'symbol': 'AAPL'})], ['subscribed'])
        quote = self.client.get('/api/v1/market-data/realtime/quote/AAPL').json()
        self.assertEqual((quote['price'], quote['status']), (0, 'subscribed_waiting_for_data'))

    def test_what_the_source_leaves_out_is_zero(self):
        page = self.page('A')
        flat = {'symbol': 'FLAT', 'price': 0, 'change': 0, 'changePercent': 0, 'volume': 0}
        _, last = self.tell(page, {**WATCH, 'symbol': 'FLAT'})
        self.tell(page, WATCH_BARS)
        self.publish('quotes:FLAT', {})
        self.publish('bars:NVDA:5m', {})
        live, bars = self.tell(page)
        for quote in (last['data'], live['data']):
            self.assertRegex(quote.pop('timestamp'), UTC_TEXT)
            self.assertEqual(quote, flat)
        self.assertEqual(bars['data']['bars'], [dict.fromkeys(BAR, 0)])

    def test_what_cannot_be_done_is_answered_and_the_connection_stays(self):
        self.source.get_bars.return_value = HISTORY[:0]
        page = self.page('A')
        for message, reason in (
                ({'type': 'nonsense'}, 'Unknown message type: nonsense'), ({**WATCH, 'symbol': ' '}, 'Invalid symbol'),
                ({'type': 'unsubscribe'}, 'Invalid symbol'), ({**WATCH_BARS, 'interval': '7m'}, 'Invalid interval: 7m'),
                (WATCH_BARS, 'No bars data available for NVDA 5m'), ([], 'Internal server error'),
                ({'type': 'room_broadcast', 'room_id': 'quotes:NVDA'}, 'Room ID and message are required'),
                ({'type': 'room_broadcast', 'message': 'x'}, 'Room ID and message are required')):
            with self.subTest(message):
                *_, answer = self.tell(page, message)
                self.assertEqual((answer['type'], answer['message'][:len(reason)]), ('error', reason))
        page.send_text('no json')
        self.assertEqual(self.tell(page), [{'type': 'error', 'message': 'Invalid JSON format'}])
        self.source.subscribe.side_effect = None
        *_, answer = self.tell(page, {**WATCH, 'symbol': 'AAPL'})
        self.assertEqual(answer, {'type': 'error', 'message': 'No quote data available for AAPL'})

    def test_a_page_tells_the_others_in_the_room(self):
        first, second = self.page('A', WATCH), self.page('B', WATCH)
        note = {'type': 'room_broadcast', 'room_id': 'quotes:NVDA', 'message': '{"type": "note"}'}
        self.assertEqual(self.tell(first, note),
                         [{'type': 'room_broadcast_sent', 'room_id': 'quotes:NVDA', 'client_count': 1}])
        self.publish('quotes:NVDA', QUOTE)
        self.assertEqual((self.tell(first), self.tell(second)), ([LIVE], [{'type': 'note'}, LIVE]))
        self.assertEqual(self.tell(first, {'type': 'get_rooms'}), [{'type': 'client_rooms', 'rooms': ['quotes:NVDA']}])


class AddressTest(LiveQuotesTest):
    def test_the_state_of_the_live_quotes(self):
        self.start()
        self.page('A', WATCH)
        self.assertEqual(self.get('/status'), {
            'status': 'healthy', 'process': {'local_connections': 1, 'running': True}, 'rooms': {'quotes:NVDA': 1},
            'redis': {'connected_clients': 2, 'used_memory': '1M', 'uptime': 60}})
        self.assertEqual(self.get('/rooms/quotes:NVDA'), {'room_id': 'quotes:NVDA', 'client_count': 1})
        self.assertEqual(self.get('/rooms/quotes:AAPL'), {'error': 'Room quotes:AAPL not found'})
        connection, = self.get('/connections')['connections']
        self.assertEqual(connection['client_id'], 'A')
        self.assertRegex(connection['connected_at'], UTC_TEXT)
        self.redis.info.side_effect = OSError('no answer')
        status = self.get('/status')
        self.assertEqual((status['status'], status['redis']), ('unavailable', {'error': 'no answer'}))

    def test_rooms_and_messages_from_outside(self):
        self.start()
        page = self.page('A')
        self.assertIn('error', self.post('/rooms/quotes:NVDA/join', client_id='nobody'))
        self.assertEqual(self.post('/rooms/quotes:NVDA/join', client_id='A')['status'], 'success')
        for path in ('/rooms/quotes:NVDA/broadcast', '/broadcast'):
            self.assertIn('to 1 clients', self.post(path, message='{"type": "news"}')['message'])
        nobody = self.post('/rooms/quotes:NVDA/broadcast', message='x', exclude_client='A')
        self.assertIn('to 0 clients', nobody['message'])
        self.assertEqual(self.tell(page), [{'type': 'news'}] * 2)
        self.assertEqual(self.post('/rooms/quotes:NVDA/leave', client_id='A')['status'], 'success')
        self.assertEqual((self.get('/rooms'), self.asked()),
                         ({'rooms': []}, [('subscribe', 'NVDA'), ('unsubscribe', 'NVDA')]))

    def test_quotes_and_bars_can_be_read_without_a_connection(self):
        def read(path):
            return self.client.get(f'/api/v1/market-data{path}').json()
        self.start()
        self.assertEqual(read('/realtime/quote/$nvda'), {**LIVE['data'], 'volume': 1300})
        self.assertEqual(read('/realtime/quote/BRK-B'), {'error': 'No quote data available for BRK-B'})
        bars = read('/bars/0700.hk/5m')
        self.assertEqual((bars['symbol'], bars['interval'], len(bars['bars'])), ('0700.HK', '5m', 1))
        self.assertIn('Invalid interval: 7m. Allowed: 1m, 5m', read('/bars/NVDA/7m')['error'])
        self.source.get_bars.return_value = HISTORY[:0]
        self.assertEqual(read('/bars/NVDA/5m'), {'error': 'No bars data available for NVDA 5m'})
        self.source.get_bars.side_effect = self.source.get_latest_quote.side_effect = OSError('away')
        for path in ('/bars/NVDA/5m', '/realtime/quote/NVDA'):
            self.assertIn('for NVDA', read(path)['error'])


class ServiceTest(LiveQuotesTest):
    def test_the_service_starts_without_redis_and_the_quotes_come_with_it(self):
        self.redis.away = 3
        with mock.patch.object(redis_subscription_service, 'RETRY_S', .01):
            self.start()
            page = self.page('A', WATCH)
            watchdog = time.monotonic() + 30
            while not self.redis.reading:
                self.assertLess(time.monotonic(), watchdog)
                self.tell(page)
        self.assertEqual(self.redis.away, 0)
        self.publish('quotes:NVDA', QUOTE)
        self.assertEqual(self.tell(page), [LIVE])

    def test_the_reader_goes_on_after_a_broken_message_and_waits_while_redis_is_away(self):
        self.start()
        for error, pauses in ((ValueError('broken'), []), (ConnectionError('away'), [mock.call(RETRY_S)])):
            with self.subTest(error), mock.patch.object(redis_subscription_service.asyncio, 'sleep') as sleep:
                asyncio.run(self.redis.exception_handler(error, None))
                self.assertEqual(sleep.await_args_list, pauses)

    def test_production_has_its_own_redis(self):
        for prod, host in ((True, 'miner-redis'), (False, 'localhost')):
            with mock.patch.object(connection_manager, 'is_prod', return_value=prod), TestClient(main.app):
                options = connection_manager.redis.Redis.call_args.kwargs
                self.assertEqual((options['host'], options['decode_responses']), (host, True))

    def test_the_end_of_the_service_closes_the_reader_and_redis(self):
        self.assertFalse(self.manager.running)
        with TestClient(main.app) as client:
            client.get('/api/v1/websocket/status')
            self.assertTrue(self.redis.reading)
        self.assertEqual((self.manager.running, self.redis.read_while_closed), (False, [False, False]))

    def test_a_page_that_leaves_before_its_answer_is_no_error(self):
        page, manager = mock.AsyncMock(), mock.AsyncMock()
        page.receive_text.return_value = '{"type": "ping"}'
        page.send_text.side_effect = (None, WebSocketDisconnect(1006))
        visit = session.Session(page, 'A', manager)
        with mock.patch.object(visit, 'logger') as logger:
            asyncio.run(visit.run())
        logger.exception.assert_not_called()
        manager.disconnect.assert_awaited_once_with(page, 'A')

    def test_only_production_looks_for_vegas_signals(self):
        for prod in (True, False):
            with self.subTest(prod=prod), mock.patch.object(main, 'is_prod', return_value=prod), \
                    mock.patch.object(main, 'VegasTunnelIntegration') as vegas:
                with TestClient(main.app):
                    self.assertEqual((vegas().start.call_count, vegas().stop.call_count), (prod, 0))
                self.assertEqual(vegas().stop.call_count, prod)


if __name__ == '__main__':
    unittest.main()
