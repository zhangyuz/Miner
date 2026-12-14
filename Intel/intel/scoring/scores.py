"""Rise and fade scores with per-term contributions and zh reasons (WP5.3; spec §2.3; plan rulings 11-12).

A score is the sum of ``weight x term`` over its terms; every term is clipped to [0, 1] and is 0 when any of
its inputs is None, so a missing input never pushes a score and is never named as a reason. Weights and
normalization points come from ``settings.scores`` (hand-set, uncalibrated). Reasons are rebuilt from a
stored ``ThemeMetric`` row alone, so a brief can show them without recomputing anything.
"""
from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass

from intel.config.defaults import FADE_TERMS, RISE_TERMS, ScoreCfg
from intel.contracts import Direction, ThemeMetric
from intel.scoring.lifecycle import peak_share


@dataclass(frozen=True)
class ScoreInputs:
    """One theme's daily values; ``diffusion_before``: diffusion ``diffusion_lag_days`` daily rows earlier;
    ``peak_mentions``: the highest daily ``mentions_w`` of the recent rows including today."""
    mentions_w: float | None
    authors: float | None
    new_authors: float | None
    diffusion: float | None
    diffusion_before: float | None
    disagreement: float | None
    sentiment: float | None
    sentiment_extreme: float | None
    attn_ratio: float | None
    attn_accel: float | None
    rs_spy_5d: float | None
    rs_spy_20d: float | None
    rs_change: float | None
    age_days: float | None
    reactivated: bool | None
    peak_mentions: float | None


@dataclass(frozen=True)
class Score:
    value: float
    contributions: dict[str, float]


@dataclass(frozen=True)
class Reason:
    term: str
    text: str
    contribution: float


def clip01(value: float) -> float:
    return min(1.0, max(0.0, value))


def ramp(value: float, start: float, full: float) -> float:
    """0 at ``start`` or below, 1 at ``full`` or above, linear between."""
    return clip01((value - start) / (full - start))


def _known(*values) -> bool:
    return all(v is not None for v in values)


def new_author_share(new_authors: float | None, authors: float | None) -> float | None:
    if new_authors is None or authors is None or authors <= 0:
        return None
    return new_authors / authors


def _rise_terms(x: ScoreInputs, c: ScoreCfg) -> dict[str, float]:
    new_share = new_author_share(x.new_authors, x.authors)
    terms = dict.fromkeys(RISE_TERMS, 0.0)
    if _known(x.attn_ratio, x.mentions_w):
        terms['attn_ratio'] = ramp(x.attn_ratio, 1.0, c.ratio_full) * \
            (1 - ramp(x.mentions_w, 0.0, c.high_level_mentions))
    if _known(x.attn_accel):
        terms['attn_accel'] = ramp(x.attn_accel, 0.0, c.accel_full)
    if _known(x.diffusion, x.diffusion_before):
        terms['diffusion_gain'] = ramp(x.diffusion - x.diffusion_before, 0.0, c.diffusion_gain_full)
    if new_share is not None:
        terms['new_authors'] = ramp(new_share, 0.0, c.new_author_share_full)
    if _known(x.disagreement):
        terms['disagreement'] = clip01(x.disagreement)
    terms['rs_turn'] = _rs_turn(x, c)
    terms['novelty'] = _novelty(x, c)
    return terms


def _rs_turn(x: ScoreInputs, c: ScoreCfg) -> float:
    if not _known(x.rs_change, x.rs_spy_5d, x.rs_spy_20d) or x.rs_spy_5d <= 0:
        return 0.0
    return ramp(x.rs_change, 0.0, c.rs_change_full) * \
        (1 - ramp(x.rs_spy_20d, c.rs_overextended_from, c.rs_overextended_full))


def _novelty(x: ScoreInputs, c: ScoreCfg) -> float:
    if x.reactivated:
        return 1.0
    return 0.0 if x.age_days is None else 1 - ramp(x.age_days, 0.0, c.novelty_days)


def _deceleration(x: ScoreInputs, c: ScoreCfg) -> float | None:
    share = peak_share(x.mentions_w, x.peak_mentions)
    drops = []
    if x.attn_ratio is not None:
        drops.append(ramp(1 - x.attn_ratio, 0.0, 1 - c.decel_full_ratio))
    if share is not None:
        drops.append(ramp(1 - share, 0.0, 1 - c.decel_full_peak_share))
    return max(drops) if drops else None


