"""Who watches the live quotes"""

from typing import Optional

from fastapi import APIRouter

from ...ws.connection_manager import get_websocket_manager
from ._own_pages import OWN_PAGES_ONLY

router = APIRouter(prefix="/websocket", tags=["websocket"], dependencies=OWN_PAGES_ONLY)


@router.get('/status')
async def get_websocket_status():
    """Connections, watched channels and the state of Redis"""
    manager = get_websocket_manager()
    live = manager.redis_subscription_service
    return {
        'status': 'healthy' if live and live.running else 'unavailable',
        'process': {'local_connections': len(manager.connections), 'running': manager.running},
        'redis': await manager.get_redis_status(),
        'rooms': {room_id: len(clients) for room_id, clients in manager.rooms.items()},
    }


@router.get('/connections')
async def get_websocket_connections():
    """All open connections"""
    return {'connections': [{'client_id': client_id, 'connected_at': connection.connected_at}
                            for client_id, connection in get_websocket_manager().connections.items()]}


@router.get('/rooms')
async def get_websocket_rooms():
    """All rooms somebody is in"""
    return {'rooms': [{'room_id': room_id, 'client_count': len(clients)}
                      for room_id, clients in get_websocket_manager().rooms.items()]}


@router.get('/rooms/{room_id}')
async def get_room_info(room_id: str):
    """One room"""
    clients = get_websocket_manager().rooms.get(room_id)
    return {'room_id': room_id, 'client_count': len(clients)} if clients else {'error': f'Room {room_id} not found'}


@router.post('/rooms/{room_id}/join')
async def join_room(room_id: str, client_id: str):
    """Let a connected client watch a room"""
    if not get_websocket_manager().join_room(client_id, room_id):
        return {'error': f'Failed to join room {room_id}'}
    return {'status': 'success', 'message': f'Client {client_id} joined room {room_id}'}


@router.post('/rooms/{room_id}/leave')
async def leave_room(room_id: str, client_id: str):
    """Remove a client from a room"""
    get_websocket_manager().leave_room(client_id, room_id)
    return {'status': 'success', 'message': f'Client {client_id} left room {room_id}'}


@router.post('/rooms/{room_id}/broadcast')
async def broadcast_to_room(room_id: str, message: str, exclude_client: Optional[str] = None):
    """Send a message to all clients in a room"""
    reached = await get_websocket_manager().broadcast_to_room(room_id, message, exclude_client)
    return {'status': 'success', 'message': f'Message broadcasted to {reached} clients in room {room_id}'}


@router.get('/clients/{client_id}/rooms')
async def get_client_rooms(client_id: str):
    """The rooms a client is in"""
    return {'client_id': client_id, 'rooms': get_websocket_manager().rooms_of(client_id)}


@router.post('/broadcast')
async def broadcast_message(message: str):
    """Send a message to all connected clients"""
    reached = await get_websocket_manager().broadcast(message)
    return {'status': 'success', 'message': f'Message broadcasted to {reached} clients'}
