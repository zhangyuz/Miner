"""LLM spend: the ``intel_llm_usage`` ledger, per-purpose daily USD caps, and 429/529 back-off.

The ledger day is the US/Eastern calendar date (``LlmRuntime.ledger_tz``) as a ``TradeDate``.
Caps are checked before a request against what is already booked; batch usage is booked when the
batch is collected, so open batches can overshoot a cap by their own (small) cost.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from pymongo.database import Database

from intel.config import IntelSettings
from intel.contracts import LlmUsage
from intel.llm.base import TokenUsage
from intel.store import find, increment

_PER_MTOK = 1_000_000


def ledger_date(now: datetime, settings: IntelSettings) -> str:
    """The ledger day of naive-UTC ``now``: its date in ``ledger_tz`` as YYYYMMDD."""
    local = now.replace(tzinfo=timezone.utc).astimezone(ZoneInfo(settings.llm_runtime.ledger_tz))
    return local.strftime('%Y%m%d')


def cost_usd(settings: IntelSettings, model: str, usage: TokenUsage, *, batch: bool) -> float:
    """USD for ``usage`` on ``model``.

    A model outside the price table (a server-side fallback target, or a batch submitted under an
    older config) is priced at the most expensive known rates, so caps err on the safe side.
    """
    rt = settings.llm_runtime
    prices = settings.llm.prices_per_mtok
    if model in prices:
        price_in, price_out = prices[model]
        read_mult = rt.cache_read_multiplier.get(model, 1.0)
    else:
        price_in = max(p[0] for p in prices.values())
        price_out = max(p[1] for p in prices.values())
        read_mult = max(rt.cache_read_multiplier.values(), default=1.0)
    usd = (usage.input_tokens * price_in
           + usage.cache_write_tokens * price_in * rt.cache_write_multiplier
           + usage.cache_read_tokens * price_in * read_mult
           + usage.output_tokens * price_out) / _PER_MTOK
    return usd * settings.llm.batch_discount if batch else usd


def record(db: Database, settings: IntelSettings, purpose: str, model: str, usage: TokenUsage, *,
           calls: int, batch: bool, now: datetime) -> float:
    """Book ``calls`` requests with total ``usage`` on today's ledger row. Returns the USD booked."""
    usd = cost_usd(settings, model, usage, batch=batch)
    increment(db, LlmUsage,
              {'date': ledger_date(now, settings), 'model': model, 'purpose': purpose},
              calls=calls, input_tokens=usage.input_tokens, output_tokens=usage.output_tokens,
              cache_read_tokens=usage.cache_read_tokens,
              cache_write_tokens=usage.cache_write_tokens, usd=usd)
    return usd


def record_estimate(db: Database, settings: IntelSettings, purpose: str, model: str,
                    usage: TokenUsage, *, calls: int, batch: bool, now: datetime) -> float:
    """Book the upper-bound cost of ``calls`` requests whose reply was lost (a timeout may still be
    billed). Only ``usd`` and ``estimated_calls`` move: token counters stay measured values."""
    usd = cost_usd(settings, model, usage, batch=batch)
    increment(db, LlmUsage,
              {'date': ledger_date(now, settings), 'model': model, 'purpose': purpose},
              estimated_calls=calls, usd=usd)
    return usd


def spent_today(db: Database, settings: IntelSettings, purpose: str, now: datetime) -> float:
    rows = find(db, LlmUsage, {'date': ledger_date(now, settings), 'purpose': purpose})
    return sum(row.usd for row in rows)


def over_cap(db: Database, settings: IntelSettings, purpose: str, now: datetime) -> bool:
    """True when today's booked spend for ``purpose`` has reached its cap (cap 0 = disabled)."""
    return spent_today(db, settings, purpose, now) >= settings.llm.cap_for(purpose)


class Backoff:
    """After a 429/529 on a model, refuse further requests to it until the window passes.

    Lives as long as its client (one stage run); the next run starts clean and tries again.
    """

    def __init__(self, settings: IntelSettings):
        self._window = settings.llm_runtime.rate_limit_backoff_s
        self._until: dict[str, datetime] = {}

    def hit(self, model: str, now: datetime, retry_after_s: float | None) -> None:
        seconds = max(self._window, retry_after_s or 0.0)
        self._until[model] = now + timedelta(seconds=seconds)

    def blocked_until(self, model: str, now: datetime) -> datetime | None:
        until = self._until.get(model)
        return until if until is not None and now < until else None
