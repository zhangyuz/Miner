from __future__ import annotations

import time
from collections.abc import Callable

Clock = Callable[[], float]


class RoundBudget:
    """Theme rounds share one worker with the breaking alerts. Callers check after each unit of work, so every round
    progresses.
    """

    def __init__(self, seconds: float, clock: Clock = time.monotonic):
        self._clock = clock
        self._end = clock() + seconds

    def spent(self) -> bool:
        return self._clock() >= self._end
