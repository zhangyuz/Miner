"""Every tunable value of the intel pipeline, with its default. No literals elsewhere.

Sources: design spec §3.3 (cadence), §4.4 (LLM plan B, chosen 2026-12-13), §9.3 (theme
library), master plan (GDELT rate, health thresholds). Lanes that calibrate a value
(similarity thresholds, score weights) add their own section here when they land.
"""
from __future__ import annotations

import re
from typing import Annotated, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator

from intel.contracts import FetchMinutes, StaleHours, Symbol, ThemeStage

Minutes = Annotated[int, Field(gt=0)]
Count = Annotated[int, Field(ge=1)]
HHMM = Annotated[str, Field(pattern=r'^([01]\d|2[0-3]):[0-5]\d$')]


class Section(BaseModel):
    model_config = ConfigDict(extra='forbid', frozen=True)


class Cadence(Section):
    """Schedule intervals and times of day.

    ``enrich_minutes`` is a backstop: enrichment is chained after every ingest round that saved
    items; the schedule also drains a backlog left by a failed batch or a dropped chain message,
    and keeps enrich health meaningful.

    ``x_peak_start_hour``: ET, weekdays.
    """
    x_peak_minutes: Minutes = 3
    x_offpeak_minutes: Minutes = 10
    x_peak_start_hour: Annotated[int, Field(ge=0, le=23)] = 4
    x_peak_end_hour: Annotated[int, Field(ge=1, le=24)] = 20
    news_minutes: Minutes = 5
    youtube_minutes: Minutes = 30
    enrich_minutes: Minutes = 15
    annotate_minutes: Minutes = 15
    annotate_backlog: Count = 100
    assign_minutes: Minutes = 30
    discover_minutes: Minutes = 120
    after_close_time: HHMM = '17:15'
    brief_time: HHMM = '08:30'

    @model_validator(mode='after')
    def _schedulable(self) -> Cadence:
        """Every value must map onto a schedule (X rows are crontabs: at most hourly)."""
        if self.x_peak_start_hour >= self.x_peak_end_hour:
            raise ValueError('x_peak_start_hour must be before x_peak_end_hour')
        if max(self.x_peak_minutes, self.x_offpeak_minutes) > 60:
            raise ValueError('X cadence must be at most 60 minutes')
        too_long = [name for name, value in self.model_dump().items()
                    if name.endswith('_minutes') and value > 24 * 60]
        if too_long:
            raise ValueError(f'cadence above one day: {too_long}')
        return self


class Gdelt(Section):
    """GDELT request spacing and the longest window a request may span.

    ``min_interval_s``: 6 s drew 429s in live probes (WP1.4).
    """
    min_interval_s: Annotated[float, Field(gt=0)] = 30.0
    max_timespan_days: Count = 365


_JUDGE = 'claude-opus-5-5'

KNOWN_MODELS = frozenset({'claude-haiku-5-5', 'claude-sonnet-5-5', 'claude-opus-5-5'})


class LlmModels(Section):
    """Model per LLM purpose. Field names are the purposes (plan B, user 2026-12-13).

    ``theme_assign``: WP4.1 ambiguous-band assignment.
    """
    annotate: str = 'claude-haiku-5-5'
    breaking_confirm: str = _JUDGE
    theme_name: str = _JUDGE
    theme_assign: str = _JUDGE
    theme_judge: str = _JUDGE
    brief: str = _JUDGE
    video_summary: str = _JUDGE


UsdCap = Annotated[float, Field(ge=0)]


class LlmCaps(Section):
    """Daily USD cap per purpose; same field names as ``LlmModels``.

    ``theme_assign``: split from theme_judge's 1.0: total unchanged.
    """
    annotate: UsdCap = 1.0
    breaking_confirm: UsdCap = 2.0
    theme_name: UsdCap = 1.0
    theme_assign: UsdCap = 0.7
    theme_judge: UsdCap = 0.3
    brief: UsdCap = 1.5
    video_summary: UsdCap = 2.0


assert set(LlmModels.model_fields) == set(LlmCaps.model_fields), 'purposes differ'
PURPOSES = tuple(LlmModels.model_fields)


class Llm(Section):
    """Provider, model and daily cap per purpose, batch size and prices.

    ``prices_per_mtok``: USD per million tokens as (input, output); official list prices, 2026-11.
    """
    provider: str = 'claude'
    models: LlmModels = LlmModels()
    daily_usd_caps: LlmCaps = LlmCaps()
    batch_size: Count = 100
    prices_per_mtok: dict[str, tuple[float, float]] = {
        'claude-haiku-5-5': (0.10, 0.50),
        'claude-sonnet-5-5': (2.0, 10.0),
        'claude-opus-5-5': (4.0, 20.0),
    }
    batch_discount: Annotated[float, Field(gt=0, le=1)] = 0.5

    def model_for(self, purpose: str) -> str:
        return getattr(self.models, purpose)

    def cap_for(self, purpose: str) -> float:
        return getattr(self.daily_usd_caps, purpose)

    @model_validator(mode='after')
    def _known_and_priced(self) -> Llm:
        unknown = sorted(set(self.prices_per_mtok) - KNOWN_MODELS)
        if unknown:
            raise ValueError(f'prices for unknown models: {unknown}')
        unpriced = sorted({self.model_for(p) for p in PURPOSES} - set(self.prices_per_mtok))
        if unpriced:
            raise ValueError(f'models without a price: {unpriced}')
        return self


class StoryCfg(Section):
    window_hours: Count = 48
    breaking_window_minutes: Count = 15
    breaking_min_authors: Count = 3


class ThemeCfg(Section):
    discover_window_days: Count = 7
    min_events: Count = 5
    min_authors: Count = 3
    min_source_kinds: Count = 2
    dormant_after_hours: Count = 72
    basket_window_days: Count = 14
    basket_max_weight: Annotated[float, Field(gt=0, le=0.25)] = 0.25


class StaleMinutes(Section):
    """Minutes without a successful round before a collector counts as down.

    ``enrich``: four backstop intervals (cadence.enrich_minutes).
    ``annotate``: scheduled every cadence.annotate interval; failures alert.
    ``assign_themes``: five cadence.assign intervals.
    ``discover_themes``: four cadence.discover intervals (discovery + maintenance).
    ``discord_bot``: six heartbeats; the stage exists only once the bot has connected.
    ``gdelt``: one daily run and half a day. ``theme_metrics``: four hourly runs.
    ``video_summaries``, ``video_speech``: eight cadence.youtube intervals (a long video takes most of an hour).
    """
    x: Minutes = 30
    news: Minutes = 30
    youtube: Minutes = 120
    enrich: Minutes = 60
    annotate: Minutes = 120
    assign_themes: Minutes = 150
    discover_themes: Minutes = 480
    discord_posts: Minutes = 60
    discord_bot: Minutes = 30
    gdelt: Minutes = 2160
    theme_metrics: Minutes = 240
    video_summaries: Minutes = 240
    video_speech: Minutes = 240


class Health(Section):
    """Health thresholds and skipped-note announcements.

    ``notify_skipped``: announce each distinct skipped note of a stage once (X disabled, page
    overflow): email when INTEL_MAIL_RECEIVERS is set, else the log. Skipped notes never make a
    round fail. ``max_skip_notes_per_round``: new notes announced per stage round, at most; the
    rest get one summary per stage per UTC day.

    ``daily_stale_minutes``: brief/report slot + last retry 60 + expiry 60 + limit 15; also counted from the
    last after-close and grading run of the evening.
    """
    stale_minutes: StaleMinutes = StaleMinutes()
    notify_skipped: bool = True
    max_skip_notes_per_round: Count = 3
    daily_stale_minutes: Minutes = 150


_RSS_SLUG = re.compile(r'[a-z0-9_-]+')


class DefaultFeed(Section):
    """A feed that ``intel.sources seed`` adds; the fields are those of ``contracts.Source``."""
    name: str
    url: str
    flash: bool = False
    fetch_minutes: FetchMinutes | None = None
    stale_hours: StaleHours | None = None


_TWO_WEEKS_H = 14 * 24
_MONTH_H = 30 * 24


