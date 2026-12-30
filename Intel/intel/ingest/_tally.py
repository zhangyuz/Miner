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
    worth_telling: bool = False

    def success(self) -> None:
        self.successes += 1

    def failure(self, error: str, worth_telling: bool = True) -> None:
        error = redact_urls(error)
        self.logger.warning('source failed: %s', error)
        self.failures.append(error)
        self.worth_telling |= worth_telling

    def settle(self, result: RoundResult) -> None:
        if not self.successes:
            for error in self.failures:
                result.fail(error)
        elif self.worth_telling:
            result.skip(self.note)
