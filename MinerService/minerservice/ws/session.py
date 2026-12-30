"""What a web page and the service say to each other over ``/ws/{client_id}``."""

import enum
import json
from typing import Any

from detonator import get_logger
from fastapi import WebSocket, WebSocketDisconnect

from ..utils.clock import utc_text
from .connection_manager import WebSocketConnectionManager

INTERVALS = ('1m', '5m', '15m', '30m', '65m', '1d', '1wk', '1mo', '3mo')


class Said(enum.StrEnum):
    """The types of the messages of the service."""
    CONNECTED = 'connected'
    SUBSCRIBED = 'subscribed'
    UNSUBSCRIBED = 'unsubscribed'
    QUOTE_UPDATE = 'quote_update'
    BARS_SUBSCRIBED = 'bars_subscribed'
    BARS_UNSUBSCRIBED = 'bars_unsubscribed'
    BARS = 'bars'
    PONG = 'pong'
    ROOM_BROADCAST_SENT = 'room_broadcast_sent'
    CLIENT_ROOMS = 'client_rooms'
    ERROR = 'error'


class Refused(Exception):
    """Its text is the answer to the page."""


def symbol_of(message: dict[str, Any]) -> str:
    symbol = message.get('symbol')
    if not isinstance(symbol, str) or not symbol.strip():
        raise Refused(f'Invalid symbol: "{symbol}"')
    return symbol.strip().upper().replace('.', '-')


def interval_of(message: dict[str, Any]) -> str:
    interval = message.get('interval')
    if interval not in INTERVALS:
        raise Refused(f'Invalid interval: {interval}. Allowed: {", ".join(INTERVALS)}')
    return interval


class Session:
    def __init__(self, websocket: WebSocket, client_id: str, manager: WebSocketConnectionManager):
        self.logger = get_logger('Session')
        self.websocket, self.client_id, self.manager = websocket, client_id, manager
        self.answers = {
            'subscribe': self.subscribe, 'unsubscribe': self.unsubscribe,
            'subscribe_bars': self.subscribe_bars, 'unsubscribe_bars': self.unsubscribe_bars,
            'ping': self.ping, 'room_broadcast': self.room_broadcast, 'get_rooms': self.get_rooms,
        }

    async def run(self) -> None:
        await self.manager.connect(self.websocket, self.client_id)
        try:
            await self.say(Said.CONNECTED, client_id=self.client_id, message='Connected to live quotes')
            while True:
                await self.answer(await self.websocket.receive_text())
        except WebSocketDisconnect:
            self.logger.debug('%s left', self.client_id)
        except Exception:
            self.logger.exception('The session of %s broke', self.client_id)
        finally:
            await self.manager.disconnect(self.websocket, self.client_id)

    async def say(self, kind: Said, **content: Any) -> None:
        await self.websocket.send_text(json.dumps({'type': kind, 'timestamp': utc_text(), **content}))

    async def answer(self, text: str) -> None:
        try:
            message = json.loads(text)
            if message.get('type') not in self.answers:
                raise Refused(f'Unknown message type: {message.get("type")}')
            await self.answers[message['type']](message)
        except json.JSONDecodeError:
            await self.say(Said.ERROR, message='Invalid JSON format')
        except Refused as refusal:
            await self.say(Said.ERROR, message=str(refusal))
        except WebSocketDisconnect:
            raise
        except Exception as error:
            self.logger.exception('No answer to %s', self.client_id)
            await self.say(Said.ERROR, message=f'Internal server error: {error}')

    def join(self, room_id: str) -> str:
        if not self.manager.join_room(self.client_id, room_id):
            raise Refused(f'Failed to subscribe to {room_id}')
        return room_id

    async def subscribe(self, message: dict[str, Any]) -> None:
        symbol = symbol_of(message)
        room_id = self.join(f'quotes:{symbol}')
        await self.say(Said.SUBSCRIBED, symbol=symbol, room_id=room_id)
        quote = await self.manager.bars_manager_integration.get_initial_quote(symbol)
        if not quote:
            raise Refused(f'No quote data available for {symbol}')
        if quote.get('status') != 'subscribed_waiting_for_data':
            await self.say(Said.QUOTE_UPDATE, data=quote)

    async def unsubscribe(self, message: dict[str, Any]) -> None:
        symbol = symbol_of(message)
        self.manager.leave_room(self.client_id, f'quotes:{symbol}')
        await self.say(Said.UNSUBSCRIBED, symbol=symbol)

    async def subscribe_bars(self, message: dict[str, Any]) -> None:
        symbol, interval = symbol_of(message), interval_of(message)
        room_id = self.join(f'bars:{symbol}:{interval}')
        await self.say(Said.BARS_SUBSCRIBED, symbol=symbol, interval=interval, room_id=room_id)
        bars = await self.manager.bars_manager_integration.get_initial_bars_snapshot(symbol, interval)
        if not bars:
            raise Refused(f'No bars data available for {symbol} {interval}')
        await self.say(Said.BARS, data={'symbol': symbol, 'interval': interval, 'bars': bars, 'is_snapshot': True})

    async def unsubscribe_bars(self, message: dict[str, Any]) -> None:
        symbol, interval = symbol_of(message), interval_of(message)
        self.manager.leave_room(self.client_id, f'bars:{symbol}:{interval}')
        await self.say(Said.BARS_UNSUBSCRIBED, symbol=symbol, interval=interval)

    async def ping(self, _message: dict[str, Any]) -> None:
        await self.say(Said.PONG)

    async def room_broadcast(self, message: dict[str, Any]) -> None:
        room_id, text = message.get('room_id'), message.get('message')
        if not (isinstance(room_id, str) and isinstance(text, str) and room_id and text):
            raise Refused('Room ID and message are required for room broadcast')
        reached = await self.manager.broadcast_to_room(room_id, text, exclude_client=self.client_id)
        await self.say(Said.ROOM_BROADCAST_SENT, room_id=room_id, client_count=reached)

    async def get_rooms(self, _message: dict[str, Any]) -> None:
        await self.say(Said.CLIENT_ROOMS, rooms=self.manager.rooms_of(self.client_id))
