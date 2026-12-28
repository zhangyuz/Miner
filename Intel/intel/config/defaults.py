from __future__ import annotations

from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator

Minutes = Annotated[int, Field(gt=0, le=24 * 60)]
Count = Annotated[int, Field(ge=1)]
HHMM = Annotated[str, Field(pattern=r'^([01]\d|2[0-3]):[0-5]\d$')]
Usd = Annotated[float, Field(ge=0)]
Positive = Annotated[float, Field(gt=0)]
Unit = Annotated[float, Field(ge=0, le=1)]
StageName = Literal['nascent', 'emerging', 'mainstream', 'crowded', 'fading', 'dormant']


class Section(BaseModel):
    model_config = ConfigDict(extra='forbid', frozen=True)


class Cadence(Section):
    x_peak_minutes: Annotated[int, Field(gt=0, le=60)] = 3
    x_offpeak_minutes: Annotated[int, Field(gt=0, le=60)] = 10
    x_peak_start_hour: Annotated[int, Field(ge=0, le=23)] = 4
    x_peak_end_hour: Annotated[int, Field(ge=1, le=24)] = 20
    news_minutes: Minutes = 5
    youtube_minutes: Minutes = 30
    enrich_minutes: Minutes = 15
    assign_minutes: Minutes = 30
    discover_minutes: Minutes = 120
    after_close_time: HHMM = '17:15'
    brief_time: HHMM = '08:30'


LAST_EVENING_RUN = '22:15'


OPUS, HAIKU = 'claude-opus-5-5', 'claude-haiku-5-5'


class LlmModels(Section):
    annotate: str = HAIKU
    breaking_confirm: str = OPUS
    theme_name: str = OPUS
    theme_assign: str = OPUS
    brief: str = OPUS
    video_summary: str = OPUS
    day_summary: str = HAIKU
    digest: str = HAIKU


PURPOSES = tuple(LlmModels.model_fields)


class LlmCaps(Section):
    annotate: Usd = 1.0
    breaking_confirm: Usd = 2.0
    theme_name: Usd = 1.0
    theme_assign: Usd = 0.7
    brief: Usd = 1.5
    video_summary: Usd = 2.0
    day_summary: Usd = 0.25
    digest: Usd = 0.25


class Llm(Section):
    models: LlmModels = LlmModels()
    daily_usd_caps: LlmCaps = LlmCaps()
    monthly_usd_cap: Usd = 100.0


class SpeechCfg(Section):
    enabled: bool = True


class StoryCfg(Section):
    window_hours: Count = 48
    same_story_threshold: Unit = 0.62
    centroid_min: Unit = 0.55


class BreakingCfg(Section):
    window_minutes: Count = 15
    min_authors: Count = 3
    unconfirmed_min_authors: Count = 5


class ThemeCfg(Section):
    min_events: Count = 5
    min_authors: Count = 3
    min_source_kinds: Count = 2
    min_cluster_size: Annotated[int, Field(ge=2)] = 5
    min_cohesion: Unit = 0.65
    assign_threshold: Unit = 0.58
    secondary_threshold: Unit = 0.58
    ambiguous_low: Unit = 0.48
    merge_threshold: Unit = 0.9
    split_drift: Unit = 0.7
    dormant_after_hours: Count = 72
    basket_max_weight: Annotated[float, Field(gt=0, le=0.25)] = 0.25


class AttentionCfg(Section):
    secondary_weight: Unit = 0.5
    big_account_followers: Annotated[int, Field(ge=0)] = 100_000
    short_half_life_hours: Positive = 24.0
    long_half_life_hours: Positive = 168.0


class LifecycleCfg(Section):
    fading_min_peak_mentions: Positive = 20.0
    fading_max_ratio: Positive = 0.8
    fading_max_peak_share: Unit = 0.5
    crowded_min_age_days: Count = 14
    crowded_min_extreme: Unit = 0.5
    emerging_min_ratio: Positive = 1.5
    emerging_min_authors: Count = 6
    emerging_min_diffusion: Unit = 0.3
    mainstream_min_diffusion: Unit = 0.5
    mainstream_min_authors: Count = 10


def _sums_to_one(weights: dict[str, float]) -> dict[str, float]:
    if min(weights.values()) < 0 or abs(sum(weights.values()) - 1.0) > 1e-9:
        raise ValueError(f'weights must not be negative and must sum to 1: {weights}')
    return weights


Weights = Annotated[dict[str, float], AfterValidator(_sums_to_one)]


class ScoreCfg(Section):
    rise_weights: Weights = {
        'attn_ratio': 0.25, 'attn_accel': 0.1, 'diffusion_gain': 0.15, 'new_authors': 0.1,
        'disagreement': 0.1, 'rs_turn': 0.2, 'novelty': 0.1}
    fade_weights: Weights = {
        'decel_from_high': 0.3, 'saturation': 0.2, 'bullish_crowding': 0.2, 'rs_weakening': 0.2,
        'old_high': 0.1}
    ratio_full: Annotated[float, Field(gt=1)] = 3.0
    accel_full: Positive = 1.0
    high_level_mentions: Positive = 100.0
    diffusion_gain_full: Positive = 0.3
    new_author_share_full: Positive = 0.5
    rs_change_full: Positive = 0.05
    rs_overextended_from: Unit = 0.1
    rs_overextended_full: Positive = 0.25
    novelty_days: Count = 30
    extreme_from: Annotated[float, Field(ge=0, lt=1)] = 0.3
    decel_full_ratio: Annotated[float, Field(ge=0, lt=1)] = 0.5
    decel_full_peak_share: Annotated[float, Field(ge=0, lt=1)] = 0.3
    old_days: Count = 60
    list_min_score: Unit = 0.3


class CallCfg(Section):
    rise_min_score: Unit = 0.5
    fade_min_score: Unit = 0.5
    rise_stages: tuple[StageName, ...] = ('emerging',)
    fade_stages: tuple[StageName, ...] = ('crowded', 'fading')
    stage_call_cooldown_sessions: Annotated[int, Field(ge=0)] = 5


class IntelSettings(Section):
    cadence: Cadence = Cadence()
    llm: Llm = Llm()
    speech: SpeechCfg = SpeechCfg()
    story: StoryCfg = StoryCfg()
    breaking: BreakingCfg = BreakingCfg()
    theme: ThemeCfg = ThemeCfg()
    attention: AttentionCfg = AttentionCfg()
    lifecycle: LifecycleCfg = LifecycleCfg()
    scores: ScoreCfg = ScoreCfg()
    calls: CallCfg = CallCfg()

    @model_validator(mode='after')
    def _in_order(self) -> IntelSettings:
        pairs = {'cadence.x_peak hours': (self.cadence.x_peak_start_hour, self.cadence.x_peak_end_hour),
                 'theme.ambiguous_low, assign_threshold': (self.theme.ambiguous_low, self.theme.assign_threshold),
                 'attention half lives': (self.attention.short_half_life_hours, self.attention.long_half_life_hours),
                 'scores.rs_overextended': (self.scores.rs_overextended_from, self.scores.rs_overextended_full)}
        wrong = [name for name, (low, high) in pairs.items() if low >= high]
        if wrong:
            raise ValueError(f'the first value must be below the second: {wrong}')
        return self


DEFAULTS = IntelSettings()
