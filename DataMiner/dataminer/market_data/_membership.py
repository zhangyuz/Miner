"""Pure retained valid-through index membership resolution."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from typing import Callable, Sequence

from ._contracts import HISTORY_MODE, IndexConstituentResult, IndexId
from ._errors import CoverageUnavailableError, DataNotFoundError, InvalidArgumentError
from ._symbols import normalize_symbol


@dataclass(frozen=True, slots=True)
class StoredMembership:
    """One stored index-membership observation valid through its boundary date."""

    valid_through: date
    tickers: tuple[str, ...]

    def __post_init__(self) -> None:
        object.__setattr__(self, "tickers", tuple(self.tickers))


def resolve_index_constituents(
    *,
    index: IndexId | str,
    as_of_date: date | None,
    boundaries: Sequence[StoredMembership],
    latest_closed_session: date,
    session_counter: Callable[[date, date], int],
) -> IndexConstituentResult:
    """Resolve stored observations without inferring effective-date history."""
    boundaries = tuple(boundaries)
    if not boundaries:
        raise DataNotFoundError("index membership not found", field="index")
    if any(
        current.valid_through < previous.valid_through
        for previous, current in zip(boundaries, boundaries[1:])
    ):
        raise InvalidArgumentError("membership boundaries are out of order", field="boundaries")

    index_id = IndexId(index)
    earliest = boundaries[0]
    latest = boundaries[-1]
    latest_age = _latest_boundary_age(latest.valid_through, latest_closed_session, session_counter)

    if as_of_date is None:
        selected = latest
        stale = False
    elif as_of_date < earliest.valid_through:
        raise CoverageUnavailableError("index membership coverage unavailable", field="as_of_date")
    else:
        selected = next(
            (boundary for boundary in boundaries if boundary.valid_through >= as_of_date),
            latest,
        )
        stale = as_of_date > latest.valid_through

    return IndexConstituentResult(
        index=index_id,
        requested_date=as_of_date,
        resolved_boundary_date=selected.valid_through,
        earliest_resolvable_boundary=earliest.valid_through,
        latest_resolvable_boundary=latest.valid_through,
        latest_boundary_age_sessions=latest_age,
        history_mode=HISTORY_MODE,
        stale=stale,
        tickers=_normalize_distinct_tickers(selected.tickers),
    )


def _latest_boundary_age(
    latest_boundary: date,
    latest_closed_session: date,
    session_counter: Callable[[date, date], int],
) -> int:
    if latest_closed_session <= latest_boundary:
        return 0
    return session_counter(latest_boundary + timedelta(days=1), latest_closed_session)


def _normalize_distinct_tickers(tickers: tuple[str, ...]) -> tuple[str, ...]:
    normalized_tickers: list[str] = []
    seen: set[str] = set()
    for ticker in tickers:
        normalized = normalize_symbol(ticker)
        if normalized not in seen:
            seen.add(normalized)
            normalized_tickers.append(normalized)
    return tuple(normalized_tickers)