class NewsCfg(Section):
    """News RSS collector (WP1.2) and the sources CLI.

    ``stale_feed_hours``: a feed whose newest entry is older than this, or that has had no entries for as
    long, counts as failed (silently dead feeds). ``future_tolerance_minutes``: an entry dated up to this far
    past fetch time is clock skew: stored at fetch time but not marked date_estimated (WP-I); further in the
    future, the date is not trusted. ``exclude_title_patterns``: regexes searched in the cleaned title;
    matches are not news (quote and analysis pages, section landing pages, bare tickers: one ASCII
    token, which unspaced zh never is). ``max_entry_age_days``: older entries are not stored (official feeds
    list years of releases). ``failing_note_hours``: a feed is named in a health note once it has failed for this
    long while others work.
    ``default_feeds``: by slug; fetched and verified 2026-12-13, the technology and official ones 2026-12-27
    (Bloomberg moved to www.bloomberg.com). None is flash by default: the user marks 快讯源 (spec J7). The
    reuters_markets query excludes quote pages (they filled all 100 slots on 2026-12-13) and spans
    3 days so a weekend still has Friday's articles (when:1d on a Sunday returned none). Google News refused some
    requests at one every 5 minutes (429). An official feed's ``stale_hours`` is about twice its longest pause seen.

    ``total_timeout_s``: whole download, wall clock.
    ``rss_flash_default``: 快讯源 is opt-in: the user marks them (spec J7).
    """
    timeout_s: Annotated[float, Field(gt=0)] = 20.0
    total_timeout_s: Annotated[float, Field(gt=0)] = 60.0
    max_body_bytes: Count = 5_000_000
    user_agent: str = ('Mozilla/5.0 (Macintosh; Intel Mac OS X 14_0) AppleWebKit/537.36 '
                       '(KHTML, like Gecko) Chrome/131.0 Safari/537.36')
    max_entries_per_feed: Count = 100
    max_title_chars: Count = 500
    max_text_chars: Count = 2000
    stale_feed_hours: Count = 96
    max_entry_age_days: Count = 14
    failing_note_hours: Count = 6
    future_tolerance_minutes: Annotated[int, Field(ge=0)] = 10
    exclude_title_patterns: list[str] = [r'Stock Price & Latest News', r'Stock Analysis: Prediction',
                                         r'\| Breaking Stock Market News',
                                         r'^[!-~]+$']
    rss_flash_default: bool = False
    youtube_handle_url: str = 'https://www.youtube.com/@{}'
    default_feeds: dict[str, DefaultFeed] = {
        'cnbc_top': DefaultFeed(name='CNBC Top News', url='https://www.cnbc.com/id/100003114/device/rss/rss.html'),
        'cnbc_markets': DefaultFeed(name='CNBC Economy', url='https://www.cnbc.com/id/20910258/device/rss/rss.html'),
        'cnbc_tech': DefaultFeed(name='CNBC Technology', url='https://www.cnbc.com/id/19854910/device/rss/rss.html'),
        'marketwatch_top': DefaultFeed(name='MarketWatch Top Stories',
                                       url='https://feeds.content.dowjones.io/public/rss/mw_topstories'),
        'wsj_markets': DefaultFeed(name='WSJ Markets',
                                   url='https://feeds.content.dowjones.io/public/rss/RSSMarketsMain'),
        'wsj_tech': DefaultFeed(name='WSJ Technology', url='https://feeds.content.dowjones.io/public/rss/RSSWSJD'),
        'ft_markets': DefaultFeed(name='FT Markets', url='https://www.ft.com/markets?format=rss'),
        'nyt_business': DefaultFeed(name='NYT Business',
                                    url='https://rss.nytimes.com/services/xml/rss/nyt/Business.xml'),
        'bloomberg_markets': DefaultFeed(name='Bloomberg Markets',
                                         url='https://www.bloomberg.com/feeds/markets/news.rss'),
        'bloomberg_economics': DefaultFeed(name='Bloomberg Economics',
                                           url='https://www.bloomberg.com/feeds/economics/news.rss'),
        'bloomberg_technology': DefaultFeed(name='Bloomberg Technology',
                                            url='https://www.bloomberg.com/feeds/technology/news.rss'),
        'reuters_markets': DefaultFeed(
            name='Reuters Markets', fetch_minutes=15,
            url='https://news.google.com/rss/search?q=site:reuters.com/markets+-%22Stock+Price%22'
                '+-%22Stock+Analysis%22+when:3d&hl=en-US&gl=US&ceid=US:en'),
        'reuters_business': DefaultFeed(
            name='Reuters Business', fetch_minutes=15,
            url='https://news.google.com/rss/search?q=site:reuters.com/business+when:1d&hl=en-US&gl=US&ceid=US:en'),
        'fed_press': DefaultFeed(name='Federal Reserve', stale_hours=_TWO_WEEKS_H,
                                 url='https://www.federalreserve.gov/feeds/press_all.xml'),
        'fed_speeches': DefaultFeed(name='Fed Speeches', fetch_minutes=30, stale_hours=_MONTH_H,
                                    url='https://www.federalreserve.gov/feeds/speeches.xml'),
        'bea': DefaultFeed(name='BEA', fetch_minutes=10, stale_hours=_MONTH_H,
                           url='https://apps.bea.gov/rss/rss.xml'),
        'whitehouse_actions': DefaultFeed(name='White House Presidential Actions', fetch_minutes=15,
                                          stale_hours=_TWO_WEEKS_H,
                                          url='https://www.whitehouse.gov/presidential-actions/feed/'),
        'ustr': DefaultFeed(name='USTR', fetch_minutes=30, stale_hours=_TWO_WEEKS_H, url='https://ustr.gov/rss.xml'),
        'sec_press': DefaultFeed(name='SEC', fetch_minutes=15, stale_hours=_TWO_WEEKS_H,
                                 url='https://www.sec.gov/news/pressreleases.rss'),
        'fda_press': DefaultFeed(name='FDA', fetch_minutes=15, stale_hours=_MONTH_H,
                                 url='https://www.fda.gov/about-fda/contact-fda/stay-informed/rss-feeds/'
                                     'press-releases/rss.xml'),
        'nasdaq_halts': DefaultFeed(name='Nasdaq Trade Halts', stale_hours=7 * 24,
                                    url='https://www.nasdaqtrader.com/rss.aspx?feed=tradehalts'),
    }

    @model_validator(mode='after')
    def _valid(self) -> NewsCfg:
        for pattern in self.exclude_title_patterns:
            try:
                re.compile(pattern)
            except re.error as exc:
                raise ValueError(f'bad exclude_title_patterns entry {pattern!r}: {exc}') from exc
        for slug, feed in self.default_feeds.items():
            if not _RSS_SLUG.fullmatch(slug):
                raise ValueError(f'feed slug {slug!r} must match [a-z0-9_-]+')
            if not feed.url.startswith(('http://', 'https://')):
                raise ValueError(f'feed {slug!r} url must be http(s)')
        return self


class SpeechCfg(Section):
    """Speech recognition of videos without subtitles, with a local Whisper model: free, but minutes of CPU per video.

    ``wait_hours``: subtitles may still come that long after publication. ``max_age_days``, ``max_minutes``: older or
    longer videos are not listened to. ``max_attempts``: failed or killed attempts, then only subtitles are waited for.
    ``refused_pause_hours``: no download at all that long after YouTube refused one (``refusal_markers`` in the error).
    ``audio_formats``: yt-dlp's choice of track, the smallest that is good enough; 233 comes in segments, the others as
    one file, which YouTube refused in 7 of 17 tries (2026-12-27). A dubbed video has other numbers (``233-0``); its
    original sound has the language preference 10, its default track 5, which may be a dub.
    ``chunk_minutes``: how much audio the model gets at once, which bounds its memory. ``audio_dir`` is emptied before
    and after every download.
    """
    enabled: bool = True
    model: str = 'Systran/faster-whisper-small'
    revision: str = '536b0662742c02347bc0e980a01041f333bce120'
    threads: Count = 4
    beam_size: Count = 5
    chunk_minutes: Count = 5
    wait_hours: Count = 3
    max_age_days: Count = 7
    max_minutes: Count = 120
    max_attempts: Count = 3
    refused_pause_hours: Count = 6
    audio_formats: str = ('233/139/249/worstaudio[language_preference>=10]/worstaudio[language_preference>=5]/'
                          'worstaudio')
    max_audio_mb: Count = 100
    refusal_markers: list[str] = ['HTTP Error 403', 'HTTP Error 429', 'Too Many Requests', 'not a bot']
    audio_dir: str = '~/.cache/miner-intel/audio'


class YoutubeCfg(Section):
    """WP1.3 collector: channel RSS feeds, transcripts, yt-dlp auto-subtitle fallback.

    A pending video is handed to ``speech`` when that wants it; else it becomes no_transcript only when both
    ``give_up_hours`` (24 h: spec) and ``min_attempts`` (a floor for an old backlog) hold. An unplayable video (scheduled
    live/premiere, private, members-only) counts no attempt; it gives up only
    ``unplayable_give_up_days`` after published_at. ``language_sets``: named language sets a
    source's ``languages`` may refer to; order = preference. ``ytdlp_block_markers``: yt-dlp error
    texts meaning "YouTube is blocking us" (back off, count no attempt). ``transcript_max_chars``:
    stored transcript / item text cut to this (near-uncut, far below Mongo's 16 MB document cap).
    """
    feed_url: str = 'https://www.youtube.com/feeds/videos.xml?channel_id={channel_id}'
    watch_url: str = 'https://www.youtube.com/watch?v={video_id}'
    user_agent: str = ('Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 '
                       '(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36')
    http_timeout_s: Annotated[float, Field(gt=0)] = 20.0
    transcripts_per_round: Count = 5
    give_up_hours: Count = 24
    min_attempts: Count = 3
    unplayable_give_up_days: Count = 7
    language_sets: dict[str, list[str]] = {
        'zh': ['zh-Hans', 'zh-CN', 'zh', 'zh-Hant', 'zh-TW', 'en'],
        'en': ['en', 'en-US', 'en-GB'],
    }
    default_language_set: str = 'zh'
    ytdlp_fallback: bool = True
    ytdlp_block_markers: list[str] = ["not a bot", 'HTTP Error 429', 'Too Many Requests']
    error_max_chars: Count = 300
    transcript_max_chars: Count = 2_000_000
    speech: SpeechCfg = SpeechCfg()

    @model_validator(mode='after')
    def _default_set_exists(self) -> YoutubeCfg:
        if self.default_language_set not in self.language_sets:
            raise ValueError(f'default_language_set {self.default_language_set!r} '
                             'is not a key of language_sets')
        return self


