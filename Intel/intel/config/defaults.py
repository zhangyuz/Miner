"""Every tunable value of the intel pipeline, with its default. No literals elsewhere.

Sources: design spec §3.3 (cadence), §4.4 (LLM plan B, chosen 2026-12-13), §9.3 (theme
library), master plan (GDELT rate, health thresholds). Lanes that calibrate a value
(similarity thresholds, score weights) add their own section here when they land.
"""
from __future__ import annotations

from typing import Annotated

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


class Runtime(Section):
    """WP0.3: schedule cadences not in ``Cadence``, run expiry, health bookkeeping."""
    gdelt_minutes: Minutes = 60                  # spec §3.3: GDELT hourly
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


class IntelSettings(Section):
    cadence: Cadence = Cadence()
    gdelt: Gdelt = Gdelt()
    llm: Llm = Llm()
    story: StoryCfg = StoryCfg()
    theme: ThemeCfg = ThemeCfg()
    health: Health = Health()
    runtime: Runtime = Runtime()


DEFAULTS = IntelSettings()
