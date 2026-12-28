import unittest
from unittest import mock

from minerservice.api.v1 import websocket
from minerservice.services.redis_subscription_service import RedisSubscriptionService
from minerservice.ws.connection_manager_v2 import WebSocketConnectionManager


class StatusTest(unittest.IsolatedAsyncioTestCase):
    async def test_the_status_lists_what_is_subscribed(self):
        redis = mock.AsyncMock()
        redis.keys.return_value, redis.info.return_value = [], {'connected_clients': 2}
        manager = WebSocketConnectionManager()
        manager.redis_subscription_service = RedisSubscriptionService(mock.MagicMock(), mock.AsyncMock())
        manager.redis_subscription_service.active_quote_subscriptions.add('NVDA')
        with mock.patch.object(manager, 'get_redis', mock.AsyncMock(return_value=redis)), \
                mock.patch.object(websocket, 'get_websocket_manager', return_value=manager):
            status = await websocket.get_websocket_status()
        self.assertEqual((status['status'], status.get('message')), ('healthy', None))
        self.assertEqual((status['redis']['connected_clients'], status['process']['local_connections'],
                          status['redis_subscription_service']['active_quote_subscriptions']), (2, 0, ['NVDA']))


if __name__ == '__main__':
    unittest.main()
