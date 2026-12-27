"""Day-by-day replay of the curated themes (WP6.2; calib plan rulings 18-20).

For every benchmark session D the replay rebuilds what the after-close round would have seen at D's
``as_of``: GDELT's gated daily share of the UTC days up to D-1 as the only attention input, price confirmation
from the bars up to D, the WP5.3 stage, scores and calls. Two rule sets: ``production`` runs the live functions
verbatim on the inputs GDELT can observe; ``gdelt`` lets emerging rest on ``attn_ratio`` alone, scores
level-neutral inputs (ruling 23) and rescales each score over its observable terms. Forward excess uses only
bars after D. Nothing here reads Mongo.
"""
from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Literal

from intel.config.defaults import AttentionCfg, IntelSettings, ScoreCfg
from intel.contracts import BasketMember, Direction, Period, Theme, ThemeMetric, ThemeStage, ThemeStatus
from intel.evaluate.replay_data import ReplayTheme, theme_id
from intel.ingest.gdelt import VolumePoint
from intel.scoring.attention import Trend, series_trend
from intel.scoring.calls import decide_calls
from intel.scoring.daily import close_as_of, day_ts
from intel.scoring.gdelt_breadth import gated_share
from intel.scoring.lifecycle import StageInputs, stage_for
from intel.scoring.price import Bar, ForwardExcess, basket_weights, confirm_with, forward_excess_from_bars
from intel.scoring.scores import Score, ScoreInputs, metric_contributions, score_both

DAY = timedelta(days=1)
PRODUCTION, GDELT = 'production', 'gdelt'
Rules = Literal['production', 'gdelt']
OBSERVABLE = {Direction.RISE.value: ('attn_ratio', 'attn_accel', 'rs_turn'),
              Direction.FADE.value: ('decel_from_high', 'rs_weakening')}
SIGN = {Direction.RISE.value: 1, Direction.FADE.value: -1}


class BarIndex:
    """Daily bars held in memory (oldest first per symbol), cut the way ``load_bars`` and
    ``load_span`` cut them."""

    def __init__(self, bars: Mapping[str, Sequence[Bar]]):
        self._bars = {sym: list(seq) for sym, seq in bars.items()}
        self._dates = {sym: [b.date for b in seq] for sym, seq in self._bars.items()}

    def dates(self, symbol: str) -> list[str]:
        return self._dates.get(symbol, [])

    def upto(self, symbols: Iterable[str], until: str, count: int) -> dict[str, list[Bar]]:
        """The newest ``count`` bars dated ``until`` or before."""
        out = {}
        for sym in symbols:
            end = bisect_right(self.dates(sym), until)
            if end:
                out[sym] = self._bars[sym][max(0, end - count):end]
        return out

    def span(self, symbols: Iterable[str], first: str, last: str) -> dict[str, list[Bar]]:
        """The bars dated ``first`` through ``last``."""
        out = {}
        for sym in symbols:
            dates = self.dates(sym)
            got = self._bars.get(sym, [])[bisect_left(dates, first):bisect_right(dates, last)]
            if got:
                out[sym] = got
        return out


def equal_basket(theme: ReplayTheme, settings: IntelSettings) -> list[BasketMember]:
    return basket_weights(dict.fromkeys(theme.basket, 1.0), max_weight=settings.theme.basket_max_weight)


def theme_contract(theme: ReplayTheme, settings: IntelSettings, first_seen: datetime) -> Theme:
    return Theme(theme_id=theme_id(theme.key), name_zh=theme.name_zh, name_en=theme.name_en,
                 keywords=theme.keywords, basket=equal_basket(theme, settings), first_seen=first_seen,
                 last_active=first_seen)


def daily_shares(points: Sequence[VolumePoint], first: datetime, last: datetime,
                 cfg: AttentionCfg) -> dict[datetime, float | None]:
    """The gated share (``gdelt_breadth.gated_share``) of every UTC day from ``first`` through ``last``."""
    out = {}
    day = first
    while day <= last:
        out[day] = gated_share(points, day, cfg)
        day += DAY
    return out


def share_day(as_of: datetime) -> datetime:
    """The UTC day whose share a row at ``as_of`` reads (``gdelt_breadth.share_for``)."""
    return (as_of - DAY).replace(hour=0, minute=0, second=0, microsecond=0)


