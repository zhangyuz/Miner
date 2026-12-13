"""Output schemas the model fills, and their mapping onto the layer contracts.

Every field is required (nullable where optional) so the structured-output schema is strict. Limits
the API's schema dialect cannot enforce (string length, symbol shape) are enforced here, after the
response: an over-long summary is cut, an invalid ticker hint is dropped.
"""
from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from intel.contracts import Annotation, EventType, MentionSource, Stance, TickerMention

SUMMARY_MAX = 280           # contracts.Annotation.summary_zh max_length


class _Out(BaseModel):
    model_config = ConfigDict(extra='forbid')


class TickerHint(_Out):
    symbol: str = Field(description='US-listed ticker symbol, upper case, without $')
    stance: Stance | None = Field(description="this ticker's direction in the item, or null")


class AnnotationOut(_Out):
    lang: str = Field(description='ISO 639-1 code of the main language')
    market_relevant: bool
    event_type: EventType
    stance: Stance
    is_fact: bool
    breaking_candidate: bool
    summary_zh: str = Field(description='Simplified Chinese, at most 200 characters, never empty')
    entities: list[str] = Field(description='at most 8 short names, no duplicates')
    tickers: list[TickerHint]


def _dedupe(values: list[str]) -> list[str]:
    seen: dict[str, None] = {}
    for value in values:
        value = value.strip()
        if value and value not in seen:
            seen[value] = None
    return list(seen)


def to_annotation(out: AnnotationOut, *, model: str, now: datetime) -> Annotation:
    """Map model output onto ``contracts.Annotation``. Raises ValueError if it cannot be stored."""
    summary = out.summary_zh.strip()[:SUMMARY_MAX]
    if not summary:
        raise ValueError('empty summary_zh')
    tickers: dict[str, TickerMention] = {}
    for hint in out.tickers:
        try:
            mention = TickerMention(symbol=hint.symbol, source=MentionSource.LLM, stance=hint.stance)
        except ValidationError:
            continue                        # not a symbol; the linker would reject it anyway
        tickers.setdefault(mention.symbol, mention)
    return Annotation(lang=out.lang.strip().lower(), market_relevant=out.market_relevant,
                      event_type=out.event_type, stance=out.stance, is_fact=out.is_fact,
                      breaking_candidate=out.breaking_candidate, summary_zh=summary,
                      entities=_dedupe(out.entities), tickers=list(tickers.values()),
                      model=model, annotated_at=now)
