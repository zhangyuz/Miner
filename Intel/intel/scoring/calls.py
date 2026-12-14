"""Rise/fade calls after the close (WP5.4; plan ruling 13).

A theme gets a call per direction when that direction's score reaches ``calls.rise_min_score`` /
``fade_min_score``, or when its stage changed that day into one of ``calls.rise_stages`` / ``fade_stages``
(the stage change is then the first reason). A call needs at least one reason and a basket (it is graded on
the basket). A stage change does not call a direction the theme was called in within
``calls.stage_call_cooldown_sessions`` (calib plan ruling 5). The store's unique key (theme, trade date,
direction) makes writing idempotent. A call made by a catch-up run (created on a later market date) ends with a
reason saying so (calib plan ruling 3).
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from intel.config.defaults import IntelSettings
from intel.contracts import Call, Direction, Theme, ThemeMetric
from intel.scoring.scores import direction_contributions, reasons

STAGE_ZH = {'nascent': '萌芽', 'emerging': '升温', 'mainstream': '主流', 'crowded': '拥挤见顶',
            'fading': '降温', 'dormant': '沉寂'}


@dataclass(frozen=True)
class CallDecision:
    """``call`` is None when the theme qualified but cannot be called (``missing_basket``)."""
    direction: str
    call: Call | None
    missing_basket: bool = False


def _alerting_stages(direction: str, settings: IntelSettings) -> tuple[str, ...]:
    calls = settings.calls
    return calls.rise_stages if direction == Direction.RISE.value else calls.fade_stages


def _min_score(direction: str, settings: IntelSettings) -> float:
    calls = settings.calls
    return calls.rise_min_score if direction == Direction.RISE.value else calls.fade_min_score


def trade_date_of(at: datetime, settings: IntelSettings) -> str:
    """The market-zone date (YYYYMMDD) of the naive UTC time ``at``."""
    tz = ZoneInfo(settings.lifecycle.market_tz)
    return at.replace(tzinfo=timezone.utc).astimezone(tz).strftime('%Y%m%d')


def late_reason(trade_date: str, created_at: datetime, settings: IntelSettings) -> str | None:
    """The closing reason of a catch-up call (created on a market date after its trade date; graded from
    that date's close, ``forward.grade_base_date``), else None."""
    created = trade_date_of(created_at, settings)
    if created <= trade_date:
        return None
    return f'补算：{int(created[4:6])}月{int(created[6:])}日生成，自该日收盘起评'


def _score(row: ThemeMetric, direction: str) -> float:
    value = row.rise_score if direction == Direction.RISE.value else row.fade_score
    return value or 0.0


def _texts(row: ThemeMetric, direction: str, changed_into: bool, trade_date: str, now: datetime,
           settings: IntelSettings) -> list[str]:
    """The call's reasons: the stage change first, the scored terms, a late-call note last; empty when
    neither a stage change nor a term explains it."""
    texts = [r.text for r in reasons(row, direction, settings.scores)]
    if changed_into:
        texts.insert(0, f'阶段变为{STAGE_ZH.get(row.stage, row.stage)}')
    late = late_reason(trade_date, now, settings)
    if texts and late:
        texts.append(late)
    return texts


def decide_calls(theme: Theme, row: ThemeMetric, previous_stage: str | None, trade_date: str,
                 as_of: datetime, now: datetime, settings: IntelSettings,
                 cooled: frozenset[str] = frozenset()) -> list[CallDecision]:
    """The calls ``row`` (the theme's daily row for ``trade_date``) warrants, rise first. ``cooled``: the
    directions with a call within ``calls.stage_call_cooldown_sessions``; a stage change alone does not call
    them."""
    out = []
    for direction in (Direction.RISE.value, Direction.FADE.value):
        score = _score(row, direction)
        changed_into = row.stage != previous_stage and row.stage in _alerting_stages(direction, settings)
        scored = score >= _min_score(direction, settings)
        if not scored and (not changed_into or direction in cooled):
            continue
        texts = _texts(row, direction, changed_into, trade_date, now, settings)
        if not texts:
            continue
        if not theme.basket:
            out.append(CallDecision(direction, None, missing_basket=True))
            continue
        out.append(CallDecision(direction, Call(
            theme_id=theme.theme_id, trade_date=trade_date, as_of=as_of, created_at=now, direction=direction,
            score=score, stage=row.stage, reasons=texts,
            contributions=direction_contributions(row.contributions, direction), basket=theme.basket)))
    return out
