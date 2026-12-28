from __future__ import annotations

import base64
import binascii
import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Generic, Literal, Protocol, TypeVar, get_args, runtime_checkable

from pydantic import BaseModel

from intel.config import PURPOSES
from intel.contracts import Annotation, Item

Purpose = Literal['annotate', 'breaking_confirm', 'theme_name', 'theme_assign', 'theme_judge', 'brief',
                  'video_summary']
assert set(get_args(Purpose)) == set(PURPOSES), 'Purpose literal out of sync with LlmModels'

T = TypeVar('T', bound=BaseModel)


class Outcome(StrEnum):
    OK = 'ok'
    REFUSED = 'refused'
    TRUNCATED = 'truncated'
    RATE_LIMITED = 'rate_limited'
    OVER_BUDGET = 'over_budget'
    FAILED = 'failed'
    UNAVAILABLE = 'unavailable'


@dataclass(frozen=True)
class TokenUsage:
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0

    def __add__(self, other: TokenUsage) -> TokenUsage:
        return TokenUsage(self.input_tokens + other.input_tokens,
                          self.output_tokens + other.output_tokens,
                          self.cache_read_tokens + other.cache_read_tokens,
                          self.cache_write_tokens + other.cache_write_tokens)


@dataclass(frozen=True)
class LlmResult(Generic[T]):
    outcome: Outcome
    value: T | None = None
    model: str = ''
    error: str = ''
    refusal_category: str | None = None
    usage: TokenUsage | None = None
    usd: float = 0.0

    @property
    def ok(self) -> bool:
        return self.outcome == Outcome.OK


@dataclass(frozen=True)
class ItemAnnotation:
    item_id: str
    outcome: Outcome
    annotation: Annotation | None = None
    error: str = ''


@dataclass(frozen=True)
class BatchSubmit:
    outcome: Outcome
    batch_id: str | None = None
    item_ids: tuple[str, ...] = ()
    in_flight: tuple[str, ...] = ()
    failed: tuple[ItemAnnotation, ...] = ()
    error: str = ''


@dataclass(frozen=True)
class BatchCollect:
    """Results come back on every collect run until ``ack``. ``unsettled``: submissions without a reply whose batch
    cannot be looked up; their items stay in flight.
    """
    batch_id: str
    status: Literal['ended', 'failed', 'unsettled']
    results: tuple[ItemAnnotation, ...] = ()
    error: str = ''


@runtime_checkable
class LLMClient(Protocol):
    @property
    def available(self) -> bool:
        ...

    def submit_annotations(self, items: Sequence[Item]) -> BatchSubmit:
        ...

    def collect_annotations(self) -> list[BatchCollect]:
        ...

    def ack(self, batch_id: str) -> bool:
        ...

    def in_flight(self) -> set[str]:
        ...

    def in_flight_since(self) -> datetime | None:
        ...

    def generate(self, purpose: Purpose, schema: type[T], prompt: str, *,
                 system: str) -> LlmResult[T]:
        ...

    def summarize(self, purpose: Purpose, schema: type[T], text: str, *,
                  system: str = ...) -> LlmResult[T]:
        ...


_API_CUSTOM_ID = re.compile(r'[a-zA-Z0-9_-]{1,64}')


def encode_custom_id(item_id: str) -> str | None:
    cid = base64.urlsafe_b64encode(item_id.encode()).rstrip(b'=').decode()
    return cid if _API_CUSTOM_ID.fullmatch(cid) else None


def decode_custom_id(custom_id: str) -> str:
    if not _API_CUSTOM_ID.fullmatch(custom_id):
        raise ValueError(f'not an encoded item id: {custom_id!r}')
    try:
        raw = base64.urlsafe_b64decode(custom_id + '=' * (-len(custom_id) % 4))
        return raw.decode()
    except (binascii.Error, UnicodeDecodeError, ValueError) as exc:
        raise ValueError(f'not an encoded item id: {custom_id!r}') from exc
