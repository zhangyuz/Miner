from __future__ import annotations

import logging
from dataclasses import dataclass, field

from intel.contracts import RoundResult
from intel.redact import redact_urls


@dataclass
class SourceTally:
    note: str
    logger: logging.Logger
    successes: int = 0
    failures: list[str] = field(default_factory=list)

    def success(self) -> None:
        self.successes += 1

    def failure(self, error: str) -> None:
        error = redact_urls(error)
        self.logger.warning('source failed: %s', error)
        self.failures.append(error)

    def settle(self, result: RoundResult) -> None:
        if not self.failures:
            return
        if self.successes:
            result.skip(self.note)
            return
        for error in self.failures:
            result.fail(error)
