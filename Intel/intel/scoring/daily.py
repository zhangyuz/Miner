from __future__ import annotations

import logging
from collections.abc import Sequence
from datetime import datetime, timedelta

from celery.exceptions import SoftTimeLimitExceeded
from pymongo.database import Database

from intel.config import LAST_EVENING_RUN, IntelSettings
from intel.contracts import (Call, Period, RoundResult, StageState, Theme, ThemeMetric, ThemeStage, ThemeStatus,
                             utcnow)
from intel.market_time import day_of, trade_date, utc_at
from intel.scoring import gdelt_breadth
from intel.scoring.attention import (RoundContext, age_days, attention_fields, attention_trend, floor_hour,
                                     is_reactivated, trend_rows, trend_start, update_hourly)
from intel.scoring.calls import decide_calls
from intel.scoring.lifecycle import PEAK_LOOKBACK_DAYS, StageInputs, stage_for
from intel.scoring.price import BENCHMARK, exchange_was_open, load_bars, load_bars_after, price_confirmation
from intel.scoring.scores import DIFFUSION_LAG_DAYS, ScoreInputs, metric_contributions, score_both
from intel.store import find, get, insert_new, set_fields, upsert

log = logging.getLogger(__name__)

MIN_BAR_COVERAGE = 0.95
FINAL_TIME = '21:45'
CATCH_UP_SESSIONS = 5
SCORED_DATES_KEPT = 20

DAY = timedelta(hours=24)
SCORED_STATE = 'after_close_scored'
DATES_KEY = 'dates'
NOT_TRADING_NOTE = ('after_close: no benchmark bar for the trade date by the last evening run '
                    '(holiday, or bars very late: the next evening catches it up); not scored')
NO_BAR_ON_OPEN_DAY = 'after_close: no benchmark bar by the last evening run although the exchange was open'
PARTIAL_BARS_NOTE = 'after_close: scored at the final time with basket bars below the ready coverage'
THEME_FAILED = 'after_close: a theme failed; see the log'


def close_as_of(day: str, settings: IntelSettings) -> datetime:
    return floor_hour(utc_at(day_of(day), settings.cadence.after_close_time))


def sessions(db: Database, until: str, count: int) -> list[str]:
    return [bar.date for bar in load_bars(db, [BENCHMARK], until, count).get(BENCHMARK, [])]


def scored_dates(db: Database) -> list[str]:
    state = get(db, StageState, name=SCORED_STATE)
    return state.data.get(DATES_KEY, []) if state else []


def mark_scored(db: Database, day: str) -> None:
    upsert(db, StageState(name=SCORED_STATE, data={
        DATES_KEY: sorted({*scored_dates(db), day})[-SCORED_DATES_KEPT:]}))


def day_ts(day: str) -> datetime:
    return datetime.strptime(day, '%Y%m%d')


def _past_sessions(db: Database, day: str, count: int) -> list[str]:
    return [d for d in sessions(db, day, count + 1) if d < day][-count:]


def bar_coverage(db: Database, day: str, as_of: datetime) -> float:
    """Of the basket members that traded the session before, the share whose bar of the day is in."""
    themes = find(db, Theme, {'status': ThemeStatus.ACTIVE.value, 'first_seen': {'$lt': as_of}})
    bars = load_bars(db, {m.symbol for t in themes for m in t.basket}, day, 2)
    before = _past_sessions(db, day, 1)
    trading = [dates for got in bars.values() if before and before[0] in (dates := {b.date for b in got})]
    return sum(day in dates for dates in trading) / len(trading) if trading else 1.0