class VideosCfg(Section):
    """Chinese summaries of videos with a transcript.

    ``max_age_days``: older videos get none. ``min_transcript_chars``: a shorter transcript says too little.
    ``max_transcript_chars``: what the model reads, the cost bound: Chinese has about one token per character.
    ``max_attempts``: answers without a usable summary before a video is given up.
    """
    summaries_per_round: Count = 3
    max_age_days: Count = 7
    max_attempts: Count = 3
    min_transcript_chars: Count = 200
    max_transcript_chars: Count = 60_000
    summary_chars: Count = 500
    max_points: Count = 10
    max_views: Count = 12
    point_chars: Count = 200


def _ordered_range(value: tuple[float, float]) -> tuple[float, float]:
    low, high = value
    if not 0 <= low <= high:
        raise ValueError(f'need 0 <= low <= high, got {value}')
    return value


SecondsRange = Annotated[tuple[float, float], AfterValidator(_ordered_range)]


class XCfg(Section):
    """X list collector (WP1.1). Values from the P1 plan Task 3.

    ``page_limit``: tweets read per list per round, at most.
    ``start_jitter_s``: sleep before the first list.
    ``list_jitter_s``: sleep between lists.
    ``pool_db``: twscrape pool; env INTEL_X_POOL_DB wins.
    ``max_error_chars``: one RoundResult error entry, at most.
    ``query_table_url``: public table of X's current GraphQL query ids, extracted daily from x.com's bundles
    (fa0311/TwitterInternalAPIDocument, MIT); read when X refuses the list query id, and every
    ``query_check_days``; the health round mails when the table could not be read for that long.
    """
    page_limit: Count = 400
    start_jitter_s: SecondsRange = (0.0, 20.0)
    list_jitter_s: SecondsRange = (2.0, 6.0)
    pool_db: str = '~/intel/x_accounts.db'
    max_error_chars: Count = 300
    query_table_url: str = ('https://raw.githubusercontent.com/fa0311/TwitterInternalAPIDocument/develop/'
                            'docs/json/GraphQL.json')
    query_check_days: Count = 7


Seconds = Annotated[float, Field(gt=0)]


class GdeltClient(Section):
    """WP1.4 DOC 2.0 client. Request spacing and the longest window stay in ``Gdelt``.

    Live API 2026-12-13: 429s are sticky (requests 7-100 s apart after a burst still got 429),
    so back-off is long. GDELT picks the bucket size from the span (<72 h: 15 min, <=1 week:
    hour, longer: day); ``chunk_hours`` keeps each request safely inside its band.

    ``recent_ttl_s``: GDELT's own Cache-Control max-age.
    ``settle_hours``: older windows are cached forever.
    ``min_keyword_chars``: GDELT rejects shorter single words.
    """
    base_url: str = 'https://api.gdeltproject.org/api/v2/doc/doc'
    user_agent: str = 'miner-intel/0.1'
    timeout_s: Seconds = 60.0
    max_attempts: Count = 4
    backoff_base_s: Seconds = 30.0
    backoff_max_s: Seconds = 240.0
    cache_dir: str = '~/.cache/miner-intel/gdelt'
    recent_ttl_s: Annotated[float, Field(ge=0)] = 900.0
    settle_hours: Count = 24
    min_keyword_chars: Count = 3
    max_terms: Count = 20
    max_query_chars: Count = 500
    chunk_hours: dict[str, Count] = {'day': 365 * 24, 'hour': 144, '15min': 48}

    @model_validator(mode='after')
    def _resolutions(self) -> GdeltClient:
        if set(self.chunk_hours) != {'day', 'hour', '15min'}:
            raise ValueError(f'chunk_hours keys must be day, hour, 15min: {sorted(self.chunk_hours)}')
        if self.chunk_hours['hour'] >= 168 or self.chunk_hours['15min'] >= 72:
            raise ValueError('chunk_hours too long for the resolution GDELT would return')
        if self.chunk_hours['day'] % 24:
            raise ValueError('chunk_hours.day must be whole days')
        return self


class PriceCfg(Section):
    """Price confirmation of a theme basket (spec §2.3 价格确认, WP5.2). Lengths are trading days.

    ``short_window``/``long_window`` feed ``ThemeMetric.rs_spy_5d``/``rs_spy_20d`` and ``ma_short``/
    ``ma_long`` feed ``pct_above_ma20``/``pct_above_ma50``: the metric names follow these defaults.

    Unadjusted-split guard: a member whose day-over-day close ratio (over the bars it would use)
    leaves [1/split_band, split_band] and lands within ``split_tolerance`` of a ``split_ratios``
    entry or its inverse, or matches a recorded ``stock_splits`` value, is excluded as
    ``suspect_split``. 3:2 and 4:3 are left out of ``split_ratios``: +50% / -33% earnings days sit
    on them (1.2% of 2922 tickers flagged on 2026-12-11 vs 0.14% without); a recorded
    stock_splits value still catches those splits.

    ``change_lag``: rs_change = RS_long(t0) - RS_long(change_lag bars earlier).
    ``volume_recent``: volume_ratio = mean(recent) / mean(baseline before it).
    ``min_coverage``: share of members an indicator needs.
    ``rs_basis``: basket return used for RS / excess.
    ``split_recorded_min``: ignore recorded |k - 1| <= this.
    """
    benchmark: Symbol = 'SPY'
    short_window: Count = 5
    long_window: Count = 20
    change_lag: Count = 5
    ma_short: Count = 20
    ma_long: Count = 50
    volume_recent: Count = 5
    volume_baseline: Count = 50
    min_coverage: Annotated[float, Field(gt=0, le=1)] = 0.5
    rs_basis: Literal['weighted', 'equal'] = 'weighted'
    basket_min_members: Count = 1
    basket_max_members: Count = 10
    split_ratios: tuple[Annotated[float, Field(gt=1)], ...] = (2.0, 3.0, 4.0, 5.0, 10.0)
    split_tolerance: Annotated[float, Field(gt=0, lt=0.2)] = 0.03
    split_band: Annotated[float, Field(gt=1)] = 1.4
    split_recorded_min: Annotated[float, Field(gt=0, lt=1)] = 0.2

    @model_validator(mode='after')
    def _ordered(self) -> PriceCfg:
        if self.short_window >= self.long_window:
            raise ValueError('short_window must be below long_window')
        if self.ma_short >= self.ma_long:
            raise ValueError('ma_short must be below ma_long')
        if self.basket_min_members > self.basket_max_members:
            raise ValueError('basket_min_members must not exceed basket_max_members')
        return self


Effort = Literal['low', 'medium', 'high', 'xhigh', 'max']
NonStreamingMaxTokens = Annotated[int, Field(ge=1, le=21_000)]


