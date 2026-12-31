"""When the evening rounds run and the reports are tried, in New York time."""
from __future__ import annotations

from datetime import datetime, timedelta

from intel.config.defaults import Cadence
from intel.contracts import ReportKind

EVENING_RUN_EVERY = timedelta(minutes=30)
LAST_EVENING_RUN = '22:15'
_DAY_SUMMARY = '22:00'
_CLOSE_REPORT_USUALLY = '20:45'
_TRIED_AGAIN_AFTER = (timedelta(minutes=30), timedelta(minutes=60))


def _later(hhmm: str, wait: timedelta) -> str:
    return f'{datetime.strptime(hhmm, "%H:%M") + wait:%H:%M}'


def _tries(first: str) -> list[str]:
    return [first, *(_later(first, wait) for wait in _TRIED_AGAIN_AFTER)]


def evening_runs(cadence: Cadence) -> list[str]:
    runs, at = [], cadence.after_close_time
    while at < LAST_EVENING_RUN:
        runs.append(at)
        at = _later(at, EVENING_RUN_EVERY)
    return [*runs, LAST_EVENING_RUN]


def report_tries(kind: ReportKind, cadence: Cadence, trading: bool) -> list[str]:
    """The close report of a trading day goes out with the first evening run that finds the prices of the day."""
    if kind == 'premarket':
        return _tries(cadence.brief_time) if trading else []
    return [*evening_runs(cadence)[:-1], *_tries(LAST_EVENING_RUN)] if trading else _tries(_DAY_SUMMARY)


def hours_of_report(kind: ReportKind, cadence: Cadence, trading: bool) -> set[int]:
    expected = ([_CLOSE_REPORT_USUALLY, *_tries(LAST_EVENING_RUN)] if kind == 'close' and trading
                else report_tries(kind, cadence, trading))
    return {int(hhmm[:2]) for hhmm in expected}
