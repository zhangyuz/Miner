from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
from functools import cache
from zoneinfo import ZoneInfo

from exchange_calendars import get_calendar

NEW_YORK = ZoneInfo('America/New_York')


def new_york(utc: datetime) -> datetime:
    return utc.replace(tzinfo=timezone.utc).astimezone(NEW_YORK)


def utc_at(day: date, hhmm: str = '00:00') -> datetime:
    return datetime.combine(day, time.fromisoformat(hhmm), NEW_YORK).astimezone(timezone.utc).replace(tzinfo=None)


def previous_weekday(day: date) -> date:
    return day - timedelta(days={0: 3, 6: 2}.get(day.weekday(), 1))


@cache
def trading_day(day: date) -> bool:
    week = timedelta(days=7)
    return get_calendar('XNYS', start=day - week, end=day + week).is_session(day)


def trade_date(utc: datetime) -> str:
    return f'{new_york(utc):%Y%m%d}'


def day_of(trade_date: str) -> date:
    return datetime.strptime(trade_date, '%Y%m%d').date()
