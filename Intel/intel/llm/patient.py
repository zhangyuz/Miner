from __future__ import annotations

import time
from collections.abc import Sequence

from intel.llm.base import LLMClient, LlmResult, Outcome, Picture, Purpose, T

PATIENCE_S = 8 * 60
ASKED_AGAIN_EVERY_S = 15


class PatientClient:
    """A mail waits for a busy model instead of going out without a part; all its requests share the time to wait."""

    def __init__(self, client: LLMClient):
        self._client = client
        self._until = time.monotonic() + PATIENCE_S

    @property
    def available(self) -> bool:
        return self._client.available

    def generate(self, purpose: Purpose, schema: type[T], prompt: str, *, system: str,
                 pictures: Sequence[Picture] = ()) -> LlmResult[T]:
        while True:
            result = self._client.generate(purpose, schema, prompt, system=system, pictures=pictures)
            if result.outcome is not Outcome.RATE_LIMITED or time.monotonic() >= self._until:
                return result
            time.sleep(ASKED_AGAIN_EVERY_S)