class LlmRuntime(Section):
    """How the LLM layer (WP0.2) calls models. Dict keys are exactly the purposes.

    ``timeout_s``: read timeout of one synchronous request per purpose (long outputs need minutes).
    Requests that cost money are never resent, so a timed-out one is booked as an estimate.

    ``max_tokens`` stays at or below ~21k: above it the SDK refuses a non-streaming request
    (expected time > 10 min). ``request_timeout_s`` is the SDK client default (batch calls); its
    retries apply to reads only. Synchronous judgments run on the single-writer enrich path, so a
    hung API call must not stall it for the SDK default (600 s). Cache pricing is a multiple of the
    model's input price: ``cache_write_multiplier`` for 5-minute-TTL writes,
    ``cache_read_multiplier`` per model for reads.

    ``batch_poll_minutes``: leave a batch alone this long after submit.
    ``batch_give_up_hours``: API expires batches at 24 h; past this mark failed.
    ``batch_results_give_up_hours``: after ended_at, unreadable results; API keeps 29 days.
    ``max_ann_attempts``: WP2.3: stop retrying an item after this many failures.
    ``ledger_tz``: day boundary of intel_llm_usage.date.
    """
    effort: dict[str, Effort] = {
        'annotate': 'low', 'breaking_confirm': 'medium', 'theme_name': 'medium',
        'theme_assign': 'medium', 'theme_judge': 'high', 'brief': 'medium', 'video_summary': 'medium',
    }
    max_tokens: dict[str, NonStreamingMaxTokens] = {
        'annotate': 2048, 'breaking_confirm': 4096, 'theme_name': 4096,
        'theme_assign': 8192, 'theme_judge': 8192, 'brief': 16000, 'video_summary': 16000,
    }
    batch_poll_minutes: Minutes = 5
    batch_give_up_hours: Count = 30
    batch_results_give_up_hours: Count = 72
    max_ann_attempts: Count = 3
    rate_limit_backoff_s: Annotated[float, Field(gt=0)] = 60.0
    request_timeout_s: Annotated[float, Field(gt=0)] = 60.0
    sdk_max_retries: Annotated[int, Field(ge=0, le=3)] = 1
    cache_write_multiplier: Annotated[float, Field(gt=0)] = 1.25
    cache_read_multiplier: dict[str, Annotated[float, Field(gt=0, le=1)]] = {
        'claude-haiku-5-5': 0.1, 'claude-sonnet-5-5': 0.05, 'claude-opus-5-5': 0.05,
    }
    ledger_tz: str = 'America/New_York'
    timeout_s: dict[str, Annotated[float, Field(gt=0, le=600)]] = {
        'annotate': 60.0, 'breaking_confirm': 60.0, 'theme_name': 180.0, 'theme_assign': 180.0,
        'theme_judge': 180.0, 'brief': 420.0, 'video_summary': 420.0,
    }

    @model_validator(mode='after')
    def _complete(self) -> LlmRuntime:
        for name in ('effort', 'max_tokens', 'timeout_s'):
            keys = set(getattr(self, name))
            if keys != set(PURPOSES):
                raise ValueError(f'llm_runtime.{name} keys {sorted(keys)} != purposes {sorted(PURPOSES)}')
        unknown = sorted(set(self.cache_read_multiplier) - KNOWN_MODELS)
        if unknown:
            raise ValueError(f'cache multipliers for unknown models: {unknown}')
        try:
            ZoneInfo(self.ledger_tz)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError(f'unknown ledger_tz {self.ledger_tz!r}') from exc
        return self


class Runtime(Section):
    """WP0.3: schedule cadences not in ``Cadence``, run expiry, health bookkeeping.

    ``gdelt_time_utc``: GDELT is a daily D-1 breadth feature (user decision 2026-12-13): one run a
    day, every day, at this time in UTC (not the Celery timezone, so DST does not move it).
    ``expires_fraction``: a scheduled run left in the queue expires after this share of its interval
    (P1: 150 s / 3 min). ``brief_retry_minutes``: re-runs of the brief after its time and of the close report
    after the last evening run; a sent one is a no-op, a failed or lost send is retried. ``pending_resend_after_checks``: a health alert claimed
    but unconfirmed for this many check intervals is resent (crash mid-send).
    ``linker_max_age_hours``: the enrich worker builds the ticker dictionary once and rebuilds it
    when older than this (the ticker universe changes daily at most). ``embed_mem_arena``: the
    onnxruntime CPU memory arena of the embedding session; off because the arm64 image (mpnet,
    32 x 500 Chinese chars) measured steady RSS 1617 MB vs 1766 MB on, with the same vectors.

    ``theme_metrics_minutes``: spec §3.3: hourly theme metrics.
    ``health_check_minutes``: P1 plan: health check every 10 min. ``health_mail_budget_s``: no new mail of one
    check after this long (the task is killed at 5 min); the next check sends the rest.
    ``daily_expires_minutes``: time-of-day runs (after close, briefs).
    ``chain_expires_minutes``: enrich/annotate enqueued after a round.
    ``error_chars``: stored error text per stage.
    """
    gdelt_time_utc: HHMM = '06:00'
    theme_metrics_minutes: Minutes = 60
    health_check_minutes: Minutes = 10
    health_mail_budget_s: Annotated[float, Field(gt=0, le=150)] = 120.0
    expires_fraction: Annotated[float, Field(gt=0, le=1)] = 0.8
    daily_expires_minutes: Minutes = 60
    brief_retry_minutes: tuple[Minutes, ...] = (30, 60)
    chain_expires_minutes: Minutes = 10
    error_chars: Count = 500
    pending_resend_after_checks: Count = 2
    linker_max_age_hours: Count = 24
    embed_mem_arena: bool = False



STAGE_TIME_LIMIT_MINUTES: dict[str, int] = {
    'x': 10, 'news': 15, 'youtube': 20, 'gdelt': 90,
    'enrich': 20, 'annotate': 30, 'assign_themes': 20, 'discover_themes': 30,
    'theme_metrics': 20, 'after_close': 30, 'grade_calls': 30,
    'premarket_brief': 15, 'close_report': 15, 'health': 5,
    'discord_posts': 10, 'video_summaries': 30, 'video_speech': 90,
}
DEFAULT_STAGE_TIME_LIMIT_MINUTES = 15
SOFT_TIME_LIMIT_MARGIN_S = 60

class TickerCfg(Section):
    """WP2.2 ticker linker: dictionary building and matching rules (decisions in the WP2.2 plan).

    A text whose share of all-caps words (symbols excluded) is above ``shout_upper_ratio`` is
    shouting: bare symbols are then ignored. Texts with fewer than ``shout_min_words`` words are
    never shouting.

    ``min_universe``: fewer symbols = wrong source: link nothing, fail the round.
    ``max_batches``: per round.
    ``max_text_chars``: longer texts (transcripts) are scanned up to this length.
    ``bare_symbol_min_len``: shorter symbols need a cashtag.
    ``acronym_max_len``: all-caps aliases up to this many letters match exactly.
    ``zh_cue_window``: chars around a guarded Chinese name searched for a stock cue.
    ``truncated_name_len``: the ticker collection cuts names at this length.
    """
    universe_collection: str = 'ticker'
    min_universe: Count = 500
    batch_size: Count = 500
    max_batches: Count = 20
    max_text_chars: Count = 200_000
    min_alias_len: Count = 3
    bare_symbol_min_len: Count = 3
    shout_upper_ratio: Annotated[float, Field(gt=0, le=1)] = 0.6
    shout_min_words: Count = 4
    acronym_max_len: Count = 4
    zh_cue_window: Count = 6
    truncated_name_len: Count = 31
    legal_suffixes: tuple[str, ...] = (
        'inc', 'incorporated', 'corp', 'corporation', 'co', 'company', 'companies', 'ltd',
        'limited', 'plc', 'llc', 'lp', 'l.p', 'n.v', 'nv', 's.a', 'sa', 'ag', 'se', 'holdings',
        'holding', 'group', 'reit', 'new', 'common', 'stock', 'class', 'a', 'b', 'c', 'and', 'of',
        '&', 'the')
    descriptors: tuple[str, ...] = (
        'technologies', 'technology', 'pharmaceuticals', 'pharmaceutical', 'therapeutics',
        'biosciences', 'bioscience', 'biotherapeutics', 'biopharma', 'pharma', 'sciences',
        'systems', 'solutions', 'software', 'semiconductor', 'semiconductors', 'networks',
        'entertainment', 'communications', 'industries', 'enterprises', 'enterprise', 'brands',
        'international', 'worldwide', 'global', 'automotive', 'laboratories', 'labs',
        'interactive', 'platforms', 'media', 'motor', 'motors', 'robotics', 'transportation',
        'markets', 'computing', 'quantum')


class EmbedCfg(Section):
    """Local embedding model and Qdrant (WP2.1). Model, prefix and threshold come from the spike:
    docs/superpowers/specs/2026-12-13-intel-embedding-spike.md. Changing ``model``/``dim`` needs
    ``python -m intel.store.rebuild_vectors``.

    ``max_tokens`` is set on the tokenizer after load (fastembed loads it at 512); 128 = mpnet's
    training length, so a news item is embedded as its title + lead. ``same_story_threshold``:
    cosine at/above which two items are one story; a spike placeholder that WP3.1 calibrates.

    ``text_prefix``: prepended to every text (e5 models need 'query: ').
    ``max_chars``: coarse pre-cut before tokenising.
    ``threads``: onnxruntime intra-op threads; 0 = its default.
    ``max_per_round``: items per embed_pending call (and rebuild page).
    ``centroid_days``: rebuild: story window for centroid and seed.
    ``rebuild_lease_hours``: a rebuild lease not renewed for this long is stale.
    ``item_retention_days``: older item points leave Qdrant (Mongo keeps the items).
    ``max_vector_losses``: an item whose vector is gone more often than this gets no story.
    """
    model: str = 'sentence-transformers/paraphrase-multilingual-mpnet-base-v2'
    dim: Count = 768
    text_prefix: str = ''
    batch_size: Count = 32
    max_chars: Count = 1000
    max_tokens: Annotated[int, Field(ge=1, le=512)] = 128
    cache_dir: str = '~/.cache/miner-intel-models'
    threads: Annotated[int, Field(ge=0)] = 0
    qdrant_url: str = 'http://qdrant:6333'
    qdrant_timeout_s: Count = 30
    same_story_threshold: Annotated[float, Field(gt=0, le=1)] = 0.62
    max_per_round: Count = 300
    centroid_days: Count = 14
    rebuild_lease_hours: Count = 12
    item_retention_days: Count = 60
    max_vector_losses: Count = 3


