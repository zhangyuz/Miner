from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from celery.exceptions import SoftTimeLimitExceeded
from pymongo.database import Database

from intel.config import DEFAULTS
from intel.config.defaults import IntelSettings
from intel.contracts import (Call, Period, RoundResult, StageState, Theme, ThemeMetric, ThemeStage, ThemeStatus,
                             utcnow)
from intel.scoring import gdelt_breadth
from intel.scoring.attention import (RoundContext, age_days, attention_fields, attention_trend, floor_hour,
                                     is_reactivated, trend_rows, trend_start, update_hourly)
from intel.scoring.calls import decide_calls, trade_date_of
from intel.scoring.lifecycle import StageInputs, stage_for
from intel.scoring.price import METRIC_FIELDS, exchange_was_open, load_bars, load_bars_after, price_confirmation
from intel.scoring.scores import ScoreInputs, metric_contributions, score_both
from intel.store import find, get, insert_new, set_fields, upsert

log = logging.getLogger(__name__)

DAY = timedelta(hours=24)
SCORED_STATE = 'after_close_scored'
DATES_KEY = 'dates'
TOO_EARLY_NOTE = "after_close: run before today's after-close time; today not scored yet"
NOT_IN_YET_NOTE = 'after_close: no benchmark bar for the trade date yet; retried next run'
NOT_TRADING_NOTE = ('after_close: no benchmark bar for the trade date by the last evening run '
                    '(holiday, or bars very late: the next evening catches it up); not scored')
NO_BAR_ON_OPEN_DAY = 'after_close: no benchmark bar by the last evening run although the exchange was open'
NOT_READY_NOTE = 'after_close: basket bars below the ready coverage; retried next run'
PARTIAL_BARS_NOTE = 'after_close: scored at the final time with basket bars below the ready coverage'
NO_BASKET_NOTE = 'after_close: a theme qualified for a call but has no basket; no call'
THEME_FAILED = 'after_close: a theme failed; see the log'


@dataclass
class AfterCloseResult(RoundResult):
    scored: list[str] = field(default_factory=list)
    waiting: list[str] = field(default_factory=list)
    coverage: dict[str, float] = field(default_factory=dict)
    calls: list[str] = field(default_factory=list)
    stages: dict[str, str] = field(default_factory=dict)


def market_time(trade_date: str, hhmm: str, settings: IntelSettings) -> datetime:
    hour, minute = map(int, hhmm.split(':'))
    local = datetime.combine(datetime.strptime(trade_date, '%Y%m%d').date(), time(hour, minute),
                             ZoneInfo(settings.lifecycle.market_tz))
    return local.astimezone(timezone.utc).replace(tzinfo=None)


def close_as_of(trade_date: str, settings: IntelSettings) -> datetime:
    return floor_hour(market_time(trade_date, settings.cadence.after_close_time, settings))


def sessions(db: Database, until: str, count: int, settings: IntelSettings) -> list[str]:
    benchmark = settings.price.benchmark
    return [bar.date for bar in load_bars(db, [benchmark], until, count).get(benchmark, [])]


def scored_dates(db: Database) -> list[str]:
    state = get(db, StageState, name=SCORED_STATE)
    return list(state.data.get(DATES_KEY, [])) if state else []


def mark_scored(db: Database, trade_date: str, settings: IntelSettings = DEFAULTS) -> None:
    keep = settings.after_close.catch_up_sessions * 4
    dates = sorted({*scored_dates(db), trade_date})[-keep:]
    upsert(db, StageState(name=SCORED_STATE, data={DATES_KEY: dates}))


def bar_coverage(db: Database, trade_date: str, as_of: datetime, settings: IntelSettings) -> float:
    previous = [d for d in sessions(db, trade_date, 2, settings) if d < trade_date]
    if not previous:
        return 1.0
    themes = find(db, Theme, {'status': ThemeStatus.ACTIVE.value, 'first_seen': {'$lt': as_of}})
    bars = load_bars(db, {m.symbol for t in themes for m in t.basket}, trade_date, 2)
    dates_by_symbol = {sym: {b.date for b in got} for sym, got in bars.items()}
    trading = [dates for dates in dates_by_symbol.values() if previous[-1] in dates]
    if not trading:
        return 1.0
    return sum(1 for dates in trading if trade_date in dates) / len(trading)


def recent_peak(today: float | None, previous: Sequence[ThemeMetric], days: int) -> float | None:
    known = [v for v in (today, *(r.mentions_w for r in previous[:days - 1])) if v is not None]
    return max(known) if known else None


def lagged_diffusion(previous: Sequence[ThemeMetric], lag: int) -> float | None:
    return previous[lag - 1].diffusion if len(previous) >= lag else None


def day_ts(trade_date: str) -> datetime:
    return datetime.strptime(trade_date, '%Y%m%d')