class DayScorer:
    def __init__(self, db: Database, settings: IntelSettings, day: str, now: datetime):
        self.db, self.settings, self.day, self.now = db, settings, day, now
        self.ts, self.as_of = day_ts(day), close_as_of(day, settings)
        self.ctx = RoundContext(db, settings)

    def _attention(self, theme: Theme) -> dict:
        cfg, start = self.settings.attention, self.as_of - DAY
        update_hourly(self.ctx, theme, self.as_of)
        counts = self.ctx.data(theme, start, self.as_of).counts(start, self.as_of)
        trend = attention_trend(trend_rows(self.db, theme.theme_id, self.as_of), floor_hour(theme.first_seen),
                                self.as_of, cfg, self.ctx.covered_from,
                                self.ctx.quiet(trend_start(self.as_of), self.as_of))
        return attention_fields(theme, counts, trend, self.ctx.rss_total(start, self.as_of),
                                gdelt_breadth.share_for(self.ctx.gdelt, theme.theme_id, self.as_of), self.as_of)

    def _previous_rows(self, theme: Theme) -> list[ThemeMetric]:
        return find(self.db, ThemeMetric, {'theme_id': theme.theme_id, 'period': Period.DAY.value,
                                           'ts': {'$lt': self.ts}}, sort=[('ts', -1)], limit=PEAK_LOOKBACK_DAYS)

    def score(self, theme: Theme) -> None:
        if theme.status == ThemeStatus.DORMANT:
            self._mark_dormant(theme)
            return
        fields = {**self._attention(theme), **price_confirmation(self.db, theme.basket, self.day)}
        previous = self._previous_rows(theme)
        previous_stage = previous[0].stage if previous else theme.stage
        inputs = score_inputs(fields, previous)
        stage = stage_for(StageInputs(
            status=theme.status, age_days=inputs.age_days, mentions_w=inputs.mentions_w, authors=inputs.authors,
            diffusion=inputs.diffusion, sentiment_extreme=inputs.sentiment_extreme, attn_ratio=inputs.attn_ratio,
            peak_mentions=inputs.peak_mentions, previous=previous_stage), self.settings.lifecycle)
        rise, fade = score_both(inputs, self.settings.scores)
        row = ThemeMetric(theme_id=theme.theme_id, period=Period.DAY, ts=self.ts, stage=stage, **fields,
                          rise_score=rise.value, fade_score=fade.value,
                          contributions=metric_contributions(rise, fade), basket=theme.basket)
        upsert(self.db, row)
        insert_new(self.db, decide_calls(theme, row, previous_stage, self.as_of, self.now, self.settings,
                                         self._cooled(theme)))
        self._set_stage(theme, stage)

    def _cooled(self, theme: Theme) -> frozenset[str]:
        window = self.settings.calls.stage_call_cooldown_sessions
        before = _past_sessions(self.db, self.day, window) if window else []
        recent = find(self.db, Call, {'theme_id': theme.theme_id,
                                      'trade_date': {'$gte': before[0], '$ne': self.day}}) if before else []
        return frozenset(c.direction for c in recent)

    def _set_stage(self, theme: Theme, stage: str) -> None:
        newer = find(self.db, ThemeMetric, {'theme_id': theme.theme_id, 'period': Period.DAY.value,
                                            'ts': {'$gt': self.ts}}, limit=1)
        if theme.stage != stage and not newer:
            set_fields(self.db, Theme, {'theme_id': theme.theme_id}, stage=stage)

    def _mark_dormant(self, theme: Theme) -> None:
        if theme.stage == ThemeStage.DORMANT:
            return
        upsert(self.db, ThemeMetric(
            theme_id=theme.theme_id, period=Period.DAY, ts=self.ts, stage=ThemeStage.DORMANT,
            age_days=age_days(theme.first_seen, self.as_of),
            reactivated=is_reactivated(theme.reactivated_at, self.as_of)))
        self._set_stage(theme, ThemeStage.DORMANT.value)


def score_inputs(fields: dict, previous: Sequence[ThemeMetric]) -> ScoreInputs:
    known = [v for v in (fields['mentions_w'], *(r.mentions_w for r in previous[:PEAK_LOOKBACK_DAYS - 1]))
             if v is not None]
    before = previous[DIFFUSION_LAG_DAYS - 1].diffusion if len(previous) >= DIFFUSION_LAG_DAYS else None
    return ScoreInputs(peak_mentions=max(known, default=None), diffusion_before=before,
                       **{name: fields[name] for name in ScoreInputs.__dataclass_fields__ if name in fields})


def _score_day(db: Database, settings: IntelSettings, day: str, now: datetime, result: RoundResult) -> None:
    scorer, failed = DayScorer(db, settings, day, now), False
    live = {'status': {'$in': [ThemeStatus.ACTIVE.value, ThemeStatus.DORMANT.value]},
            'first_seen': {'$lt': scorer.as_of}}
    for theme in find(db, Theme, live, sort=[('theme_id', 1)]):
        try:
            scorer.score(theme)
            result.saved += 1
        except SoftTimeLimitExceeded:
            raise
        except Exception:  # pylint: disable=broad-exception-caught
            log.exception('after-close scoring of %s failed for %s', day, theme.theme_id)
            failed = True
    if failed:
        result.fail(THEME_FAILED)
    if not failed or now >= utc_at(day_of(day), LAST_EVENING_RUN):
        mark_scored(db, day)


def _missing_bar(db: Database, today: str, now: datetime, result: RoundResult) -> None:
    later_bar = load_bars_after(db, [BENCHMARK], today, 1)
    if not later_bar and now < utc_at(day_of(today), LAST_EVENING_RUN):
        log.info('after_close: no benchmark bar for %s yet', today)
    elif exchange_was_open(db, today):
        result.fail(NO_BAR_ON_OPEN_DAY)
    else:
        result.skip(NOT_TRADING_NOTE)


def due_days(db: Database, settings: IntelSettings, now: datetime) -> list[str]:
    passed = [d for d in sessions(db, trade_date(now), CATCH_UP_SESSIONS) if close_as_of(d, settings) <= now]
    done = scored_dates(db)
    return [d for d in passed if d > done[0] and d not in done] if done else passed[-1:]


def run_after_close_round(db: Database, settings: IntelSettings, now: datetime | None = None) -> RoundResult:
    now, result = now or utcnow(), RoundResult()
    today = trade_date(now)
    if now >= close_as_of(today, settings) and today not in sessions(db, today, 1):
        _missing_bar(db, today, now, result)
    for day in due_days(db, settings, now):
        coverage = bar_coverage(db, day, close_as_of(day, settings))
        if coverage < MIN_BAR_COVERAGE:
            if now < utc_at(day_of(day), FINAL_TIME):
                log.info('after_close: %.0f%% of the basket bars of %s are in; waiting', coverage * 100, day)
                break
            result.skip(PARTIAL_BARS_NOTE)
        _score_day(db, settings, day, now, result)
    return result
