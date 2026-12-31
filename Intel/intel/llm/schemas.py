"""The API's schema dialect cannot limit string lengths or symbol shapes, so these limits are applied to the answer."""
from __future__ import annotations

from datetime import datetime

from pydantic import Field, ValidationError

from intel.contracts import Annotation, EventType, MentionSource, Stance, TickerMention
from intel.llm.base import Answer

SUMMARY_MAX, CHART_MAX = 280, 400


class TickerHint(Answer):
    symbol: str = Field(description='US-listed ticker symbol, upper case, without $')
    stance: Stance | None = Field(description="this ticker's direction in the item, or null")


class AnnotationOut(Answer):
    lang: str = Field(description='ISO 639-1 code of the main language')
    market_relevant: bool
    event_type: EventType
    stance: Stance
    is_fact: bool
    breaking_candidate: bool
    summary_zh: str = Field(description='Simplified Chinese, at most 200 characters, never empty')
    entities: list[str] = Field(description='at most 8 short names, no duplicates')
    tickers: list[TickerHint]
    wrong_tickers: list[str] = Field(description='detected tickers that do not belong on the item')


class ChartAnnotationOut(AnnotationOut):
    chart_zh: str = Field(description='Simplified Chinese, at most 300 characters, or empty')


def _dedupe(values: list[str]) -> list[str]:
    seen: dict[str, None] = {}
    for value in values:
        value = value.strip()
        if value and value not in seen:
            seen[value] = None
    return list(seen)


def chart_text(out: AnnotationOut) -> str:
    return out.chart_zh.strip()[:CHART_MAX] if isinstance(out, ChartAnnotationOut) else ''


def to_annotation(out: AnnotationOut, *, model: str, now: datetime) -> Annotation:
    summary = out.summary_zh.strip()[:SUMMARY_MAX]
    if not summary:
        raise ValueError('empty summary_zh')
    tickers: dict[str, TickerMention] = {}
    for hint in out.tickers:
        try:
            mention = TickerMention(symbol=hint.symbol, source=MentionSource.LLM, stance=hint.stance)
        except ValidationError:
            continue
        tickers.setdefault(mention.symbol, mention)
    return Annotation(lang=out.lang.strip().lower(), market_relevant=out.market_relevant,
                      event_type=out.event_type, stance=out.stance, is_fact=out.is_fact,
                      breaking_candidate=out.breaking_candidate, summary_zh=summary,
                      entities=_dedupe(out.entities), tickers=list(tickers.values()),
                      model=model, annotated_at=now)
