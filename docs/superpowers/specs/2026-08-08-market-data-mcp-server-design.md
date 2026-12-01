# Dedicated Market Data MCP Server Design

Date: 2026-08-08

Status: Concept approved; written specification awaiting review

## 1. Decision

Build a dedicated Python service named MinerMCP and run it as a default Docker Compose service on the private Compose network.

MinerMCP will use the official low-level MCP Python Server API and expose Streamable HTTP at /mcp. It will not publish a host port. Other containers will reach it at http://miner-mcp:8000/mcp.

DataMiner remains the only domain and persistence layer. MinerMCP owns protocol concerns only: MCP registration, request and response schemas, cursor signing, validation, and translation of domain errors into MCP tool errors.

The v1 surface is deliberately small:

1. Tool get_index_constituents
2. Tool get_market_data
3. Resource market://capabilities

The design uses MongoDB for source data, revision state, and a persistent write-through indicator cache. Source market-data collections remain immutable from this service.

## 2. Evidence and constraints

### 2.1 Repository facts

- DataMiner/dataminer/models/_index_tickers.py stores index_name, tickers, and as_of_date with a compound uniqueness rule.
- DataMiner/dataminer/_market_data_shovel.py updates the existing IndexTickers document's as_of_date when membership has not changed. It creates a new document only when membership changes.
- DataMiner/dataminer/_market_data_shovel.py currently resolves a dated membership query with the earliest stored as_of_date greater than or equal to the requested date.
- DataMiner/dataminer/models/_ticker_daily_info.py stores daily OHLCV and selected precomputed moving averages but has no per-record adjustment provenance field.
- DataMiner/dataminer/models/_bar.py stores intraday OHLCV and has an optional amount field, but the current writer does not reliably populate amount.
- DataMiner/dataminer/_indicators.py defines SMA as a rolling mean and EMA with pandas ewm span and adjust=False.
- Deploy/compose.yaml uses the default project network. The ib-gateway and trader services are behind the trading profile, so a normal Compose up does not start them.
- MongoDB is reachable to peer containers by service name mongodb on port 27017.

The current IndexTickers records therefore represent observed valid-through boundaries, not immutable effective-date snapshots. Strict historical reconstruction is not supportable from the current collection alone.

The repository owner has established a deployment data invariant that stored OHLC values are already adjusted and directed this service to return them unchanged. The schema cannot independently prove that invariant for historical rows. The API therefore declares stored_adjusted with adjustment_provenance set to operator_asserted and never performs a second adjustment.

### 2.2 Observed production coverage

The following read-only inventory was observed during design:

| Dataset | Observed coverage |
| --- | --- |
| Daily bars | About 17,458,261 records, interval 1d, 1962-01-02 through 2026-08-07 |
| Intraday bars | About 2,148,014 records, 108 tickers, native interval 5m |
| iwd membership | 50 retained boundaries, 2025-06-18 through 2026-05-15 |
| iwf membership | 22 retained boundaries, 2025-06-27 through 2026-05-15 |
| iwm membership | 133 retained boundaries, 2025-06-13 through 2026-05-15 |
| ndx membership | 2 retained boundaries, 2026-01-29 through 2026-04-01 |
| spx membership | 31 retained boundaries, 2025-03-18 through 2026-04-01 |

These counts and dates are deployment observations, not API guarantees. Because unchanged membership updates overwrite dates, the minimum retained date is only the earliest resolvable boundary, not the original observation or true historical coverage start. Capabilities report live retained boundary ranges computed from storage.

### 2.3 Protocol choice

The implementation pins the official Python MCP SDK at mcp==2.0.0 and targets MCP protocol revision 2026-07-28. The exact dependency remains locked by uv so a later SDK release cannot change the server contract without review.

Primary references:

- https://github.com/modelcontextprotocol/python-sdk/releases/tag/v2.0.0
- https://py.sdk.modelcontextprotocol.io/
- https://modelcontextprotocol.io/specification/2026-07-28

Streamable HTTP is selected because it is the current network transport for deployed MCP services. The older HTTP plus SSE transport is not selected.

## 3. Goals

The service must:

1. Return a canonical index ticker list for an index and optional as-of date.
2. Return adjusted OHLCV, estimated turnover amount, and requested technical indicators for one ticker over a date range.
3. Support native and derived intervals with deterministic exchange-session semantics.
4. Provide bounded, signed cursor pagination and both columnar and object output.
5. Persist expensive computed indicator series without mutating source records.
6. Start in a normal deployment without starting stopped trading services; preserve an explicitly running trading stack.

## 4. Non-goals

Version 1 will not:

- expose MinerMCP directly to the host or public internet;
- provide arbitrary MongoDB query access;
- fetch missing market data from external providers;
- adjust prices because stored OHLC values are already adjusted;
- detect, synthesize, or fill missing bars;
- support indexes other than spx, ndx, iwd, iwf, and iwm;
- promise strict index membership history before the phase 2 history migration;
- provide user authentication or OAuth inside the trusted Compose network;
- expose write tools for source market data;
- start trading services as a side effect.

## 5. Architecture

~~~text
Docker MCP clients
        |
        | Streamable HTTP, private Compose DNS
        v
http://miner-mcp:8000/mcp
        |
        v
MinerMCP
  - low-level MCP Server
  - tool and resource registration
  - JSON input and output schemas
  - cursor signing and request validation
  - tool and resource error translation
        |
        v
DataMiner domain operations
  - index membership lookup
  - normalized market-data reads
  - interval resampling
  - indicator calculation
  - revision tracking and cache operations
        |
        v
MongoDB
  - existing source collections
  - market_data_revision
  - market_data_revision_event
  - indicator_series_cache
  - cache lease state
~~~

### 5.1 MinerMCP responsibilities

MinerMCP must:

- validate every tool input against versioned, closed JSON Schema 2020-12 artifacts before calling DataMiner;
- apply semantic validation that JSON Schema cannot express, including columnar row width and request-dependent column names;
- validate every successful and expected-error structured output before returning it;
- register the two tools and capabilities resource;
- convert DataMiner result objects to columnar or object responses;
- issue and validate opaque cursors;
- map known domain exceptions to stable public error codes;
- expose HTTP liveness and readiness checks.

MinerMCP must not:

- import MongoEngine models and query them directly;
- contain resampling or indicator formulas;
- update source bars or membership records;
- log full market-data responses or secrets.

### 5.2 DataMiner responsibilities

DataMiner will provide typed operations for:

- index membership lookup with explicit history semantics;
- daily and intraday range reads in a canonical internal bar shape;
- interval derivation;
- amount estimation;
- dynamic indicator computation;
- source revision reads and writes by every source mutation path;
- persistent cache lookup, lease acquisition, population, and invalidation.

This separation prevents a second data model from forming in the MCP layer.

## 6. MCP endpoint and capability discovery

### 6.1 Endpoint

- Transport: Streamable HTTP
- Internal URL: http://miner-mcp:8000/mcp
- Host port: none
- Listen address: 0.0.0.0:8000 inside the container
- Server process: one Uvicorn worker
- Preferred negotiated protocol: 2026-07-28, which is sessionless
- Legacy Streamable HTTP mode: stateless_http enabled for revisions supported by SDK 2.0.0
- SDK transport settings: json_response=True with no request-scoped streaming or progress

SDK 2.0.0 also negotiates the earlier revisions it supports; the server does not falsely advertise that only one revision is accepted. The service provides no event store, event replay, or resumability. A client retries an idempotent read tool call with the same arguments after a transport failure.

TransportSecuritySettings enables DNS-rebinding protection with these default allowed hosts:

- miner-mcp
- miner-mcp:8000
- localhost
- localhost:8000
- 127.0.0.1
- 127.0.0.1:8000

Requests with any other Host value receive the SDK transport rejection. Requests without Origin are accepted for non-browser server-to-server clients. When Origin is present, it must exactly match an entry in the deployment's MCP_ALLOWED_ORIGINS allowlist; otherwise the request is rejected. The default list contains only http://miner-mcp:8000 and may be narrowed or extended through deployment configuration.

### 6.2 Resource market://capabilities

The resource returns application/json with a machine-readable document containing:

- service version;
- preferred and supported MCP protocol versions;
- supported index IDs;
- supported native and derived intervals;
- supported indicator names and parameter bounds;
- pagination defaults and maximums;
- output formats;
- adjusted price declaration;
- amount estimation formula and field name;
- date and timestamp conventions;
- partial-period behavior;
- index history mode and retained resolvable boundaries;
- current algorithm version;
- current bar transformation version;
- current source revision semantics.

The same required behavior appears in tool descriptions, schemas, and errors. The capabilities resource is supplemental discovery data because an MCP host decides whether resources are exposed to a model.

Both tools declare closed inputSchema and outputSchema definitions during tool discovery. The low-level SDK does not enforce these schemas, so MinerMCP performs explicit input and output validation.

The resource handler returns ReadResourceResult with one TextResourceContents item whose URI is market://capabilities, MIME type is application/json, and text is canonical JSON. An unknown resource uses JSON-RPC -32602. An internal resource failure uses JSON-RPC -32603; resources do not use the tool isError contract.

## 7. Tool get_index_constituents

### 7.1 Input schema

~~~json
{
  "index": "spx",
  "as_of_date": "2026-08-07"
}
~~~

Rules:

- index is required and is one of spx, ndx, iwd, iwf, or iwm.
- as_of_date is optional and uses ISO 8601 calendar date format YYYY-MM-DD.
- Unknown fields are rejected with additionalProperties set to false.

### 7.2 Version 1 history semantics

The resource advertises index_history_mode as observed_valid_through.

For an explicit as_of_date:

1. If the date is earlier than earliest_resolvable_boundary, return coverage_unavailable.
2. If the date is within the retained boundary range, return the earliest valid-through boundary whose as_of_date is greater than or equal to the request.
3. If the date is later than latest_resolvable_boundary, return the latest list and set stale to true.

If as_of_date is omitted, return the latest stored list, set requested_date to null, and set stale to false.

stale has one narrow definition: an explicit requested date is later than latest_resolvable_boundary. It is not a general freshness judgment. Every result also includes latest_boundary_age_sessions relative to the latest closed NYSE session so clients can assess age when as_of_date is omitted.

The output metadata must make the limitation unambiguous. The field resolved_boundary_date is the stored valid-through boundary selected by DataMiner; it is not represented as an immutable membership effective date.

### 7.3 Phase 2 history semantics

Phase 2 introduces an append-only membership history populated from authoritative effective-date sources or an auditable backfill. Resolution then changes to the latest effective date less than or equal to the request.

The MCP tool schema remains stable. The capability resource changes index_history_mode to strict_effective_date. No phase 2 record may be inferred solely from the mutable valid-through records.

### 7.4 Output

The result member of a successful tool envelope is:

~~~json
{
  "index": "spx",
  "requested_date": "2026-08-07",
  "resolved_boundary_date": "2026-04-01",
  "earliest_resolvable_boundary": "2025-03-18",
  "latest_resolvable_boundary": "2026-04-01",
  "latest_boundary_age_sessions": 89,
  "history_mode": "observed_valid_through",
  "stale": true,
  "tickers": ["AAPL", "MSFT"]
}
~~~

Ticker order is deterministic: preserve stored order, normalize symbols, and remove any normalization-created duplicate by keeping its first occurrence. Empty storage is data_not_found, not a successful empty list.

## 8. Tool get_market_data

### 8.1 Input schema

~~~json
{
  "ticker": "AAPL",
  "start": "2026-01-01",
  "end": "2026-08-07",
  "interval": "1d",
  "indicators": [
    {"name": "ema", "periods": [10, 20, 50]},
    {"name": "macd", "configs": [{"fast": 12, "slow": 26, "signal": 9}]},
    {"name": "rsi", "periods": [14]},
    {"name": "atr", "periods": [14]}
  ],
  "include_partial": false,
  "output_format": "columnar",
  "page_size": 500,
  "cursor": null
}
~~~

Rules:

- ticker, start, end, and interval are required on the first page.
- start and end accept either ISO dates or RFC 3339 timestamps with an explicit offset.
- start must be less than or equal to end after normalization.
- Date-only bounds refer to New York session dates and are inclusive.
- DataMiner applies a new pure deterministic symbol normalizer: trim ASCII surrounding whitespace, uppercase ASCII letters, convert the repository's accepted hyphen form to canonical dot form, and reject characters outside A-Z, 0-9, dot, caret, and hyphen before conversion.
- Each indicator period is an integer from 2 through 2000.
- A request may contain at most 50 unique expanded indicator configurations after normalization.
- Exact duplicate configurations are de-duplicated before the unique-configuration limit is applied.
- Raw input is independently bounded to 50 indicator groups and 200 expanded entries before de-duplication.
- page_size defaults to 500 and is limited to 1 through 2000.
- include_partial defaults to false.
- output_format defaults to columnar and accepts columnar or objects.
- indicators defaults to an empty list.
- Unknown fields are rejected.

JSON Schema default keywords are descriptive annotations; MinerMCP explicitly applies these defaults after structural validation and before semantic validation.

The MCP read path does not call the existing SEC-backed ticker regulator because that regulator can refresh from the network. Symbol existence is established only by the local market-data query. This keeps read tools independent of external network availability.

On a cursor page, clients repeat the original query fields unchanged and supply cursor. MinerMCP verifies that the query fingerprint still matches.

### 8.2 Supported intervals

| Interval | Source |
| --- | --- |
| 5m | Native Bar records |
| 10m | Derived from 5m |
| 15m | Derived from 5m |
| 30m | Derived from 5m |
| 65m | Derived from 5m |
| 98m | Derived from 5m |
| 130m | Derived from 5m |
| 1d | Native TickerDailyInfo records |
| 1w | Derived from 1d |
| 1mo | Derived from 1d |

No other interval is accepted in version 1.

The MCP interval 1w maps deliberately to DataMiner's existing 1wk literal at the boundary. The public MCP spelling remains 1w.

### 8.3 Dynamic indicator schema

Supported forms are:

~~~json
[
  {"name": "sma", "periods": [10, 20, 200]},
  {"name": "ema", "periods": [10, 20, 50]},
  {
    "name": "macd",
    "configs": [
      {"fast": 10, "slow": 20, "signal": 5},
      {"fast": 12, "slow": 26, "signal": 9}
    ]
  },
  {"name": "rsi", "periods": [7, 14]},
  {"name": "atr", "periods": [14]}
]
~~~

For MACD, fast must be less than slow. All three MACD periods use the same 2 through 2000 bound.

Canonical output column names are:

- sma:N
- ema:N
- rsi:N
- atr:N
- macd:F/S/G.line
- macd:F/S/G.signal
- macd:F/S/G.histogram

N, F, S, and G are decimal integer parameters after validation.

Output columns always begin with the eight base fields in documented order. Indicator columns follow the first occurrence of each de-duplicated configuration in the request; one MACD configuration emits line, signal, then histogram.

### 8.4 Base output fields

Each logical row has:

- timestamp: UTC RFC 3339 timestamp;
- session_date: New York calendar date;
- open;
- high;
- low;
- close;
- volume;
- amount_estimate.

Stored OHLC values are returned unchanged under the owner-provided adjusted-data invariant. Metadata declares price_adjustment as stored_adjusted and adjustment_provenance as operator_asserted.

amount_estimate is calculated for every source bar as:

~~~text
((high + low + close) / 3) * volume
~~~

The field is named amount_estimate, not amount, because it is an estimate rather than exchange-reported turnover. A source estimate is null when any required price or volume value is null. Derived intervals sum available non-null source estimates and return null when every source estimate is null.

### 8.5 Columnar output

Columnar is the default because it avoids repeating field names for every bar. The result member of a successful tool envelope is:

~~~json
{
  "ticker": "AAPL",
  "interval": "1d",
  "output_format": "columnar",
  "columns": [
    "timestamp",
    "session_date",
    "open",
    "high",
    "low",
    "close",
    "volume",
    "amount_estimate",
    "ema:10"
  ],
  "data": [
    ["2026-08-07T20:00:00Z", "2026-08-07", 1, 2, 0.5, 1.5, 100, 133.3333333333, 1.4]
  ],
  "next_cursor": null,
  "metadata": {
    "requested_start": "2026-01-01",
    "requested_end": "2026-08-07",
    "returned_start": "2026-08-07T20:00:00Z",
    "returned_end": "2026-08-07T20:00:00Z",
    "row_count": 1,
    "requested_page_size": 500,
    "effective_page_size": 500,
    "native_source_interval": "1d",
    "interval_source": "native",
    "timezone": "America/New_York",
    "timestamp_semantics": "period_end",
    "price_adjustment": "stored_adjusted",
    "adjustment_provenance": "operator_asserted",
    "amount_field": "amount_estimate",
    "amount_method": "typical_price_times_volume",
    "include_partial": false,
    "partial_periods_included": false,
    "missing_bar_policy": "stored_as_is",
    "source_completeness": "not_evaluated",
    "source_revision": 42,
    "bar_transform_version": "bars-v1",
    "algorithm_version": "ta-v1",
    "indicators": [{"name": "ema", "period": 10}]
  }
}
~~~

### 8.6 Object output

Object output uses the same canonical field names. The result member of a successful tool envelope is:

~~~json
{
  "ticker": "AAPL",
  "interval": "1d",
  "output_format": "objects",
  "data": [
    {
      "timestamp": "2026-08-07T20:00:00Z",
      "session_date": "2026-08-07",
      "open": 1,
      "high": 2,
      "low": 0.5,
      "close": 1.5,
      "volume": 100,
      "amount_estimate": 133.3333333333,
      "ema:10": 1.4
    }
  ],
  "next_cursor": null,
  "metadata": {
    "requested_start": "2026-01-01",
    "requested_end": "2026-08-07",
    "returned_start": "2026-08-07T20:00:00Z",
    "returned_end": "2026-08-07T20:00:00Z",
    "row_count": 1,
    "requested_page_size": 500,
    "effective_page_size": 500,
    "native_source_interval": "1d",
    "interval_source": "native",
    "timezone": "America/New_York",
    "timestamp_semantics": "period_end",
    "price_adjustment": "stored_adjusted",
    "adjustment_provenance": "operator_asserted",
    "amount_field": "amount_estimate",
    "amount_method": "typical_price_times_volume",
    "include_partial": false,
    "partial_periods_included": false,
    "missing_bar_policy": "stored_as_is",
    "source_completeness": "not_evaluated",
    "source_revision": 42,
    "bar_transform_version": "bars-v1",
    "algorithm_version": "ta-v1",
    "indicators": [{"name": "ema", "period": 10}]
  }
}
~~~

Missing numeric values are null. NaN and infinity must never cross the MCP boundary.

### 8.7 Common response metadata

Both output formats use the same envelope and metadata. The envelope includes ticker, interval, output_format, data, next_cursor, and metadata; columnar output additionally includes columns.

metadata contains:

- requested_start and requested_end exactly as normalized;
- returned_start and returned_end;
- row_count for the current page;
- requested_page_size and effective_page_size;
- native_source_interval;
- interval_source, either native or derived;
- timezone as America/New_York;
- timestamp_semantics as period_end;
- price_adjustment as stored_adjusted;
- adjustment_provenance as operator_asserted;
- amount_field as amount_estimate;
- amount_method as typical_price_times_volume;
- include_partial and partial_periods_included;
- missing_bar_policy as stored_as_is;
- source_completeness as not_evaluated;
- source_revision;
- bar_transform_version;
- algorithm_version;
- normalized indicator specifications.

A valid range with no stored rows returns data_not_found. It does not return a successful empty first page. A later cursor page cannot be empty unless next_cursor on the preceding page was non-null because of a concurrent source change; that case returns cursor_stale.

### 8.8 Tool wire envelope

Each tool's outputSchema validates the structuredContent object and is a closed oneOf union:

- success: ok is true and result is the tool-specific success object;
- failure: ok is false and error is the common structured error object.

A successful CallToolResult has this shape:

~~~json
{
  "content": [
    {
      "type": "text",
      "text": "get_index_constituents succeeded: spx, 2 tickers"
    }
  ],
  "structuredContent": {
    "ok": true,
    "result": {
      "index": "spx",
      "requested_date": "2026-08-07",
      "resolved_boundary_date": "2026-04-01",
      "earliest_resolvable_boundary": "2025-03-18",
      "latest_resolvable_boundary": "2026-04-01",
      "latest_boundary_age_sessions": 89,
      "history_mode": "observed_valid_through",
      "stale": true,
      "tickers": ["AAPL", "MSFT"]
    }
  },
  "isError": false,
  "resultType": "complete"
}
~~~

An expected tool failure has this shape:

~~~json
{
  "content": [
    {
      "type": "text",
      "text": "get_market_data failed: cursor_stale; retry from the first page"
    }
  ],
  "structuredContent": {
    "ok": false,
    "error": {
      "code": "cursor_stale",
      "message": "Source data changed after this cursor was issued.",
      "retryable": true,
      "correlation_id": "01K2EXAMPLE",
      "retry_after_ms": null,
      "field": null
    }
  },
  "isError": true,
  "resultType": "complete"
}
~~~

content is required by MCP but contains only a bounded human-readable summary of at most 2048 UTF-8 bytes. Full bar arrays and constituent arrays appear only in structuredContent, avoiding a duplicate model-visible payload. Clients of this service must consume structuredContent for complete data.

Unknown tool names and malformed tools/call protocol parameters return JSON-RPC -32602. Known domain exceptions are translated to expected tool errors. Unexpected exceptions are caught only to attach a correlation ID, logged safely, and returned as JSON-RPC -32603 rather than a tool result.

### 8.9 Normative JSON Schema artifacts

Implementation stores these versioned JSON Schema 2020-12 documents under MinerMCP/src/miner_mcp/schemas and registers them unchanged with the low-level Server. The validator enables format assertion for date and date-time. The schemas below are normative; semantic checks listed after them are also mandatory.

get_index_constituents.input.json:

~~~json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "$id": "urn:miner-mcp:get-index-constituents:input:v1",
  "type": "object",
  "additionalProperties": false,
  "required": ["index"],
  "properties": {
    "index": {
      "type": "string",
      "enum": ["spx", "ndx", "iwd", "iwf", "iwm"]
    },
    "as_of_date": {
      "type": "string",
      "format": "date"
    }
  }
}
~~~

get_index_constituents.output.json:

~~~json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "$id": "urn:miner-mcp:get-index-constituents:output:v1",
  "$defs": {
    "error": {
      "type": "object",
      "additionalProperties": false,
      "required": ["code", "message", "retryable", "correlation_id", "retry_after_ms", "field"],
      "properties": {
        "code": {
          "type": "string",
          "enum": [
            "invalid_argument",
            "coverage_unavailable",
            "data_not_found",
            "cursor_invalid",
            "cursor_stale",
            "resource_busy",
            "rate_limited",
            "dependency_unavailable"
          ]
        },
        "message": {"type": "string", "minLength": 1, "maxLength": 1024},
        "retryable": {"type": "boolean"},
        "correlation_id": {"type": "string", "minLength": 1, "maxLength": 128},
        "retry_after_ms": {
          "oneOf": [
            {"type": "integer", "minimum": 0},
            {"type": "null"}
          ]
        },
        "field": {
          "oneOf": [
            {"type": "string", "minLength": 1, "maxLength": 256},
            {"type": "null"}
          ]
        }
      }
    },
    "result": {
      "type": "object",
      "additionalProperties": false,
      "required": [
        "index",
        "requested_date",
        "resolved_boundary_date",
        "earliest_resolvable_boundary",
        "latest_resolvable_boundary",
        "latest_boundary_age_sessions",
        "history_mode",
        "stale",
        "tickers"
      ],
      "properties": {
        "index": {"type": "string", "enum": ["spx", "ndx", "iwd", "iwf", "iwm"]},
        "requested_date": {
          "oneOf": [
            {"type": "string", "format": "date"},
            {"type": "null"}
          ]
        },
        "resolved_boundary_date": {"type": "string", "format": "date"},
        "earliest_resolvable_boundary": {"type": "string", "format": "date"},
        "latest_resolvable_boundary": {"type": "string", "format": "date"},
        "latest_boundary_age_sessions": {"type": "integer", "minimum": 0},
        "history_mode": {
          "type": "string",
          "enum": ["observed_valid_through", "strict_effective_date"]
        },
        "stale": {"type": "boolean"},
        "tickers": {
          "type": "array",
          "uniqueItems": true,
          "items": {"type": "string", "minLength": 1, "maxLength": 32}
        }
      }
    }
  },
  "oneOf": [
    {
      "type": "object",
      "additionalProperties": false,
      "required": ["ok", "result"],
      "properties": {
        "ok": {"const": true},
        "result": {"$ref": "#/$defs/result"}
      }
    },
    {
      "type": "object",
      "additionalProperties": false,
      "required": ["ok", "error"],
      "properties": {
        "ok": {"const": false},
        "error": {"$ref": "#/$defs/error"}
      }
    }
  ]
}
~~~