def attention_on(shares: Mapping[datetime, float | None], as_of: datetime,
                 settings: IntelSettings) -> tuple[float | None, float | None, Trend]:
    """(share, ``mentions_w``, trend) at ``as_of``: the share of the UTC day before ``as_of``'s date scaled by
    ``replay.share_scale``, and the trend of the ``baseline_days + 1`` daily values ending that day (days whose
    share is None are left out, like quiet hours). Always seeded: a replay theme existed before its data
    starts, so the start of the data is not a surge."""
    cfg, scale = settings.attention, settings.replay.share_scale
    last = share_day(as_of)
    window = [last - n * DAY for n in range(cfg.baseline_days, -1, -1)]
    values = [shares[d] * scale for d in window if shares.get(d) is not None]
    share = shares.get(last)
    trend = series_trend(values, seeded=True, cfg=cfg, steps_per_day=1)
    return share, None if share is None else share * scale, trend


@dataclass(frozen=True)
class Day:
    """One theme on one session, before the stage: what does not depend on the previous stage. ``rise``/``fade``:
    production scores; ``gdelt_rise``/``gdelt_fade``: scores from level-neutral inputs (``level_neutral``)."""
    trade_date: str
    as_of: datetime
    stage_inputs: StageInputs
    rise: Score
    fade: Score
    gdelt_rise: Score
    gdelt_fade: Score
    row: ThemeMetric


def level_neutral(x: ScoreInputs, cfg: ScoreCfg) -> tuple[ScoreInputs, ScoreInputs]:
    """(rise, fade) inputs without the level terms (calib plan ruling 23): GDELT share times ``share_scale`` is not
    our weighted-mention level, so the rise ``attn_ratio`` term is not damped by it (``mentions_w`` 0) and the
    fade ``decel_from_high`` level factor is 1 (today and the peak rescaled so the peak is
    ``high_level_mentions``; the share of the peak is kept)."""
    rise = replace(x, mentions_w=0.0) if x.mentions_w is not None else x
    if x.mentions_w is None or not x.peak_mentions:
        return rise, x
    factor = cfg.high_level_mentions / x.peak_mentions
    return rise, replace(x, mentions_w=x.mentions_w * factor, peak_mentions=cfg.high_level_mentions)


def rescaled(score: Score, weights: Mapping[str, float], direction: str) -> float:
    """``score`` over the weights of the terms GDELT and bars can observe (calib plan ruling 19)."""
    terms = OBSERVABLE[direction]
    return sum(score.contributions[t] for t in terms) / sum(weights[t] for t in terms)


def prepare_days(theme: ReplayTheme, shares: Mapping[datetime, float | None], bars: BarIndex,
                 trade_dates: Sequence[str], settings: IntelSettings) -> list[Day]:
    basket = equal_basket(theme, settings)
    tid = theme_id(theme.key)
    load = bars.upto
    lookback = settings.lifecycle.peak_lookback_days
    recent: list[float | None] = []
    out = []
    for trade_date in trade_dates:
        as_of = close_as_of(trade_date, settings)
        share, mentions, trend = attention_on(shares, as_of, settings)
        price = confirm_with(load, basket, trade_date, settings.price).metric_fields()
        recent = [*recent, mentions][-lookback:]
        known = [v for v in recent if v is not None]
        peak = max(known) if known else None
        stage_inputs = StageInputs(status=ThemeStatus.ACTIVE.value, age_days=None, mentions_w=mentions,
                                   authors=None, diffusion=None, sentiment_extreme=None,
                                   attn_ratio=trend.attn_ratio, peak_mentions=peak, previous=None)
        score_inputs = ScoreInputs(
            mentions_w=mentions, authors=None, new_authors=None, diffusion=None, diffusion_before=None,
            disagreement=None, sentiment=None, sentiment_extreme=None, attn_ratio=trend.attn_ratio,
            attn_accel=trend.attn_accel, rs_spy_5d=price['rs_spy_5d'], rs_spy_20d=price['rs_spy_20d'],
            rs_change=price['rs_change'], age_days=None, reactivated=None, peak_mentions=peak)
        rise, fade = score_both(score_inputs, settings.scores)
        neutral_rise, neutral_fade = level_neutral(score_inputs, settings.scores)
        gdelt_rise = score_both(neutral_rise, settings.scores)[0]
        gdelt_fade = score_both(neutral_fade, settings.scores)[1]
        row = ThemeMetric(theme_id=tid, period=Period.DAY, ts=day_ts(trade_date), mentions_w=mentions,
                          gdelt_volume=share, attn_ratio=trend.attn_ratio, attn_accel=trend.attn_accel,
                          attn_z30=trend.attn_z30, **price, rise_score=rise.value, fade_score=fade.value,
                          contributions=metric_contributions(rise, fade))
        out.append(Day(trade_date, as_of, stage_inputs, rise, fade, gdelt_rise, gdelt_fade, row))
    return out


