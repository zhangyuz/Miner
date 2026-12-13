"""Read-only market-intel tools (WP7.4) over ``dataminer.intel_read``.

The ``intel`` package is never imported (it would pull the embedding and LLM libraries into this
image). Search is keyword search, not semantic (WP7.3 plan, decision 2). Source-management tools are
deferred: they would write ``intel_source`` outside ``intel.store`` (decision 10).
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Annotated, Any, Awaitable, Callable, Literal

from dataminer import intel_read as ir
from mcp.server import MCPServer
from mcp.types import ToolAnnotations
from pydantic import Field
from pymongo.database import Database

from .server import ToolFailure   # server imports this module lazily, inside build_server
from .settings import INTEL_TOOLS

READ_ONLY = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)

# Read-layer field names that differ from this server's parameter names.
PARAMETER_NAMES = {"q": "query"}
StageName = Literal["nascent", "emerging", "mainstream", "crowded", "fading", "dormant"]
ThemeId = Annotated[str, Field(pattern=r"^th_[0-9a-f]{12}$", description="Theme id, e.g. th_0123456789ab")]
Symbol = Annotated[str, Field(min_length=1, max_length=16, description="US ticker, e.g. NVDA, $nvda or BRK.B")]
Limit = Annotated[int, Field(ge=1, le=ir.limits.MAX_LIMIT)]
DateStr = Annotated[str, Field(pattern=r"^\d{4}-\d{2}-\d{2}$", description="YYYY-MM-DD")]


def register_intel_tools(mcp: MCPServer, run: Callable[[str, dict[str, Any], Callable[[], Any]], Awaitable[Any]],
                         intel_db: Callable[[], Database], clock: Callable[[], datetime]) -> None:
    """Add the five intel tools; ``run`` is the server's rate-limit/error wrapper."""

    def reading(fn: Callable[[Database], Any]) -> Callable[[], Any]:
        def call():
            try:
                db = intel_db()
            except Exception as error:  # pymongo or mongoengine connection failures (precedent: market_data)
                raise ToolFailure("dependency_unavailable", "intel database unavailable", retryable=True) from error
            try:
                result = fn(db)
            except ir.InvalidQuery as error:
                field = PARAMETER_NAMES.get(error.field, error.field)
                raise ToolFailure("invalid_argument", error.message, field=field) from error
            except ir.DeadlineExceeded as error:
                raise ToolFailure("deadline_exceeded", "intel query exceeded its time limit", retryable=True) from error
            except ir.Unavailable as error:
                raise ToolFailure("dependency_unavailable", "intel database unavailable", retryable=True) from error
            if result is None:
                raise ToolFailure("data_not_found", "no such theme", field="theme_id")
            return result
        return call

    @mcp.tool(annotations=READ_ONLY, structured_output=True)
    async def intel_search(
            query: Annotated[str, Field(min_length=1, max_length=400, description=(
                "Keywords; every term must appear (case-insensitive, literal). A $TICKER or upper-case symbol "
                "also matches linked tickers. Chinese and English both work"))],
            days: Annotated[int, Field(ge=1, le=ir.limits.SEARCH_MAX_DAYS,
                                       description="Items and stories active within this many days")] = 30,
            limit: Limit = 20,
    ) -> ir.SearchResult:
        """Search collected market intel (tweets, news, video transcripts), stories and themes by keyword.

        Not semantic: phrase the query with words the sources would use."""
        return await run("intel_search", {"days": days, "limit": limit},
                         reading(lambda db: ir.search(db, query, days=days, limit=limit, now=clock())))

    @mcp.tool(annotations=READ_ONLY, structured_output=True)
    async def intel_themes(
            status: Annotated[Literal["active", "dormant", "merged", "all"], Field(
                description="Lifecycle status; merged themes point to their survivor")] = "active",
            stage: Annotated[StageName | None, Field(description="Optional lifecycle stage filter")] = None,
            limit: Limit = ir.limits.DEFAULT_THEMES,
    ) -> ir.ThemeList:
        """Market narrative themes tracked from social, news and video, most recently active first:
        names (zh/en), keywords, ticker basket with weights, lifecycle stage."""
        return await run("intel_themes", {"status": status, "stage": stage}, reading(
            lambda db: ir.ThemeList(themes=ir.list_themes(db, status=None if status == "all" else status,
                                                          stage=stage, limit=limit))))

    @mcp.tool(annotations=READ_ONLY, structured_output=True)
    async def intel_theme(
            theme_id: ThemeId,
            period: Annotated[Literal["day", "hour"], Field(description="Metric granularity")] = "day",
            metrics: Annotated[int, Field(ge=1, le=ir.limits.MAX_METRICS,
                                          description="Newest metric rows to return")] = ir.limits.DEFAULT_METRICS,
    ) -> ir.ThemeDetail:
        """One theme with its merge lineage, attention/price metrics and rise/fade scores (newest first),
        recent stories and the rise/fade calls made on it with their graded excess returns."""
        return await run("intel_theme", {"theme_id": theme_id, "period": period}, reading(
            lambda db: ir.theme_detail(db, theme_id, period=period, metric_limit=metrics)))

    @mcp.tool(annotations=READ_ONLY, structured_output=True)
    async def intel_ticker(
            symbol: Symbol,
            days: Annotated[int | None, Field(ge=1, le=ir.limits.SEARCH_MAX_DAYS, description=(
                "Only items and stories of the last N days; omit for the newest regardless of age"))] = None,
            limit: Limit = 20,
    ) -> ir.TickerView:
        """What the collected intel says about one US stock: newest items and stories mentioning it and the
        themes whose basket holds it."""
        since = clock() - timedelta(days=days) if days else None
        return await run("intel_ticker", {"symbol": symbol, "days": days}, reading(
            lambda db: ir.ticker_view(db, symbol, since=since, limit=limit)))

    @mcp.tool(annotations=READ_ONLY, structured_output=True)
    async def intel_calls(
            theme_id: Annotated[str | None, Field(pattern=r"^th_[0-9a-f]{12}$",
                                                  description="Only calls on this theme")] = None,
            direction: Annotated[Literal["rise", "fade"] | None, Field(description="rise or fade")] = None,
            since_date: Annotated[DateStr | None, Field(description="Trade date, inclusive")] = None,
            limit: Limit = 50,
    ) -> ir.CallList:
        """Rise/fade calls on themes (newest trade date first) with score, reasons, per-term contributions,
        the basket at call time and the 5/20-day excess return vs SPY once graded (null until then)."""
        def calls(db):
            return ir.CallList(calls=ir.list_calls(db, theme_id=theme_id, direction=direction,
                                                   since_date=_date(since_date, "since_date"), limit=limit))
        return await run("intel_calls", {"theme_id": theme_id, "direction": direction}, reading(calls))


