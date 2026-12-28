import ast
import asyncio
import json
import logging
import os
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

import minerservice
from minerservice.api.v1 import watchlist
from minerservice.services.redis_subscription_service import RedisSubscriptionService
from minerservice.utils.clock import epoch_text, parse_time, utc_text
from minerservice.ws.connection_manager_v2 import WebSocketConnectionManager
from minerservice.ws.room_manager import RoomManager

NOON = datetime(2026, 12, 28, 17, 0, tzinfo=timezone.utc)
UTC_TEXT = r'^\d{4}-\d\d-\d\dT[\d:.]+\+00:00$'


def times_without_a_zone(code: str) -> list[str]:
    def zoned(call: ast.Call) -> bool:
        given = [*call.args, *(k.value for k in call.keywords)][call.func.attr == 'fromtimestamp':]
        return call.func.attr in ('now', 'fromtimestamp') and any(ast.unparse(zone) != 'None' for zone in given)
    return [ast.unparse(n) for n in ast.walk(ast.parse(code)) if isinstance(n, ast.Call)
            and isinstance(n.func, ast.Attribute) and ast.unparse(n.func.value).endswith('datetime')
            and n.func.attr in ('now', 'today', 'utcnow', 'fromtimestamp', 'utcfromtimestamp') and not zoned(n)]


class ClockTest(unittest.TestCase):
    def setUp(self):
        zone = mock.patch.dict(os.environ, TZ='America/Toronto')
        zone.start()
        self.addCleanup(time.tzset)
        self.addCleanup(zone.stop)
        time.tzset()

    def test_times_are_written_in_utc_with_their_offset(self):
        self.assertRegex(utc_text(), UTC_TEXT)
        self.assertLess(abs(datetime.now(timezone.utc) - parse_time(utc_text())), timedelta(minutes=1))

    def test_an_epoch_in_seconds_or_milliseconds_is_the_same_moment(self):
        for epoch in (NOON.timestamp(), str(int(NOON.timestamp())), NOON.timestamp() * 1000):
            self.assertEqual(epoch_text(epoch), '2026-12-28T17:00:00+00:00')
        for unknown in (None, 0, '0', '0.0', 'soon', 'nan', float('inf'), '1e17', 10 ** 400, [], -1e30):
            self.assertLess(abs(datetime.now(timezone.utc) - parse_time(epoch_text(unknown))), timedelta(minutes=1), unknown)

    def test_a_time_stored_before_this_rule_is_read_as_local(self):
        self.assertEqual(parse_time('2026-12-28T12:00:00'), NOON)
        self.assertEqual(parse_time('2026-12-28T17:00:00+00:00'), NOON)

    def test_no_code_writes_a_time_without_its_zone(self):
        for path in Path(minerservice.__file__).parent.rglob('*.py'):
            self.assertEqual(times_without_a_zone(path.read_text()), [], path)
        for relapse in ('datetime.now()', 'datetime.datetime.now(\n)', 'datetime.now(tz=None)', 'datetime.utcnow()',
                        'datetime.today()', 'datetime.fromtimestamp(ts)', 'f(datetime.fromtimestamp(ts), 1)'):
            self.assertEqual(len(times_without_a_zone(relapse)), 1, relapse)
        for fine in ('datetime.now(timezone.utc)', 'datetime.fromtimestamp(ts, tz=timezone.utc)'):
            self.assertEqual(times_without_a_zone(fine), [], fine)


class StoredTimesTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        logging.disable(logging.CRITICAL)
        self.addCleanup(logging.disable, logging.NOTSET)

    async def test_only_connections_without_a_recent_heartbeat_are_removed(self):
        now = datetime.now(timezone.utc)
        beats = {'fresh': now, 'stale': now - timedelta(minutes=3)}
        stored = {name: at.isoformat() for name, at in beats.items()}
        stored |= {f'{name} before the change': at.astimezone().replace(tzinfo=None).isoformat()
                   for name, at in beats.items()}
        redis = mock.AsyncMock()
        redis.keys.return_value = list(stored)
        redis.hget.side_effect = lambda key, _field: stored[key]
        manager = WebSocketConnectionManager()
        with mock.patch.object(manager, 'get_redis', mock.AsyncMock(return_value=redis)):
            await manager.cleanup_stale_connections()
        self.assertEqual([call.args[0] for call in redis.delete.await_args_list], ['stale', 'stale before the change'])

    async def test_a_room_is_stale_after_an_hour(self):
        now = datetime.now(timezone.utc)
        rooms = [{'room_id': name, 'client_count': 1, 'last_activity': (now - timedelta(minutes=minutes)).isoformat()}
                 for name, minutes in (('quiet', 61), ('busy', 59))]
        manager = RoomManager(mock.AsyncMock(), mock.MagicMock())
        manager.running, manager.logger = True, mock.MagicMock()
        with mock.patch.object(manager, 'list_rooms', mock.AsyncMock(return_value=rooms)), \
                mock.patch('minerservice.ws.room_manager.asyncio.sleep',
                           mock.AsyncMock(side_effect=[None, asyncio.CancelledError])), \
                self.assertRaises(asyncio.CancelledError):
            await manager._cleanup_loop()
        manager.logger.error.assert_not_called()
        self.assertEqual([call.args[0] for call in manager.logger.warning.call_args_list],
                         ['Room quiet is stale but has 1 clients'])

    async def test_a_quote_carries_the_time_of_the_trade_in_utc(self):
        send = mock.AsyncMock()
        service = RedisSubscriptionService(mock.MagicMock(), send)
        await service._handle_quote_message('quotes:NVDA', {'price': 1, 'time': str(int(NOON.timestamp() * 1000))})
        message = send.await_args.args[1]
        self.assertEqual(message['data']['timestamp'], '2026-12-28T17:00:00+00:00')
        self.assertRegex(message['timestamp'], UTC_TEXT)

    async def test_the_watchlist_file_holds_utc(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(folder.name)
        self.assertEqual((await watchlist.add_to_watchlist('nvda'))['status'], 'success')
        self.assertRegex(json.loads(Path('watchlist.json').read_text())[0]['added_at'], UTC_TEXT)
