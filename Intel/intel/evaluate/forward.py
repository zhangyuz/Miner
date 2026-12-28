from __future__ import annotations

import logging
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta
from statistics import fmean

from pymongo.database import Database

from intel.config import IntelSettings
from intel.contracts import Call, Direction, RoundResult, utcnow
from intel.market_time import trade_date
from intel.scoring.price import BENCHMARK, forward_excess, load_bars_after
from intel.store import find, set_fields

log = logging.getLogger(__name__)

GRACE_SESSIONS = 2
MAX_GRADE_AGE_DAYS = 60

HORIZONS = {5: ('excess_5d', 'graded_5d_at'), 20: ('excess_20d', 'graded_20d_at')}
PARTIAL_NOTE = 'grade_calls: a grade with partial basket coverage was stored after the grace sessions'
UNGRADABLE_NOTE = ('grade_calls: a call stayed below the price coverage after the grace sessions; '
                   'closed without a grade')
ALL_STAGES = 'all'


def _grade(db: Database, call: Call, horizon: int, now: datetime, result: RoundResult) -> None:
    value_field, at_field = HORIZONS[horizon]
    base = max(call.trade_date, trade_date(call.created_at))
    fx = forward_excess(db, call.basket, base, horizon)
    if fx.end_date is None:
        return
    if not fx.complete:
        if len(load_bars_after(db, [BENCHMARK], fx.end_date, GRACE_SESSIONS).get(BENCHMARK, ())) < GRACE_SESSIONS:
            return
        log.warning('call %s/%s/%s at %dd: %d of %d members priced (%s)', call.theme_id, call.trade_date,
                    call.direction, horizon, fx.used, fx.members, fx.excluded)
        result.skip(UNGRADABLE_NOTE if fx.value is None else PARTIAL_NOTE)
    set_fields(db, Call, {'theme_id': call.theme_id, 'trade_date': call.trade_date, 'direction': call.direction},
               **{value_field: fx.value, at_field: now})
    result.saved += fx.value is not None


def run_grade_calls_round(db: Database, _settings: IntelSettings, now: datetime | None = None) -> RoundResult:
    now, result = now or utcnow(), RoundResult()
    oldest = f'{now - timedelta(days=MAX_GRADE_AGE_DAYS):%Y%m%d}'
    for horizon, (_, at_field) in HORIZONS.items():
        for call in find(db, Call, {'trade_date': {'$gte': oldest}, at_field: None}, sort=[('trade_date', 1)]):
            _grade(db, call, horizon, now, result)
    return result


@dataclass(frozen=True)
class HitRate:
    calls: int
    hits: int
    mean_excess: float


def hit_rates(calls: Iterable[Call], horizon: int) -> dict[tuple[str, str], HitRate]:
    groups: dict[tuple[str, str], list[float]] = defaultdict(list)
    for call in calls:
        excess = getattr(call, HORIZONS[horizon][0])
        if excess is not None:
            for stage in (call.stage, ALL_STAGES):
                groups[call.direction, stage].append(excess)
    return {(direction, stage): HitRate(
        calls=len(rows), hits=sum(e > 0 if direction == Direction.RISE else e < 0 for e in rows),
        mean_excess=fmean(rows))
        for (direction, stage), rows in groups.items()}
