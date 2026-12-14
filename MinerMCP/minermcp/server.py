"""MinerMCP: read-only market-data MCP server over Streamable HTTP.

``intel_tools`` is imported inside ``build_server`` and ``capabilities``: it imports ``ToolFailure``
from this module.
"""

from __future__ import annotations

import hmac
import json
import logging
import time
import uuid
from contextvars import ContextVar
from datetime import date, datetime, timezone
from typing import Annotated, Any, Callable, Literal

import anyio
from dataminer import market_data as md
from detonator import get_logger
from mcp.server import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import CallToolResult, TextContent, ToolAnnotations
from pydantic import Field
from starlette.applications import Starlette
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse

from ._version import version
from .cursor import CursorError, decode_cursor, encode_cursor, fingerprint
from .models import Capabilities, IndexConstituents, Indicator, MarketData, PageMetadata
from .ratelimit import RateLimiter
from .settings import Settings

_l = get_logger("MinerMCP", logging.INFO)
_client: ContextVar[str] = ContextVar("mcp_client", default="unknown")

SERVICE_NAME = "miner-market-data"
PUBLIC_PATHS = ("/healthz", "/readyz")
READ_ONLY = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)

IndexName = Literal["spx", "ndx", "iwd", "iwf", "iwm"]
IntervalName = Literal["5m", "10m", "15m", "30m", "65m", "98m", "130m", "1d", "1w", "1mo"]
Ticker = Annotated[str, Field(min_length=1, max_length=32, pattern=r"^\s*[A-Za-z0-9.^-]+\s*$",
                              description="Ticker, e.g. AAPL or BRK.B (BRK-B is accepted)")]
DateStr = Annotated[str, Field(pattern=r"^\d{4}-\d{2}-\d{2}$", description="YYYY-MM-DD")]
Bound = Annotated[str, Field(min_length=10, max_length=40, description=(
    "YYYY-MM-DD (New York session date, inclusive) or RFC 3339 timestamp with offset (inclusive)"))]

_DOMAIN_ERRORS: tuple[tuple[type[Exception], str, bool], ...] = (
    (md.InvalidArgumentError, "invalid_argument", False),
    (md.CoverageUnavailableError, "coverage_unavailable", False),
    (md.DataNotFoundError, "data_not_found", False),
    (md.SourceChangedError, "cursor_stale", False),
    (md.ResourceBusyError, "resource_busy", True),
    (md.DeadlineExceededError, "deadline_exceeded", True),
    (md.DependencyUnavailableError, "dependency_unavailable", True),
)
ERROR_CODES = ("invalid_argument", "coverage_unavailable", "data_not_found", "cursor_invalid", "cursor_stale",
               "resource_busy", "rate_limited", "deadline_exceeded", "dependency_unavailable")


class ToolFailure(Exception):
    def __init__(self, code: str, message: str, *, retryable: bool = False, field: str | None = None,
                 retry_after_ms: int | None = None) -> None:
        super().__init__(message)
        self.code, self.message, self.retryable = code, message, retryable
        self.field, self.retry_after_ms = field, retry_after_ms


def error_result(failure: ToolFailure, correlation_id: str) -> CallToolResult:
    error = {"code": failure.code, "message": failure.message, "retryable": failure.retryable,
             "field": failure.field, "retry_after_ms": failure.retry_after_ms, "correlation_id": correlation_id}
    return CallToolResult(is_error=True, content=[TextContent(type="text", text=json.dumps({"error": error}))],
                          structured_content={"error": error})


def default_service() -> md.MarketDataService:
    from detonator import make_db_connection
    from mongoengine import get_db

    def provider():
        make_db_connection()
        return get_db()

    return md.MarketDataService(provider)


def default_intel_db():
    """The default Miner database, where the intel collections live."""
    from detonator import make_db_connection
    from mongoengine import get_db

    make_db_connection()
    return get_db()