class AnnotateCfg(Section):
    """WP2.3 LLM annotator; decisions in docs/superpowers/plans/2026-12-13-intel-wp2.3.md. Batch size
    is ``llm.batch_size``, the retry cap ``llm_runtime.max_ann_attempts``.

    Spend is booked when a batch is collected, so the daily USD cap cannot stop submits made before
    then: no new batch while ``max_in_flight_items`` items are in flight (3 batches of 100). That is normal while a
    backlog drains; it is noted once the oldest batch has run for ``slow_batch_hours``.

    ``max_text_chars``: item text cut for the request (transcripts reach 2 M chars).
    ``max_age_days``: older items are not queued (nor counted in the backlog).
    ``batches_per_round``: spec: 100 items per run; the enrich chain re-triggers.
    ``error_chars``: stored ann_error / RoundResult entry, at most.
    """
    max_text_chars: Count = 6000
    max_age_days: Count = 14
    batches_per_round: Count = 1
    error_chars: Count = 300
    max_in_flight_items: Count = 300
    slow_batch_hours: Count = 6


class StoryClusterCfg(Section):
    """Story clustering (WP3.1, plan docs/superpowers/plans/2026-12-13-intel-wp3.1.md). The join
    threshold is ``embed.same_story_threshold`` (item-to-item cosine, calibrated by the WP2.1 spike);
    the window and the longest story span are ``story.window_hours``. ``centroid_min`` is the
    anti-chaining guard: cosine of the item to the candidate story's normalised centroid.

    ``max_per_round``: items per cluster_pending call (embed's round size).
    ``search_limit``: nearest clustered items read per item.
    """
    max_per_round: Count = 300
    search_limit: Count = 20
    centroid_min: Annotated[float, Field(gt=0, le=1)] = 0.55


class EmailCfg(Section):
    """Email delivery: breaking alerts, pre-market brief, close report (WP7.1, plan
    docs/superpowers/plans/2026-12-13-intel-wp7.1.md). The pre-market brief goes out at ``cadence.brief_time``.
    The close report follows the evening's after-close rounds: it goes out once the day is scored, or at
    ``after_close.last_run_time`` with what there is. A brief is sent only on a weekday (ET) from its first
    possible time to its last ``runtime.brief_retry_minutes`` retry plus ``send_window_margin_minutes``: a run
    beat replays after a restart, or a manual run, outside it sends and claims nothing.

    ``video_lookback_hours``: a video's zh summary can arrive long after publication, so a brief
    lists videos summarized in its window; one with an annotation only must be published at most this long before it.

    ``tz``: brief windows and the once-per-day key (ET date).
    ``max_breaking``: breaking stories listed in a brief.
    ``min_story_authors``: top stories need at least this many distinct authors.
    ``max_themes``: per theme list (themes, rising, fading).
    ``max_reasons``: reason terms shown per theme.
    ``items_per_story``: top items (with links) under a story.
    ``items_scan``: earliest members read per story to pick them from.
    ``text_chars``: item text / video summary / reason text.
    ``narrative_chars``: LLM narrative, cut after the response.
    ``prompt_chars``: brief facts sent to the LLM.
    ``max_html_bytes``: Gmail clips > ~102 KB.
    ``pending_resend_minutes``: a claim pending this long was lost in a crash: resend.
    """
    tz: str = 'America/New_York'
    max_breaking: Count = 10
    max_top_stories: Count = 10
    min_story_authors: Count = 2
    max_videos: Count = 5
    video_lookback_hours: Count = 48
    max_themes: Count = 10
    max_calls: Count = 10
    max_reasons: Count = 5
    items_per_story: Count = 3
    items_scan: Count = 50
    title_chars: Count = 120
    text_chars: Count = 280
    narrative_chars: Count = 600
    subject_chars: Count = 120
    prompt_chars: Count = 8000
    max_html_bytes: Annotated[int, Field(ge=10_000, le=102_000)] = 95_000
    pending_resend_minutes: Minutes = 20
    send_window_margin_minutes: Minutes = 60

    @model_validator(mode='after')
    def _known_tz(self) -> EmailCfg:
        try:
            ZoneInfo(self.tz)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError(f'unknown email.tz {self.tz!r}') from exc
        return self


class DiscordCfg(Section):
    """WP7.2 Discord posts and slash commands.

    ``lookback_hours``: things older than this are never posted (switching Discord on, a long outage).
    ``videos_scan``: newest videos looked at per round; more than that in one lookback are not posted.
    ``max_messages``: a command answer is cut after this many Discord messages.
    ``search_days``: how far back /search and /ticker read.
    ``search_max_words``, ``search_timeout_s``: a /search with more words is refused, a slower one is stopped.
    """
    post_minutes: Minutes = 5
    lookback_hours: Count = 24
    max_posts_per_round: Count = 20
    videos_scan: Count = 200
    max_messages: Count = 5
    search_days: Count = 7
    search_max_words: Count = 8
    search_timeout_s: Count = 10
    list_limit: Count = 10
    heartbeat_minutes: Minutes = 5


class BreakingCfg(Section):
    """WP3.2 breaking detection (plan docs/superpowers/plans/2026-12-13-intel-wp3.2.md). Owns every breaking
    threshold: ``window_minutes``/``min_authors`` supersede ``story.breaking_*`` (same defaults).

    A story's judging episode ends ``rejudge_after_minutes`` after its last judgement; the next burst starts a
    new one with ``max_judgments_per_story`` fresh requests. Within an episode whose requests are spent, a burst
    of at least ``much_larger_burst_factor`` times the last judged peak (and ``min_authors``) still alerts,
    unconfirmed, under the unconfirmed rules.

    Newness is a recent burst, not the story's age (FOMC/CPI: chatter founds the story hours before
    the news): independent authors published within the last ``window_minutes`` +
    ``burst_lag_minutes`` (fetch delay). ``round_budget_s``: wall-clock budget for judging in one
    round (the enrich chain is single-writer; an LLM call can take up to
    ``llm_runtime.timeout_s['breaking_confirm']``); past it, candidates wait a round. The
    ``unconfirmed_fallback`` alerts only a stronger burst (``unconfirmed_min_authors`` independent
    authors, or ``unconfirmed_min_families`` source families: X, news, YouTube) and at most
    ``unconfirmed_max_per_hour`` alerts an hour; the rest wait for the LLM.

    ``window_minutes``: rule: >= min_authors independent authors within this.
    ``flash_max_age_minutes``: a flash item counts while at most this old (RSS lag).
    ``rejudge_after_minutes``: a rejected story with a new burst this much later is asked again.
    ``annotation_prefilter``: all items annotated, none a breaking_candidate -> reject.
    ``max_confirms_per_round``: LLM calls per round; the rest wait a round.
    ``rejudge_author_step``: a rejected story is asked again once its peak grows this much.
    ``max_judgments_per_story``: LLM requests per judging episode of a story, at most.
    ``hold_minutes``: transient LLM failure: retry this long, then fall back.
    ``unconfirmed_fallback``: authors-rule hits alert unconfirmed when the LLM cannot judge.
    ``dedup_hours``: alerted stories shown to the LLM for rehash detection.
    ``reason_max_chars``: Story.breaking_reason / payload reason_zh.
    ``update_hours``: follow an alerted story this long for updates.
    ``send_retry_minutes``: failed/pending alerts are retried this long after the claim.
    """
    window_minutes: Count = 15
    min_authors: Count = 3
    burst_lag_minutes: Annotated[int, Field(ge=0)] = 10
    flash_max_age_minutes: Count = 60
    rejudge_after_minutes: Count = 120
    annotation_prefilter: bool = True
    max_confirms_per_round: Count = 5
    round_budget_s: Annotated[float, Field(gt=0)] = 90.0
    rejudge_author_step: Count = 3
    max_judgments_per_story: Count = 3
    hold_minutes: Count = 6
    unconfirmed_fallback: bool = True
    unconfirmed_min_authors: Count = 5
    unconfirmed_min_families: Count = 2
    unconfirmed_max_per_hour: Count = 3
    dedup_hours: Count = 24
    dedup_max_alerts: Count = 20
    prompt_max_items: Count = 8
    prompt_item_chars: Count = 400
    title_max_chars: Count = 60
    reason_max_chars: Count = 200
    payload_max_items: Count = 5
    update_author_milestones: tuple[Count, ...] = (6, 12, 24)
    max_updates_per_alert: Count = 5
    update_hours: Count = 24
    send_retry_minutes: Count = 30
    error_chars: Count = 300
    much_larger_burst_factor: Annotated[float, Field(gt=1)] = 2.0

    @model_validator(mode='after')
    def _milestones(self) -> BreakingCfg:
        ms = self.update_author_milestones
        if list(ms) != sorted(set(ms)):
            raise ValueError('update_author_milestones must be strictly ascending')
        return self


Cosine = Annotated[float, Field(gt=0, le=1)]


