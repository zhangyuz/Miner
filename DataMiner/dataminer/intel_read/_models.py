"""Light response models of the intel collections.

Each view mirrors one ``intel.contracts`` model (that package is not imported here: it would pull the
embedding and LLM libraries into the services). ``OMITTED`` names the contract fields a view leaves out
on purpose, ``DERIVED`` the view fields the contract does not have; ``Intel/test/test_intel_read_contract.py``
fails when a view and its contract disagree. Stored datetimes are naive UTC; views return them UTC-aware.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Annotated, ClassVar, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


UtcTime = Annotated[datetime, AfterValidator(_as_utc)]


class View(BaseModel):
    model_config = ConfigDict(extra='ignore', frozen=True)
    OMITTED: ClassVar[frozenset[str]] = frozenset()
    DERIVED: ClassVar[frozenset[str]] = frozenset()


# ---------------------------------------------------------------- items

class TickerMentionView(View):
    symbol: str
    source: str = Field(description='cashtag | symbol | name | llm')
    stance: str | None = None


class AnnotationView(View):
    OMITTED: ClassVar[frozenset[str]] = frozenset({'model', 'annotated_at'})
    lang: str
    market_relevant: bool
    event_type: str
    stance: str = Field(description='bullish | bearish | neutral | mixed')
    is_fact: bool
    breaking_candidate: bool
    summary_zh: str
    entities: list[str] = []
    tickers: list[TickerMentionView] = []


class ItemView(View):
    OMITTED: ClassVar[frozenset[str]] = frozenset({
        'fetched_at', 'links', 'media', 'list_ids', 'quoted_id', 'retweeted_id', 'reply_to_id',
        'ann_attempts', 'ann_error', 'embedded_at', 'linked_at', 'clustered_at'})
    DERIVED: ClassVar[frozenset[str]] = frozenset({'text_truncated'})
    item_id: str
    kind: str = Field(description='tweet | video | news')
    source_key: str
    author: str = ''
    published_at: UtcTime
    title: str = ''
    text: str
    text_truncated: bool = Field(default=False, description='text was cut for this list')
    url: str = ''
    lang: str = ''
    tickers: list[str] = []
    story_id: str | None = None
    ann: AnnotationView | None = None
    date_estimated: bool = Field(default=False, description='published_at is the fetch time')


class ItemPage(BaseModel):
    items: list[ItemView]
    next_before: UtcTime | None = Field(
        default=None, description='pass as `before` for the next (older) page; null when this page is the last')


# ---------------------------------------------------------------- stories

class StoryView(View):
    story_id: str
    first_seen: UtcTime
    last_seen: UtcTime
    item_count: int
    author_count: int
    source_kinds: list[str]
    breaking: bool = False
    breaking_confirmed_at: UtcTime | None = None
    title_zh: str = ''
    tickers: list[str] = []
    primary_theme_id: str | None = None
    secondary_theme_ids: list[str] = []


class StoryDetail(BaseModel):
    story: StoryView
    items: list[ItemView] = Field(description='oldest first')


# ---------------------------------------------------------------- themes

class BasketMemberView(View):
    symbol: str
    weight: float


class LineageEventView(View):
    at: UtcTime
    op: str
    other_id: str | None = None


class ThemeView(View):
    OMITTED: ClassVar[frozenset[str]] = frozenset({'lineage'})    # in ThemeDetail
    theme_id: str
    name_zh: str
    name_en: str
    description: str = ''
    keywords: list[str] = []
    basket: list[BasketMemberView] = []
    stage: str = Field(default='nascent', description='nascent | emerging | mainstream | crowded | fading | dormant')
    status: str = Field(default='active', description='active | dormant | merged')
    first_seen: UtcTime
    last_active: UtcTime
    merged_into: str | None = Field(default=None, description='survivor theme when status is merged')
    reactivated_at: UtcTime | None = None
    split_candidate: bool = False


class ThemeMetricView(View):
    theme_id: str
    period: str = Field(description='hour | day')
    ts: UtcTime
    stage: str | None = None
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


class CallView(View):
    theme_id: str
    trade_date: str = Field(description='YYYYMMDD')
    as_of: UtcTime
    created_at: UtcTime
    direction: str = Field(description='rise | fade')
    score: float
    stage: str
    reasons: list[str]
    contributions: dict[str, float]
    basket: list[BasketMemberView]
    excess_5d: float | None = None
    excess_20d: float | None = None
    graded_5d_at: UtcTime | None = None
    graded_20d_at: UtcTime | None = None


class ThemeDetail(BaseModel):
    theme: ThemeView
    lineage: list[LineageEventView]
    metrics: list[ThemeMetricView] = Field(description='newest first')
    stories: list[StoryView] = Field(description='most recently active first')
    calls: list[CallView] = Field(description='newest trade date first')


# ---------------------------------------------------------------- composite answers

class TickerView(BaseModel):
    symbol: str
    items: list[ItemView]
    stories: list[StoryView]
    themes: list[ThemeView] = Field(description='themes whose basket holds the symbol, and themes of its stories')


class SearchResult(BaseModel):
    query: str
    mode: Literal['keyword'] = Field(
        default='keyword', description='keyword: every term must appear (case-insensitive); not semantic')
    days: int = Field(description='items and stories active within this many days')
    items: list[ItemView]
    stories: list[StoryView]
    themes: list[ThemeView]


class CallList(BaseModel):
    calls: list[CallView]


class ThemeList(BaseModel):
    themes: list[ThemeView]


class StoryList(BaseModel):
    stories: list[StoryView]
