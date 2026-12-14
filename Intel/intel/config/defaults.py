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

from intel.contracts import Symbol

Minutes = Annotated[int, Field(gt=0)]
Count = Annotated[int, Field(ge=1)]
HHMM = Annotated[str, Field(pattern=r'^([01]\d|2[0-3]):[0-5]\d$')]


class Section(BaseModel):
    model_config = ConfigDict(extra='forbid', frozen=True)


class Cadence(Section):
    x_peak_minutes: Minutes = 3
    x_offpeak_minutes: Minutes = 10
    x_peak_start_hour: Annotated[int, Field(ge=0, le=23)] = 4      # ET, weekdays
    x_peak_end_hour: Annotated[int, Field(ge=1, le=24)] = 20
    news_minutes: Minutes = 5
    youtube_minutes: Minutes = 30
    # Enrichment is chained after every ingest round that saved items; this backstop also drains a
    # backlog left by a failed batch or a dropped chain message, and keeps enrich health meaningful.
    enrich_minutes: Minutes = 15
    annotate_minutes: Minutes = 15
    annotate_backlog: Count = 100
    assign_minutes: Minutes = 30
    discover_minutes: Minutes = 120
    after_close_time: HHMM = '17:15'
    brief_time: HHMM = '08:30'
    close_report_time: HHMM = '17:30'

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
    min_interval_s: Annotated[float, Field(gt=0)] = 30.0   # 6 s drew 429s in live probes (WP1.4)
    max_timespan_days: Count = 365


_JUDGE = 'claude-opus-5-5'

# Model ids the pipeline may be configured with (a price key outside this set is a typo).
KNOWN_MODELS = frozenset({'claude-haiku-5-5', 'claude-sonnet-5-5', 'claude-opus-5-5'})


class LlmModels(Section):
    """Model per LLM purpose. Field names are the purposes (plan B, user 2026-12-13)."""
    annotate: str = 'claude-haiku-5-5'
    breaking_confirm: str = _JUDGE
    theme_name: str = _JUDGE
    theme_assign: str = _JUDGE      # WP4.1 ambiguous-band assignment
    theme_judge: str = _JUDGE
    brief: str = _JUDGE
    video_summary: str = _JUDGE


UsdCap = Annotated[float, Field(ge=0)]


class LlmCaps(Section):
    """Daily USD cap per purpose; same field names as ``LlmModels``."""
    annotate: UsdCap = 1.0
    breaking_confirm: UsdCap = 2.0
    theme_name: UsdCap = 1.0
    theme_assign: UsdCap = 0.7      # split from theme_judge's 1.0: total unchanged
    theme_judge: UsdCap = 0.3
    brief: UsdCap = 1.5
    video_summary: UsdCap = 2.0


assert set(LlmModels.model_fields) == set(LlmCaps.model_fields), 'purposes differ'
PURPOSES = tuple(LlmModels.model_fields)


class Llm(Section):
    provider: str = 'claude'
    models: LlmModels = LlmModels()
    daily_usd_caps: LlmCaps = LlmCaps()
    batch_size: Count = 100
    # USD per million tokens: (input, output). Official list prices, 2026-11.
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
    """Minutes without a successful round before a collector counts as down."""
    x: Minutes = 30
    news: Minutes = 30
    youtube: Minutes = 120
    enrich: Minutes = 60             # four backstop intervals (cadence.enrich_minutes)
    annotate: Minutes = 120          # scheduled every cadence.annotate interval; failures alert


class Health(Section):
    stale_minutes: StaleMinutes = StaleMinutes()
    # Announce each distinct skipped note of a stage once (X disabled, page overflow): email when
    # INTEL_MAIL_RECEIVERS is set, else the log. Skipped notes never make a round fail.
    notify_skipped: bool = True
    # New notes announced per stage round, at most; the rest get one summary per stage per UTC day.
    max_skip_notes_per_round: Count = 3


_RSS_SLUG = re.compile(r'[a-z0-9_-]+')


