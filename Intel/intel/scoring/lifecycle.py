from __future__ import annotations

from dataclasses import dataclass

from intel.config.defaults import LifecycleCfg
from intel.contracts import ThemeStage, ThemeStatus

PEAK_LOOKBACK_DAYS = 14


@dataclass(frozen=True)
class StageInputs:
    status: str
    age_days: float | None
    mentions_w: float | None
    authors: float | None
    diffusion: float | None
    sentiment_extreme: float | None
    attn_ratio: float | None
    peak_mentions: float | None
    previous: str | None


def _at_least(value: float | None, threshold: float) -> bool:
    return value is not None and value >= threshold


def _at_most(value: float | None, threshold: float) -> bool:
    return value is not None and value <= threshold


def share(part: float | None, whole: float | None) -> float | None:
    if part is None or whole is None or whole <= 0:
        return None
    return part / whole


def _fading(x: StageInputs, cfg: LifecycleCfg) -> bool:
    fell = _at_most(x.attn_ratio, cfg.fading_max_ratio) or \
        _at_most(share(x.mentions_w, x.peak_mentions), cfg.fading_max_peak_share)
    return _at_least(x.peak_mentions, cfg.fading_min_peak_mentions) and fell


def _mainstream(x: StageInputs, cfg: LifecycleCfg) -> bool:
    return _at_least(x.diffusion, cfg.mainstream_min_diffusion) and \
        _at_least(x.authors, cfg.mainstream_min_authors)


def _crowded(x: StageInputs, cfg: LifecycleCfg) -> bool:
    return _at_least(x.age_days, cfg.crowded_min_age_days) and _mainstream(x, cfg) and \
        _at_least(x.sentiment_extreme, cfg.crowded_min_extreme)


def _emerging(x: StageInputs, cfg: LifecycleCfg) -> bool:
    return _at_least(x.attn_ratio, cfg.emerging_min_ratio) and \
        _at_least(x.authors, cfg.emerging_min_authors) and \
        _at_least(x.diffusion, cfg.emerging_min_diffusion)


_RULES = ((ThemeStage.FADING, _fading), (ThemeStage.CROWDED, _crowded), (ThemeStage.EMERGING, _emerging),
          (ThemeStage.MAINSTREAM, _mainstream))


def stage_for(x: StageInputs, cfg: LifecycleCfg) -> str:
    if x.status == ThemeStatus.DORMANT.value:
        return ThemeStage.DORMANT.value
    for stage, rule in _RULES:
        if rule(x, cfg):
            return stage.value
    if x.previous is None or x.previous == ThemeStage.DORMANT.value:
        return ThemeStage.NASCENT.value
    return x.previous