class ThemeAssignCfg(Section):
    """Theme assignment (WP4.1) and maintenance (WP4.3); plan docs/superpowers/plans/2026-12-13-intel-wp4.1-4.3.md.
    Reused from other sections: ``theme.dormant_after_hours``, ``theme.basket_window_days``,
    ``theme.basket_max_weight``, ``price.basket_min_members``/``basket_max_members``, ``embed.centroid_days``.

    Thresholds are story-vector-to-theme-centroid cosines, calibrated on the WP8.1 corpus with the real model
    (GLP-1 stories 0.53-0.78 to the GLP-1 seed, 0.57-0.79 to the other GLP-1 stories' mean; noise stories at most
    0.50 / 0.53). Placeholders: recalibrate in the first two weeks (spec §9.3).

    ``pending_share``: share of ``max_per_round`` kept for never-assigned stories (touched ones get
    the rest; unused slots of either side go to the other), so re-touched stories cannot starve new
    ones. One theme_assign call (Opus): <= 6 stories x 2 items x 200 chars + <= 18 theme lines of
    160 chars ~ 4-5k input tokens + ~1-1.5k output (verdicts + thinking) ~ $0.02-0.04; the
    $0.7/day cap allows 20+ calls. ``judge_max_defers``: a band story waits for the judge budget at
    most this many rounds, then keeps its themes (or stays in the pool) as if the LLM were down;
    stories deferred in a round sit out the next round's window. ``seed_weight``: centroid =
    normalise(seed_weight x seed + sum of window story vectors), so one borderline story moves the
    centroid a small step (spec §9.3); 0 = plain story mean. ``merge_threshold``: two live themes'
    centroids at/above it merge. Effectively OFF until merges are LLM-confirmed: the WP4.1 review
    measured real duplicates at 0.66-0.86 and distinct siblings at 0.58-0.73, so no safe vector-only
    threshold exists; 0.9 only catches near-identical themes. ``dormancy_fetch_hours``: dormancy
    pauses while the newest item was fetched longer ago than this (a collection outage must not
    make themes dormant and then look like comebacks).

    ``max_per_round``: stories handled per assignment round.
    ``touched_scan_limit``: newly clustered items read per round to find touched stories.
    ``search_limit``: nearest themes read per story.
    ``assign_threshold``: at/above: primary theme without the LLM.
    ``secondary_threshold``: other themes at/above: secondary.
    ``ambiguous_low``: [ambiguous_low, assign_threshold): ask the LLM judge.
    ``keep_margin``: current primary kept within this of the best.
    ``judge_max_stories``: band stories per theme_assign call.
    ``judge_calls_per_round``: the rest of the band waits a round.
    ``judge_max_themes``: candidate themes shown per story.
    ``judge_items_per_story``: item texts shown per story.
    ``judge_item_chars``: each cut to this length.
    ``judge_theme_chars``: theme description cut to this length.
    ``judge_memory_size``: last verdicts remembered (same candidates -> no new call).
    ``story_max_items``: newest items averaged into a story vector.
    ``centroid_max_stories``: most recent stories read for a theme centroid.
    ``split_drift``: cosine(centroid, seed) below: split_candidate.
    ``basket_min_stories``: a symbol joins a basket with at least this many story votes.
    ``basket_seed_min_stories``: an existing basket stays until this many window stories exist.
    ``round_budget_s``: wall clock per assignment round.
    ``maintain_budget_s``: theme refreshes per maintenance round.
    """
    max_per_round: Count = 500
    touched_scan_limit: Count = 5000
    pending_share: Annotated[float, Field(gt=0, le=1)] = 0.5
    search_limit: Count = 5
    assign_threshold: Cosine = 0.58
    secondary_threshold: Cosine = 0.58
    max_secondary: Annotated[int, Field(ge=0)] = 2
    ambiguous_low: Cosine = 0.48
    keep_margin: Annotated[float, Field(ge=0, lt=1)] = 0.02
    judge_max_stories: Count = 6
    judge_calls_per_round: Annotated[int, Field(ge=0)] = 1
    judge_max_themes: Count = 3
    judge_items_per_story: Count = 2
    judge_item_chars: Count = 200
    judge_theme_chars: Count = 160
    judge_memory_size: Count = 2000
    judge_max_defers: Count = 3
    story_max_items: Count = 200
    centroid_max_stories: Count = 300
    seed_weight: Annotated[float, Field(ge=0)] = 3.0
    merge_threshold: Cosine = 0.9
    merge_search_limit: Count = 5
    split_drift: Cosine = 0.7
    basket_min_stories: Count = 2
    basket_seed_min_stories: Count = 5
    dormancy_fetch_hours: Count = 6
    round_budget_s: Annotated[float, Field(gt=0)] = 120.0
    maintain_budget_s: Annotated[float, Field(gt=0)] = 120.0

    @model_validator(mode='after')
    def _ordered(self) -> ThemeAssignCfg:
        if self.ambiguous_low >= self.assign_threshold:
            raise ValueError('ambiguous_low must be below assign_threshold')
        if self.secondary_threshold < self.ambiguous_low:
            raise ValueError('secondary_threshold must not be below ambiguous_low')
        return self


Share = Annotated[float, Field(gt=0, le=1)]


class ThemeDiscoverCfg(Section):
    """Theme discovery and naming (WP4.2, plan docs/superpowers/plans/2026-12-13-intel-wp4.2.md).
    The window and the gates (events, authors, source kinds) are ``ThemeCfg``; the basket cap is
    ``theme.basket_max_weight`` and its member bounds ``price.basket_min_members/max_members``.
    HDBSCAN and cohesion values were calibrated on the WP8.1 corpus with the production model.

    ``min_cluster_size``: HDBSCAN.
    ``min_samples``: HDBSCAN core distance: k-th neighbour, the point included.
    ``min_cohesion``: mean cosine of member stories to the cluster centroid.
    ``max_pool``: most recent unassigned stories clustered (dense n x n).
    ``max_named_per_round``: LLM theme_name calls per round, at most.
    ``reject_overlap``: share of recently rejected (or failed) stories that skips a cluster.
    ``reject_ttl_hours``: a not-market-relevant verdict is trusted this long.
    ``fail_ttl_hours``: a cluster the LLM could not name waits this long.
    ``nearest_themes``: existing themes shown to the LLM for the duplicate check.
    ``keyword_min_stories``: a keyword is used by at least this many member stories.
    ``keyword_item_chars``: item text read for keywords (transcripts are long).
    ``representatives``: member stories shown with their best item in full.
    ``prompt_stories``: member stories shown in the prompt, one line each beyond those.
    ``basket_min_stories``: stories that must mention a symbol for the first basket.
    ``vector_batch``: item vectors read from Qdrant per request.
    ``story_items``: newest items per story read (vector, keywords, prompt).
    ``round_budget_s``: naming calls stop past this wall clock.
    """
    min_cluster_size: Annotated[int, Field(ge=2)] = 5
    min_samples: Count = 3
    min_cohesion: Share = 0.65
    max_pool: Count = 3000
    max_named_per_round: Count = 5
    reject_overlap: Share = 0.5
    reject_ttl_hours: Count = 24
    fail_ttl_hours: Count = 6
    nearest_themes: Count = 5
    keywords: Count = 10
    keyword_min_stories: Count = 2
    keyword_item_chars: Count = 2000
    representatives: Count = 5
    prompt_stories: Count = 20
    item_chars: Count = 600
    line_chars: Count = 160
    basket_min_stories: Count = 1
    name_max_chars: dict[str, Count] = {'zh': 40, 'en': 80}
    description_max_chars: Count = 500
    vector_batch: Count = 512
    story_items: Count = 50
    extra_stopwords: list[str] = []
    round_budget_s: Annotated[float, Field(gt=0)] = 120.0

    @model_validator(mode='after')
    def _names(self) -> ThemeDiscoverCfg:
        if set(self.name_max_chars) != {'zh', 'en'}:
            raise ValueError(f'name_max_chars keys must be zh, en: {sorted(self.name_max_chars)}')
        return self


NonNegative = Annotated[float, Field(ge=0)]
Positive = Annotated[float, Field(gt=0)]
Unit = Annotated[float, Field(ge=0, le=1)]
Hours = Annotated[int, Field(ge=1)]