class NewsCfg(Section):
    """News RSS collector (WP1.2) and the sources CLI."""
    timeout_s: Annotated[float, Field(gt=0)] = 20.0
    total_timeout_s: Annotated[float, Field(gt=0)] = 60.0   # whole download, wall clock
    max_body_bytes: Count = 5_000_000
    user_agent: str = ('Mozilla/5.0 (Macintosh; Intel Mac OS X 14_0) AppleWebKit/537.36 '
                       '(KHTML, like Gecko) Chrome/131.0 Safari/537.36')
    max_entries_per_feed: Count = 100
    max_title_chars: Count = 500
    max_text_chars: Count = 2000
    # A feed whose newest entry is older than this counts as failed (silently dead feeds).
    stale_feed_hours: Count = 96
    # An entry dated up to this far past fetch time is clock skew: stored at fetch time but not
    # marked date_estimated (WP-I). Further in the future, the date is not trusted.
    future_tolerance_minutes: Annotated[int, Field(ge=0)] = 10
    # Regexes searched in the cleaned title; matches are not news (quote and analysis pages,
    # section landing pages, bare tickers).
    exclude_title_patterns: list[str] = [r'Stock Price & Latest News', r'Stock Analysis: Prediction',
                                         r'\| Breaking Stock Market News',
                                         r'^[!-~]+$']   # one ASCII token (bare ticker); not unspaced zh
    rss_flash_default: bool = False              # 快讯源 is opt-in: the user marks them (spec J7)
    youtube_handle_url: str = 'https://www.youtube.com/@{}'
    # slug -> (name, url, flash); fetched and verified 2026-12-13 (Bloomberg moved to
    # www.bloomberg.com). None is flash by default: the user marks 快讯源 (spec J7).
    default_feeds: dict[str, tuple[str, str, bool]] = {
        'cnbc_top': ('CNBC Top News', 'https://www.cnbc.com/id/100003114/device/rss/rss.html', False),
        'cnbc_markets': ('CNBC Economy', 'https://www.cnbc.com/id/20910258/device/rss/rss.html',
                         False),
        'marketwatch_top': ('MarketWatch Top Stories',
                            'https://feeds.content.dowjones.io/public/rss/mw_topstories', False),
        'wsj_markets': ('WSJ Markets',
                        'https://feeds.content.dowjones.io/public/rss/RSSMarketsMain', False),
        'ft_markets': ('FT Markets', 'https://www.ft.com/markets?format=rss', False),
        'bloomberg_markets': ('Bloomberg Markets',
                              'https://www.bloomberg.com/feeds/markets/news.rss', False),
        'bloomberg_economics': ('Bloomberg Economics',
                                'https://www.bloomberg.com/feeds/economics/news.rss', False),
        # Quote pages excluded in the query (they filled all 100 slots on 2026-12-13); 3 days so a
        # weekend still has Friday's articles (when:1d on a Sunday returned none).
        'reuters_markets': ('Reuters Markets', 'https://news.google.com/rss/search?q=site:reuters.com/'
                            'markets+-%22Stock+Price%22+-%22Stock+Analysis%22+when:3d'
                            '&hl=en-US&gl=US&ceid=US:en', False),
        'reuters_business': ('Reuters Business', 'https://news.google.com/rss/search?q=site:reuters.com/'
                             'business+when:1d&hl=en-US&gl=US&ceid=US:en', False),
    }

    @model_validator(mode='after')
    def _valid(self) -> NewsCfg:
        for pattern in self.exclude_title_patterns:
            try:
                re.compile(pattern)
            except re.error as exc:
                raise ValueError(f'bad exclude_title_patterns entry {pattern!r}: {exc}') from exc
        for slug, (_, url, _) in self.default_feeds.items():
            if not _RSS_SLUG.fullmatch(slug):
                raise ValueError(f'feed slug {slug!r} must match [a-z0-9_-]+')
            if not url.startswith(('http://', 'https://')):
                raise ValueError(f'feed {slug!r} url must be http(s)')
        return self