def _fade_terms(x: ScoreInputs, c: ScoreCfg) -> dict[str, float]:
    new_share = new_author_share(x.new_authors, x.authors)
    decel = _deceleration(x, c)
    terms = dict.fromkeys(FADE_TERMS, 0.0)
    if decel is not None and x.peak_mentions is not None:
        terms['decel_from_high'] = decel * ramp(x.peak_mentions, 0.0, c.high_level_mentions)
    if _known(x.diffusion) and new_share is not None:
        terms['saturation'] = clip01(x.diffusion) * (1 - ramp(new_share, 0.0, c.new_author_share_full))
    if _known(x.sentiment_extreme):
        terms['bullish_crowding'] = ramp(x.sentiment_extreme, c.extreme_from, 1.0)
    if _known(x.rs_change):
        terms['rs_weakening'] = ramp(-x.rs_change, 0.0, c.rs_change_full)
    if _known(x.age_days, x.mentions_w):
        terms['old_high'] = ramp(x.age_days, 0.0, c.old_days) * ramp(x.mentions_w, 0.0, c.high_level_mentions)
    return terms


def _weighted(terms: Mapping[str, float], weights: Mapping[str, float]) -> Score:
    contributions = {term: weights[term] * value for term, value in terms.items()}
    return Score(value=sum(contributions.values()), contributions=contributions)


def score_both(x: ScoreInputs, cfg: ScoreCfg) -> tuple[Score, Score]:
    """(rise, fade)."""
    return _weighted(_rise_terms(x, cfg), cfg.rise_weights), _weighted(_fade_terms(x, cfg), cfg.fade_weights)


def metric_contributions(rise: Score, fade: Score) -> dict[str, float]:
    """``ThemeMetric.contributions``: ``rise:<term>`` and ``fade:<term>``."""
    return {**{f'{Direction.RISE.value}:{t}': v for t, v in rise.contributions.items()},
            **{f'{Direction.FADE.value}:{t}': v for t, v in fade.contributions.items()}}


def direction_contributions(contributions: Mapping[str, float], direction: str) -> dict[str, float]:
    prefix = f'{direction}:'
    return {key[len(prefix):]: value for key, value in contributions.items() if key.startswith(prefix)}


def _pct(value: float | None, signed: bool = False) -> str:
    if value is None:
        return '—'
    return f'{value:+.1%}' if signed else f'{value:.0%}'


def _rs_turn_text(row: ThemeMetric) -> str:
    if row.rs_spy_20d is not None and row.rs_change is not None and \
            row.rs_spy_20d - row.rs_change <= 0 < row.rs_spy_20d:
        return '相对 SPY 强弱刚转正'
    return f'相对 SPY 强弱改善（{_pct(row.rs_change, signed=True)}）'


def _decel_text(row: ThemeMetric) -> str:
    return '关注度从高位回落' + ('' if row.attn_ratio is None else f'（短/长 {row.attn_ratio:.2f}）')


def _num(value: float | None, spec: str) -> str:
    return '—' if value is None else format(value, spec)


_TEXT: dict[str, Callable[[ThemeMetric], str]] = {
    'attn_ratio': lambda r: f'关注度加速 {_num(r.attn_ratio, ".1f")} 倍',
    'attn_accel': lambda r: f'加速度仍在上升（{_num(r.attn_accel, "+.2f")}）',
    'diffusion_gain': lambda r: f'向主流扩散（主流声音 {_pct(r.diffusion)}）',
    'new_authors': lambda r: f'新作者 {_num(r.new_authors, ".0f")} 位'
                             f'（占 {_pct(new_author_share(r.new_authors, r.authors))}）',
    'disagreement': lambda r: f'多空分歧大（看多 {_pct(r.sentiment)}）',
    'rs_turn': _rs_turn_text,
    'novelty': lambda r: '沉寂后重新激活' if r.reactivated else f'新主题（{_num(r.age_days, ".0f")} 天）',
    'decel_from_high': _decel_text,
    'saturation': lambda r: f'已全面主流化（主流声音 {_pct(r.diffusion)}），'
                            f'新作者少（占 {_pct(new_author_share(r.new_authors, r.authors))}）',
    'bullish_crowding': lambda r: f'观点一边倒看多（看多 {_pct(r.sentiment)}）',
    'rs_weakening': lambda r: f'相对 SPY 强弱转弱（{_pct(r.rs_change, signed=True)}）',
    'old_high': lambda r: f'老主题长期高位（{_num(r.age_days, ".0f")} 天）',
}


def reasons(row: ThemeMetric, direction: str, cfg: ScoreCfg) -> list[Reason]:
    """The ``max_reasons`` largest positive contributions of ``direction`` that reach
    ``min_reason_contribution``, largest first, each with its zh text."""
    ranked = sorted(direction_contributions(row.contributions, direction).items(),
                    key=lambda kv: (-kv[1], kv[0]))
    picked = [(term, value) for term, value in ranked
              if value > 0 and value >= cfg.min_reason_contribution and term in _TEXT]
    return [Reason(term=term, text=_TEXT[term](row), contribution=value)
            for term, value in picked[:cfg.max_reasons]]
