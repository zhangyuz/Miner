"""Layer contracts: the only definition of every shape the intel layers exchange and store.

Every layer reads and writes Mongo documents of these shapes (``intel.store`` maps each to
its collection). Changing a field here means changing every producer, consumer and test
that uses it; only the integrator edits this file.

Datetimes are naive UTC everywhere: aware values are converted once, here, at the boundary.
"""
from __future__ import annotations

import re
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import StrEnum
from typing import Annotated, Any, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator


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
    """Life-cycle stage of a theme; the notes give the Chinese labels.

    ``NASCENT``: 萌芽.
    ``EMERGING``: 升温.
    ``MAINSTREAM``: 主流.
    ``CROWDED``: 拥挤见顶.
    ``FADING``: 降温.
    ``DORMANT``: 沉寂.
    """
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
    """What an ``Alert`` announces.

    ``BRIEF``: daily pre-market brief / close report (one claim per ET day). ``NEW_THEME`` and ``VIDEO``: Discord
    posts.
    """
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
    """How a ticker mention was found.

    ``SYMBOL``: upper-case symbol without $ (WP2.2).
    """
    CASHTAG = 'cashtag'
    SYMBOL = 'symbol'
    NAME = 'name'
    LLM = 'llm'


def _naive_utc(value: datetime) -> datetime:
    """Aware -> UTC; drop tzinfo; truncate to milliseconds (what BSON stores)."""
    if value.tzinfo is not None:
        value = value.astimezone(timezone.utc).replace(tzinfo=None)
    return value.replace(microsecond=value.microsecond // 1000 * 1000)


def utcnow() -> datetime:
    """The current time as the contracts store it. The only way package code reads the clock."""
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


def new_story_id() -> str:
    return f'st_{uuid.uuid4().hex[:12]}'


def alert_id(kind: str, ref_id: str) -> str:
    """Deterministic alert key: one alert per (kind, subject), so a claim is idempotent."""
    return f'{kind}:{ref_id}'


class Contract(BaseModel):
    model_config = ConfigDict(extra='forbid', use_enum_values=True, validate_default=True)


FetchMinutes = Annotated[int, Field(ge=1, le=24 * 60)]
StaleHours = Annotated[int, Field(ge=1)]


class Source(Contract):
    """A collected feed, list or channel.

    ``flash``: 快讯源: one post is enough for a breaking candidate.
    ``fetch_minutes`` (RSS): asked at most this often; None: in every news round.
    ``stale_hours`` (RSS): without a newer entry for this long the feed counts as failed; None:
    ``news.stale_feed_hours``.
    """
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
    """One collected post, article or video, with its enrichment state.

    ``ann_attempts``: failed/refused annotation tries; capped by config.
    ``embedded_at``: vector written to Qdrant (backlog marker).
    ``vector_losses``: times that vector was gone again; capped by config.
    ``linked_at``: ticker linker ran (backlog marker).
    ``clustered_at``: story clustering ran (backlog marker; blank items too).
    ``date_estimated``: published_at is fetch time (feed gave no usable date).
    """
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
    vector_losses: int = 0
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
    """An X account seen in collected posts; reach feeds the diffusion indicator.

    ``username``: lower-cased handle.
    """
    username: Annotated[str, Field(pattern=r'^[a-z0-9_]{1,15}$')]
    display_name: str = ''
    followers: int | None = None
    verified: bool = False
    updated_at: UtcDatetime


class VideoView(Contract):
    """What a video's author thinks of one stock, fund, index or sector; ``symbol`` is '' for one without a US ticker."""
    name: str
    symbol: Symbol | Literal[''] = ''
    stance: Stance
    reason_zh: str


class YoutubeVideo(Contract):
    """``summary_*``: the Chinese summary of the transcript (``intel.process.videos``), complete once ``summarized_at``
    is set. ``listen_*``: speech recognition (``intel.ingest.listening``); ``listen_refused_at``: YouTube refused the
    audio."""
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
    """A cluster of items about one event.

    ``breaking_checked_at``/``_authors``/``_check_requests`` and ``breaking_reason`` are WP3.2's
    breaking judgment memory (it survives restarts): the last LLM check, the author count it saw, how
    many requests were actually sent, and the confirmed reason (kept for resent alerts).
    ``discover_rejected_at``/``discover_failed_at`` are WP4.2's discovery memory: judged not market
    relevant / naming failed; both expire by config TTL.

    ``item_count``: 0 only once merged into another story.
    ``merged_into``: set when clustering folded this story into another.
    ``assigned_at``: theme assignment ran (null theme = unassigned pool).
    """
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
    breaking_reason: str = ''
    discover_rejected_at: UtcDatetime | None = None
    discover_failed_at: UtcDatetime | None = None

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
    """A market narrative that groups stories.

    ``first_seen``: its earliest story, which can be days before ``created_at``, when discovery made it.
    ``reactivated_at``: last return from dormancy (novelty signal).
    ``split_candidate``: centroid drifted far from the seed (§9.3).
    """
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
    """One row per theme per hour (``ts`` = start of the UTC hour) or per trading day
    (``ts`` = 00:00 of the US/Eastern trade date, e.g. 2026-12-11 00:00 for that session).
    ``basket``: the members a daily row was scored with (the theme's own basket changes later)."""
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
    """A rise/fade call on a theme for one trading day.

    ``as_of``: newest data the call used (look-ahead audit).
    """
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
    """The rendered text of one pre-market brief or close report; ``day``: its ET date."""
    kind: Literal['premarket', 'close']
    day: Annotated[str, Field(pattern=r'^\d{4}-\d{2}-\d{2}$')]
    created_at: UtcDatetime
    subject: str
    text: str


class AlertUpdate(Contract):
    at: UtcDatetime
    text: str


class Alert(Contract):
    """Claimed (``insert_new``, status pending) before sending; marked sent afterwards.
    ``channels`` have it completely; ``mailed_to``: the mail receivers who have it (hashes). ``subject`` and
    ``body``: a health mail, or a Discord post that was refused, as it was written, so that it can be sent again.
    ``parts_sent``: how many messages of a long Discord post arrived before one was refused."""
    alert_id: str
    kind: AlertKind
    ref_id: str
    created_at: UtcDatetime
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
        """The channels on which anyone has the alert, so that its updates make sense there."""
        mail = ['email'] if self.mailed_to and 'email' not in self.channels else []
        return [*self.channels, *mail]

    @model_validator(mode='after')
    def _consistent(self) -> Alert:
        if (self.status == 'sent') != (self.sent_at is not None):
            raise ValueError('sent_at is required exactly when status is sent')
        return self


class StageState(Contract):
    """Health and bookkeeping of one stage (``intel_state`` row).

    ``since``: first recorded round (staleness of never-ok stages).
    ``data``: a stage's own round memory (JSON-safe values).
    """
    name: str
    since: UtcDatetime | None = None
    last_ok_at: UtcDatetime | None = None
    last_error: str = ''
    last_error_at: UtcDatetime | None = None
    watermark: UtcDatetime | None = None
    data: dict[str, Any] = {}


class LlmUsage(Contract):
    """One ledger row per (date, model, purpose). ``estimated_calls`` were requests whose reply was
    lost; ``usd`` includes an upper-bound estimate for them, the token counters do not."""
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
    """A submitted Message Batches job; results are collected on a later run.

    ``submitting``: written before the batch is sent, under an id of our own (``submit:...``); the record under
    the batch's id replaces it once that id is known.
    ``ended``: results readable and delivered to the caller until it acks (``collected``).
    ``usage_booked_at``: the batch's usage is on the ledger; re-reads must not book it again.
    """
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
    """Outcome of one collector or stage round.

    ``skipped``: deliberate non-runs (disabled, overflow notes); ok unchanged.
    """
    ok: bool = True
    saved: int = 0
    errors: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)

    def fail(self, msg: str) -> None:
        self.ok = False
        self.errors.append(msg)

    def skip(self, msg: str) -> None:
        self.skipped.append(msg)