class YoutubeCfg(Section):
    """WP1.3 collector: channel RSS feeds, transcripts, yt-dlp auto-subtitle fallback."""
    feed_url: str = 'https://www.youtube.com/feeds/videos.xml?channel_id={channel_id}'
    watch_url: str = 'https://www.youtube.com/watch?v={video_id}'
    user_agent: str = ('Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 '
                       '(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36')
    http_timeout_s: Annotated[float, Field(gt=0)] = 20.0
    transcripts_per_round: Count = 5
    # A pending video becomes no_transcript only when both hold (24 h: spec; floor: old backlog).
    give_up_hours: Count = 24
    min_attempts: Count = 3
    # Unplayable (scheduled live/premiere, private, members-only) counts no attempt; it gives
    # up only this many days after published_at.
    unplayable_give_up_days: Count = 7
    # Named language sets a source's ``languages`` may refer to; order = preference.
    language_sets: dict[str, list[str]] = {
        'zh': ['zh-Hans', 'zh-CN', 'zh', 'zh-Hant', 'zh-TW', 'en'],
        'en': ['en', 'en-US', 'en-GB'],
    }
    default_language_set: str = 'zh'
    ytdlp_fallback: bool = True
    # yt-dlp error texts meaning "YouTube is blocking us" (back off, count no attempt).
    ytdlp_block_markers: list[str] = ["not a bot", 'HTTP Error 429', 'Too Many Requests']
    error_max_chars: Count = 300
    # Stored transcript / item text cut to this (near-uncut, far below Mongo's 16 MB document cap).
    transcript_max_chars: Count = 2_000_000

    @model_validator(mode='after')
    def _default_set_exists(self) -> YoutubeCfg:
        if self.default_language_set not in self.language_sets:
            raise ValueError(f'default_language_set {self.default_language_set!r} '
                             'is not a key of language_sets')
        return self


def _ordered_range(value: tuple[float, float]) -> tuple[float, float]:
    low, high = value
    if not 0 <= low <= high:
        raise ValueError(f'need 0 <= low <= high, got {value}')
    return value


SecondsRange = Annotated[tuple[float, float], AfterValidator(_ordered_range)]


class XCfg(Section):
    """X list collector (WP1.1). Values from the P1 plan Task 3."""
    page_limit: Count = 400                              # tweets read per list per round, at most
    start_jitter_s: SecondsRange = (0.0, 20.0)           # sleep before the first list
    list_jitter_s: SecondsRange = (2.0, 6.0)             # sleep between lists
    pool_db: str = '~/intel/x_accounts.db'               # twscrape pool; env INTEL_X_POOL_DB wins
    max_error_chars: Count = 300                         # one RoundResult error entry, at most


Seconds = Annotated[float, Field(gt=0)]


