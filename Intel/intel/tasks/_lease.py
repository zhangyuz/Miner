"""Per-stage leases: a task never overlaps itself (``intel_ingest`` runs two at once, and a slow
round can outlive its schedule interval). Production uses Redis (the Celery result backend's
server); elsewhere a process-local lease, so tests and dev never reach a shared Redis. A release
deletes the key only while the token still owns it: an expired holder must not free its successor's
lease.
"""
from __future__ import annotations

import threading
import time
import uuid
from collections.abc import Callable
from typing import Protocol

from detonator import is_prod

KEY_PREFIX = 'intel:lease:'
_DELETE_IF_STILL_OWNED = ("if redis.call('get', KEYS[1]) == ARGV[1] then "
            "return redis.call('del', KEYS[1]) else return 0 end")


class Leases(Protocol):
    def acquire(self, name: str, ttl_s: int) -> str | None: ...

    def release(self, name: str, token: str) -> None: ...


class RedisLeases:
    def __init__(self, url: str, client=None):
        self._url = url
        self._client = client

    def _redis(self):
        if self._client is None:
            import redis  # pylint: disable=import-outside-toplevel
            self._client = redis.Redis.from_url(self._url, socket_timeout=5,
                                                socket_connect_timeout=5)
        return self._client

    def acquire(self, name: str, ttl_s: int) -> str | None:
        token = uuid.uuid4().hex
        return token if self._redis().set(KEY_PREFIX + name, token, nx=True, ex=ttl_s) else None

    def release(self, name: str, token: str) -> None:
        self._redis().eval(_DELETE_IF_STILL_OWNED, 1, KEY_PREFIX + name, token)


class LocalLeases:
    def __init__(self, clock: Callable[[], float] = time.monotonic):
        self._clock = clock
        self._held: dict[str, tuple[str, float]] = {}
        self._lock = threading.Lock()

    def acquire(self, name: str, ttl_s: int) -> str | None:
        with self._lock:
            held = self._held.get(name)
            if held and held[1] > self._clock():
                return None
            token = uuid.uuid4().hex
            self._held[name] = (token, self._clock() + ttl_s)
            return token

    def release(self, name: str, token: str) -> None:
        with self._lock:
            if self._held.get(name, ('',))[0] == token:
                del self._held[name]


_local = LocalLeases()
_redis_leases: RedisLeases | None = None


def default_leases() -> Leases:
    global _redis_leases  # pylint: disable=global-statement
    if not is_prod():
        return _local
    if _redis_leases is None:
        from minerworkers import app  # pylint: disable=import-outside-toplevel
        _redis_leases = RedisLeases(app.conf.result_backend)
    return _redis_leases
