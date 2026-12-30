"""Who is connected and who watches what. One process serves all pages, so all of it is kept in memory."""

from contextlib import suppress
from dataclasses import dataclass, field
from functools import cache
from typing import Any, Iterable, Optional

import redis.asyncio as redis
from detonator import get_logger, is_prod
from fastapi import WebSocket
from starlette.websockets import WebSocketState

from ..services.bars_manager_integration import BarsManagerIntegration
from ..services.redis_subscription_service import RedisSubscriptionService
from ..utils.clock import utc_text


@dataclass(frozen=True)
class Connection:
    websocket: WebSocket
    connected_at: str = field(default_factory=utc_text)


class WebSocketConnectionManager:
    """A room is named like the Redis channel its clients watch: ``quotes:NVDA`` or ``bars:NVDA:5m``."""

    def __init__(self):
        self.logger = get_logger('WebSocketConnectionManager')
        self.running = False
        self.connections: dict[str, Connection] = {}
        self.rooms: dict[str, set[str]] = {}
        self.redis_client: Optional[redis.Redis] = None
        self.bars_manager_integration: Optional[BarsManagerIntegration] = None
        self.redis_subscription_service: Optional[RedisSubscriptionService] = None

    async def startup(self) -> None:
        """Without Redis the service still starts, only without live quotes."""
        self.running = True
        self.redis_client = redis.Redis(host='miner-redis' if is_prod() else 'localhost', decode_responses=True,
                                        health_check_interval=30)
        try:
            await self.redis_client.ping()
            self.bars_manager_integration = BarsManagerIntegration()
            self.redis_subscription_service = RedisSubscriptionService(self.redis_client, self.broadcast_to_room)
            await self.redis_subscription_service.start()
        except Exception:
            self.logger.exception('No live quotes')
            self.bars_manager_integration = self.redis_subscription_service = None

    async def shutdown(self) -> None:
        self.running = False
        if self.redis_subscription_service:
            await self.redis_subscription_service.stop()
        for connection in list(self.connections.values()):
            with suppress(Exception):
                await connection.websocket.close()
        await self.redis_client.aclose()

    async def connect(self, websocket: WebSocket, client_id: str) -> None:
        await websocket.accept()
        self.connections[client_id] = Connection(websocket)

    async def disconnect(self, websocket: WebSocket, client_id: str) -> None:
        """A page that reconnects keeps its id: the end of its former connection must not end the new one."""
        if websocket.client_state == WebSocketState.CONNECTED:
            with suppress(Exception):
                await websocket.close(1001)
        if client_id in self.connections and self.connections[client_id].websocket is websocket:
            del self.connections[client_id]
            for room_id in self.rooms_of(client_id):
                self.leave_room(client_id, room_id)

    def rooms_of(self, client_id: str) -> list[str]:
        return [room_id for room_id, clients in self.rooms.items() if client_id in clients]

    def join_room(self, client_id: str, room_id: str) -> bool:
        if client_id not in self.connections or not self.bars_manager_integration:
            return False
        if room_id not in self.rooms:
            self.bars_manager_integration.subscribe(room_id)
        self.rooms.setdefault(room_id, set()).add(client_id)
        return True

    def leave_room(self, client_id: str, room_id: str) -> None:
        if client_id not in self.rooms.get(room_id, ()):
            return
        self.rooms[room_id].remove(client_id)
        if not self.rooms[room_id]:
            del self.rooms[room_id]
            self.bars_manager_integration.unsubscribe(room_id)

    async def broadcast(self, message: str) -> int:
        return await self._send(message, list(self.connections))

    async def broadcast_to_room(self, room_id: str, message: str, exclude_client: Optional[str] = None) -> int:
        return await self._send(message, self.rooms.get(room_id, set()) - {exclude_client})

    async def _send(self, message: str, client_ids: Iterable[str]) -> int:
        """The number of clients reached; a client that cannot be reached is disconnected."""
        reached = 0
        for client_id in client_ids:
            connection = self.connections.get(client_id)
            if not connection:
                continue
            try:
                await connection.websocket.send_text(message)
                reached += 1
            except Exception as error:
                self.logger.warning('%s is gone: %s', client_id, error)
                await self.disconnect(connection.websocket, client_id)
        return reached

    async def get_redis_status(self) -> dict[str, Any]:
        try:
            info = await self.redis_client.info()
        except Exception as error:
            return {'error': str(error)}
        return {'connected_clients': info.get('connected_clients', 0),
                'used_memory': info.get('used_memory_human', 'N/A'), 'uptime': info.get('uptime_in_seconds', 0)}


@cache
def get_websocket_manager() -> WebSocketConnectionManager:
    return WebSocketConnectionManager()