get_market_data.input.json:

~~~json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "$id": "urn:miner-mcp:get-market-data:input:v1",
  "$defs": {
    "periodsIndicator": {
      "type": "object",
      "additionalProperties": false,
      "required": ["name", "periods"],
      "properties": {
        "name": {"type": "string", "enum": ["sma", "ema", "rsi", "atr"]},
        "periods": {
          "type": "array",
          "minItems": 1,
          "maxItems": 200,
          "items": {"type": "integer", "minimum": 2, "maximum": 2000}
        }
      }
    },
    "macdConfig": {
      "type": "object",
      "additionalProperties": false,
      "required": ["fast", "slow", "signal"],
      "properties": {
        "fast": {"type": "integer", "minimum": 2, "maximum": 2000},
        "slow": {"type": "integer", "minimum": 2, "maximum": 2000},
        "signal": {"type": "integer", "minimum": 2, "maximum": 2000}
      }
    },
    "macdIndicator": {
      "type": "object",
      "additionalProperties": false,
      "required": ["name", "configs"],
      "properties": {
        "name": {"const": "macd"},
        "configs": {
          "type": "array",
          "minItems": 1,
          "maxItems": 200,
          "items": {"$ref": "#/$defs/macdConfig"}
        }
      }
    }
  },
  "type": "object",
  "additionalProperties": false,
  "required": ["ticker", "start", "end", "interval"],
  "properties": {
    "ticker": {"type": "string", "minLength": 1, "maxLength": 32},
    "start": {
      "type": "string",
      "oneOf": [
        {"format": "date"},
        {"format": "date-time"}
      ]
    },
    "end": {
      "type": "string",
      "oneOf": [
        {"format": "date"},
        {"format": "date-time"}
      ]
    },
    "interval": {
      "type": "string",
      "enum": ["5m", "10m", "15m", "30m", "65m", "98m", "130m", "1d", "1w", "1mo"]
    },
    "indicators": {
      "type": "array",
      "maxItems": 50,
      "items": {
        "oneOf": [
          {"$ref": "#/$defs/periodsIndicator"},
          {"$ref": "#/$defs/macdIndicator"}
        ]
      },
      "default": []
    },
    "include_partial": {"type": "boolean", "default": false},
    "output_format": {
      "type": "string",
      "enum": ["columnar", "objects"],
      "default": "columnar"
    },
    "page_size": {
      "type": "integer",
      "minimum": 1,
      "maximum": 2000,
      "default": 500
    },
    "cursor": {
      "oneOf": [
        {"type": "string", "minLength": 1, "maxLength": 4096},
        {"type": "null"}
      ],
      "default": null
    }
  }
}
~~~

Mandatory semantic input validation additionally enforces start less than or equal to end, explicit RFC 3339 offsets for date-time values, MACD fast less than slow, at most 200 raw expanded entries, at most 50 expanded configurations after de-duplication, at most 158 emitted columns, and an unchanged normalized query fingerprint on cursor pages.

get_market_data.output.json:

~~~json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "$id": "urn:miner-mcp:get-market-data:output:v1",
  "$defs": {
    "error": {
      "type": "object",
      "additionalProperties": false,
      "required": ["code", "message", "retryable", "correlation_id", "retry_after_ms", "field"],
      "properties": {
        "code": {
          "type": "string",
          "enum": [
            "invalid_argument",
            "coverage_unavailable",
            "data_not_found",
            "cursor_invalid",
            "cursor_stale",
            "resource_busy",
            "rate_limited",
            "dependency_unavailable"
          ]
        },
        "message": {"type": "string", "minLength": 1, "maxLength": 1024},
        "retryable": {"type": "boolean"},
        "correlation_id": {"type": "string", "minLength": 1, "maxLength": 128},
        "retry_after_ms": {
          "oneOf": [
            {"type": "integer", "minimum": 0},
            {"type": "null"}
          ]
        },
        "field": {
          "oneOf": [
            {"type": "string", "minLength": 1, "maxLength": 256},
            {"type": "null"}
          ]
        }
      }
    },
    "normalizedIndicator": {
      "oneOf": [
        {
          "type": "object",
          "additionalProperties": false,
          "required": ["name", "period"],
          "properties": {
            "name": {"type": "string", "enum": ["sma", "ema", "rsi", "atr"]},
            "period": {"type": "integer", "minimum": 2, "maximum": 2000}
          }
        },
        {
          "type": "object",
          "additionalProperties": false,
          "required": ["name", "fast", "slow", "signal"],
          "properties": {
            "name": {"const": "macd"},
            "fast": {"type": "integer", "minimum": 2, "maximum": 2000},
            "slow": {"type": "integer", "minimum": 2, "maximum": 2000},
            "signal": {"type": "integer", "minimum": 2, "maximum": 2000}
          }
        }
      ]
    },
    "metadata": {
      "type": "object",
      "additionalProperties": false,
      "required": [
        "requested_start",
        "requested_end",
        "returned_start",
        "returned_end",
        "row_count",
        "requested_page_size",
        "effective_page_size",
        "native_source_interval",
        "interval_source",
        "timezone",
        "timestamp_semantics",
        "price_adjustment",
        "adjustment_provenance",
        "amount_field",
        "amount_method",
        "include_partial",
        "partial_periods_included",
        "missing_bar_policy",
        "source_completeness",
        "source_revision",
        "bar_transform_version",
        "algorithm_version",
        "indicators"
      ],
      "properties": {
        "requested_start": {
          "type": "string",
          "oneOf": [
            {"format": "date"},
            {"format": "date-time"}
          ]
        },
        "requested_end": {
          "type": "string",
          "oneOf": [
            {"format": "date"},
            {"format": "date-time"}
          ]
        },
        "returned_start": {"type": "string", "format": "date-time"},
        "returned_end": {"type": "string", "format": "date-time"},
        "row_count": {"type": "integer", "minimum": 1, "maximum": 2000},
        "requested_page_size": {"type": "integer", "minimum": 1, "maximum": 2000},
        "effective_page_size": {"type": "integer", "minimum": 1, "maximum": 2000},
        "native_source_interval": {"type": "string", "enum": ["5m", "1d"]},
        "interval_source": {"type": "string", "enum": ["native", "derived"]},
        "timezone": {"const": "America/New_York"},
        "timestamp_semantics": {"const": "period_end"},
        "price_adjustment": {"const": "stored_adjusted"},
        "adjustment_provenance": {"const": "operator_asserted"},
        "amount_field": {"const": "amount_estimate"},
        "amount_method": {"const": "typical_price_times_volume"},
        "include_partial": {"type": "boolean"},
        "partial_periods_included": {"type": "boolean"},
        "missing_bar_policy": {"const": "stored_as_is"},
        "source_completeness": {"const": "not_evaluated"},
        "source_revision": {"type": "integer", "minimum": 1},
        "bar_transform_version": {"const": "bars-v1"},
        "algorithm_version": {"const": "ta-v1"},
        "indicators": {
          "type": "array",
          "maxItems": 50,
          "items": {"$ref": "#/$defs/normalizedIndicator"}
        }
      }
    },
    "columns": {
      "type": "array",
      "minItems": 8,
      "maxItems": 158,
      "uniqueItems": true,
      "prefixItems": [
        {"const": "timestamp"},
        {"const": "session_date"},
        {"const": "open"},
        {"const": "high"},
        {"const": "low"},
        {"const": "close"},
        {"const": "volume"},
        {"const": "amount_estimate"}
      ],
      "items": {
        "type": "string",
        "pattern": "^(sma|ema|rsi|atr):[0-9]+$|^macd:[0-9]+/[0-9]+/[0-9]+\\.(line|signal|histogram)$"
      }
    },
    "columnarRow": {
      "type": "array",
      "minItems": 8,
      "maxItems": 158,
      "prefixItems": [
        {"type": "string", "format": "date-time"},
        {"type": "string", "format": "date"},
        {"type": ["number", "null"]},
        {"type": ["number", "null"]},
        {"type": ["number", "null"]},
        {"type": ["number", "null"]},
        {"type": ["number", "null"]},
        {"type": ["number", "null"]}
      ],
      "items": {
        "type": ["number", "null"]
      }
    },
    "objectRow": {
      "type": "object",
      "additionalProperties": false,
      "required": [
        "timestamp",
        "session_date",
        "open",
        "high",
        "low",
        "close",
        "volume",
        "amount_estimate"
      ],
      "properties": {
        "timestamp": {"type": "string", "format": "date-time"},
        "session_date": {"type": "string", "format": "date"},
        "open": {"type": ["number", "null"]},
        "high": {"type": ["number", "null"]},
        "low": {"type": ["number", "null"]},
        "close": {"type": ["number", "null"]},
        "volume": {"type": ["number", "null"]},
        "amount_estimate": {"type": ["number", "null"]}
      },
      "patternProperties": {
        "^(sma|ema|rsi|atr):[0-9]+$|^macd:[0-9]+/[0-9]+/[0-9]+\\.(line|signal|histogram)$": {
          "type": ["number", "null"]
        }
      }
    },
    "result": {
      "type": "object",
      "additionalProperties": false,
      "required": ["ticker", "interval", "output_format", "data", "next_cursor", "metadata"],
      "properties": {
        "ticker": {"type": "string", "minLength": 1, "maxLength": 32},
        "interval": {
          "type": "string",
          "enum": ["5m", "10m", "15m", "30m", "65m", "98m", "130m", "1d", "1w", "1mo"]
        },
        "output_format": {"type": "string", "enum": ["columnar", "objects"]},
        "columns": {"$ref": "#/$defs/columns"},
        "data": {"type": "array", "minItems": 1, "maxItems": 2000},
        "next_cursor": {
          "oneOf": [
            {"type": "string", "minLength": 1, "maxLength": 4096},
            {"type": "null"}
          ]
        },
        "metadata": {"$ref": "#/$defs/metadata"}
      },
      "oneOf": [
        {
          "required": ["columns"],
          "properties": {
            "output_format": {"const": "columnar"},
            "data": {
              "type": "array",
              "minItems": 1,
              "maxItems": 2000,
              "items": {"$ref": "#/$defs/columnarRow"}
            }
          }
        },
        {
          "not": {"required": ["columns"]},
          "properties": {
            "output_format": {"const": "objects"},
            "data": {
              "type": "array",
              "minItems": 1,
              "maxItems": 2000,
              "items": {"$ref": "#/$defs/objectRow"}
            }
          }
        }
      ]
    }
  },
  "oneOf": [
    {
      "type": "object",
      "additionalProperties": false,
      "required": ["ok", "result"],
      "properties": {
        "ok": {"const": true},
        "result": {"$ref": "#/$defs/result"}
      }
    },
    {
      "type": "object",
      "additionalProperties": false,
      "required": ["ok", "error"],
      "properties": {
        "ok": {"const": false},
        "error": {"$ref": "#/$defs/error"}
      }
    }
  ]
}
~~~