class AttentionCfg(Section):
    """WP5.1 theme attention metrics (spec §2.3 关注趋势/扩散度/情绪与分歧). Every value is hand-set and
    uncalibrated: the WP6.2 replay and 8-12 weeks of graded calls recalibrate them (spec §6).

    ``secondary_weight``: an item of a story whose secondary theme this is counts this much (primary 1).
    ``big_account_followers``: X authors with at least this many followers are mainstream voices.
    ``short_half_life_hours``/``long_half_life_hours``: EWMA half-lives of hourly weighted mentions.
    ``min_long_ewma``: below this long EWMA there is no base and ``attn_ratio`` is None.
    ``accel_lag_hours``: ``attn_accel`` = ratio now minus ratio this many hours earlier.
    ``baseline_days``: ``attn_z30`` compares the last 24 h with this many preceding 24 h sums.
    ``min_baseline_days``: fewer baseline days with the theme alive gives ``attn_z30`` None.
    ``z_std_floor``: a baseline spread below this is raised to it (a silent baseline still gives a z).
    ``new_author_days``: an author is new when the theme saw nothing from them this many days before.
    ``min_directional_weight``: sentiment needs this much bullish plus bearish vote weight.
    ``refresh_hours``: the newest hourly rows recomputed every round (late annotations, assignments).
    Every hour of the known trend window without a row is computed (new theme, outage, a round cut short).
    ``hourly_keep_days``: hourly rows older than this are deleted by the hourly round; it must exceed two trend
    windows (a rebuild of the window reads one more window behind its oldest hour).
    ``min_history_days``: trend fields are None until collection covers this many days of the trend
    window (cold start: earlier hours are unknown, not zero).
    ``reactivated_days``: a theme reactivated this recently counts as reactivated.
    ``gdelt_*``: a GDELT day is valid when its monitored-article ``norm`` is at least
    ``gdelt_min_norm_ratio`` times the median norm of the days of its kind (weekday or weekend) among the
    ``gdelt_baseline_days`` before it (with at least ``gdelt_min_baseline_days`` days in all); the ``intel_state``
    row keeps ``gdelt_keep_days`` days; each run fills the last ``gdelt_catch_up_days`` days a theme misses (a
    rate-limited run's days are caught up). A theme whose query fails run after run is noted in the first
    ``gdelt_failed_runs_noted`` runs only; it is still asked every day.
    """
    secondary_weight: Unit = 0.5
    big_account_followers: Annotated[int, Field(ge=0)] = 100_000
    short_half_life_hours: Positive = 24.0
    long_half_life_hours: Positive = 168.0
    min_long_ewma: Positive = 0.05
    accel_lag_hours: Hours = 24
    baseline_days: Count = 30
    min_baseline_days: Count = 7
    z_std_floor: Positive = 1.0
    new_author_days: Count = 30
    min_directional_weight: Positive = 1.0
    refresh_hours: Hours = 3
    min_history_days: Annotated[int, Field(ge=0)] = 7
    reactivated_days: Count = 7
    gdelt_baseline_days: Count = 90
    gdelt_min_norm_ratio: Positive = 0.5
    gdelt_min_baseline_days: Count = 30
    gdelt_keep_days: Count = 7
    gdelt_catch_up_days: Count = 3
    gdelt_failed_runs_noted: Count = 3
    hourly_keep_days: Count = 63

    @model_validator(mode='after')
    def _half_lives_ordered(self) -> AttentionCfg:
        if self.short_half_life_hours >= self.long_half_life_hours:
            raise ValueError('short_half_life_hours must be below long_half_life_hours')
        if self.min_history_days > self.baseline_days:
            raise ValueError('min_history_days must not exceed baseline_days')
        if self.gdelt_catch_up_days > self.gdelt_keep_days:
            raise ValueError('gdelt_catch_up_days must not exceed gdelt_keep_days')
        if self.hourly_keep_days <= 2 * (self.baseline_days + 1):
            raise ValueError('hourly_keep_days must exceed two trend windows (2 x (baseline_days + 1))')
        return self


class LifecycleCfg(Section):
    """WP5.3 stage rules, evaluated after the close in this order (first match wins; a missing input never
    matches): dormant (theme status) → fading → crowded → emerging → mainstream → the previous stage
    (nascent when none or dormant). Hand-set and uncalibrated (spec §6).

    ``fading_min_peak_mentions``: the highest daily ``mentions_w`` of the last ``peak_lookback_days`` daily
    rows must reach this (a high level was reached) before a fall counts as fading.
    ``fading_max_ratio`` / ``fading_max_peak_share``: fading when ``attn_ratio`` is at most the first, or
    today's ``mentions_w`` is at most this share of the recent peak.
    ``crowded_min_age_days``: a younger theme is never crowded.
    ``crowded_min_extreme``: one-sided bullishness (``sentiment_extreme``) that makes a mainstream theme crowded.
    ``market_tz``: the exchange's zone; the trade date and the after-close time are read in it.
    """
    fading_min_peak_mentions: Positive = 20.0
    fading_max_ratio: Positive = 0.8
    fading_max_peak_share: Unit = 0.5
    peak_lookback_days: Count = 14
    crowded_min_age_days: Count = 14
    crowded_min_extreme: Unit = 0.5
    emerging_min_ratio: Positive = 1.5
    emerging_min_authors: Count = 6
    emerging_min_diffusion: Unit = 0.3
    mainstream_min_diffusion: Unit = 0.5
    mainstream_min_authors: Count = 10
    market_tz: str = 'America/New_York'

    @model_validator(mode='after')
    def _known_zone(self) -> LifecycleCfg:
        try:
            ZoneInfo(self.market_tz)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError(f'unknown market_tz {self.market_tz!r}') from exc
        return self


RISE_TERMS = ('attn_ratio', 'attn_accel', 'diffusion_gain', 'new_authors', 'disagreement', 'rs_turn',
              'novelty')
FADE_TERMS = ('decel_from_high', 'saturation', 'bullish_crowding', 'rs_weakening', 'old_high')


def _weights_over(terms: tuple[str, ...]):
    def check(weights: dict[str, float]) -> dict[str, float]:
        if set(weights) != set(terms):
            raise ValueError(f'weights must name exactly {sorted(terms)}, got {sorted(weights)}')
        if any(w < 0 for w in weights.values()):
            raise ValueError('weights must not be negative')
        if abs(sum(weights.values()) - 1.0) > 1e-9:
            raise ValueError(f'weights must sum to 1, got {sum(weights.values())}')
        return weights
    return AfterValidator(check)


class ScoreCfg(Section):
    """WP5.3 rise and fade scores: weighted sums of terms clipped to [0, 1] (spec §2.3), so each score
    is in [0, 1]. Weights and normalization points are hand-set and uncalibrated (spec §6).

    ``ratio_full``: ``attn_ratio`` at which acceleration is full (1 = none).
    ``accel_full``: ``attn_accel`` at which the acceleration-trend term is full.
    ``high_level_mentions``: daily ``mentions_w`` counted as a high level (low base = far below it).
    ``diffusion_lag_days``: diffusion gain is measured against the daily row this many rows earlier.
    ``diffusion_gain_full`` / ``new_author_share_full`` / ``rs_change_full``: full-term points.
    ``rs_overextended_from`` / ``rs_overextended_full``: 20-day RS where the RS-turn term starts to shrink
    and where it is gone (overextended).
    ``novelty_days``: themes older than this are no longer new.
    ``extreme_from``: ``sentiment_extreme`` below this is not crowding.
    ``decel_full_ratio`` / ``decel_full_peak_share``: deceleration is full at this ``attn_ratio`` or at this
    share of the recent peak.
    ``old_days``: age at which a theme is fully old.
    ``list_min_score``: the brief's rise/fade lists show themes scoring at least this.
    """
    rise_weights: Annotated[dict[str, float], _weights_over(RISE_TERMS)] = {
        'attn_ratio': 0.25, 'attn_accel': 0.1, 'diffusion_gain': 0.15, 'new_authors': 0.1,
        'disagreement': 0.1, 'rs_turn': 0.2, 'novelty': 0.1}
    fade_weights: Annotated[dict[str, float], _weights_over(FADE_TERMS)] = {
        'decel_from_high': 0.3, 'saturation': 0.2, 'bullish_crowding': 0.2, 'rs_weakening': 0.2,
        'old_high': 0.1}
    ratio_full: Annotated[float, Field(gt=1)] = 3.0
    accel_full: Positive = 1.0
    high_level_mentions: Positive = 100.0
    diffusion_lag_days: Count = 3
    diffusion_gain_full: Positive = 0.3
    new_author_share_full: Positive = 0.5
    rs_change_full: Positive = 0.05
    rs_overextended_from: NonNegative = 0.1
    rs_overextended_full: Positive = 0.25
    novelty_days: Count = 30
    extreme_from: Annotated[float, Field(ge=0, lt=1)] = 0.3
    decel_full_ratio: Annotated[float, Field(ge=0, lt=1)] = 0.5
    decel_full_peak_share: Annotated[float, Field(ge=0, lt=1)] = 0.3
    old_days: Count = 60
    max_reasons: Count = 3
    min_reason_contribution: NonNegative = 0.02
    list_min_score: Unit = 0.3

    @model_validator(mode='after')
    def _overextension_ordered(self) -> ScoreCfg:
        if self.rs_overextended_from >= self.rs_overextended_full:
            raise ValueError('rs_overextended_from must be below rs_overextended_full')
        return self


StageName = Literal['nascent', 'emerging', 'mainstream', 'crowded', 'fading', 'dormant']


