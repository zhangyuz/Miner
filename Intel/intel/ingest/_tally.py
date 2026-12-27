"""Per-source outcomes of one collector round."""
from __future__ import annotations

import logging
from dataclasses import dataclass, field

from intel.contracts import RoundResult
from intel.redact import redact_urls


@dataclass
class SourceTally:
    """A collector round is ok when any source succeeded: then the failed sources become one
    fixed-text skipped ``note`` (their keys and errors go to ``logger`` only), so one dead feed
    neither marks the collector down nor mails per-source text; None: the collector writes its own note. A round
    where every source failed fails with each source's error."""
    note: str | None
    logger: logging.Logger
    successes: int = 0
    failures: list[str] = field(default_factory=list)

    def success(self) -> None:
        self.successes += 1

    def failure(self, error: str) -> None:
        """``error`` names the source (``<key>: <cause>``); URL secrets are removed."""
        error = redact_urls(error)
        self.logger.warning('source failed: %s', error)
        self.failures.append(error)

    def settle(self, result: RoundResult) -> None:
        if not self.failures:
            return
        if self.successes:
            if self.note:
                result.skip(self.note)
            return
        for error in self.failures:
            result.fail(error)