class GdeltClient(Section):
    """WP1.4 DOC 2.0 client. Request spacing and the longest window stay in ``Gdelt``.

    Live API 2026-12-13: 429s are sticky (requests 7-100 s apart after a burst still got 429),
    so back-off is long. GDELT picks the bucket size from the span (<72 h: 15 min, <=1 week:
    hour, longer: day); ``chunk_hours`` keeps each request safely inside its band.
    """
    base_url: str = 'https://api.gdeltproject.org/api/v2/doc/doc'
    user_agent: str = 'miner-intel/0.1'
    timeout_s: Seconds = 60.0
    max_attempts: Count = 4
    backoff_base_s: Seconds = 30.0
    backoff_max_s: Seconds = 240.0
    cache_dir: str = '~/.cache/miner-intel/gdelt'
    recent_ttl_s: Annotated[float, Field(ge=0)] = 900.0     # GDELT's own Cache-Control max-age
    settle_hours: Count = 24                                 # older windows are cached forever
    min_keyword_chars: Count = 3                             # GDELT rejects shorter single words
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
    """
    benchmark: Symbol = 'SPY'
    short_window: Count = 5
    long_window: Count = 20
    change_lag: Count = 5                  # rs_change = RS_long(t0) - RS_long(change_lag bars earlier)
    ma_short: Count = 20
    ma_long: Count = 50
    volume_recent: Count = 5               # volume_ratio = mean(recent) / mean(baseline before it)
    volume_baseline: Count = 50
    min_coverage: Annotated[float, Field(gt=0, le=1)] = 0.5   # share of members an indicator needs
    rs_basis: Literal['weighted', 'equal'] = 'weighted'       # basket return used for RS / excess
    basket_min_members: Count = 1
    basket_max_members: Count = 10
    # Unadjusted-split guard: a member whose day-over-day close ratio (over the bars it would use)
    # leaves [1/split_band, split_band] and lands within split_tolerance of a split ratio or its
    # inverse, or matches a recorded ``stock_splits`` value, is excluded as ``suspect_split``.
    # 3:2 and 4:3 left out: +50% / -33% earnings days sit on them (1.2% of 2922 tickers flagged
    # on 2026-12-11 vs 0.14% without); a recorded stock_splits value still catches those splits.
    split_ratios: tuple[Annotated[float, Field(gt=1)], ...] = (2.0, 3.0, 4.0, 5.0, 10.0)
    split_tolerance: Annotated[float, Field(gt=0, lt=0.2)] = 0.03
    split_band: Annotated[float, Field(gt=1)] = 1.4
    split_recorded_min: Annotated[float, Field(gt=0, lt=1)] = 0.2   # ignore recorded |k - 1| <= this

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
# Above ~21k max_tokens the SDK refuses a non-streaming request (expected time > 10 min).
MaxTokens = Annotated[int, Field(ge=1, le=21_000)]


class LlmRuntime(Section):
    """How the LLM layer (WP0.2) calls models. Dict keys are exactly the purposes."""
    effort: dict[str, Effort] = {
        'annotate': 'low', 'breaking_confirm': 'medium', 'theme_name': 'medium',
        'theme_assign': 'medium', 'theme_judge': 'high', 'brief': 'medium', 'video_summary': 'medium',
    }
    max_tokens: dict[str, MaxTokens] = {
        'annotate': 2048, 'breaking_confirm': 4096, 'theme_name': 4096,
        'theme_assign': 8192, 'theme_judge': 8192, 'brief': 16000, 'video_summary': 16000,
    }
    batch_poll_minutes: Minutes = 5          # leave a batch alone this long after submit
    batch_give_up_hours: Count = 30          # API expires batches at 24 h; past this mark failed
    batch_results_give_up_hours: Count = 72  # after ended_at, unreadable results; API keeps 29 days
    max_ann_attempts: Count = 3              # WP2.3: stop retrying an item after this many failures
    rate_limit_backoff_s: Annotated[float, Field(gt=0)] = 60.0
    # SDK client: synchronous judgments run on the single-writer enrich path, so a hung API call must
    # not stall it for the SDK default (600 s x 3 attempts).
    request_timeout_s: Annotated[float, Field(gt=0)] = 60.0
    sdk_max_retries: Annotated[int, Field(ge=0, le=3)] = 1
    # Cache pricing as multiples of the model's input price (5-minute TTL writes; reads per model).
    cache_write_multiplier: Annotated[float, Field(gt=0)] = 1.25
    cache_read_multiplier: dict[str, Annotated[float, Field(gt=0, le=1)]] = {
        'claude-haiku-5-5': 0.1, 'claude-sonnet-5-5': 0.05, 'claude-opus-5-5': 0.05,
    }
    ledger_tz: str = 'America/New_York'      # day boundary of intel_llm_usage.date

    @model_validator(mode='after')
    def _complete(self) -> LlmRuntime:
        for name in ('effort', 'max_tokens'):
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
    """WP0.3: schedule cadences not in ``Cadence``, run expiry, health bookkeeping."""
    # GDELT is a daily D-1 breadth feature (user decision 2026-12-13): one run a day, every day,
    # at this time in UTC (not the Celery timezone, so DST does not move it).
    gdelt_time_utc: HHMM = '06:00'
    theme_metrics_minutes: Minutes = 60          # spec §3.3: hourly theme metrics
    health_check_minutes: Minutes = 10           # P1 plan: health check every 10 min
    # A scheduled run left in the queue expires after this share of its interval (P1: 150 s / 3 min).
    expires_fraction: Annotated[float, Field(gt=0, le=1)] = 0.8
    daily_expires_minutes: Minutes = 60          # time-of-day runs (after close, briefs)
    chain_expires_minutes: Minutes = 10          # enrich/annotate enqueued after a round
    error_chars: Count = 500                     # stored error text per stage
    # A health alert claimed but unconfirmed for this many check intervals is resent (crash mid-send).
    pending_resend_after_checks: Count = 2
    # A stage round holds a lease so it never overlaps itself; a killed holder blocks the stage for
    # at most this long (below the 30-minute X alert threshold, above any normal round).
    lease_minutes: Minutes = 15
    # Stages whose rounds run longer get their own lease (GDELT: 30 s+ between requests, many themes).
    stage_lease_minutes: dict[str, Minutes] = {'gdelt': 90}
    # The enrich worker builds the ticker dictionary once and rebuilds it when older than this
    # (the ticker universe changes daily at most).
    linker_max_age_hours: Count = 24
    # onnxruntime CPU memory arena of the embedding session. Off: measured in the arm64 image
    # (mpnet, 32 x 500 Chinese chars) steady RSS 1617 MB vs 1766 MB on; same vectors.
    embed_mem_arena: bool = False


class TickerCfg(Section):
    """WP2.2 ticker linker: dictionary building and matching rules (decisions in the WP2.2 plan)."""
    universe_collection: str = 'ticker'
    min_universe: Count = 500             # fewer symbols = wrong source: link nothing, fail the round
    batch_size: Count = 500
    max_batches: Count = 20               # per round
    max_text_chars: Count = 200_000       # longer texts (transcripts) are scanned up to this length
    min_alias_len: Count = 3
    bare_symbol_min_len: Count = 3        # shorter symbols need a cashtag
    # A text whose share of all-caps words (symbols excluded) is above the ratio is shouting:
    # bare symbols are then ignored. Texts with fewer words are never shouting.
    shout_upper_ratio: Annotated[float, Field(gt=0, le=1)] = 0.6
    shout_min_words: Count = 4
    acronym_max_len: Count = 4            # all-caps aliases up to this many letters match exactly
    zh_cue_window: Count = 6              # chars around a guarded Chinese name searched for a stock cue
    truncated_name_len: Count = 31        # the ticker collection cuts names at this length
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
    ``python -m intel.store.rebuild_vectors``."""
    model: str = 'sentence-transformers/paraphrase-multilingual-mpnet-base-v2'
    dim: Count = 768
    text_prefix: str = ''                     # prepended to every text (e5 models need 'query: ')
    batch_size: Count = 32
    max_chars: Count = 1000                   # coarse pre-cut before tokenising
    # token cap set on the tokenizer after load (fastembed loads it at 512); 128 = mpnet's
    # training length, so a news item is embedded as its title + lead
    max_tokens: Annotated[int, Field(ge=1, le=512)] = 128
    cache_dir: str = '~/.cache/miner-intel-models'
    threads: Annotated[int, Field(ge=0)] = 0  # onnxruntime intra-op threads; 0 = its default
    qdrant_url: str = 'http://qdrant:6333'
    qdrant_timeout_s: Count = 30
    # cosine at/above which two items are one story; spike placeholder, WP3.1 calibrates
    same_story_threshold: Annotated[float, Field(gt=0, le=1)] = 0.62
    max_per_round: Count = 300                # items per embed_pending call (and rebuild page)
    centroid_days: Count = 14                 # rebuild: story window for centroid and seed
    rebuild_lease_hours: Count = 12           # a rebuild lease not renewed for this long is stale