Mandatory semantic output validation additionally enforces column names exactly match the normalized indicator request, every columnar row has the same width as columns, timestamp and session_date occupy the first two positions, numeric values are finite before serialization, row_count equals data length, row_count is no greater than effective_page_size, timestamps increase strictly, and the cell and serialized-byte limits are satisfied.

## 9. Time and resampling rules

### 9.1 Canonical time model

- Intraday source timestamps are normalized from epoch seconds to timezone-aware UTC.
- timestamp is always serialized as UTC RFC 3339 and denotes the exclusive right edge, or period end, of the bar.
- session_date is derived in America/New_York.
- Date-only request bounds select complete New York exchange sessions inclusively.
- Timestamp bounds filter instants inclusively after conversion to UTC.

DataMiner normalizes the native source's label convention to period-end timestamps before filtering or pagination. For a regular 5-minute bar beginning at 09:30 New York, timestamp is the 09:35 New York instant. A daily bar is timestamped at that session's official close.

Resampling always materializes the complete exchange or calendar bucket from available stored source rows before applying start and end filters. Output inclusion is decided by the normalized period-end timestamp. A request beginning in the middle of a week therefore does not manufacture a truncated weekly bar.

### 9.2 Intraday resampling

All version 1 intraday output is limited to the official NYSE regular session. Derived intraday buckets are anchored to the regular-session open at 09:30 America/New_York for each session. Buckets never cross a session boundary. Stored pre-market and post-market rows, if any, are outside the version 1 result contract.

DataMiner must implement this with a timezone-aware exchange schedule. It must not reuse the current fixed 13:30 UTC anchoring helper, which is wrong when New York is not on daylight time, or the generic pandas weekly resampler without an exchange calendar.

Aggregation is:

- open: open from the chronologically first stored source row, including null;
- high: maximum non-null source high, or null when every source high is null;
- low: minimum non-null source low, or null when every source low is null;
- close: close from the chronologically last stored source row, including null;
- volume: sum of available non-null source volume, or null when every source volume is null;
- amount_estimate: sum of source amount_estimate.

The period-end timestamp is the earlier of the nominal bucket end and the official session close. The 98-minute interval creates four session-anchored buckets on a normal session. The final bucket can be shorter than 98 minutes and is period_closed when the exchange session closes.

The same end-of-session rule applies to any derived bucket truncated by the regular close. A bucket is not an open partial merely because its elapsed duration is shorter than its nominal interval.

### 9.3 Weekly and monthly resampling

Weekly and monthly bars are derived only from native daily bars.

- Weekly groups use New York exchange weeks.
- Monthly groups use New York calendar months.
- OHLCV and amount_estimate use the same first, maximum, minimum, last, and sum rules.
- The output timestamp is the UTC instant corresponding to the final included session close.
- session_date is the final included New York session date.

### 9.4 Partial periods

When include_partial is false, the current not-yet-closed native bar or derived period is excluded using the exchange calendar.

When include_partial is true, it is returned and metadata includes partial_periods_included as true. Completed historical periods are unaffected.

For an included open period, timestamp is the end of its last stored source bar, never a future scheduled close. Its values and timestamp may advance as source data arrives, which also advances the source revision and invalidates older cursors.

Open native or derived periods are request-only. Their indicator values are computed from the last closed cached checkpoint plus current source rows and are never persisted as cache chunks or reusable checkpoints.

### 9.5 Missing bars

The service returns stored bars as-is:

- no synthetic bars;
- no gap filling;
- no forward filling;
- no gap flags;
- no completeness claim beyond the stored records and partial-period rule.

period_closed describes time only. It never implies source_complete. Response metadata declares source_completeness as not_evaluated.

## 10. Indicator algorithms

Indicators are computed after the requested interval has been materialized. This makes a 20-period EMA on 30m data an EMA over 30m closes, not a resampled 5m EMA.

The initial algorithm namespace is ta-v1.

The initial normalization and resampling namespace is bars-v1. It covers source timestamp normalization, regular-session filtering, interval aggregation, partial-period labeling, and amount estimation. Any behavioral change increments this namespace.

Existing precomputed SMA and EMA fields on TickerDailyInfo are not authoritative for this API. Version 1 computes or reads ta-v1 cached series through the same dynamic path for every interval and parameter, which prevents mixed algorithm histories.

### 10.1 SMA

SMA(N) is the arithmetic rolling mean of close over N observations. It requires N observations before producing a value.

### 10.2 EMA

EMA(N) uses pandas ewm with span=N and adjust=False, matching the existing DataMiner implementation.

### 10.3 MACD

For MACD(fast, slow, signal):

- line = EMA(fast) of close minus EMA(slow) of close;
- signal = EMA(signal) of line;
- histogram = line minus signal.

All EMA calculations use adjust=False.

### 10.4 RSI

RSI(N) uses Wilder smoothing:

