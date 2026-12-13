"""Every tunable value of the intel pipeline, with its default. No literals elsewhere.

Sources: design spec §3.3 (cadence), §4.4 (LLM plan B, chosen 2026-12-13), §9.3 (theme
library), master plan (GDELT rate, health thresholds). Lanes that calibrate a value
(similarity thresholds, score weights) add their own section here when they land.
"""
from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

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


class IntelSettings(Section):
    cadence: Cadence = Cadence()
    gdelt: Gdelt = Gdelt()
    llm: Llm = Llm()
    story: StoryCfg = StoryCfg()
    theme: ThemeCfg = ThemeCfg()
    health: Health = Health()
    price: PriceCfg = PriceCfg()


DEFAULTS = IntelSettings()