class AnnotateCfg(Section):
    """WP2.3 LLM annotator; decisions in docs/superpowers/plans/2026-12-13-intel-wp2.3.md. Batch size
    is ``llm.batch_size``, the retry cap ``llm_runtime.max_ann_attempts``."""
    max_text_chars: Count = 6000          # item text cut for the request (transcripts reach 2 M chars)
    max_age_days: Count = 14              # older items are not queued (nor counted in the backlog)
    batches_per_round: Count = 1          # spec: 100 items per run; the enrich chain re-triggers
    error_chars: Count = 300              # stored ann_error / RoundResult entry, at most
    # Spend is booked when a batch is collected, so the daily USD cap cannot stop submits made
    # before then: no new batch while this many items are in flight (3 batches of 100).
    max_in_flight_items: Count = 300


class StoryClusterCfg(Section):
    """Story clustering (WP3.1, plan docs/superpowers/plans/2026-12-13-intel-wp3.1.md). The join
    threshold is ``embed.same_story_threshold`` (item-to-item cosine, calibrated by the WP2.1 spike);
    the window and the longest story span are ``story.window_hours``."""
    max_per_round: Count = 300                # items per cluster_pending call (embed's round size)
    search_limit: Count = 20                  # nearest clustered items read per item
    # anti-chaining guard: cosine of the item to the candidate story's normalised centroid
    centroid_min: Annotated[float, Field(gt=0, le=1)] = 0.55


Cosine = Annotated[float, Field(gt=0, le=1)]


