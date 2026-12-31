"""Hands on what BarsManager publishes in Redis, in the form the web page expects."""

import asyncio
import json
from contextlib import suppress
from typing import Any, Awaitable, Callable, Optional

import redis.asyncio as redis
from detonator import get_logger

from ..utils.clock import epoch_text, utc_text


def quote_message(channel: str, quote: dict[str, Any]) -> dict[str, Any]:
    return {'type': 'quote', 'timestamp': utc_text(), 'data': {
        'symbol': channel.split(':')[1],
        'price': quote.get('price', 0),
        'change': quote.get('change', 0),
        'changePercent': quote.get('change_percent', 0),
        'volume': quote.get('day_volume', 0),
        'timestamp': epoch_text(quote.get('time')),
    }}


def bars_message(channel: str, bar: dict[str, Any]) -> dict[str, Any]:
    _, symbol, interval = channel.split(':')
    fields = ('timestamp', 'open', 'high', 'low', 'close', 'volume')
    return {'type': 'bars', 'timestamp': utc_text(), 'data': {
        'symbol': symbol, 'interval': interval, 'is_snapshot': False,
        'bars': [{name: bar.get(name, 0) for name in fields}],
    }}


RETRY_S = 2
MESSAGES = {'quotes': quote_message, 'bars': bars_message}


class RedisSubscriptionService:
    def __init__(self, redis_client: redis.Redis, forward: Callable[[str, str], Awaitable[Any]]):
        self.logger = get_logger('RedisSubscriptionService')
        self.pubsub = redis_client.pubsub()
        self.forward = forward
        self.task: Optional[asyncio.Task] = None

    def start(self) -> None:
        self.task = asyncio.create_task(self._read())

    async def stop(self) -> None:
        self.task.cancel()
        with suppress(asyncio.CancelledError):
            await self.task
        await self.pubsub.aclose()

    async def _read(self) -> None:
        while True:
            try:
                await self.pubsub.psubscribe(**{f'{kind}:*': self._hand_on for kind in MESSAGES})
                await self.pubsub.run(exception_handler=self._on_error)
            except redis.RedisError as error:
                await self._on_error(error, self.pubsub)

    async def _hand_on(self, message: dict[str, Any]) -> None:
        channel = message['channel']
        build = MESSAGES[channel.split(':')[0]]
        await self.forward(channel, json.dumps(build(channel, json.loads(message['data']))))

    async def _on_error(self, error: BaseException, _pubsub) -> None:
        self.logger.error('A live message is lost: %s', error)
        if isinstance(error, redis.RedisError):
            await asyncio.sleep(RETRY_S)
