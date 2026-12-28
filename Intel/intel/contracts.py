from __future__ import annotations

import re
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import StrEnum
from typing import Annotated, Any, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, field_validator, model_validator


class SourceKind(StrEnum):
    X_LIST = 'x_list'
    X_ACCOUNT = 'x_account'
    YOUTUBE = 'youtube'
    RSS = 'rss'
    GDELT = 'gdelt'


class ItemKind(StrEnum):
    TWEET = 'tweet'
    VIDEO = 'video'
    NEWS = 'news'


class EventType(StrEnum):
    EARNINGS = 'earnings'
    GUIDANCE = 'guidance'
    MACRO_DATA = 'macro_data'
    CENTRAL_BANK = 'central_bank'
    POLICY = 'policy'
    TRADE_TARIFF = 'trade_tariff'
    M_AND_A = 'm_and_a'
    PRODUCT = 'product'
    LEGAL = 'legal'
    ANALYST = 'analyst'
    FLOWS = 'flows'
    GEOPOLITICS = 'geopolitics'
    OTHER = 'other'


class Stance(StrEnum):
    BULLISH = 'bullish'
    BEARISH = 'bearish'
    NEUTRAL = 'neutral'
    MIXED = 'mixed'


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


class Direction(StrEnum):
    RISE = 'rise'
    FADE = 'fade'


class Period(StrEnum):
    HOUR = 'hour'
    DAY = 'day'


class AlertKind(StrEnum):
    BREAKING = 'breaking'
    STAGE_CHANGE = 'stage_change'
    RISE = 'rise'
    FADE = 'fade'
    HEALTH = 'health'
    BRIEF = 'brief'
    NEW_THEME = 'new_theme'
    VIDEO = 'video'


class YoutubeStatus(StrEnum):
    PENDING = 'pending'
    TO_LISTEN = 'to_listen'
    TRANSCRIBED = 'transcribed'
    NO_TRANSCRIPT = 'no_transcript'


class MentionSource(StrEnum):
    CASHTAG = 'cashtag'
    SYMBOL = 'symbol'
    NAME = 'name'
    LLM = 'llm'