class ThemeAssignCfg(Section):
    """Theme assignment (WP4.1) and maintenance (WP4.3); plan docs/superpowers/plans/2026-12-13-intel-wp4.1-4.3.md.
    Reused from other sections: ``theme.dormant_after_hours``, ``theme.basket_window_days``,
    ``theme.basket_max_weight``, ``price.basket_min_members``/``basket_max_members``, ``embed.centroid_days``.

    Thresholds are story-vector-to-theme-centroid cosines, calibrated on the WP8.1 corpus with the real model
    (GLP-1 stories 0.53-0.78 to the GLP-1 seed, 0.57-0.79 to the other GLP-1 stories' mean; noise stories at most
    0.50 / 0.53). Placeholders: recalibrate in the first two weeks (spec §9.3)."""
    max_per_round: Count = 500                # stories handled per assignment round
    touched_scan_limit: Count = 5000          # newly clustered items read per round to find touched stories
    # share of max_per_round kept for never-assigned stories (touched ones get the rest; unused slots of
    # either side go to the other), so re-touched stories cannot starve new ones
    pending_share: Annotated[float, Field(gt=0, le=1)] = 0.5
    search_limit: Count = 5                   # nearest themes read per story
    assign_threshold: Cosine = 0.58           # at/above: primary theme without the LLM
    secondary_threshold: Cosine = 0.58        # other themes at/above: secondary
    max_secondary: Annotated[int, Field(ge=0)] = 2
    ambiguous_low: Cosine = 0.48              # [ambiguous_low, assign_threshold): ask the LLM judge
    keep_margin: Annotated[float, Field(ge=0, lt=1)] = 0.02   # current primary kept within this of the best
    # One theme_assign call (Opus): <= 6 stories x 2 items x 200 chars + <= 18 theme lines of 160 chars
    # ~ 4-5k input tokens + ~1-1.5k output (verdicts + thinking) ~ $0.02-0.04; cap $0.7/day ~ 20+ calls.
    judge_max_stories: Count = 6              # band stories per theme_assign call
    judge_calls_per_round: Annotated[int, Field(ge=0)] = 1    # the rest of the band waits a round
    judge_max_themes: Count = 3               # candidate themes shown per story
    judge_items_per_story: Count = 2          # item texts shown per story
    judge_item_chars: Count = 200             # each cut to this length
    judge_theme_chars: Count = 160            # theme description cut to this length
    judge_memory_size: Count = 2000           # last verdicts remembered (same candidates -> no new call)
    # a band story waits for the judge budget at most this many rounds, then keeps its themes (or stays in
    # the pool) as if the LLM were down; stories deferred in a round sit out the next round's window
    judge_max_defers: Count = 3
    story_max_items: Count = 200              # newest items averaged into a story vector
    centroid_max_stories: Count = 300         # most recent stories read for a theme centroid
    # centroid = normalise(seed_weight x seed + sum of window story vectors): the seed counts as this many
    # stories, so one borderline story moves the centroid a small step (spec §9.3); 0 = plain story mean
    seed_weight: Annotated[float, Field(ge=0)] = 3.0
    # two live themes' centroids at/above: merge. Effectively OFF until merges are LLM-confirmed: the WP4.1
    # review measured real duplicates at 0.66-0.86 and distinct siblings at 0.58-0.73, so no safe
    # vector-only threshold exists; 0.9 only catches near-identical themes.
    merge_threshold: Cosine = 0.9
    merge_search_limit: Count = 5
    split_drift: Cosine = 0.7                 # cosine(centroid, seed) below: split_candidate
    basket_min_stories: Count = 2             # a symbol joins a basket with at least this many story votes
    basket_seed_min_stories: Count = 5        # an existing basket stays until this many window stories exist
    # dormancy pauses while the newest item was fetched longer ago than this (a collection outage must not
    # make themes dormant and then look like comebacks)
    dormancy_fetch_hours: Count = 6

    @model_validator(mode='after')
    def _ordered(self) -> ThemeAssignCfg:
        if self.ambiguous_low >= self.assign_threshold:
            raise ValueError('ambiguous_low must be below assign_threshold')
        if self.secondary_threshold < self.ambiguous_low:
            raise ValueError('secondary_threshold must not be below ambiguous_low')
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
    x: XCfg = XCfg()
    gdelt_client: GdeltClient = GdeltClient()
    price: PriceCfg = PriceCfg()
    llm_runtime: LlmRuntime = LlmRuntime()
    runtime: Runtime = Runtime()
    tickers: TickerCfg = TickerCfg()
    embed: EmbedCfg = EmbedCfg()
    annotate: AnnotateCfg = AnnotateCfg()
    stories: StoryClusterCfg = StoryClusterCfg()
    theme_assign: ThemeAssignCfg = ThemeAssignCfg()


DEFAULTS = IntelSettings()
