"""Immutable domain contracts for read-only market-data queries."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from enum import StrEnum
from typing import Any, Iterable, Mapping

from ._errors import InvalidArgumentError
from ._symbols import normalize_symbol

_UTC = timezone.utc

BAR_TRANSFORM_VERSION = "bars-v2"
TA_ALGORITHM_VERSION = "ta-v1"
HISTORY_MODE = "observed_valid_through"

MIN_PERIOD = 2
MAX_PERIOD = 2000
MAX_INDICATOR_CONFIGS = 50
MAX_INDICATOR_GROUPS = 50
MAX_RAW_INDICATOR_ENTRIES = 200
DEFAULT_PAGE_SIZE = 500
MAX_PAGE_SIZE = 2000
MAX_PAGE_CELLS = 50_000

BASE_COLUMNS = ("timestamp", "session_date", "open", "high", "low", "close", "volume", "amount_estimate")
MAX_COLUMNS = len(BASE_COLUMNS) + 3 * MAX_INDICATOR_CONFIGS


class IndexId(StrEnum):
    SPX = "spx"
    NDX = "ndx"
    IWD = "iwd"
    IWF = "iwf"
    IWM = "iwm"


class NativeInterval(StrEnum):
    FIVE_MINUTES = "5m"
    DAILY = "1d"


class Interval(StrEnum):
    M5 = "5m"
    M10 = "10m"
    M15 = "15m"
    M30 = "30m"
    M65 = "65m"
    M98 = "98m"
    M130 = "130m"
    D1 = "1d"
    W1 = "1w"
    MO1 = "1mo"

    @property
    def native(self) -> NativeInterval:
        return NativeInterval.FIVE_MINUTES if self.is_intraday else NativeInterval.DAILY

    @property
    def is_intraday(self) -> bool:
        return self.value.endswith("m") and self is not Interval.MO1

    @property
    def is_derived(self) -> bool:
        return self.value != self.native.value

    @property
    def minutes(self) -> int:
        if not self.is_intraday:
            raise ValueError(f"{self.value} has no fixed minute length")
        return int(self.value[:-1])


class IndicatorKind(StrEnum):
    SMA = "sma"
    EMA = "ema"
    RSI = "rsi"
    ATR = "atr"
    MACD = "macd"


PERIOD_KINDS = (IndicatorKind.SMA, IndicatorKind.EMA, IndicatorKind.RSI, IndicatorKind.ATR)


@dataclass(frozen=True, slots=True)
class IndicatorSpec:
    """One expanded indicator configuration."""

    kind: IndicatorKind
    period: int | None = None
    fast: int | None = None
    slow: int | None = None
    signal: int | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "kind", IndicatorKind(self.kind))
        if self.kind is IndicatorKind.MACD:
            for name in ("fast", "slow", "signal"):
                _require_period(getattr(self, name), name)
            if self.period is not None:
                raise InvalidArgumentError("macd takes fast, slow and signal", field="period")
            if self.fast >= self.slow:
                raise InvalidArgumentError("fast period must be less than slow period", field="fast")
        else:
            _require_period(self.period, "period")
            if any(getattr(self, name) is not None for name in ("fast", "slow", "signal")):
                raise InvalidArgumentError("only macd takes fast, slow and signal", field="fast")

    @property
    def columns(self) -> tuple[str, ...]:
        if self.kind is IndicatorKind.MACD:
            base = f"macd:{self.fast}/{self.slow}/{self.signal}"
            return (f"{base}.line", f"{base}.signal", f"{base}.histogram")
        return (f"{self.kind.value}:{self.period}",)


def normalize_indicators(groups: Iterable[Mapping[str, Any]] | None) -> tuple[IndicatorSpec, ...]:
    """Expand request groups into unique specs, keeping first-occurrence order.

    A group is ``{"name": "ema", "periods": [10, 20]}`` or
    ``{"name": "macd", "configs": [{"fast": 12, "slow": 26, "signal": 9}]}``.
    """
    groups = list(groups or [])
    if len(groups) > MAX_INDICATOR_GROUPS:
        raise InvalidArgumentError("too many indicator groups", field="indicators")
    specs: list[IndicatorSpec] = []
    raw_entries = 0
    for position, group in enumerate(groups):
        where = f"indicators.{position}"
        if not isinstance(group, Mapping):
            raise InvalidArgumentError("indicator group must be an object", field=where)
        try:
            kind = IndicatorKind(group.get("name"))
        except ValueError as error:
            raise InvalidArgumentError("unsupported indicator", field=f"{where}.name") from error
        if kind is IndicatorKind.MACD:
            _only_keys(group, {"name", "configs"}, where)
            configs = _non_empty_list(group.get("configs"), f"{where}.configs")
            raw_entries += len(configs)
            for config in configs:
                if not isinstance(config, Mapping):
                    raise InvalidArgumentError("macd config must be an object", field=f"{where}.configs")
                _only_keys(config, {"fast", "slow", "signal"}, f"{where}.configs")
                specs.append(IndicatorSpec(kind, fast=config.get("fast"), slow=config.get("slow"),
                                           signal=config.get("signal")))
        else:
            _only_keys(group, {"name", "periods"}, where)
            periods = _non_empty_list(group.get("periods"), f"{where}.periods")
            raw_entries += len(periods)
            specs.extend(IndicatorSpec(kind, period=period) for period in periods)
        if raw_entries > MAX_RAW_INDICATOR_ENTRIES:
            raise InvalidArgumentError("too many indicator entries", field="indicators")
    unique = tuple(dict.fromkeys(specs))
    if len(unique) > MAX_INDICATOR_CONFIGS:
        raise InvalidArgumentError("too many indicator configurations", field="indicators")
    return unique


@dataclass(frozen=True, slots=True)
class MarketDataQuery:
    """A normalized query; everything except paging."""

    ticker: str
    start: date | datetime
    end: date | datetime
    interval: Interval
    indicators: tuple[IndicatorSpec, ...] = ()
    include_partial: bool = False

    def __post_init__(self) -> None:
        object.__setattr__(self, "ticker", normalize_symbol(self.ticker))
        try:
            object.__setattr__(self, "interval", Interval(self.interval))
        except ValueError as error:
            raise InvalidArgumentError("unsupported interval", field="interval") from error
        object.__setattr__(self, "indicators", tuple(self.indicators))
        object.__setattr__(self, "start", _bound(self.start, "start"))
        object.__setattr__(self, "end", _bound(self.end, "end"))
        if bound_start_utc(self.start) > bound_end_utc(self.end):
            raise InvalidArgumentError("start must not be after end", field="start")

    @property
    def indicator_columns(self) -> tuple[str, ...]:
        return tuple(column for spec in self.indicators for column in spec.columns)

    @property
    def columns(self) -> tuple[str, ...]:
        return BASE_COLUMNS + self.indicator_columns


@dataclass(frozen=True, slots=True)
class PageRequest:
    """Where a page starts and how big it may be."""

    limit: int = DEFAULT_PAGE_SIZE
    after: datetime | None = None
    watermark: datetime | None = None
    source_digest: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.limit, int) or isinstance(self.limit, bool) or not 1 <= self.limit <= MAX_PAGE_SIZE:
            raise InvalidArgumentError(f"page size must be from 1 to {MAX_PAGE_SIZE}", field="page_size")
        for name in ("after", "watermark"):
            value = getattr(self, name)
            if value is not None and (value.tzinfo is None or value.utcoffset() != timedelta(0)):
                raise InvalidArgumentError("cursor timestamps must be UTC", field="cursor")
        if (self.watermark is None) != (self.source_digest is None):
            raise InvalidArgumentError("watermark and digest go together", field="cursor")


@dataclass(frozen=True, slots=True)
class MarketDataPage:
    """One page of rows, columnar, in output column order."""

    columns: tuple[str, ...]
    rows: tuple[tuple[Any, ...], ...]
    has_more: bool
    next_after: datetime | None
    watermark: datetime
    source_digest: str
    native_interval: NativeInterval
    partial_periods_included: bool
    first_page: bool
    metadata: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class IndexConstituentResult:
    index: IndexId
    requested_date: date | None
    resolved_boundary_date: date
    earliest_resolvable_boundary: date
    latest_resolvable_boundary: date
    latest_boundary_age_sessions: int
    history_mode: str
    stale: bool
    tickers: tuple[str, ...]

    def __post_init__(self) -> None:
        object.__setattr__(self, "tickers", tuple(self.tickers))


@dataclass(frozen=True, slots=True)
class IndexCoverage:
    index: IndexId
    earliest_resolvable_boundary: date
    latest_resolvable_boundary: date
    boundaries: int


def bound_start_utc(value: date | datetime) -> datetime:
    """Earliest instant a start bound can admit (dates are NY sessions; compared later)."""
    if isinstance(value, datetime):
        return value
    return datetime.combine(value, datetime.min.time()).replace(tzinfo=_UTC)


def bound_end_utc(value: date | datetime) -> datetime:
    if isinstance(value, datetime):
        return value
    return datetime.combine(value, datetime.max.time()).replace(tzinfo=_UTC)



def _bound(value: Any, name: str) -> date | datetime:
    if isinstance(value, datetime):
        if value.tzinfo is None or value.utcoffset() is None:
            raise InvalidArgumentError("timestamp bounds need an explicit offset", field=name)
        return value.astimezone(_UTC)
    if isinstance(value, date):
        return value
    raise InvalidArgumentError("bound must be a date or timestamp", field=name)


def _require_period(value: Any, name: str) -> None:
    if not isinstance(value, int) or isinstance(value, bool) or not MIN_PERIOD <= value <= MAX_PERIOD:
        raise InvalidArgumentError(f"period must be from {MIN_PERIOD} to {MAX_PERIOD}", field=name)


def _only_keys(mapping: Mapping[str, Any], allowed: set[str], where: str) -> None:
    unknown = set(mapping) - allowed
    if unknown:
        raise InvalidArgumentError("unknown indicator field", field=f"{where}.{sorted(unknown)[0]}")


def _non_empty_list(value: Any, where: str) -> list[Any]:
    if not isinstance(value, list) or not value:
        raise InvalidArgumentError("must be a non-empty list", field=where)
    return value
