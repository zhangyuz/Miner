"""Tool input pieces and structured outputs (pydantic → JSON Schema)."""

from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field

Period = Annotated[int, Field(ge=2, le=2000)]


class _Closed(BaseModel):
    model_config = ConfigDict(extra="forbid")


class PeriodIndicator(_Closed):
    name: Literal["sma", "ema", "rsi", "atr"]
    periods: Annotated[list[Period], Field(min_length=1, max_length=200)]


class MacdConfig(_Closed):
    fast: Period
    slow: Period
    signal: Period


class MacdIndicator(_Closed):
    name: Literal["macd"]
    configs: Annotated[list[MacdConfig], Field(min_length=1, max_length=200)]


Indicator = Annotated[PeriodIndicator | MacdIndicator, Field(discriminator="name")]


class IndexConstituents(BaseModel):
    index: str
    requested_date: str | None
    resolved_boundary_date: str = Field(description="Stored valid-through boundary that was selected")
    earliest_resolvable_boundary: str
    latest_resolvable_boundary: str
    latest_boundary_age_sessions: int
    history_mode: str = Field(description="observed_valid_through: lists are what was observed valid "
                                          "through a boundary date, not strict effective-date history")
    stale: bool = Field(description="True only when as_of_date is after the latest stored boundary")
    count: int
    tickers: list[str]


class PageMetadata(BaseModel):
    ticker: str
    interval: str
    native_interval: str
    output_format: Literal["columnar", "objects"]
    returned_rows: int
    requested_page_size: int
    effective_page_size: int
    has_more: bool
    partial_periods_included: bool
    price_adjustment: str = "stored_adjusted"
    adjustment_provenance: str = "operator_asserted"
    session: str = "regular"
    timestamp_semantics: str = "UTC period end (exclusive right edge of the bar)"
    source_completeness: str = "not_evaluated"
    bar_transform_version: str
    algorithm_version: str
    elapsed_ms: float


class MarketData(BaseModel):
    columns: list[str]
    rows: list[list[str | float | None]] | None = Field(
        default=None, description="output_format=columnar: one array per bar, in `columns` order")
    bars: list[dict[str, str | float | None]] | None = Field(
        default=None, description="output_format=objects: one object per bar")
    next_cursor: str | None = Field(description="Pass back with the same arguments to get the next page")
    metadata: PageMetadata


class Capabilities(BaseModel):
    model_config = ConfigDict(extra="allow")
    service: str
    service_version: str
    data: dict[str, Any]