def build_server(settings: Settings, service: md.MarketDataService,
                 clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
                 intel_db: Callable[[], Any] = default_intel_db) -> MCPServer:
    from .intel_tools import register_intel_tools

    mcp = MCPServer(
        name=SERVICE_NAME, version=version,
        instructions=("Read-only US equity market data from the Miner database: index constituents and "
                      "OHLCV bars with technical indicators (NYSE regular session only). Call get_capabilities "
                      "first for supported intervals, indicators and limits. The intel_* tools read the "
                      "private market-intel store: narrative themes with lifecycle stage and rise/fade scores, "
                      "stories, collected posts/news/videos per ticker, keyword search and graded calls."),
    )
    limiter = RateLimiter(settings.client_limits, settings.global_limits)

    async def run(tool: str, log: dict[str, Any], fn: Callable[[], Any]) -> Any:
        correlation_id = uuid.uuid4().hex
        started = time.monotonic()
        code = "ok"
        try:
            wait = limiter.check(_client.get(), tool)
            if wait is not None:
                raise ToolFailure("rate_limited", "rate limit exceeded", retryable=True, retry_after_ms=wait)
            with anyio.fail_after(settings.request_timeout_s + 5):
                return await anyio.to_thread.run_sync(fn)
        except ToolFailure as failure:
            code = failure.code
            return error_result(failure, correlation_id)
        except md.MarketDataDomainError as error:
            failure = _translate(error)
            code = failure.code
            return error_result(failure, correlation_id)
        except TimeoutError:
            code = "deadline_exceeded"
            return error_result(ToolFailure(code, "request deadline exceeded", retryable=True), correlation_id)
        except Exception:
            code = "internal"
            _l.exception("tool %s failed correlation_id=%s", tool, correlation_id)
            raise
        finally:
            _l.info("tool=%s client=%s code=%s ms=%.1f correlation_id=%s %s", tool, _client.get(), code,
                    (time.monotonic() - started) * 1000, correlation_id,
                    " ".join(f"{k}={v}" for k, v in log.items()))

    @mcp.tool(annotations=READ_ONLY, structured_output=True)
    async def get_index_constituents(
            index: Annotated[IndexName, Field(description="Index id")],
            as_of_date: Annotated[DateStr | None, Field(description=(
                "Optional date. Omit for the latest stored list; otherwise the earliest stored list valid "
                "through a boundary on or after this date"))] = None,
    ) -> IndexConstituents:
        """Tickers of a US index (spx, ndx, iwd, iwf, iwm) from the Miner database.

        Stored lists are observed valid-through snapshots, not strict effective-date history:
        see `history_mode` and `stale` in the result."""
        def call():
            requested = _parse_date(as_of_date, "as_of_date") if as_of_date else None
            result = service.get_index_constituents(index, requested, clock())
            return IndexConstituents(
                index=result.index.value,
                requested_date=result.requested_date.isoformat() if result.requested_date else None,
                resolved_boundary_date=result.resolved_boundary_date.isoformat(),
                earliest_resolvable_boundary=result.earliest_resolvable_boundary.isoformat(),
                latest_resolvable_boundary=result.latest_resolvable_boundary.isoformat(),
                latest_boundary_age_sessions=result.latest_boundary_age_sessions,
                history_mode=result.history_mode, stale=result.stale, count=len(result.tickers),
                tickers=list(result.tickers))
        return await run("get_index_constituents", {"index": index}, call)

    @mcp.tool(annotations=READ_ONLY, structured_output=True)
    async def get_market_data(
            ticker: Ticker,
            start: Bound,
            end: Bound,
            interval: Annotated[IntervalName, Field(description=(
                "5m and 1d are stored; 10m-130m are built from 5m, anchored at the 09:30 ET open; "
                "1w (exchange week) and 1mo (calendar month) are built from 1d"))],
            indicators: Annotated[list[Indicator], Field(max_length=50, description=(
                "e.g. [{\"name\":\"ema\",\"periods\":[20,50]}, "
                "{\"name\":\"macd\",\"configs\":[{\"fast\":12,\"slow\":26,\"signal\":9}]}]. Periods 2-2000; "
                "at most 50 unique configurations. Computed on the requested interval over the full stored "
                "history (EMA = pandas ewm(span, adjust=False); RSI/ATR use Wilder smoothing)"))] = [],
            include_partial: Annotated[bool, Field(description="Include the not-yet-closed current period")] = False,
            output_format: Literal["columnar", "objects"] = "columnar",
            page_size: Annotated[int, Field(ge=1, le=2000)] = 500,
            cursor: Annotated[str | None, Field(max_length=4096, description=(
                "next_cursor from the previous page; repeat all other arguments unchanged"))] = None,
    ) -> MarketData:
        """OHLCV bars with optional indicators for one US stock, NYSE regular session only.

        Rows are chronological; `timestamp` is the UTC end of each bar and `session_date` its New York
        trading day. Prices are stored adjusted and returned unchanged; `amount_estimate` is
        (high+low+close)/3*volume. Large results are paged: pass `next_cursor` back as `cursor`."""
        groups = [group.model_dump() for group in indicators]

        def call():
            query = md.MarketDataQuery(ticker=ticker, start=_parse_bound(start, "start"),
                                       end=_parse_bound(end, "end"), interval=interval,
                                       indicators=md.normalize_indicators(groups),
                                       include_partial=include_partial)
            fp = fingerprint({"ticker": query.ticker, "start": _iso(query.start), "end": _iso(query.end),
                              "interval": query.interval.value, "indicators": list(query.indicator_columns),
                              "include_partial": include_partial, "output_format": output_format,
                              "page_size": page_size})
            page_request = _page_request(cursor, fp, page_size, settings, clock())
            deadline = time.monotonic() + settings.request_timeout_s
            page = service.get_market_data(query, page_request, clock(), deadline)
            return _render_page(query, page, fp, output_format, page_size, settings, clock())
        return await run("get_market_data", {"ticker": ticker, "interval": interval,
                                             "indicators": len(indicators), "page_size": page_size,
                                             "cursor": cursor is not None}, call)

    @mcp.tool(annotations=READ_ONLY, structured_output=True)
    async def get_capabilities() -> Capabilities:
        """What this server supports: indexes and their stored date ranges, intervals, indicators,
        paging limits, time and price conventions, rate limits and error codes."""
        return await run("get_capabilities", {}, lambda: capabilities(settings, service))

    @mcp.resource("market://capabilities", name="capabilities", mime_type="application/json",
                  description="Same document as the get_capabilities tool")
    def capabilities_resource() -> str:
        return capabilities(settings, service).model_dump_json()

    register_intel_tools(mcp, run, intel_db, clock)

    @mcp.custom_route("/healthz", methods=["GET"], include_in_schema=False)
    async def healthz(_request: Request) -> JSONResponse:
        return JSONResponse({"status": "ok"})

    @mcp.custom_route("/readyz", methods=["GET"], include_in_schema=False)
    async def readyz(_request: Request) -> JSONResponse:
        ready = await anyio.to_thread.run_sync(service.check_readiness)
        return JSONResponse({"status": "ready" if ready else "not_ready"}, status_code=200 if ready else 503)

    _close_schemas(mcp)
    return mcp