class CallCfg(Section):
    """WP5.4 calls and WP6.1 grading. Thresholds are hand-set and uncalibrated (spec §6: refit after
    8-12 weeks of graded calls).

    A call is written when the direction's score reaches ``rise_min_score``/``fade_min_score``, or when the
    stage changed into one of ``rise_stages``/``fade_stages`` that day.
    Calls are graded 5 and 20 sessions after the call date (the ``Call`` contract's two grade fields).
    ``grade_grace_sessions``: sessions after a horizon's end before a partially covered grade is stored.
    ``max_grade_age_days``: calls older than this (calendar days) are no longer graded.
    ``stage_call_cooldown_sessions``: a call triggered only by a stage change is not written when the theme has a
    same-direction call on any of this many benchmark sessions before the trade date (0: no cooldown), or on a later
    date when the date is scored late; a theme oscillating across a stage threshold is called once, not on every
    re-entry. Score calls are never cooled.
    """
    rise_min_score: Unit = 0.5
    fade_min_score: Unit = 0.5
    rise_stages: tuple[StageName, ...] = (ThemeStage.EMERGING.value,)
    fade_stages: tuple[StageName, ...] = (ThemeStage.CROWDED.value, ThemeStage.FADING.value)
    grade_grace_sessions: Annotated[int, Field(ge=0)] = 2
    max_grade_age_days: Count = 60
    stage_call_cooldown_sessions: Annotated[int, Field(ge=0)] = 5


class AfterCloseCfg(Section):
    """When the after-close round (and call grading) run and when a trade date counts as ready. The day's
    bars come from the MinerService US daily chain, which starts at 17:00 ET and writes the benchmark and
    basket members over the evening (ended near 20:30 ET), so the round reruns until the date is scored.
    Times are ET on weekdays; the values are hand-set.

    ``retry_minutes``/``last_run_time``: runs every ``retry_minutes`` from ``cadence.after_close_time`` up to
    ``last_run_time``; a run whose dates are all scored does nothing. A trade date without a benchmark bar is
    a holiday only from ``last_run_time`` on (or once a later session exists).
    ``min_bar_coverage``: a trade date is ready when the benchmark has its bar and at least this share of
    the live baskets' symbols have a bar dated that day.
    ``final_time``: from this time on an un-ready date is scored with the bars that exist (with a note).
    ``catch_up_sessions``: trading sessions looked back for dates not scored yet (a missed evening, or a late
    benchmark bar, is filled by the next run); with nothing scored yet only the newest session is scored.
    """
    retry_minutes: Minutes = 30
    last_run_time: HHMM = '22:15'
    min_bar_coverage: Unit = 0.95
    final_time: HHMM = '21:45'
    catch_up_sessions: Count = 5


class ReplayCfg(Section):
    """WP6.2 GDELT historical replay (spec §6 历史回放): research settings, never read by the live pipeline.

    ``gdelt_window_days``: longest GDELT request window; the replay's client cap (``gdelt.max_timespan_days``,
    ``gdelt_client.chunk_hours['day']``) is raised to it for the replay only.
    ``max_keywords``: OR terms per replay query at most (lighter GDELT queries).
    ``client_attempts``: tries per replay request; a rate limit then pauses the whole fetch for the next of
    ``cool_off_minutes`` (the last repeats; a success starts over).
    ``max_rate_limits_in_a_row``: the fetch gives up after this many refusals without a success.
    ``node_rest_minutes``: how long the machine that was rate limited rests, growing with each refusal.
    ``share_scale``: GDELT daily share times this is the replay's ``mentions_w`` (articles per 100k monitored).
    ``horizons``: forward sessions graded (the live ``Call`` grades 5 and 20).
    ``block_horizons``: intervals treat calls in blocks of whole weeks spanning at least this many horizons as one
    observation (forward windows overlap across neighbouring blocks only).
    ``confidence``: two-sided level of the intervals.
    ``streak_gap_sessions``: a call counts as a new signal only after this many sessions without a call of the
    same theme and direction (the live rules call every day the score stays high).
    ``sweep_*``: the threshold grids of the GDELT-adapted rules; ``min_suggest_calls``: fewest selection-window
    calls a grid point needs before it can be suggested; ``min_suggest_blocks``: fewest blocks (independent
    stretches of time) those calls must fall in; ``suggest_horizon``: the horizon whose lift ranks them.
    ``min_ratio_days``: a theme whose ``attn_ratio`` is known on a smaller share of the fit days is named quiet.
    """
    gdelt_window_days: Count = 365
    max_keywords: Count = 3
    client_attempts: Count = 1
    cool_off_minutes: tuple[Positive, ...] = (15.0, 30.0, 60.0)
    max_rate_limits_in_a_row: Count = 8
    node_rest_minutes: tuple[Positive, ...] = (60.0, 120.0, 240.0)
    share_scale: Positive = 100_000.0
    horizons: tuple[Count, ...] = (5, 20)
    block_horizons: Count = 2
    confidence: Annotated[float, Field(gt=0, lt=1)] = 0.95
    sweep_emerging_min_ratio: tuple[Positive, ...] = (1.2, 1.5, 2.0, 2.5, 3.0)
    sweep_rise_min_score: tuple[Unit, ...] = (0.3, 0.4, 0.5, 0.6, 0.7, 0.8)
    sweep_fading_max_ratio: tuple[Positive, ...] = (0.6, 0.7, 0.8, 0.9)
    sweep_fade_min_score: tuple[Unit, ...] = (0.3, 0.4, 0.5, 0.6, 0.7, 0.8)
    min_suggest_calls: Count = 30
    min_suggest_blocks: Count = 6
    min_ratio_days: Annotated[float, Field(gt=0, le=1)] = 0.5
    streak_gap_sessions: Count = 5
    suggest_horizon: Count = 20

    @model_validator(mode='after')
    def _suggest_horizon_graded(self) -> ReplayCfg:
        if self.suggest_horizon not in self.horizons:
            raise ValueError('suggest_horizon must be one of horizons')
        return self


class IntelSettings(Section):
    cadence: Cadence = Cadence()
    gdelt: Gdelt = Gdelt()
    llm: Llm = Llm()
    story: StoryCfg = StoryCfg()
    theme: ThemeCfg = ThemeCfg()
    health: Health = Health()
    news: NewsCfg = NewsCfg()
    youtube: YoutubeCfg = YoutubeCfg()
    videos: VideosCfg = VideosCfg()
    x: XCfg = XCfg()
    gdelt_client: GdeltClient = GdeltClient()
    price: PriceCfg = PriceCfg()
    llm_runtime: LlmRuntime = LlmRuntime()
    runtime: Runtime = Runtime()
    tickers: TickerCfg = TickerCfg()
    embed: EmbedCfg = EmbedCfg()
    annotate: AnnotateCfg = AnnotateCfg()
    stories: StoryClusterCfg = StoryClusterCfg()
    email: EmailCfg = EmailCfg()
    discord: DiscordCfg = DiscordCfg()
    breaking: BreakingCfg = BreakingCfg()
    theme_assign: ThemeAssignCfg = ThemeAssignCfg()
    discover: ThemeDiscoverCfg = ThemeDiscoverCfg()
    attention: AttentionCfg = AttentionCfg()
    lifecycle: LifecycleCfg = LifecycleCfg()
    scores: ScoreCfg = ScoreCfg()
    calls: CallCfg = CallCfg()
    after_close: AfterCloseCfg = AfterCloseCfg()
    replay: ReplayCfg = ReplayCfg()

    def evening_runs(self) -> list[str]:
        """The HH:MM times (ET) of the after-close and grading runs of one evening; the last one is at
        ``after_close.last_run_time`` whatever the spacing (a holiday is only told then)."""
        first, last = self.cadence.after_close_time, self.after_close.last_run_time
        start, end = (int(t[:2]) * 60 + int(t[3:]) for t in (first, last))
        return [*(f'{t // 60:02d}:{t % 60:02d}' for t in range(start, end, self.after_close.retry_minutes)), last]

    @model_validator(mode='after')
    def _evening_in_order(self) -> IntelSettings:
        first, final, last = self.cadence.after_close_time, self.after_close.final_time, self.after_close.last_run_time
        if not first <= final <= last:
            raise ValueError(f'cadence.after_close_time ({first}) <= after_close.final_time ({final}) <= '
                             f'after_close.last_run_time ({last}) must hold')
        return self

    @model_validator(mode='after')
    def _mail_retries_end_before_midnight(self) -> IntelSettings:
        longest = max(self.runtime.brief_retry_minutes, default=0)
        for name, hhmm in (('cadence.brief_time', self.cadence.brief_time),
                           ('after_close.last_run_time', self.after_close.last_run_time)):
            if int(hhmm[:2]) * 60 + int(hhmm[3:]) + longest >= 24 * 60:
                raise ValueError(f'{name} ({hhmm}) + the last of runtime.brief_retry_minutes ({longest}) crosses midnight')
        return self

    @model_validator(mode='after')
    def _item_vectors_outlive_their_readers(self) -> IntelSettings:
        keep_hours = self.embed.item_retention_days * 24
        readers = {'story.window_hours': self.story.window_hours,
                   'embed.centroid_days': self.embed.centroid_days * 24,
                   'theme.discover_window_days': self.theme.discover_window_days * 24,
                   'theme.basket_window_days': self.theme.basket_window_days * 24}
        too_long = sorted(name for name, hours in readers.items() if hours >= keep_hours)
        if too_long:
            raise ValueError(f'embed.item_retention_days must exceed {too_long}')
        return self


DEFAULTS = IntelSettings()