def intel_capabilities() -> dict[str, Any]:
    """Conventions of the intel tools, for get_capabilities."""
    lim = ir.limits
    return {
        "tools": list(INTEL_TOOLS),
        "data": "private market intel: posts, news and video transcripts grouped into stories and narrative "
                "themes (lifecycle stage, attention and price metrics, rise/fade scores, graded calls)",
        "search": {"mode": "keyword", "semantics": "every term must appear, literal, case-insensitive; a $TICKER "
                   "or upper-case symbol also matches linked tickers; not semantic",
                   "default_days": lim.SEARCH_DEFAULT_DAYS, "max_days": lim.SEARCH_MAX_DAYS,
                   "max_terms": lim.SEARCH_MAX_TERMS},
        "timestamps": "UTC, RFC 3339 with Z; published_at = source time (fetch time when date_estimated)",
        "dates": "YYYY-MM-DD (call trade dates are returned as YYYYMMDD)",
        "symbols": "US tickers; $ and case ignored; BRK.B and BRK-B are the same; answers use the stored form",
        "themes": "merged themes point to their survivor (merged_into); intel_ticker answers with survivors",
        "limits": {"max_rows": lim.MAX_LIMIT, "max_metrics": lim.MAX_METRICS,
                   "text_preview_chars": lim.TEXT_PREVIEW_CHARS, "query_time_ms": lim.MAX_TIME_MS},
        "errors": {"invalid_argument": "bad input (field named)", "data_not_found": "unknown theme",
                   "deadline_exceeded": "query too slow, retryable",
                   "dependency_unavailable": "database unreachable, retryable"},
    }


def _date(value: str | None, field: str) -> date | None:
    """YYYY-MM-DD that is a real date (the schema pattern alone accepts 2026-02-30)."""
    if value is None:
        return None
    try:
        return date.fromisoformat(value)
    except ValueError as error:
        raise ir.InvalidQuery(field, "not a valid date") from error
