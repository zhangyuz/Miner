from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from intel.contracts.base import Contract, TradeDate, UtcDatetime


class StageState(Contract):
    name: str
    since: UtcDatetime | None = None
    last_ok_at: UtcDatetime | None = None
    last_error: str = ''
    last_error_at: UtcDatetime | None = None
    watermark: UtcDatetime | None = None
    data: dict[str, Any] = {}


class LlmUsage(Contract):
    date: TradeDate
    model: str
    purpose: str
    calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    usd: float = 0.0
    estimated_calls: int = 0


@dataclass
class RoundResult:
    ok: bool = True
    saved: int = 0
    errors: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)

    def fail(self, msg: str) -> None:
        self.ok = False
        if msg not in self.errors:
            self.errors.append(msg)

    def skip(self, msg: str) -> None:
        if msg not in self.skipped:
            self.skipped.append(msg)
