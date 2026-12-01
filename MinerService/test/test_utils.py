import json
from datetime import datetime
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, MagicMock

from minerservice import utils


class TestSendMessage(IsolatedAsyncioTestCase):
    async def test_adds_type_and_timestamp(self):
        ws = MagicMock()
        ws.send_text = AsyncMock()
        await utils.send_message(ws, 'c1', 'quote_update', {'data': {'p': 1}})
        sent = json.loads(ws.send_text.await_args.args[0])
        self.assertEqual(sent['type'], 'quote_update')
        self.assertEqual(sent['data'], {'p': 1})
        datetime.fromisoformat(sent['timestamp'])  # present and ISO formatted

    async def test_keeps_caller_timestamp(self):
        ws = MagicMock()
        ws.send_text = AsyncMock()
        await utils.send_message(ws, 'c1', 'error', {'timestamp': 'given'})
        self.assertEqual(json.loads(ws.send_text.await_args.args[0])['timestamp'], 'given')
