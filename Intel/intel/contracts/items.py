from __future__ import annotations

from enum import StrEnum
from typing import Annotated, Literal

from pydantic import Field, model_validator

from intel.contracts.base import Contract, StoryId, Symbol, UtcDatetime

Desk = Literal['news', 'macro', 'influencers', 'traders']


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


class YoutubeStatus(StrEnum):
    PENDING = 'pending'
    TO_LISTEN = 'to_listen'
    TRANSCRIBED = 'transcribed'
    NO_TRANSCRIPT = 'no_transcript'


class DownloadKind(StrEnum):
    PICTURE = 'picture'
    PAGE = 'page'


class MentionSource(StrEnum):
    CASHTAG = 'cashtag'
    SYMBOL = 'symbol'
    NAME = 'name'
    LLM = 'llm'


FetchMinutes = Annotated[int, Field(ge=1, le=24 * 60)]
StaleHours = Annotated[int, Field(ge=1)]


class Source(Contract):
    key: Annotated[str, Field(pattern=r'^(xlist|x|yt|rss|gdelt):.+')]
    kind: SourceKind
    name: str
    url: str = ''
    enabled: bool = True
    languages: list[str] = []
    podcast_url: str = ''
    desk: Desk = 'news'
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
    chart_zh: str = ''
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


NOT_FINISHED = 'not finished'


class Download(Contract):
    url: str
    kind: DownloadKind
    attempts: int
    asked_at: UtcDatetime
    retry_at: UtcDatetime | None = None
    error: str = ''
    path: str = ''
    size: int = 0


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
    episode_attempts: int = 0
    refused_since: UtcDatetime | None = None


class Listing(Contract):
    symbol: Symbol
    name: str
    etf: bool
