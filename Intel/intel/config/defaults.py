"""Every tunable value of the intel pipeline, with its default. No literals elsewhere.

Sources: design spec §3.3 (cadence), §4.4 (LLM plan B, chosen 2026-12-13), §9.3 (theme
library), master plan (GDELT rate, health thresholds). Lanes that calibrate a value
(similarity thresholds, score weights) add their own section here when they land.
"""
from __future__ import annotations

from typing import Annotated, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, Field, model_validator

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
    annotate_minutes: Minutes = 15
    annotate_backlog: Count = 100
    assign_minutes: Minutes = 30
    discover_minutes: Minutes = 120
    after_close_time: HHMM = '17:15'
    brief_time: HHMM = '08:30'
    close_report_time: HHMM = '17:30'


class Gdelt(Section):
    min_interval_s: Annotated[float, Field(gt=0)] = 6.0
    max_timespan_days: Count = 365


_JUDGE = 'claude-opus-5-5'

# Model ids the pipeline may be configured with (a price key outside this set is a typo).
KNOWN_MODELS = frozenset({'claude-haiku-5-5', 'claude-sonnet-5-5', 'claude-opus-5-5'})


class LlmModels(Section):
    """Model per LLM purpose. Field names are the purposes (plan B, user 2026-12-13)."""
    annotate: str = 'claude-haiku-5-5'
    breaking_confirm: str = _JUDGE
    theme_name: str = _JUDGE
    theme_judge: str = _JUDGE
    brief: str = _JUDGE
    video_summary: str = _JUDGE


UsdCap = Annotated[float, Field(ge=0)]


class LlmCaps(Section):
    """Daily USD cap per purpose; same field names as ``LlmModels``."""
    annotate: UsdCap = 1.0
    breaking_confirm: UsdCap = 2.0
    theme_name: UsdCap = 1.0
    theme_judge: UsdCap = 1.0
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


class Health(Section):
    stale_minutes: StaleMinutes = StaleMinutes()


Effort = Literal['low', 'medium', 'high', 'xhigh', 'max']
# Above ~21k max_tokens the SDK refuses a non-streaming request (expected time > 10 min).
MaxTokens = Annotated[int, Field(ge=1, le=21_000)]


class LlmRuntime(Section):
    """How the LLM layer (WP0.2) calls models. Dict keys are exactly the purposes."""
    effort: dict[str, Effort] = {
        'annotate': 'low', 'breaking_confirm': 'medium', 'theme_name': 'medium',
        'theme_judge': 'high', 'brief': 'medium', 'video_summary': 'medium',
    }
    max_tokens: dict[str, MaxTokens] = {
        'annotate': 2048, 'breaking_confirm': 4096, 'theme_name': 4096,
        'theme_judge': 8192, 'brief': 16000, 'video_summary': 16000,
    }
    batch_poll_minutes: Minutes = 5          # leave a batch alone this long after submit
    batch_give_up_hours: Count = 30          # API expires batches at 24 h; past this mark failed
    batch_results_give_up_hours: Count = 72  # after ended_at, unreadable results; API keeps 29 days
    max_ann_attempts: Count = 3              # WP2.3: stop retrying an item after this many failures
    rate_limit_backoff_s: Annotated[float, Field(gt=0)] = 60.0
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


class IntelSettings(Section):
    cadence: Cadence = Cadence()
    gdelt: Gdelt = Gdelt()
    llm: Llm = Llm()
    story: StoryCfg = StoryCfg()
    theme: ThemeCfg = ThemeCfg()
    health: Health = Health()
    llm_runtime: LlmRuntime = LlmRuntime()


DEFAULTS = IntelSettings()