class DayScorer:
    def __init__(self, db: Database, settings: IntelSettings, trade_date: str, as_of: datetime,
                 now: datetime, result: AfterCloseResult):
        self.db, self.settings, self.trade_date, self.as_of, self.now = db, settings, trade_date, as_of, now
        self.ts = day_ts(trade_date)
        self.result = result
        self.ctx = RoundContext(db, settings)

    def previous_rows(self, theme: Theme) -> list[ThemeMetric]:
        depth = max(self.settings.lifecycle.peak_lookback_days, self.settings.scores.diffusion_lag_days)
        return find(self.db, ThemeMetric, {'theme_id': theme.theme_id, 'period': Period.DAY.value,
                                           'ts': {'$lt': self.ts}}, sort=[('ts', -1)], limit=depth)

    def attention(self, theme: Theme) -> dict:
        cfg = self.settings.attention
        update_hourly(self.ctx, theme, self.as_of)
        start = self.as_of - DAY
        counts = self.ctx.data(theme, start, self.as_of).counts(start, self.as_of, cfg)
        trend = attention_trend(trend_rows(self.db, theme.theme_id, self.as_of, cfg),
                                floor_hour(theme.first_seen), self.as_of, cfg, self.ctx.covered_from,
                                self.ctx.quiet(trend_start(self.as_of, cfg), self.as_of))
        return attention_fields(theme, counts, trend, self.ctx.rss_total(start, self.as_of),
                                gdelt_breadth.share_for(self.ctx.gdelt, theme.theme_id, self.as_of),
                                self.as_of, cfg)

    def price(self, theme: Theme) -> dict:
        if not theme.basket:
            return dict.fromkeys(METRIC_FIELDS)
        return price_confirmation(self.db, theme.basket, self.trade_date, self.settings.price).metric_fields()

    def score(self, theme: Theme) -> None:
        fields = {**self.attention(theme), **self.price(theme)}
        previous = self.previous_rows(theme)
        previous_stage = previous[0].stage if previous else theme.stage
        peak = recent_peak(fields['mentions_w'], previous, self.settings.lifecycle.peak_lookback_days)
        diffusion_before = lagged_diffusion(previous, self.settings.scores.diffusion_lag_days)
        stage = stage_for(StageInputs(
            status=theme.status, age_days=fields['age_days'], mentions_w=fields['mentions_w'],
            authors=fields['authors'], diffusion=fields['diffusion'],
            sentiment_extreme=fields['sentiment_extreme'], attn_ratio=fields['attn_ratio'],
            peak_mentions=peak, previous=previous_stage), self.settings.lifecycle)
        rise, fade = score_both(ScoreInputs(
            mentions_w=fields['mentions_w'], authors=fields['authors'], new_authors=fields['new_authors'],
            diffusion=fields['diffusion'], diffusion_before=diffusion_before,
            disagreement=fields['disagreement'], sentiment=fields['sentiment'],
            sentiment_extreme=fields['sentiment_extreme'], attn_ratio=fields['attn_ratio'],
            attn_accel=fields['attn_accel'], rs_spy_5d=fields['rs_spy_5d'], rs_spy_20d=fields['rs_spy_20d'],
            rs_change=fields['rs_change'], age_days=fields['age_days'], reactivated=fields['reactivated'],
            peak_mentions=peak), self.settings.scores)
        row = ThemeMetric(theme_id=theme.theme_id, period=Period.DAY, ts=self.ts, stage=stage, **fields,
                          rise_score=rise.value, fade_score=fade.value,
                          contributions=metric_contributions(rise, fade), basket=theme.basket)
        upsert(self.db, row)
        self.result.saved += 1
        self.call(theme, row, previous_stage)
        self.set_stage(theme, stage)

    def cooled(self, theme: Theme) -> frozenset[str]:
        window = self.settings.calls.stage_call_cooldown_sessions
        if not window:
            return frozenset()
        before = [d for d in sessions(self.db, self.trade_date, window + 1, self.settings) if d < self.trade_date]
        if not before:
            return frozenset()
        recent = find(self.db, Call, {'theme_id': theme.theme_id,
                                      'trade_date': {'$gte': before[-window:][0], '$ne': self.trade_date}})
        return frozenset(c.direction for c in recent)

    def call(self, theme: Theme, row: ThemeMetric, previous_stage: str | None) -> None:
        for decision in decide_calls(theme, row, previous_stage, self.trade_date, self.as_of, self.now,
                                     self.settings, self.cooled(theme)):
            if decision.call is None:
                log.info('theme %s qualified for a %s call without a basket', theme.theme_id,
                         decision.direction)
                if NO_BASKET_NOTE not in self.result.skipped:
                    self.result.skip(NO_BASKET_NOTE)
            elif insert_new(self.db, [decision.call]):
                self.result.calls.append(f'{theme.theme_id}:{decision.direction}')

    def newer_row_exists(self, theme: Theme) -> bool:
        return bool(find(self.db, ThemeMetric, {'theme_id': theme.theme_id, 'period': Period.DAY.value,
                                                'ts': {'$gt': self.ts}}, limit=1))

    def set_stage(self, theme: Theme, stage: str) -> None:
        self.result.stages[theme.theme_id] = stage
        if theme.stage != stage and not self.newer_row_exists(theme):
            set_fields(self.db, Theme, {'theme_id': theme.theme_id}, stage=stage)

    def dormant(self, theme: Theme) -> None:
        if theme.stage == ThemeStage.DORMANT.value:
            return
        upsert(self.db, ThemeMetric(
            theme_id=theme.theme_id, period=Period.DAY, ts=self.ts, stage=ThemeStage.DORMANT,
            age_days=age_days(theme.first_seen, self.as_of),
            reactivated=is_reactivated(theme.reactivated_at, self.as_of, self.settings.attention)))
        self.result.saved += 1
        self.set_stage(theme, ThemeStage.DORMANT.value)