1. Calculate consecutive close changes, gains, and absolute losses.
2. Seed average gain and average loss from the arithmetic mean of the first N changes.
3. Continue recursively with alpha equal to 1 divided by N.
4. Calculate relative strength and RSI as 100 minus 100 divided by 1 plus relative strength.

If average loss is zero and average gain is positive, RSI is 100. If both are zero, RSI is 50.

### 10.5 ATR

ATR(N) uses true range:

~~~text
max(
  high - low,
  abs(high - previous_close),
  abs(low - previous_close)
)
~~~

The first ATR is the arithmetic mean of the first N true ranges. Later values use Wilder smoothing with alpha equal to 1 divided by N.

For the earliest stored bar, where previous_close does not exist, true range is high minus low. ATR therefore first becomes non-null on the Nth available bar.

This ta-v1 ATR is intentionally distinct from the existing wedge strategy's immediate pandas EWM ATR. The MCP result never mixes those algorithms.

### 10.6 Warm-up data

Warm-up rows are used for calculation only and are not returned.

- SMA reads at least N minus 1 output bars before the first returned bar.
- EMA and MACD resume from a prior ta-v1 cached recursive state. On a cold build with no prior state, they read from the earliest stored output bar so initialization exactly matches pandas adjust=False over the full available series.
- RSI and ATR resume from a prior ta-v1 Wilder state. On a cold build with no prior state, they read from the earliest stored output bar to seed and advance the recursive state.

SMA is null until N closes exist. RSI is null until N price changes exist. ATR is null until N true ranges exist. EMA follows the existing pandas behavior and produces a value from the first available close; MACD components follow their underlying EMA initialization. Storage history, rather than synthetic observations, determines the first non-null value.

### 10.7 Null indicator inputs

No indicator input is imputed. SMA is null when any close in its N-row window is null. For EMA, MACD, RSI, and ATR, a row missing a required input produces null and does not advance recursive state; the next valid row resumes from the last valid checkpoint. ATR retains the last valid previous close across such a row.

## 11. Pagination and cursors

Pagination is ordered strictly by timestamp ascending.

An opaque cursor contains:

- schema version;
- normalized query fingerprint;
- last returned period-end timestamp;
- source revision;
- bar transformation version;
- algorithm version;
- output format;
- issue time and expiry time.

The cursor is JSON encoded, URL-safe base64 encoded, and signed with HMAC-SHA256 using a runtime secret. It expires after one hour.

The fingerprint is SHA-256 over RFC 8785 canonical JSON after defaults, ticker/date normalization, and indicator de-duplication. It includes page_size and the first-occurrence indicator order and excludes cursor itself. DataMiner enforces one output row per ticker, requested interval, and period-end timestamp, so no secondary pagination tie-breaker is required.

Cursor behavior:

- Signature failure, expiry, or malformed state returns cursor_invalid.
- Query parameters that differ from the signed fingerprint return cursor_invalid.
- A source revision, bar transformation version, or indicator algorithm version change returns cursor_stale.
- A cursor is never accepted for a different ticker, interval, range, indicator set, partial flag, or output format.

The page size may be repeated but must match the signed query. Returning a stale error instead of silently mixing revisions keeps every multi-page result internally consistent.

## 12. Revision tracking

Persistent caching requires a source revision that changes whenever an ingestion operation inserts, updates, or deletes bars relevant to a cached series.

### 12.1 Collection market_data_revision

One current state record exists per ticker and native source interval, with at least:

- ticker;
- source_interval, either 1d or 5m;
- status, either stable or mutating;
- committed_revision;
- pending_revision and mutation_id while mutating;
- dirty_from and dirty_to timestamps;
- latest_source_timestamp;
- change_type;
- updated_at;
- writer_id.

The companion market_data_revision_event collection is mandatory. Every committed event contains its revision, mutation_id, affected source range, change type, and commit time. mutation_id is unique, making recovery idempotent.

All repository paths that insert, update, replace, or delete daily or intraday source data must use the revision protocol. This includes ingestion, maintenance, repair, and backfill paths. Direct out-of-band MongoDB writes are outside the cache-coherency contract and must be disabled operationally.

### 12.2 Standalone MongoDB mutation protocol

The deployed MongoDB is standalone, so version 1 does not assume multi-document transactions. Each mutation uses this two-phase barrier:

1. Acquire an exclusive writer lease for the ticker and source interval.
2. Atomically change the state from stable to mutating, allocate pending_revision, and record mutation_id plus the conservative dirty range.
3. Readers that observe mutating wait within their deadline. They do not read or publish source-dependent results while the state is mutating.
4. Perform the source mutation idempotently under mutation_id.
5. Insert the committed revision event idempotently.
6. Atomically set committed_revision to pending_revision, clear pending state, set status to stable, and release the writer lease.

A crash before step 6 leaves the state mutating, so readers cannot accept an old cache entry against partially changed source data. Recovery replays or verifies the idempotent mutation, ensures the revision event exists, and completes step 6. If automatic reconciliation cannot prove the mutation outcome, readiness stays false for that source key and an operator must resolve it.

Every source read follows an optimistic snapshot protocol:

1. Read a stable committed_revision.
2. Read the required source rows and validated cache rows.
3. Re-read market_data_revision.
4. Accept the data only if status is still stable and committed_revision is unchanged; otherwise discard the work and retry within the deadline.

This final revision check is required even for requests without indicators.

If the deployment later moves MongoDB to a replica set, a transactionally consistent source mutation and revision event can replace this protocol. That is an optimization, not a version 1 dependency.

### 12.3 Bootstrap and operational invariant

Deployment creates required revision records and indexes before MinerMCP becomes ready. Each existing ticker and native interval starts at committed_revision 1 with a conservative dirty range covering all stored history.

Every supported source writer must be migrated to the revision protocol before MinerMCP becomes ready. A migration records revision_protocol_version 1 only after the deployed writers and maintenance entry points use the shared mutation API; readiness requires that marker. Until it exists, get_market_data returns dependency_unavailable because an optimistic revision check cannot detect an uninstrumented writer.

## 13. Persistent indicator cache

### 13.1 Collection indicator_series_cache

Cache entries are stored per individual indicator configuration and chunked to at most 2000 output points.

The logical key includes:

- ticker;
- output interval;
- normalized indicator specification hash;
- bar transformation version;
- algorithm version;
- chunk start;
- chunk end.

Each record also contains:

- ordered timestamps and indicator values;
- the recursive checkpoint required to continue EMA, MACD, RSI, or ATR;
- built_revision;
- source_dependency_start and source_dependency_end;
- terminal state, such as ready or failed;
- created_at and last_accessed_at;
- source coverage used;
- lease owner and lease expiry while building;
- failure metadata that is safe to expose internally.

Base OHLCV rows remain sourced from canonical collections. The cache stores derived indicator series, not a second authoritative copy of source bars.

### 13.2 Write-through flow

1. Resolve a stable committed source revision.
2. Read ready chunks for the requested indicator configurations.
3. Validate or promote older chunks using every intervening revision event.
4. Acquire a bounded Mongo lease for missing chunks and the target revision.
5. Read warm-up source data and compute each missing indicator.
6. Re-read the revision and discard the build unless it is still stable and unchanged.
7. Persist closed-period ready chunks using an idempotent compare-and-set for the target revision; never persist an open-period value or checkpoint.
8. Assemble indicators with the source rows read under the same optimistic snapshot.
9. Re-read the revision again immediately before returning; discard and retry if it changed.

At most two cold cache builds may execute concurrently in one service container. Additional cold builds fail with resource_busy rather than consuming unbounded memory.

If another worker owns a valid lease, the request waits only within the request deadline. Expired leases can be recovered safely.

### 13.3 Invalidation

- built_revision is metadata, not part of the logical cache key.
- A chunk from an older revision is considered only when all intervening revision events are present.
- For SMA, an event invalidates a chunk when its dirty range intersects the chunk's finite source dependency range.
- For EMA, MACD, RSI, and ATR, an event invalidates a chunk when dirty_from is at or before the chunk end because recursive state depends on earlier history.
- An append strictly after a closed historical chunk end leaves that chunk valid. A compare-and-set promotes its built_revision to the current revision without copying values.
- A missing revision event forces a cache miss and rebuild; it can never produce a cache hit.
- A bar transformation change uses a new bars version namespace.
- An algorithm change uses a new algorithm version namespace instead of mutating old values.
- Cache publication and response assembly both require a final unchanged-revision check.

