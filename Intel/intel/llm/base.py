"""The provider-neutral LLM interface every intel stage uses.

Expected failures are values, not exceptions: each call returns an ``Outcome`` so a stage can tell a
refusal from a truncation, a rate limit, an exhausted daily budget or a missing API key, and carry on
with its local work. Exceptions mean programming errors (unknown purpose, wrong schema type).

Annotation is two-phase because Message Batches finish minutes to hours later: a stage submits
un-annotated items, and a later run collects the results (keyed by ``item_id``, never by position).

The ``Purpose`` values are the field names of config ``LlmModels`` (each has a model, cap, effort and
max_tokens).
"""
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
    """How an LLM call ended.

    ``REFUSED``: stop_reason "refusal" (after any server-side fallback).
    ``TRUNCATED``: stop_reason "max_tokens" / context window exceeded.
    ``RATE_LIMITED``: 429/529 (or a transient 5xx batch item): retry later.
    ``OVER_BUDGET``: purpose's daily USD cap reached; no request was sent.
    ``FAILED``: other API error, invalid output, batch item errored/expired.
    ``UNAVAILABLE``: no API key: skip LLM stages.
    """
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
    """One synchronous call. ``value`` is set exactly when ``outcome`` is OK."""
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
    """One item's annotation result. ``annotation`` is set exactly when ``outcome`` is OK."""
    item_id: str
    outcome: Outcome
    annotation: Annotation | None = None
    error: str = ''


@dataclass(frozen=True)
class BatchSubmit:
    """Result of submitting items for annotation.

    ``item_ids`` went into batch ``batch_id``; ``in_flight`` are held by an open batch or by a
    submission whose fate is unknown, possibly this one; ``failed`` could not be submitted at all
    (count them as an attempt).
    """
    outcome: Outcome
    batch_id: str | None = None
    item_ids: tuple[str, ...] = ()
    in_flight: tuple[str, ...] = ()
    failed: tuple[ItemAnnotation, ...] = ()
    error: str = ''


@dataclass(frozen=True)
class BatchCollect:
    """One batch's results from a collect run.

    ``ended``: the results are delivered at least once: the same batch comes back on every collect
    run until the caller saves its results and calls ``ack(batch_id)``. ``failed``: the batch was
    given up (every item failed); it needs no ack. ``unsettled``: a submission without a reply whose
    batch cannot be looked up, although it must exist by now or never will; its items stay in flight.
    """
    batch_id: str
    status: Literal['ended', 'failed', 'unsettled']
    results: tuple[ItemAnnotation, ...] = ()
    error: str = ''


@runtime_checkable
class LLMClient(Protocol):
    @property
    def available(self) -> bool:
        """False when no credentials are configured; every call then returns UNAVAILABLE."""

    def submit_annotations(self, items: Sequence[Item]) -> BatchSubmit:
        """Queue items for annotation (one request per item). Items already in flight are skipped."""

    def collect_annotations(self) -> list[BatchCollect]:
        """Results of every ended, un-acked annotation batch; running ones wait for a later run."""

    def ack(self, batch_id: str) -> bool:
        """The caller saved this batch's results: stop delivering it. False if not ended/unknown."""

    def in_flight(self) -> set[str]:
        """Item ids in annotation batches that are not collected yet."""

    def in_flight_since(self) -> datetime | None:
        """When the oldest of those batches was submitted; None without one."""

    def generate(self, purpose: Purpose, schema: type[T], prompt: str, *,
                 system: str) -> LlmResult[T]:
        """One structured generation: ``system`` (cached) + ``prompt`` -> an instance of ``schema``."""

    def summarize(self, purpose: Purpose, schema: type[T], text: str, *,
                  system: str = ...) -> LlmResult[T]:
        """Structured summary of a long text (video transcript, article)."""


_API_CUSTOM_ID = re.compile(r'[a-zA-Z0-9_-]{1,64}')


def encode_custom_id(item_id: str) -> str | None:
    """Unpadded base64url of ``item_id`` (exactly the API's alphabet), or None if it would exceed 64."""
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