def capabilities(settings: Settings, service: md.MarketDataService) -> Capabilities:
    from .intel_tools import intel_capabilities
    coverage = [{"index": c.index.value, "earliest_resolvable_boundary": c.earliest_resolvable_boundary.isoformat(),
                 "latest_resolvable_boundary": c.latest_resolvable_boundary.isoformat(), "boundaries": c.boundaries}
                for c in service.index_coverage()]
    return Capabilities(service=SERVICE_NAME, service_version=version, data={
        "indexes": [i.value for i in md.IndexId],
        "index_history_mode": md.HISTORY_MODE,
        "index_coverage": coverage,
        "intervals": {i.value: {"native": i.native.value, "derived": i.is_derived} for i in md.Interval},
        "session": "NYSE regular session only (09:30-16:00 ET, early closes honored); "
                   "pre-market, after-hours and overnight (23/5) trading are not served",
        "indicators": {
            "sma": "rolling mean of close over N bars", "ema": "pandas ewm(span=N, adjust=False) of close",
            "rsi": "Wilder RSI(N)", "atr": "Wilder ATR(N) of true range",
            "macd": "line=EMA(fast)-EMA(slow), signal=EMA(signal) of line, histogram=line-signal",
            "period_range": [md.MIN_PERIOD, md.MAX_PERIOD], "max_configurations": md.MAX_INDICATOR_CONFIGS,
            "history": "computed over the full stored history of the requested interval",
            "column_names": ["sma:N", "ema:N", "rsi:N", "atr:N", "macd:F/S/G.line", "macd:F/S/G.signal",
                             "macd:F/S/G.histogram"],
        },
        "base_columns": list(md.BASE_COLUMNS),
        "timestamps": "timestamp = UTC end of bar (RFC 3339, Z); session_date = New York trading day",
        "prices": {"price_adjustment": "stored_adjusted", "adjustment_provenance": "operator_asserted"},
        "amount_estimate": "(high + low + close) / 3 * volume; derived bars sum their source estimates",
        "missing_bars": "returned as stored: no gap filling",
        "partial_periods": "excluded unless include_partial=true",
        "paging": {"default_page_size": md.DEFAULT_PAGE_SIZE, "max_page_size": md.MAX_PAGE_SIZE,
                   "max_cells_per_page": md.MAX_PAGE_CELLS, "max_result_bytes": settings.max_result_bytes,
                   "cursor_ttl_seconds": settings.cursor_ttl_s,
                   "stale_cursor": "cursor_stale when stored bars before the first page's watermark change"},
        "output_formats": ["columnar", "objects"],
        "versions": {"bar_transform": md.BAR_TRANSFORM_VERSION, "algorithm": md.TA_ALGORITHM_VERSION},
        "rate_limits_per_minute": {tool: {"per_client": l.per_minute, "burst": l.burst}
                                   for tool, l in settings.client_limits.items()},
        "error_codes": list(ERROR_CODES),
        "intel": intel_capabilities(),
    })


