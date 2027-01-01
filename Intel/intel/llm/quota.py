from __future__ import annotations

from datetime import datetime, timedelta
from typing import NamedTuple

from pymongo.database import Database

from intel.contracts import LlmUsage
from intel.llm.base import TokenUsage
from intel.market_time import trade_date
from intel.store import find, increment


class Price(NamedTuple):
    given: float
    written: float
    cached: float


PRICES_PER_MTOK = {
    'claude-haiku-5-5': Price(0.10, 0.50, 0.01),
    'claude-opus-4-8': Price(5.0, 25.0, 0.50),
    'claude-opus-5': Price(5.0, 25.0, 0.50),
    'claude-opus-5-5': Price(4.0, 20.0, 0.20),
    'claude-opus-5-6': Price(4.0, 20.0, 0.20),
}
CACHE_WRITE_MULTIPLIER = 1.25
RATE_LIMIT_BACKOFF_S = 60.0


def cost_usd(model: str, usage: TokenUsage) -> float:
    price = PRICES_PER_MTOK.get(model, max(PRICES_PER_MTOK.values()))
    return (price.given * (usage.input_tokens + CACHE_WRITE_MULTIPLIER * usage.cache_write_tokens)
            + price.cached * usage.cache_read_tokens + price.written * usage.output_tokens) / 1_000_000


def record(db: Database, purpose: str, model: str, usage: TokenUsage, *, calls: int, now: datetime,
           estimated: bool = False) -> float:
    usd = cost_usd(model, usage)
    counts = {'estimated_calls': calls} if estimated else {'calls': calls, **vars(usage)}
    increment(db, LlmUsage, {'date': trade_date(now), 'model': model, 'purpose': purpose}, usd=usd, **counts)
    return usd


def spent_today(db: Database, purpose: str, now: datetime) -> float:
    return sum(row.usd for row in find(db, LlmUsage, {'date': trade_date(now), 'purpose': purpose}))


def spent_this_month(db: Database, now: datetime) -> float:
    return sum(row.usd for row in find(db, LlmUsage, {'date': {'$regex': f'^{trade_date(now)[:6]}'}}))


class Backoff:
    def __init__(self) -> None:
        self._hits: dict[str, tuple[datetime, str]] = {}

    def hit(self, model: str, now: datetime, retry_after_s: float | None, error: str) -> None:
        self._hits[model] = now + timedelta(seconds=max(RATE_LIMIT_BACKOFF_S, retry_after_s or 0.0)), error

    def problem(self, model: str, now: datetime) -> str:
        until, error = self._hits.get(model, (now, ''))
        return f'{error}; asked again after {until:%H:%M:%S} UTC' if now < until else ''
