"""Forward grading of calls (WP6.1; spec §6 前瞻记录; plan ruling 14).

Each call is graded 5 and 20 trading sessions after its trade date: basket return minus benchmark return
from the call-date close (``scoring.price.forward_excess``: the end bar is strictly after the call date, so
nothing the call could not know is used as its base; a window not yet elapsed, or whose benchmark bar is still
missing on its first or last session, is not graded). A catch-up
call is graded from the close of the market date it was created on (``grade_base_date``). A grade
is stored when every member is priced, or, once the benchmark has ``calls.grade_grace_sessions`` more
sessions after the window end, with partial coverage (fixed skip note, never silently). A call still below
``price.min_coverage`` by then can never be graded: its grade time is stored with the excess None and a fixed
skip note (calib plan ruling 14). Graded calls are never graded again; calls older than
``calls.max_grade_age_days`` are left.
"""
from __future__ import annotations

import logging
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta
from statistics import fmean

from pymongo.database import Database

from intel.config.defaults import IntelSettings
from intel.contracts import Call, Direction, RoundResult, utcnow
from intel.scoring.calls import trade_date_of
from intel.scoring.price import ForwardExcess, forward_excess, load_bars_after
from intel.store import find, set_fields

log = logging.getLogger(__name__)

HORIZONS = {5: ('excess_5d', 'graded_5d_at'), 20: ('excess_20d', 'graded_20d_at')}
PARTIAL_NOTE = 'grade_calls: a grade with partial basket coverage was stored after the grace sessions'
UNGRADABLE_NOTE = ('grade_calls: a call stayed below the price coverage after the grace sessions; '
                   'closed without a grade')
ALL_STAGES = 'all'


def _grace_passed(db: Database, fx: ForwardExcess, settings: IntelSettings) -> bool:
    grace = settings.calls.grade_grace_sessions
    benchmark = settings.price.benchmark
    later = load_bars_after(db, [benchmark], fx.end_date, grace).get(benchmark, []) if grace else []
    return len(later) >= grace


def grade_base_date(call: Call, settings: IntelSettings) -> str:
    """The date whose close a call is graded from: its trade date, or for a catch-up call the market date it
    was created on (what the owner could act on; calib plan ruling 3)."""
    return max(call.trade_date, trade_date_of(call.created_at, settings))


def _close_ungradable(db: Database, call: Call, horizon: int, fx: ForwardExcess, now: datetime,
                      result: RoundResult) -> None:
    log.warning('call %s/%s/%s closed ungraded at %dd: %d of %d members priced (%s)', call.theme_id,
                call.trade_date, call.direction, horizon, fx.used, fx.members, fx.excluded)
    if UNGRADABLE_NOTE not in result.skipped:
        result.skip(UNGRADABLE_NOTE)
    set_fields(db, Call, {'theme_id': call.theme_id, 'trade_date': call.trade_date, 'direction': call.direction},
               **{HORIZONS[horizon][1]: now})


def _grade(db: Database, settings: IntelSettings, call: Call, horizon: int, now: datetime,
           result: RoundResult) -> None:
    value_field, at_field = HORIZONS[horizon]
    if getattr(call, at_field) is not None:
        return
    fx = forward_excess(db, call.basket, grade_base_date(call, settings), horizon, settings.price)
    if fx.value is None:
        if fx.end_date is not None and _grace_passed(db, fx, settings):
            _close_ungradable(db, call, horizon, fx, now, result)
        return
    if not fx.complete:
        if not _grace_passed(db, fx, settings):
            return
        log.warning('call %s/%s/%s graded at %dd with %d of %d members (%s)', call.theme_id, call.trade_date,
                    call.direction, horizon, fx.used, fx.members, fx.excluded)
        if PARTIAL_NOTE not in result.skipped:
            result.skip(PARTIAL_NOTE)
    set_fields(db, Call, {'theme_id': call.theme_id, 'trade_date': call.trade_date,
                          'direction': call.direction}, **{value_field: fx.value, at_field: now})
    result.saved += 1


def run_grade_calls_round(db: Database, settings: IntelSettings, now: datetime | None = None) -> RoundResult:
    """Grade every due horizon of the recent ungraded calls. ``saved`` = grades stored."""
    now = now or utcnow()
    oldest = (now - timedelta(days=settings.calls.max_grade_age_days)).strftime('%Y%m%d')
    ungraded = [{at_field: None} for _, at_field in HORIZONS.values()]
    result = RoundResult()
    for call in find(db, Call, {'trade_date': {'$gte': oldest}, '$or': ungraded}, sort=[('trade_date', 1)]):
        for horizon in HORIZONS:
            _grade(db, settings, call, horizon, now, result)
    return result


@dataclass(frozen=True)
class HitRate:
    """Graded calls, those that went the called way (rise: excess > 0; fade: excess < 0), mean excess."""
    calls: int
    hits: int
    mean_excess: float | None

    @property
    def rate(self) -> float | None:
        return self.hits / self.calls if self.calls else None


def _hit(direction: str, excess: float) -> bool:
    return excess > 0 if direction == Direction.RISE.value else excess < 0


def hit_rates(calls: Iterable[Call], horizon: int) -> dict[tuple[str, str], HitRate]:
    """Hit rates of graded calls at ``horizon`` by (direction, stage) and (direction, 'all')."""
    if horizon not in HORIZONS:
        raise ValueError(f'calls are graded at {sorted(HORIZONS)} sessions, not {horizon}')
    value_field = HORIZONS[horizon][0]
    groups: dict[tuple[str, str], list[tuple[str, float]]] = defaultdict(list)
    for call in calls:
        excess = getattr(call, value_field)
        if excess is not None:
            for key in ((call.direction, call.stage), (call.direction, ALL_STAGES)):
                groups[key].append((call.direction, excess))
    return {key: HitRate(calls=len(rows), hits=sum(_hit(d, e) for d, e in rows),
                         mean_excess=fmean(e for _, e in rows))
            for key, rows in groups.items()}