# ---- helpers -------------------------------------------------------------------------------------


def _translate(error: md.MarketDataDomainError) -> ToolFailure:
    for kind, code, retryable in _DOMAIN_ERRORS:
        if isinstance(error, kind):
            return ToolFailure(code, error.message, retryable=retryable, field=error.field,
                               retry_after_ms=1000 if code == "resource_busy" else None)
    return ToolFailure("invalid_argument", error.message, field=error.field)


def _parse_date(value: str, field: str) -> date:
    try:
        return date.fromisoformat(value)
    except ValueError as error:
        raise ToolFailure("invalid_argument", "invalid date", field=field) from error


def _parse_bound(value: str, field: str) -> date | datetime:
    if len(value) == 10:
        return _parse_date(value, field)
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as error:
        raise ToolFailure("invalid_argument", "invalid timestamp", field=field) from error
    if parsed.tzinfo is None:
        raise ToolFailure("invalid_argument", "timestamp needs an explicit offset", field=field)
    return parsed


def _iso(value: date | datetime) -> str:
    return value.isoformat() if not isinstance(value, datetime) else value.astimezone(timezone.utc).isoformat()


def _parse_utc(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(timezone.utc)


def _page_request(cursor: str | None, fp: str, page_size: int, settings: Settings, now: datetime) -> md.PageRequest:
    if cursor is None:
        return md.PageRequest(limit=page_size)
    try:
        payload = decode_cursor(cursor, settings.cursor_secret, now.timestamp())
    except CursorError as error:
        raise ToolFailure("cursor_invalid", str(error), field="cursor") from error
    if payload.get("fp") != fp:
        raise ToolFailure("cursor_invalid", "cursor does not match these arguments", field="cursor")
    if payload.get("alg") != md.TA_ALGORITHM_VERSION or payload.get("bars") != md.BAR_TRANSFORM_VERSION:
        raise ToolFailure("cursor_stale", "server algorithms changed; restart from the first page", field="cursor")
    try:
        return md.PageRequest(limit=page_size, after=_parse_utc(payload["after"]),
                              watermark=_parse_utc(payload["wm"]), source_digest=payload["dg"])
    except (KeyError, TypeError, ValueError) as error:
        raise ToolFailure("cursor_invalid", "cursor is malformed", field="cursor") from error


def _render_page(query: md.MarketDataQuery, page: md.MarketDataPage, fp: str, output_format: str,
                 page_size: int, settings: Settings, now: datetime) -> MarketData:
    rows = [list(row) for row in page.rows]
    has_more, next_after = page.has_more, page.next_after
    # Stop before the first row that would push the result past the byte budget.
    budget = settings.max_result_bytes - 4096
    size = 0
    for count, row in enumerate(rows):
        size += len(json.dumps(row)) + (len(json.dumps(dict(zip(page.columns, row)))) if output_format == "objects" else 0)
        if size > budget and count > 0:
            rows = rows[:count]
            has_more, next_after = True, _parse_utc(rows[-1][0])
            break
    next_cursor = None
    if has_more:
        next_cursor = encode_cursor({"fp": fp, "after": next_after.isoformat(), "wm": page.watermark.isoformat(),
                                     "dg": page.source_digest, "alg": md.TA_ALGORITHM_VERSION,
                                     "bars": md.BAR_TRANSFORM_VERSION,
                                     "exp": int(now.timestamp()) + settings.cursor_ttl_s}, settings.cursor_secret)
    metadata = PageMetadata(
        ticker=query.ticker, interval=query.interval.value, native_interval=page.native_interval.value,
        output_format=output_format, returned_rows=len(rows), requested_page_size=page_size,
        effective_page_size=min(page.metadata["effective_page_size"], len(rows)) if has_more
        else page.metadata["effective_page_size"],
        has_more=has_more, partial_periods_included=page.partial_periods_included,
        bar_transform_version=page.metadata["bar_transform_version"],
        algorithm_version=page.metadata["algorithm_version"], elapsed_ms=page.metadata["elapsed_ms"])
    columns = list(page.columns)
    if output_format == "objects":
        return MarketData(columns=columns, bars=[dict(zip(columns, row)) for row in rows],
                          next_cursor=next_cursor, metadata=metadata)
    return MarketData(columns=columns, rows=rows, next_cursor=next_cursor, metadata=metadata)


def _close_schemas(mcp: MCPServer) -> None:
    """Advertise closed input schemas; the SDK would otherwise ignore unknown arguments."""
    for tool in mcp._tool_manager.list_tools():  # pylint: disable=protected-access
        tool.parameters["additionalProperties"] = False


class _RejectUnknownArguments:
    """MCP middleware: reject tools/call arguments that are not in the tool's input schema."""

    def __init__(self, mcp: MCPServer) -> None:
        self.mcp = mcp

    async def __call__(self, ctx, call_next):
        if ctx.method == "tools/call" and isinstance(ctx.params, dict):
            tool = self.mcp._tool_manager.get_tool(ctx.params.get("name"))  # pylint: disable=protected-access
            arguments = ctx.params.get("arguments") or {}
            if tool is not None and isinstance(arguments, dict):
                unknown = sorted(set(arguments) - set(tool.parameters.get("properties", {})))
                if unknown:
                    failure = ToolFailure("invalid_argument", "unknown argument", field=unknown[0])
                    return error_result(failure, uuid.uuid4().hex)
        return await call_next(ctx)


class _AuthAndClient(BaseHTTPMiddleware):
    """Bearer-token check for /mcp and client identity for rate limiting."""

    def __init__(self, app, token: str) -> None:
        super().__init__(app)
        self._expected = f"Bearer {token}".encode()

    async def dispatch(self, request: Request, call_next):
        if request.url.path not in PUBLIC_PATHS:
            given = request.headers.get("authorization", "").encode()
            if not hmac.compare_digest(given, self._expected):
                return JSONResponse({"error": "unauthorized"}, status_code=401,
                                    headers={"WWW-Authenticate": "Bearer"})
        _client.set(request.client.host if request.client else "unknown")
        return await call_next(request)


def create_app(settings: Settings | None = None, service: md.MarketDataService | None = None,
               clock: Callable[[], datetime] | None = None, intel_db: Callable[[], Any] | None = None) -> Starlette:
    settings = settings or Settings.from_env()
    service = service or default_service()
    mcp = build_server(settings, service, **({"clock": clock} if clock else {}),
                       **({"intel_db": intel_db} if intel_db else {}))
    mcp.middleware.append(_RejectUnknownArguments(mcp))
    app = mcp.streamable_http_app(
        stateless_http=True, json_response=True, host="0.0.0.0",
        transport_security=TransportSecuritySettings(allowed_hosts=list(settings.allowed_hosts),
                                                     allowed_origins=list(settings.allowed_origins)))
    app.add_middleware(_AuthAndClient, token=settings.auth_token)
    _l.info("MinerMCP %s ready: hosts=%s", version, ",".join(settings.allowed_hosts))
    return app
