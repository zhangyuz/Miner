"""Read-only market-data operations: the one domain service MinerMCP calls."""

from __future__ import annotations

import math
import threading
import time
from datetime import date, datetime, timezone
from typing import Any, Callable

import pandas as pd

from ._bars import canonical_native, load_native, materialize, source_digest
from ._contracts import (BAR_TRANSFORM_VERSION, HISTORY_MODE, MAX_PAGE_CELLS, TA_ALGORITHM_VERSION,
                         IndexConstituentResult, IndexCoverage, IndexId, MarketDataPage, MarketDataQuery,
                         NativeInterval, PageRequest)
from ._errors import (DataNotFoundError, DeadlineExceededError, DependencyUnavailableError,
                      InvalidArgumentError, ResourceBusyError, SourceChangedError)
from ._indicators import compute_indicators
from ._membership import StoredMembership, resolve_index_constituents
from ._sessions import XnysSchedule, get_schedule

INDEX_COLLECTION = "index_tickers"
DEFAULT_CONCURRENCY = 2


class MarketDataService:
    """Stateless reads over the Miner MongoDB.

    Every call reads the full stored series of one ticker and computes
    indicators from scratch, so results never depend on a cache. At most
    ``concurrency`` market-data calls run at once; extra callers get
    ``ResourceBusyError`` immediately instead of queueing.
    """

    def __init__(self, db_provider: Callable[[], Any], *,
                 schedule_provider: Callable[[datetime], XnysSchedule] = get_schedule,
                 concurrency: int = DEFAULT_CONCURRENCY) -> None:
        self._db = db_provider
        self._schedule = schedule_provider
        self._slots = threading.BoundedSemaphore(concurrency)
        self.concurrency = concurrency

    # ---- index constituents -------------------------------------------------

    def get_index_constituents(self, index: IndexId | str, as_of_date: date | None,
                               now_utc: datetime) -> IndexConstituentResult:
        try:
            index_id = IndexId(index)
        except ValueError as error:
            raise InvalidArgumentError("unsupported index", field="index") from error
        schedule = self._schedule(now_utc)
        boundaries = [
            StoredMembership(valid_through=_parse_yyyymmdd(doc["as_of_date"]), tickers=tuple(doc.get("tickers") or ()))
            for doc in self._find(INDEX_COLLECTION, {"index_name": index_id.value},
                                  {"_id": 0, "as_of_date": 1, "tickers": 1}, sort=("as_of_date", 1))
        ]
        return resolve_index_constituents(
            index=index_id, as_of_date=as_of_date, boundaries=boundaries,
            latest_closed_session=schedule.latest_closed_session(now_utc),
            session_counter=schedule.sessions_between,
        )

    def index_coverage(self) -> tuple[IndexCoverage, ...]:
        pipeline = [{"$group": {"_id": "$index_name", "first": {"$min": "$as_of_date"},
                                "last": {"$max": "$as_of_date"}, "count": {"$sum": 1}}}]
        try:
            groups = {g["_id"]: g for g in self._db()[INDEX_COLLECTION].aggregate(pipeline)}
        except Exception as error:  # pymongo errors
            raise DependencyUnavailableError("database unavailable") from error
        return tuple(
            IndexCoverage(index=index, earliest_resolvable_boundary=_parse_yyyymmdd(g["first"]),
                          latest_resolvable_boundary=_parse_yyyymmdd(g["last"]), boundaries=g["count"])
            for index in IndexId if (g := groups.get(index.value))
        )

    # ---- market data -------------------------------------------------------

    def get_market_data(self, query: MarketDataQuery, page: PageRequest, now_utc: datetime,
                        deadline: float | None = None) -> MarketDataPage:
        if not self._slots.acquire(blocking=False):
            raise ResourceBusyError("market data workers are busy, retry shortly")
        try:
            return self._get_market_data(query, page, now_utc, deadline)
        finally:
            self._slots.release()

    def _get_market_data(self, query: MarketDataQuery, page: PageRequest, now_utc: datetime,
                         deadline: float | None) -> MarketDataPage:
        started = time.monotonic()
        native = query.interval.native
        schedule = self._schedule(now_utc)
        try:
            raw = load_native(self._db(), query.ticker, native)
        except Exception as error:
            raise DependencyUnavailableError("database unavailable") from error
        if raw.empty:
            raise DataNotFoundError("no bars for ticker and interval", field="ticker")
        _check(deadline)

        if page.watermark is None:
            watermark_key = raw["key"].iloc[-1]
        else:
            watermark_key = _key_from_watermark(page.watermark, native)
        digest = source_digest(raw, watermark_key)
        if page.source_digest is not None and digest != page.source_digest:
            raise SourceChangedError("source data changed since the first page")
        _check(deadline)

        bars = canonical_native(raw, native, schedule, now_utc)
        frame = materialize(bars, query.interval, schedule, now_utc)
        if not query.include_partial:
            frame = frame[frame["period_closed"]].reset_index(drop=True)
        indicators = compute_indicators(frame, query.indicators)
        _check(deadline)

        selected = _within_bounds(frame, query.start, query.end)
        if page.after is not None:
            selected &= frame["timestamp"] > pd.Timestamp(page.after)
        rows = frame[selected]
        if page.after is None and rows.empty:
            raise DataNotFoundError("no bars in the requested range", field="start")

        columns = query.columns
        max_rows = max(1, min(page.limit, MAX_PAGE_CELLS // len(columns)))
        has_more = len(rows) > max_rows
        rows = rows.iloc[:max_rows]
        values = _render_rows(rows, indicators.loc[rows.index], query.indicator_columns)
        partial_included = bool(query.include_partial and (~rows["period_closed"]).any())
        return MarketDataPage(
            columns=columns,
            rows=values,
            has_more=has_more,
            next_after=rows["timestamp"].iloc[-1].to_pydatetime() if has_more else None,
            watermark=_watermark_from_key(watermark_key, native),
            source_digest=digest,
            native_interval=native,
            partial_periods_included=partial_included,
            first_page=page.after is None,
            metadata={
                "bar_transform_version": BAR_TRANSFORM_VERSION,
                "algorithm_version": TA_ALGORITHM_VERSION,
                "effective_page_size": max_rows,
                "elapsed_ms": round((time.monotonic() - started) * 1000, 1),
            },
        )

    # ---- health --------------------------------------------------------------

    def check_readiness(self) -> bool:
        try:
            self._db().command("ping")
            return True
        except Exception:  # pylint: disable=broad-exception-caught
            return False

    @staticmethod
    def describe() -> dict[str, Any]:
        return {"history_mode": HISTORY_MODE, "bar_transform_version": BAR_TRANSFORM_VERSION,
                "algorithm_version": TA_ALGORITHM_VERSION}

    def _find(self, collection: str, query: dict, projection: dict, sort: tuple[str, int]):
        try:
            return list(self._db()[collection].find(query, projection).sort(*sort))
        except Exception as error:
            raise DependencyUnavailableError("database unavailable") from error


def _check(deadline: float | None) -> None:
    if deadline is not None and time.monotonic() > deadline:
        raise DeadlineExceededError("request deadline exceeded")


def _within_bounds(frame: pd.DataFrame, start: date | datetime, end: date | datetime) -> pd.Series:
    mask = pd.Series(True, index=frame.index)
    if isinstance(start, datetime):
        mask &= frame["timestamp"] >= pd.Timestamp(start)
    else:
        mask &= frame["session_date"] >= pd.Timestamp(start)
    if isinstance(end, datetime):
        mask &= frame["timestamp"] <= pd.Timestamp(end)
    else:
        mask &= frame["session_date"] <= pd.Timestamp(end)
    return mask


def _render_rows(rows: pd.DataFrame, indicators: pd.DataFrame, indicator_columns: tuple[str, ...]):
    timestamps = rows["timestamp"].dt.strftime("%Y-%m-%dT%H:%M:%SZ").tolist()
    sessions = rows["session_date"].dt.strftime("%Y-%m-%d").tolist()
    numeric = pd.concat([rows[["open", "high", "low", "close", "volume", "amount_estimate"]],
                         indicators[list(indicator_columns)]], axis=1).to_numpy("float64")
    out = []
    for ts, session, values in zip(timestamps, sessions, numeric):
        out.append((ts, session, *(None if math.isnan(v) else float(v) for v in values)))
    return tuple(out)


def _key_from_watermark(watermark: datetime, native: NativeInterval):
    if native is NativeInterval.FIVE_MINUTES:
        return int(watermark.timestamp())
    return pd.Timestamp(watermark.replace(tzinfo=None))


def _watermark_from_key(key, native: NativeInterval) -> datetime:
    """Cursor-safe UTC form of the last stored key (bar start / trade date)."""
    if native is NativeInterval.FIVE_MINUTES:
        return datetime.fromtimestamp(int(key), tz=timezone.utc)
    return pd.Timestamp(key).to_pydatetime().replace(tzinfo=timezone.utc)


def _parse_yyyymmdd(value: str) -> date:
    return datetime.strptime(str(value)[:8], "%Y%m%d").date()