Old cache records have an expire_at field backed by a TTL index. A successful hit extends expiry. The default idle retention is 14 days. A maintenance job also removes obsolete algorithm namespaces and failed builds. Correctness does not depend on immediate deletion.

The indicator cache has a default 512 MiB logical-data budget. Before a write that would cross the budget, maintenance evicts least-recently-used ready chunks down to a 90 percent target. If capacity cannot be recovered, the request returns correctly computed data but skips cache persistence. Source data is never deleted to make room for cache.

## 14. Errors

Expected domain failures return an MCP tool result with isError set to true and structured error content. Transport-level or protocol-level failures remain protocol errors.

Stable public codes are:

| Code | Meaning |
| --- | --- |
| invalid_argument | Schema, enum, range, ordering, or indicator validation failed |
| coverage_unavailable | Requested index date predates the earliest resolvable retained boundary |
| data_not_found | No matching index record or market bars exist |
| cursor_invalid | Cursor is malformed, expired, mismatched, or has a bad signature |
| cursor_stale | Source data changed since the cursor was issued |
| resource_busy | Cold-build concurrency is exhausted |
| rate_limited | Per-client or global tool rate limit is exhausted |
| dependency_unavailable | MongoDB or another required internal dependency is unavailable |

Every error response includes code, message, retryable, correlation_id, nullable retry_after_ms, and nullable field. Validation errors put the safe input path in field; other errors set it to null. Internal exception text and stack traces are not returned.

Unexpected exceptions are not expected tool errors and never enter structuredContent. MinerMCP returns JSON-RPC -32603 with safe error data containing only correlation_id; sanitized diagnostic detail and a stack trace remain in server logs.

## 15. Resource limits and deadlines

Version 1 limits are:

- indicator period: 2 through 2000;
- expanded indicator configurations: at most 50;
- default page size: 500;
- maximum page size: 2000;
- maximum emitted columns: 158;
- maximum cells in one result page: 50,000;
- maximum serialized structuredContent: 4 MiB;
- maximum text content summary: 2048 UTF-8 bytes;
- persistent indicator-cache logical budget: 512 MiB;
- cold cache builds per service container: 2;
- tool deadline: 120 seconds;
- service memory limit: 1536 MiB;
- service CPU limit: 2 cores;
- Uvicorn workers: 1;
- blocking calculation thread pool: 2 threads.

The requested page size is an upper bound. effective_page_size is the largest row count that satisfies the requested size, 2000-row maximum, 50,000-cell maximum, and 4 MiB serialized-byte maximum. The server stops before the first row that would exceed a bound and returns a cursor for that row. metadata reports requested_page_size and effective_page_size.

The 158-column ceiling is eight base columns plus 50 MACD configurations at three columns each. Requests exceeding the column ceiling fail before source reads.

The bounds are part of the capability resource and must be enforced before expensive reads or calculations.

### 15.1 Tool rate limits

An in-process token bucket applies per source container IP and tool name, with a second global bucket:

| Tool | Per-client sustained rate | Per-client burst | Global sustained rate | Global burst |
| --- | --- | --- | --- | --- |
| get_index_constituents | 120 per minute | 20 | 600 per minute | 100 |
| get_market_data | 60 per minute | 10 | 240 per minute | 40 |

Rate state need not persist across a restart. A rejected tool call returns rate_limited with isError true and retry_after_ms. Cold-build concurrency remains a separate resource limit. Defaults are configurable downward or upward through validated runtime settings and are reported by the capabilities resource.

## 16. Deployment

### 16.1 Compose service

The service design is:

~~~yaml
miner-mcp:
  platform: linux/amd64
  build:
    context: ./mcp
    args:
      BASE_IMAGE: miner-base:latest
  restart: unless-stopped
  container_name: miner-mcp
  hostname: miner-mcp
  mem_limit: 1536m
  cpus: 2.0
  deploy:
    resources:
      limits:
        memory: 1536M
        cpus: "2.0"
  depends_on:
    mongodb:
      condition: service_healthy
  command: ["uvicorn", "miner_mcp.app:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1"]
  environment:
    RUNTIME_ENV: ${RUNTIME_ENV}
    MONGO_HOST: mongodb
    MONGO_PORT: "27017"
    MONGO_DB: ${MONGO_DB:?MONGO_DB must be derived and exported by deploy.sh}
    MCP_CURSOR_HMAC_SECRET: ${MCP_CURSOR_HMAC_SECRET:?MCP_CURSOR_HMAC_SECRET is required}
    MCP_ALLOWED_ORIGINS: ${MCP_ALLOWED_ORIGINS:-http://miner-mcp:8000}
    MCP_CACHE_MAX_BYTES: ${MCP_CACHE_MAX_BYTES:-536870912}
  expose:
    - "8000"
  healthcheck:
    test: ["CMD", "curl", "-fsS", "http://127.0.0.1:8000/readyz"]
    interval: 10s
    timeout: 5s
    retries: 12
    start_period: 20s
~~~

There is no profiles entry, so a normal deployment starts MinerMCP. There is no ports entry, so the endpoint is not published to the host.

The existing trading profile remains unchanged. deploy.sh clears COMPOSE_PROFILES for its default Compose up, so a value inherited from MINER_ENV cannot accidentally activate trading. A stopped ib-gateway or trader remains stopped. If an operator explicitly started the trading profile earlier, routine deployment preserves those running containers rather than interrupting a live trading session.

### 16.2 Build and release staging

The implementation adds:

- a top-level MinerMCP Python project and miner_mcp package;
- MinerMCP in the root project dependencies, tool.uv.sources, and tool.uv.workspace members, followed by a refreshed uv.lock;
- Deploy/mcp/Dockerfile and Deploy/mcp/release as the image context;
- MCP_RELEASE_DIR handling in Deploy/deploy.sh.

Before Compose build, deploy.sh recreates Deploy/mcp/release and copies Detonator, DataMiner, and MinerMCP into it. The Dockerfile copies release into the image and installs the three local packages with uv. The existing EXIT cleanup removes MCP_RELEASE_DIR on both success and failure.

This matches the repository's current image-build pattern and makes DataMiner importable without broadening the Docker context to the repository root.

### 16.3 MongoDB connection and readiness

Detonator's current make_db_connection chooses a hard-coded host and database from RUNTIME_ENV and does not consume MONGO_HOST, MONGO_PORT, or MONGO_DB. Version 1 must add an explicit environment-driven connection path used by DataMiner's MCP operations:

- explicit MONGO_HOST, MONGO_PORT, and MONGO_DB override legacy environment defaults;
- deploy.sh derives MONGO_DB as mongogo for PROD and mongogo-test for TEST or DEV when no explicit value is supplied, then exports the resolved value for Compose;
- MONGO_PORT is parsed as an integer from 1 through 65535;
- RUNTIME_ENV and the resolved database pair are validated so TEST or DEV cannot silently target mongogo;
- missing or invalid explicit values fail readiness;
- existing callers that do not provide explicit values retain their current behavior.

MongoDB receives an explicit healthcheck based on a local ping command. MinerMCP waits for service_healthy rather than service_started.

~~~yaml
mongodb:
  healthcheck:
    test: ["CMD", "mongosh", "--quiet", "--eval", "quit(db.adminCommand({ping: 1}).ok ? 0 : 2)"]
    interval: 10s
    timeout: 5s
    retries: 12
    start_period: 20s
~~~

Readiness succeeds only when:

- the process is accepting HTTP requests;
- DataMiner can ping MongoDB;
- required source and cache indexes are available;
- the cursor signing secret is present.

Liveness at /healthz checks process health only. Readiness at /readyz checks dependency readiness. Neither endpoint returns secrets or collection data.

### 16.4 Deployment completion

MCP_CURSOR_HMAC_SECRET is a base64url string without padding that decodes to exactly 32 bytes generated by a cryptographically secure random source. It is generated once, stored outside Git in the MINER_ENV file with mode 0600, and reused across routine deployments. deploy.sh validates the encoding and decoded length without printing it; Compose also uses required-variable interpolation, and the application repeats validation at startup.

Rotating the secret deliberately invalidates every active cursor. Because cursors expire after one hour, rotation is performed as a maintenance action and clients restart pagination from the first page. Version 1 does not retain an old verification key.

While deploy.sh is being changed, existing GitHub-token and mail-password value logging is replaced with presence-only status. No deployment path prints credential values.

A normal deployment:

1. Clears COMPOSE_PROFILES for the default deployment command.
2. Builds the selected images without starting stopped trading services.
3. Runs default-profile Compose up with --wait and a 420-second timeout, covering the approximately 400-second sequential MongoDB and MinerMCP healthcheck budget plus scheduling overhead.
4. Fails if the MinerMCP healthcheck never becomes healthy.

Detached container creation alone is not deployment success.

### 16.5 Runtime image

The service follows the repository's existing Python 3.12 and uv base-image pattern and runs as the existing non-root miner user.

Deploy/base/Dockerfile.base currently pins linux/amd64. Version 1 makes that inherited constraint explicit with platform: linux/amd64; Docker Desktop on the current arm64 host therefore uses emulation. Native multi-architecture base-image work is a separate repository-wide change, not hidden inside the MCP service. Performance evidence records whether execution was native or emulated.

## 17. Security

- The MCP port is private to the Compose network.
- No OAuth is required for the trusted internal network in version 1.
- The cursor HMAC secret is runtime-only and is never a build argument.
- Deployment scripts must not print the cursor secret.
- MongoDB credentials, if enabled, are injected at runtime.
- Tool schemas are closed and reject unknown fields.
- DNS-rebinding protection validates every Host header and every present Origin header.
- Per-client and global token buckets rate-limit both tools.
- Ticker, interval, and indicator values are validated before reaching persistence operations.
- The MCP layer exposes fixed DataMiner operations, never arbitrary query documents.
- Logs exclude full result rows, cursor secrets, MongoDB credentials, and environment dumps.

If host or external access is added later, authentication, TLS, stronger network policy, and an externally meaningful client identity become prerequisites rather than optional enhancements.

## 18. Observability

Each request emits structured logs with:

- correlation ID;
- MCP method or resource URI;
- normalized ticker or index;
- interval;
- requested row limit;
- indicator configuration count;
- cache hit and miss counts;
- source revision;
- elapsed milliseconds;
- result status and stable error code.

Metrics should include request count, latency, result rows, cache hit ratio, cold-build duration, active leases, stale cursor count, MongoDB dependency status, and process memory.

Raw bar arrays and constituent lists are not logged.

## 19. Testing strategy

### 19.1 Unit tests

Unit tests cover:

- every input bound and enum;
- phase 1 index resolution before, within, and after coverage;
- date and timezone normalization across daylight-saving changes;
- session-anchored resampling for every derived interval;
- shortened final session buckets;
- weekly and monthly grouping;
- partial-period exclusion and inclusion;
- open periods are computed but never persisted or promoted in the indicator cache;
- amount_estimate calculation;
- SMA, EMA, MACD, Wilder RSI, and Wilder ATR against fixed golden vectors;
- warm-up behavior and null serialization;
- cursor signing, expiry, fingerprint mismatch, and revision mismatch;
- JSON Schema input and output validation plus semantic row-width and dynamic-column validation;
- duplicate indicator normalization, 200-entry raw bound, and 50-configuration unique bound;
- payload cell and byte limit calculation;
- per-client and global rate-limit behavior;
- error translation.

### 19.2 DataMiner integration tests

Integration tests run against a disposable real MongoDB and cover:

- canonical daily and intraday reads;
- source revision updates;
- pending revision reader blocking and crash recovery;
- a mutation interleaved between source read, cache publication, and response assembly;
- final revision recheck for requests with and without indicators;
- cache miss, build, persist, and hit;
- concurrent lease acquisition;
- expired lease recovery;
- append invalidation;
- historical correction invalidation;
- promotion of unaffected historical chunks across revisions;
- conservative cache miss when a revision event is absent;
- cache-budget eviction and persistence bypass at capacity;
- algorithm-version isolation.

Production MongoDB, live scraping, email, and external market-data providers are prohibited in tests.

### 19.3 MCP contract tests

Contract tests start the low-level MCP application and verify:

- tool and resource discovery;
- closed input schemas;
- explicit validation of inputs and generated outputs;
- successful columnar and object results;
- normative success and failure CallToolResult envelopes;
- resultType complete on protocol 2026-07-28 tool results;
- structured tool errors with isError true;
- unexpected handler exceptions return sanitized JSON-RPC -32603 with a correlation ID;
- unknown tool and resource protocol errors;
- pagination across multiple pages;
- automatic page reduction at cell and serialized-byte limits;
- text content summaries remain at or below 2048 bytes;
- per-client and global rate-limit errors;
- cursor_stale after a source revision change;
- capabilities match actual server validation.

### 19.4 Container and deployment tests

Container tests verify:

- the image runs as non-root;
- /healthz becomes live;
- /readyz remains false without MongoDB and true with healthy MongoDB;
- another Compose service can call /mcp by the miner-mcp hostname;
- valid Docker Host values succeed and invalid Host or Origin values are rejected;
- no MinerMCP port is bound on the host;
- normal Compose up starts MinerMCP;
- a stopped ib-gateway and trader remain stopped during normal deployment even if MINER_ENV contained COMPOSE_PROFILES=trading;
- an explicitly running trading stack remains running during routine deployment;
- within the supported Compose workflow, an explicit trading-profile command is required to start the two trading services.

## 20. Performance acceptance

On the deployment host and within the configured 1536 MiB memory limit:

- a warm-cache page of up to 50,000 cells completes within 1 second at the service boundary;
- the first bounded page of a cold request with the maximum 50 configurations completes within 15 seconds when source data is local and MongoDB is healthy;
- a valid page request never loads an unbounded source range into the MCP response;
- process resident memory remains below the container limit during the maximum supported request;
- a third simultaneous cold build receives resource_busy instead of causing memory pressure.

Performance tests use fixed seeded data and record the host architecture plus native or emulated execution so regressions can be compared consistently.

## 21. Delivery phases

### Phase 1: trustworthy internal service

- Add DataMiner query, normalization, resampling, indicator, revision, and cache operations.
- Add MinerMCP with two tools, one resource, signed cursors, and error mapping.
- Add MongoDB healthcheck and the default internal-only Compose service.
- Add tests and operational documentation.
- Advertise index history as observed_valid_through.

### Phase 2: strict membership history

- Select authoritative historical membership sources.
- Build an append-only effective-date model.
- Backfill with provenance and reconciliation reports.
- Switch lookup semantics only after audit checks pass.
- Advertise index history as strict_effective_date.

## 22. Alternatives considered

### 22.1 High-level FastMCP API

The high-level API reduces registration boilerplate, but it hides protocol and schema behavior that this service must control precisely. The low-level Server API was selected for explicit schemas, error translation, resource behavior, and transport lifecycle.

### 22.2 Separate MCP-owned data model

Direct Mongo queries from MinerMCP would be faster to prototype, but would duplicate ticker normalization, time semantics, resampling rules, and indicator logic. It was rejected because DataMiner is the canonical data and operations layer.

### 22.3 In-memory-only cache

An in-memory cache is simpler, but loses all warm results on redeploy and cannot coordinate duplicate work. Persistent Mongo write-through caching was selected.

### 22.4 Precompute a fixed indicator catalog

Fixed columns are efficient for a few popular periods but do not meet the dynamic indicator requirement. Per-configuration persistent series caching preserves dynamic parameters while bounding repeated computation.

### 22.5 Expose a host port

A loopback host port would simplify manual tests but expands the service boundary without a client requirement. Internal-only service discovery was selected. Manual tests run from a peer container.

## 23. Definition of done

Implementation is complete only when:

1. The two tools and capability resource match their closed schemas and documented semantics.
2. All supported intervals and dynamic indicator algorithms pass golden and integration tests.
3. Revision-aware persistent caching and signed pagination pass concurrency and invalidation tests.
4. The Compose deployment is healthy and internal-only, and it never starts a stopped trading service during a default deployment.
5. The complete test suite, container smoke test, performance acceptance test, and deployment validation pass with recorded evidence.

No implementation begins until this written design is reviewed and accepted.
