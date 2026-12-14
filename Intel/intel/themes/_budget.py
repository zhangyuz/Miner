"""Wall-clock budget of one theme round."""
from __future__ import annotations

import time
from collections.abc import Callable

Clock = Callable[[], float]


class RoundBudget:
    """Theme rounds share the single ``intel_process`` worker with the enrich chain (breaking
    alerts): each stops between two units of work once its budget is spent and leaves the rest
    to its next round. Callers check only after one unit is done, so every round progresses."""

    def __init__(self, seconds: float, clock: Clock = time.monotonic):
        self._clock = clock
        self._end = clock() + seconds

    def spent(self) -> bool:
        return self._clock() >= self._end