def _score_date(db: Database, settings: IntelSettings, trade_date: str, now: datetime,
                result: AfterCloseResult) -> None:
    as_of = close_as_of(trade_date, settings)
    day = DayScorer(db, settings, trade_date, as_of, now, result)
    live = {'status': {'$in': [ThemeStatus.ACTIVE.value, ThemeStatus.DORMANT.value]},
            'first_seen': {'$lt': as_of}}
    failed = False
    for theme in find(db, Theme, live, sort=[('theme_id', 1)]):
        try:
            if theme.status == ThemeStatus.DORMANT.value:
                day.dormant(theme)
            else:
                day.score(theme)
        except SoftTimeLimitExceeded:
            raise
        except Exception:  # pylint: disable=broad-exception-caught
            log.exception('after-close scoring failed for %s', theme.theme_id)
            failed = True
    if failed:
        if THEME_FAILED not in result.errors:
            result.fail(THEME_FAILED)
        if now < market_time(trade_date, settings.after_close.last_run_time, settings):
            return
        if THEME_FAILED not in result.skipped:
            result.skip(THEME_FAILED)
    mark_scored(db, trade_date, settings)
    result.scored.append(trade_date)


def _wait(result: AfterCloseResult, note: str) -> None:
    log.info(note)
    result.waiting.append(note)


def _no_benchmark_bar(db: Database, settings: IntelSettings, trade_date: str, now: datetime,
                      result: AfterCloseResult) -> None:
    benchmark = settings.price.benchmark
    proven = bool(load_bars_after(db, [benchmark], trade_date, 1).get(benchmark))
    if proven or now >= market_time(trade_date, settings.after_close.last_run_time, settings):
        if exchange_was_open(db, trade_date):
            result.fail(NO_BAR_ON_OPEN_DAY)
        else:
            result.skip(NOT_TRADING_NOTE)
    else:
        _wait(result, NOT_IN_YET_NOTE)


def _note_today(db: Database, today: str, session_dates: list[str], now: datetime, settings: IntelSettings,
                result: AfterCloseResult) -> None:
    if now < close_as_of(today, settings):
        _wait(result, TOO_EARLY_NOTE)
    elif today not in session_dates:
        _no_benchmark_bar(db, settings, today, now, result)


def due_dates(db: Database, settings: IntelSettings, now: datetime, result: AfterCloseResult) -> list[str]:
    today = trade_date_of(now, settings)
    found = sessions(db, today, settings.after_close.catch_up_sessions, settings)
    _note_today(db, today, found, now, settings, result)
    passed = [d for d in found if close_as_of(d, settings) <= now]
    done = scored_dates(db)
    return [d for d in passed if d > done[0] and d not in done] if done else passed[-1:]


def _ready(db: Database, settings: IntelSettings, trade_date: str, now: datetime,
           result: AfterCloseResult) -> bool:
    coverage = bar_coverage(db, trade_date, close_as_of(trade_date, settings), settings)
    result.coverage[trade_date] = coverage
    if coverage >= settings.after_close.min_bar_coverage:
        return True
    if now < market_time(trade_date, settings.after_close.final_time, settings):
        _wait(result, NOT_READY_NOTE)
        return False
    log.warning('after-close %s scored with %.0f%% of basket bars', trade_date, coverage * 100)
    if PARTIAL_BARS_NOTE not in result.skipped:
        result.skip(PARTIAL_BARS_NOTE)
    return True


def run_after_close_round(db: Database, settings: IntelSettings, now: datetime | None = None,
                          trade_date: str | None = None) -> AfterCloseResult:
    now = now or utcnow()
    result = AfterCloseResult()
    if trade_date is None:
        dates = due_dates(db, settings, now, result)
    elif now < close_as_of(trade_date, settings):
        _wait(result, TOO_EARLY_NOTE)
        dates = []
    elif trade_date not in sessions(db, trade_date, 1, settings):
        _no_benchmark_bar(db, settings, trade_date, now, result)
        dates = []
    else:
        dates = [trade_date]
    for due in dates:
        if not _ready(db, settings, due, now, result):
            break
        _score_date(db, settings, due, now, result)
    return result
