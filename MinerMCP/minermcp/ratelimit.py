"""In-process token buckets: one per (client, tool) plus one global per tool."""

from __future__ import annotations

import threading
import time
from collections import OrderedDict
from typing import Callable, Mapping

from .settings import RateLimit

MAX_TRACKED_CLIENTS = 1024


class TokenBucket:
    def __init__(self, limit: RateLimit, clock: Callable[[], float]) -> None:
        self.rate = limit.per_minute / 60.0
        self.capacity = float(limit.burst)
        self.tokens = self.capacity
        self.updated = clock()
        self.clock = clock

    def _refill(self) -> None:
        now = self.clock()
        self.tokens = min(self.capacity, self.tokens + (now - self.updated) * self.rate)
        self.updated = now

    def wait_ms(self) -> int:
        """0 if a token is available now, else milliseconds until one is."""
        self._refill()
        return 0 if self.tokens >= 1 else int((1 - self.tokens) / self.rate * 1000) + 1

    def take(self) -> None:
        self.tokens -= 1


class RateLimiter:
    def __init__(self, client_limits: Mapping[str, RateLimit], global_limits: Mapping[str, RateLimit],
                 clock: Callable[[], float] = time.monotonic) -> None:
        self._client_limits = client_limits
        self._clock = clock
        self._global = {tool: TokenBucket(limit, clock) for tool, limit in global_limits.items()}
        self._clients: OrderedDict[tuple[str, str], TokenBucket] = OrderedDict()
        self._lock = threading.Lock()

    def check(self, client: str, tool: str) -> int | None:
        """Consume a token; return ``retry_after_ms`` when the call must be rejected."""
        with self._lock:
            key = (client, tool)
            bucket = self._clients.pop(key, None) or TokenBucket(self._client_limits[tool], self._clock)
            self._clients[key] = bucket
            while len(self._clients) > MAX_TRACKED_CLIENTS:
                self._clients.popitem(last=False)
            buckets = [bucket, self._global[tool]]
            wait = max(b.wait_ms() for b in buckets)
            if wait:
                return wait
            for b in buckets:
                b.take()
            return None
