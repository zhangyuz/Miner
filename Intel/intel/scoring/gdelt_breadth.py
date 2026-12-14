"""GDELT daily news breadth per theme (WP5.1 secondary feature; plan ruling 8).

The share (matching / monitored articles) of one UTC day is valid only when that day's ``norm`` is at least
``attention.gdelt_min_norm_ratio`` times the median norm of the ``gdelt_baseline_days`` before it; otherwise,
or when GDELT has no point for the day, it is None (never 0 as a stand-in). Shares live in the ``intel_state``
row ``gdelt_breadth`` (``data['days'][YYYYMMDD][theme_id]``) for ``gdelt_keep_days`` days; metric rows copy
the share of the UTC day before their ``as_of``.
"""
from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timedelta

from intel.contracts import StageState

STATE_NAME = 'gdelt_breadth'
DAYS_KEY = 'days'


def day_key(day: datetime) -> str:
    return day.strftime('%Y%m%d')


def share_for(state: StageState | None, theme_id: str, as_of: datetime) -> float | None:
    """The stored share of ``theme_id`` for the UTC day before ``as_of``'s date (complete by ``as_of``)."""
    if state is None:
        return None
    days: Mapping[str, Mapping[str, float | None]] = state.data.get(DAYS_KEY, {})
    value = days.get(day_key(as_of - timedelta(days=1)), {}).get(theme_id)
    return float(value) if isinstance(value, (int, float)) else None