def _naive_utc(value: datetime) -> datetime:
    if value.tzinfo is not None:
        value = value.astimezone(timezone.utc).replace(tzinfo=None)
    return value.replace(microsecond=value.microsecond // 1000 * 1000)


def utcnow() -> datetime:
    return _naive_utc(datetime.now(timezone.utc))


UtcDatetime = Annotated[datetime, AfterValidator(_naive_utc)]

_SYMBOL = re.compile(r'[A-Z][A-Z0-9.\-]{0,6}')


def _symbol(value: str) -> str:
    sym = value.strip().lstrip('$').upper()
    if not _SYMBOL.fullmatch(sym):
        raise ValueError(f'not a ticker symbol: {value!r}')
    return sym


Symbol = Annotated[str, AfterValidator(_symbol)]
TradeDate = Annotated[str, Field(pattern=r'^\d{8}$')]
ThemeId = Annotated[str, Field(pattern=r'^th_[0-9a-f]{12}$')]
StoryId = Annotated[str, Field(pattern=r'^st_[0-9a-f]{12}$')]


def new_theme_id() -> str:
    return f'th_{uuid.uuid4().hex[:12]}'


def alert_id(kind: str, ref_id: str) -> str:
    return f'{kind}:{ref_id}'


class Contract(BaseModel):
    model_config = ConfigDict(extra='forbid', use_enum_values=True, validate_default=True)

    @field_validator('*', mode='before')
    @classmethod
    def _whole_characters(cls, value: Any) -> Any:
        return value.encode('utf-16', 'surrogatepass').decode('utf-16', 'replace') if isinstance(value, str) else value


FetchMinutes = Annotated[int, Field(ge=1, le=24 * 60)]
StaleHours = Annotated[int, Field(ge=1)]


class Source(Contract):
    key: Annotated[str, Field(pattern=r'^(xlist|x|yt|rss|gdelt):.+')]
    kind: SourceKind
    name: str
    url: str = ''
    enabled: bool = True
    flash: bool = False
    languages: list[str] = []
    cursor: str | None = None
    weight: Annotated[float, Field(ge=0, le=5)] = 1.0
    lead_score: float = 0.0
    fetch_minutes: FetchMinutes | None = None
    stale_hours: StaleHours | None = None
    added_at: UtcDatetime


class TickerMention(Contract):
    symbol: Symbol
    source: MentionSource
    stance: Stance | None = None


class Annotation(Contract):
    lang: str
    market_relevant: bool
    event_type: EventType
    stance: Stance
    is_fact: bool
    breaking_candidate: bool
    summary_zh: Annotated[str, Field(min_length=1, max_length=280)]
    entities: list[str] = []
    tickers: list[TickerMention] = []
    model: str
    annotated_at: UtcDatetime


_KIND_BY_PREFIX = {'x': ItemKind.TWEET, 'yt': ItemKind.VIDEO, 'rss': ItemKind.NEWS,
                   'gdelt': ItemKind.NEWS}


class Item(Contract):
    item_id: Annotated[str, Field(pattern=r'^(x|yt|rss|gdelt):.+')]
    kind: ItemKind
    source_key: str
    author: str = ''
    published_at: UtcDatetime
    fetched_at: UtcDatetime
    title: str = ''
    text: str
    url: str = ''
    links: list[str] = []
    media: list[str] = []
    list_ids: list[str] = []
    quoted_id: str | None = None
    retweeted_id: str | None = None
    reply_to_id: str | None = None
    lang: str = ''
    tickers: list[Symbol] = []
    story_id: StoryId | None = None
    ann: Annotation | None = None
    ann_attempts: int = 0
    ann_error: str = ''
    embedded_at: UtcDatetime | None = None
    linked_at: UtcDatetime | None = None
    clustered_at: UtcDatetime | None = None
    date_estimated: bool = False

    @model_validator(mode='after')
    def _kind_matches_prefix(self) -> Item:
        expected = _KIND_BY_PREFIX[self.item_id.split(':', 1)[0]]
        if self.kind != expected:
            raise ValueError(f'{self.item_id} must have kind {expected}, not {self.kind}')
        return self


class XAuthor(Contract):
    username: Annotated[str, Field(pattern=r'^[a-z0-9_]{1,15}$')]
    display_name: str = ''
    followers: int | None = None
    verified: bool = False
    updated_at: UtcDatetime


class VideoView(Contract):
    name: str
    symbol: Symbol | Literal[''] = ''
    stance: Stance
    reason_zh: str


class YoutubeVideo(Contract):
    video_id: str
    channel_id: str
    title: str
    description: str = ''
    url: str
    published_at: UtcDatetime
    status: YoutubeStatus = YoutubeStatus.PENDING
    transcript: str = ''
    transcript_lang: str = ''
    transcript_generated: bool = False
    summary_zh: str = ''
    summary_points: list[str] = []
    summary_views: list[VideoView] = []
    summarized_at: UtcDatetime | None = None
    summary_attempts: int = 0
    attempts: int = 0
    last_attempt_at: UtcDatetime | None = None
    last_error: str = ''
    listen_attempts: int = 0
    listen_refused_at: UtcDatetime | None = None


class Story(Contract):
    story_id: StoryId
    first_seen: UtcDatetime
    last_seen: UtcDatetime
    item_count: Annotated[int, Field(ge=0)]
    author_count: Annotated[int, Field(ge=0)]
    source_kinds: list[SourceKind]
    breaking: bool = False
    breaking_confirmed_at: UtcDatetime | None = None
    title_zh: str = ''
    tickers: list[Symbol] = []
    primary_theme_id: ThemeId | None = None
    secondary_theme_ids: list[ThemeId] = []
    merged_into: StoryId | None = None
    assigned_at: UtcDatetime | None = None
    breaking_checked_at: UtcDatetime | None = None
    breaking_checked_authors: Annotated[int, Field(ge=0)] = 0
    breaking_check_requests: Annotated[int, Field(ge=0)] = 0
    breaking_what: str = ''
    breaking_reason: str = ''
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


class Brief(Contract):
    kind: Literal['premarket', 'close']
    day: Annotated[str, Field(pattern=r'^\d{4}-\d{2}-\d{2}$')]
    created_at: UtcDatetime
    subject: str
    text: str


class AlertUpdate(Contract):
    at: UtcDatetime
    text: str


class Alert(Contract):
    alert_id: str
    kind: AlertKind
    ref_id: str
    created_at: UtcDatetime
    trigger: Literal['authors', 'flash'] = 'authors'
    since: UtcDatetime | None = None
    status: Literal['pending', 'sent', 'failed'] = 'pending'
    sent_at: UtcDatetime | None = None
    channels: list[str] = []
    mailed_to: list[str] = []
    subject: str = ''
    body: str = ''
    parts_sent: int = 0
    updates: list[AlertUpdate] = []
    last_error: str = ''

    def reached(self) -> list[str]:
        mail = ['email'] if self.mailed_to and 'email' not in self.channels else []
        return [*self.channels, *mail]

    @model_validator(mode='after')
    def _consistent(self) -> Alert:
        if (self.status == 'sent') != (self.sent_at is not None):
            raise ValueError('sent_at is required exactly when status is sent')
        return self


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


class LlmBatch(Contract):
    batch_id: str
    purpose: str
    model: str
    custom_ids: Annotated[list[str], Field(min_length=1)]
    submitted_at: UtcDatetime
    status: Literal['submitting', 'in_progress', 'ended', 'collected', 'failed'] = 'in_progress'
    ended_at: UtcDatetime | None = None
    collected_at: UtcDatetime | None = None
    usage_booked_at: UtcDatetime | None = None
    last_error: str = ''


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