def stage_of(inputs: StageInputs, settings: IntelSettings, rules: Rules) -> str:
    """Production ``stage_for``; the ``gdelt`` rules add emerging on ``attn_ratio`` alone when the fading
    rule does not match (a stage kept from the day before does not block it)."""
    cfg = settings.lifecycle
    stage = stage_for(inputs, cfg)
    if rules == GDELT and inputs.attn_ratio is not None and inputs.attn_ratio >= cfg.emerging_min_ratio \
            and stage_for(replace(inputs, previous=None), cfg) != ThemeStage.FADING.value:
        return ThemeStage.EMERGING.value
    return stage


def scored_row(day: Day, stage: str, settings: IntelSettings, rules: Rules) -> ThemeMetric:
    if rules == PRODUCTION:
        return day.row.model_copy(update={'stage': stage})
    weights = settings.scores
    return day.row.model_copy(update={
        'stage': stage,
        'rise_score': rescaled(day.gdelt_rise, weights.rise_weights, Direction.RISE.value),
        'fade_score': rescaled(day.gdelt_fade, weights.fade_weights, Direction.FADE.value),
        'contributions': metric_contributions(day.gdelt_rise, day.gdelt_fade)})


@dataclass(frozen=True)
class ReplayCall:
    """``trigger``: ``score`` when the score reached the direction's minimum, else ``stage`` (a stage
    change alone)."""
    key: str
    trade_date: str
    direction: str
    stage: str
    score: float
    trigger: str


def _min_score(direction: str, settings: IntelSettings) -> float:
    calls = settings.calls
    return calls.rise_min_score if direction == Direction.RISE.value else calls.fade_min_score


def replay_calls(theme: ReplayTheme, days: Sequence[Day], settings: IntelSettings, rules: Rules,
                 first_seen: datetime) -> tuple[list[ReplayCall], list[str]]:
    """The calls ``decide_calls`` makes over ``days`` (oldest first, consecutive sessions), with the
    production cooldown, and each day's stage."""
    contract = theme_contract(theme, settings, first_seen)
    window = settings.calls.stage_call_cooldown_sessions
    previous = ThemeStage.NASCENT.value
    last_call: dict[str, int] = {}
    calls, stages = [], []
    for i, day in enumerate(days):
        stage = stage_of(replace(day.stage_inputs, previous=previous), settings, rules)
        row = scored_row(day, stage, settings, rules)
        cooled = frozenset(d for d, j in last_call.items() if i - j <= window)
        for decision in decide_calls(contract, row, previous, day.trade_date, day.as_of, day.as_of, settings,
                                     cooled):
            call = decision.call
            last_call[decision.direction] = i
            trigger = 'score' if call.score >= _min_score(call.direction, settings) else 'stage'
            calls.append(ReplayCall(theme.key, day.trade_date, call.direction, stage, call.score, trigger))
        stages.append(stage)
        previous = stage
    return calls, stages


def streak_starts(calls: Sequence[ReplayCall], trade_dates: Sequence[str], gap: int) -> list[ReplayCall]:
    """The calls with no call of the same theme and direction in the ``gap`` sessions before them (a
    streak of daily calls counts once)."""
    index = {d: i for i, d in enumerate(trade_dates)}
    last: dict[tuple[str, str], int] = {}
    out = []
    for call in sorted(calls, key=lambda c: (c.trade_date, c.key, c.direction)):
        i = index[call.trade_date]
        key = (call.key, call.direction)
        if key not in last or i - last[key] > gap:
            out.append(call)
        last[key] = i
    return out


def forward_on(basket: Sequence[BasketMember], bars: BarIndex, trade_date: str, horizon: int,
               settings: IntelSettings) -> ForwardExcess:
    """Basket excess over the benchmark from ``trade_date``'s close to the ``horizon``-th session after it
    (``price.forward_excess_from_bars``; only bars after ``trade_date`` are read past the base)."""
    cfg = settings.price
    sessions = bars.dates(cfg.benchmark)
    after = bisect_right(sessions, trade_date)
    if not after or after + horizon > len(sessions):
        return ForwardExcess(value=None, members=len(basket))
    symbols = {m.symbol for m in basket} | {cfg.benchmark}
    span = bars.span(symbols, sessions[after - 1], sessions[after + horizon - 1])
    return forward_excess_from_bars(basket, span, trade_date, horizon, cfg)
