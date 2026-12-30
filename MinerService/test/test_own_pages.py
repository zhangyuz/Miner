import os
from unittest import TestCase, mock

from fastapi.testclient import TestClient
from minerservice import main
from minerservice.api.v1._database import miner_db
from starlette.testclient import WebSocketDenialResponse

LOCAL, LIVE = 'http://localhost:3080', 'ws://localhost:3080/ws/x'
STATUS, WATCHLIST, TASK = '/api/v1/websocket/status', '/api/v1/watchlist', '/api/v1/tasks/update_market_pe'
OWN = ({}, {'Sec-Fetch-Site': 'same-origin', 'Origin': 'http://localhost:5173'}, {'Origin': 'http://127.0.0.1:3080'})
FOREIGN = ({'Sec-Fetch-Site': 'cross-site'}, {'Sec-Fetch-Site': 'same-site'}, {'Origin': 'http://evil.example'},
           {'Origin': 'null'}, {'Origin': ''}, {'Origin': 'http://[::1'},
           {'Sec-Fetch-Site': 'same-origin', 'Origin': 'http://evil.example'})
TUNNEL = {'cf-connecting-ip': '203.0.113.9'}


class OwnPagesTest(TestCase):
    def setUp(self):
        for name in ('minerservice.main.manager', 'minerservice.api.v1.websocket.get_websocket_manager',
                     'minerservice.api.v1.tasks.update_market_pe_task.delay'):
            patcher = mock.patch(name, mock.MagicMock(return_value=None))
            setattr(self, name.rsplit('.', 1)[1], patcher.start())
            self.addCleanup(patcher.stop)
        self.database = mock.MagicMock()
        main.app.dependency_overrides[miner_db] = lambda: self.database
        self.addCleanup(main.app.dependency_overrides.pop, miner_db)
        self.client = TestClient(main.app, base_url=LOCAL)

    def statuses(self, headers) -> set[int]:
        return {self.client.request(method, path, headers=headers).status_code
                for method, path in (('GET', STATUS), ('POST', TASK))}

    def test_a_script_and_our_own_pages_are_served(self):
        for headers in OWN:
            with self.subTest(headers):
                self.assertEqual(self.statuses(headers), {200})

    def test_other_sites_foreign_hosts_and_an_open_tunnel_are_refused(self):
        for headers, status in (*((h, 403) for h in FOREIGN), ({'Host': 'evil.example'}, 400), (TUNNEL, 403)):
            with self.subTest(headers):
                self.assertEqual(self.statuses(headers), {status})
                for method in ('GET', 'POST'):
                    self.assertEqual(self.client.request(method, WATCHLIST, params={'ticker': 'NVDA'},
                                                         headers=headers).status_code, status)
                self.assertEqual(self.client.delete(f'{WATCHLIST}/NVDA', headers=headers).status_code, status)
        self.delay.assert_not_called()
        self.get_websocket_manager.assert_not_called()
        self.assertEqual(self.database.mock_calls, [])

    def test_cloudflare_access_in_front_of_the_tunnel_is_let_through(self):
        self.assertEqual(self.statuses({**TUNNEL, 'cf-access-jwt-assertion': 'x'}), {200})

    def test_a_configured_host_name_is_ours_as_an_origin_too(self):
        with mock.patch.dict(os.environ, INTEL_ALLOWED_HOSTS='miner.example, localhost'):
            self.assertEqual(self.statuses({'Origin': 'https://miner.example'}), {200})
            self.assertEqual(self.statuses({'Origin': 'http://127.0.0.1:3080'}), {403})

    def test_the_live_connection_is_opened_by_our_own_pages_only(self):
        async def accepted(websocket, _client):
            await websocket.accept()
        self.manager.connect = mock.AsyncMock(side_effect=accepted)
        self.manager.disconnect = mock.AsyncMock()
        for headers, status in (({'Origin': 'http://evil.example'}, 403), ({'Origin': 'null'}, 403),
                                ({'Host': 'evil.example'}, 400), (TUNNEL, 403)):
            with self.subTest(headers), self.assertRaises(WebSocketDenialResponse) as refused:
                with self.client.websocket_connect(LIVE, headers=dict(headers)):
                    pass
            self.assertEqual(refused.exception.status_code, status)
        self.manager.connect.assert_not_called()
        opened_as_127_0_0_1 = {'Sec-Fetch-Site': 'cross-site', 'Origin': 'http://127.0.0.1'}
        for headers in (*OWN, opened_as_127_0_0_1):
            with self.subTest(headers), self.client.websocket_connect(LIVE, headers=dict(headers)) as connection:
                self.assertEqual(connection.receive_json()['type'], 'connected')
