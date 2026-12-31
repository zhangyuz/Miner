from __future__ import annotations

from enum import StrEnum
from typing import Annotated, Literal

from pydantic import Field, model_validator

from intel.contracts.base import Contract, StoryId, Symbol, ThemeId, TradeDate, UtcDatetime
from intel.contracts.items import SourceKind


class ThemeStage(StrEnum):
    NASCENT = 'nascent'
    EMERGING = 'emerging'
    MAINSTREAM = 'mainstream'
    CROWDED = 'crowded'
    FADING = 'fading'
    DORMANT = 'dormant'


class ThemeStatus(StrEnum):
    ACTIVE = 'active'
    DORMANT = 'dormant'
    MERGED = 'merged'


LIVE_THEMES = (ThemeStatus.ACTIVE.value, ThemeStatus.DORMANT.value)


class Direction(StrEnum):
    RISE = 'rise'
    FADE = 'fade'


class Period(StrEnum):
    HOUR = 'hour'
    DAY = 'day'


class Story(Contract):
    story_id: StoryId
    first_seen: UtcDatetime
    last_seen: UtcDatetime
    item_count: Annotated[int, Field(ge=0)]
    author_count: Annotated[int, Field(ge=0)]
    source_kinds: list[SourceKind]
    title_zh: str = ''
    tickers: list[Symbol] = []
    primary_theme_id: ThemeId | None = None
    secondary_theme_ids: list[ThemeId] = []
    merged_into: StoryId | None = None
    assigned_at: UtcDatetime | None = None
    discover_after: UtcDatetime | None = None

    @model_validator(mode='after')
    def _consistent(self) -> Story:
        if self.last_seen < self.first_seen:
            raise ValueError('last_seen is before first_seen')
        if self.merged_into is None and (self.item_count < 1 or self.author_count < 1):
            raise ValueError('a live story has at least one item and one author')
        if self.merged_into == self.story_id:
            raise ValueError('a story cannot be merged into itself')
        if self.primary_theme_id and self.primary_theme_id in self.secondary_theme_ids:
            raise ValueError('primary theme repeated among secondary themes')
        return self


class BasketMember(Contract):
    symbol: Symbol
    weight: Annotated[float, Field(gt=0, le=0.25)]


class LineageEvent(Contract):
    at: UtcDatetime
    op: Literal['merge_in', 'merged_into', 'split_from', 'split_out', 'rename', 'dormant',
                'reactivate']
    other_id: str | None = None


def _check_basket(basket: list[BasketMember]) -> None:
    symbols = [m.symbol for m in basket]
    if len(symbols) != len(set(symbols)):
        raise ValueError('basket repeats a symbol')
    if sum(m.weight for m in basket) > 1.0 + 1e-9:
        raise ValueError('basket weights sum above 1')


class Theme(Contract):
    theme_id: ThemeId
    name_zh: str
    name_en: str
    description: str = ''
    keywords: list[str] = []
    basket: list[BasketMember] = []
    stage: ThemeStage = ThemeStage.NASCENT
    status: ThemeStatus = ThemeStatus.ACTIVE
    first_seen: UtcDatetime
    last_active: UtcDatetime
    created_at: UtcDatetime | None = None
    merged_into: ThemeId | None = None
    reactivated_at: UtcDatetime | None = None
    split_candidate: bool = False
    lineage: list[LineageEvent] = []

    @model_validator(mode='after')
    def _consistent(self) -> Theme:
        _check_basket(self.basket)
        if (self.status == ThemeStatus.MERGED) != (self.merged_into is not None):
            raise ValueError('merged_into is required exactly when status is merged')
        if self.merged_into == self.theme_id:
            raise ValueError('a theme cannot be merged into itself')
        if self.last_active < self.first_seen:
            raise ValueError('last_active is before first_seen')
        return self


class ThemeMetric(Contract):
    theme_id: ThemeId
    period: Period
    ts: UtcDatetime
    stage: ThemeStage | None = None
    mentions_w: float | None = None
    authors: float | None = None
    source_kinds: float | None = None
    diffusion: float | None = None
    sentiment: float | None = None
    sentiment_extreme: float | None = None
    disagreement: float | None = None
    new_authors: float | None = None
    news_share: float | None = None
    gdelt_volume: float | None = None
    age_days: float | None = None
    reactivated: bool | None = None
    attn_ratio: float | None = None
    attn_accel: float | None = None
    attn_z30: float | None = None
    rs_spy_5d: float | None = None
    rs_spy_20d: float | None = None
    rs_change: float | None = None
    pct_above_ma20: float | None = None
    pct_above_ma50: float | None = None
    volume_ratio: float | None = None
    rise_score: float | None = None
    fade_score: float | None = None
    contributions: dict[str, float] = {}
    basket: list[BasketMember] = []

    @model_validator(mode='after')
    def _aligned(self) -> ThemeMetric:
        ts = self.ts
        if ts.minute or ts.second or ts.microsecond or (self.period == Period.DAY and ts.hour):
            raise ValueError(f'ts {ts} is not aligned to the start of its {self.period}')
        return self


class Call(Contract):
    theme_id: ThemeId
    trade_date: TradeDate
    as_of: UtcDatetime
    created_at: UtcDatetime
    direction: Direction
    score: float
    stage: ThemeStage
    reasons: Annotated[list[str], Field(min_length=1)]
    contributions: dict[str, float]
    basket: Annotated[list[BasketMember], Field(min_length=1)]
    excess_5d: float | None = None
    excess_20d: float | None = None
    graded_5d_at: UtcDatetime | None = None
    graded_20d_at: UtcDatetime | None = None

    @model_validator(mode='after')
    def _consistent(self) -> Call:
        _check_basket(self.basket)
        return self
