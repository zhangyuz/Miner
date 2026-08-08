# Dedicated Market Data MCP Server Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Deliver the approved Phase 1 internal Market Data MCP service with deterministic index membership, adjusted OHLCV, dynamic indicators, revision-safe persistent caching, signed pagination, and deployment that preserves the trading-profile lifecycle.

**Architecture:** DataMiner remains the sole domain and persistence layer. MinerMCP is a separate low-level MCP SDK service that validates protocol inputs and outputs, signs cursors, applies limits, and translates DataMiner results and errors. MongoDB stores existing source bars plus revision state, mutation journals, revision events, and indicator cache chunks. Docker Compose exposes MinerMCP only on the private project network.

**Tech Stack:** Python 3.12, pandas 2.3.3, exchange-calendars 4.13.2, MongoEngine 0.29.3, PyMongo 4.16.0, official `mcp==2.0.0`, JSON Schema 2020-12 via `jsonschema[format-nongpl]==4.26.0`, RFC 8785 via `rfc8785==0.1.4`, Prometheus Client 0.24.1, Uvicorn 0.43.0, Docker Compose, Bash, and `unittest`.

## Global Constraints

- Implement Phase 1 only. Advertise index history as `observed_valid_through`; do not infer strict effective-date history or build the Phase 2 backfill.
- Before Task 1, use `superpowers:using-git-worktrees` and create an isolated feature worktree. Run every command from that worktree and commit only files named by the active task.
- Use `unittest`, matching the repository. Pure tests must not contact MongoDB or external providers. Integration tests may use only the disposable `mongo:8.0.5` instance and a process-unique test database.
- Never query, seed, mutate, or drop the production `mongogo` database in tests. Every destructive test fixture must validate its generated database name and drop only that database.
- Keep existing strategy, scraper, ticker-regulator, legacy resampling, and legacy indicator APIs intact. Change only the four confirmed OHLCV mutation paths. Do not revision-wrap fundamental or strategy-field updates.
- Keep public interval `1w` in MinerMCP and internal interval `1wk` in DataMiner. Keep `bars-v1`, `ta-v1`, and revision protocol version `1` immutable after release.
- Use source-period-end assignment `bucket_start < source_period_end <= bucket_end` for derived intraday bars. A regular 98-minute session therefore contains `19, 20, 19, 20` native 5-minute bars.
- Use 2,000-observation cache blocks from series inception. Extend an underfilled terminal closed block atomically under its lease; never persist an open period or an open-period checkpoint.
- The standalone-Mongo recovery claim requires a durable mutation journal written before the revision state becomes `mutating`. A missing or hash-mismatched journal blocks readiness.
- A MongoDB lease detects abandonment but cannot fence a paused process across collections on standalone MongoDB. Never take over or replay a pending source mutation while any source writer can resume. Recovery requires a closed, epoch-versioned global writer gate plus confirmed Compose and external-writer quiescence; otherwise readiness remains false and no newer mutation may start.
- Correct the approved specification's Mongo healthcheck failure status during Task 23: Docker reserves exit code `2`, so the unhealthy branch must exit `1`.
- Do not expose a host port for MinerMCP and do not add authentication in Phase 1. Host and Origin enforcement remains mandatory.
- Do not post GitHub comments or reviews. Do not push any branch without separate user confirmation.

---

## File Structure

### DataMiner and Detonator

Create:

- `DataMiner/dataminer/market_data/__init__.py` — public facade, version constants, contracts, and domain errors.
- `DataMiner/dataminer/market_data/_contracts.py` — frozen domain dataclasses and interval/indicator types.
- `DataMiner/dataminer/market_data/_errors.py` — stable domain exceptions safe for MCP translation.
- `DataMiner/dataminer/market_data/_symbols.py` — pure ASCII ticker normalization.
- `DataMiner/dataminer/market_data/_calendar.py` — XNYS sessions, bounds, period closes, and partial-state decisions.
- `DataMiner/dataminer/market_data/_membership.py` — retained valid-through index resolution.
- `DataMiner/dataminer/market_data/_source.py` — canonical native reads and idempotent source writes.
- `DataMiner/dataminer/market_data/_resample.py` — `bars-v1` normalization and derived interval aggregation.
- `DataMiner/dataminer/market_data/_indicators.py` — `ta-v1` algorithms and resumable checkpoints.
- `DataMiner/dataminer/market_data/_revision.py` — writer barrier, stable reads, events, and recovery.
- `DataMiner/dataminer/market_data/_cache.py` — chunk lookup, promotion, leases, publication, TTL, and budget eviction.
- `DataMiner/dataminer/market_data/_operations.py` — revision-safe index and market-data orchestration.
- `DataMiner/dataminer/market_data/_migration.py` — revision bootstrap, writer activation, and readiness checks.
- `DataMiner/dataminer/market_data/__main__.py` — status, writer-gate, recovery, bootstrap, and activation CLI.
- `DataMiner/dataminer/models/_market_data_revision.py` — revision, event, journal, writer-gate, bootstrap-manifest, and protocol-marker documents.
- `DataMiner/dataminer/models/_indicator_series_cache.py` — indicator cache and atomic budget-reservation documents.
- `DataMiner/test/market_data/` — focused pure and disposable-Mongo tests.
- `Detonator/test/test_db.py` — explicit Mongo environment-resolution tests.

Modify:

- `Detonator/detonator/_db.py`, `Detonator/detonator/__init__.py`.
- `DataMiner/dataminer/__init__.py`, `DataMiner/dataminer/models/__init__.py`.
- `DataMiner/dataminer/_market_data_shovel.py`.
- `Misc/maintain_ticker_daily_info.py`, `Misc/maintain_ticker_daily_info_v2.py`.
- `DataMiner/README.md`.

Do not modify `DataMiner/dataminer/models/_bar.py`, `DataMiner/dataminer/models/_ticker_daily_info.py`, `Detonator/detonator/_data_converter.py`, or `DataMiner/dataminer/_indicators.py`.

### MinerMCP

Create:

- `MinerMCP/pyproject.toml` and `MinerMCP/src/miner_mcp/{__init__.py,_version.py,config.py,schemas.py,requests.py,cursor.py,rate_limit.py,errors.py,gateway.py,presenters.py,capabilities.py,observability.py,handlers.py,app.py}`.
- `MinerMCP/src/miner_mcp/schemas/{get_index_constituents.input.json,get_index_constituents.output.json,get_market_data.input.json,get_market_data.output.json}`.
- `MinerMCP/test/{__init__.py,fakes.py,test_config.py,test_schemas.py,test_requests.py,test_cursor.py,test_rate_limit.py,test_errors.py,test_gateway.py,test_presenters.py,test_capabilities.py,test_observability.py,test_handlers.py,test_mcp_contract.py,test_app.py,performance_acceptance.py,run.sh}`.

Modify `pyproject.toml` and regenerate `uv.lock`.

### Deployment and documentation

Create:

- `Deploy/mcp/Dockerfile`, `Deploy/mcp/.dockerignore`, `Deploy/mcp/.gitignore`.
- `Deploy/deploy_env.sh`.
- `Deploy/test/{test_mcp_image.py,test_deploy_env.sh,test_compose.py,compose.profile-fixture.yaml,compose.acceptance.yaml,test_profiles.sh,run_mcp_acceptance.sh,smoke_mcp.sh,performance_mcp.sh}`.
- `Deploy/README.md`.

Modify `Deploy/deploy.sh`, `Deploy/compose.yaml`, `Deploy/.env.example`, `README.md`, and the approved design document only for the healthcheck exit-code correction and approved-status marker.

---

## Phase A — DataMiner foundation

### Task 1: Add explicit, environment-aware MongoDB settings

**Estimate:** 30–45 minutes

**Files:**

- Modify: `Detonator/detonator/_db.py`
- Modify: `Detonator/detonator/__init__.py`
- Create: `Detonator/test/test_db.py`

**Interfaces:** `resolve_mongo_connection()` consumes an environment mapping and legacy defaults; `make_db_connection()` consumes the resolved tuple. Existing no-argument callers retain their current PROD/local behavior.

- [ ] Write `Detonator/test/test_db.py` with table-driven cases for PROD defaults, TEST/DEV defaults, all three explicit overrides, invalid `RUNTIME_ENV`, empty host/database, ports `abc`, `0`, and `65536`, TEST/DEV targeting `mongogo`, a healthy matching existing alias, and a healthy alias connected to the wrong database/host. Mock `get_connection`, `get_db`, `connect`, and `disconnect` so no socket opens.

  ```python
  class ResolveMongoConnectionTestCase(unittest.TestCase):
      def test_explicit_container_values_override_legacy_defaults(self):
          resolved = resolve_mongo_connection(environ={
              "RUNTIME_ENV": "TEST",
              "MONGO_HOST": "mongodb",
              "MONGO_PORT": "27018",
              "MONGO_DB": "mongogo-test",
          })
          self.assertEqual(("mongogo-test", "mongodb", 27018), resolved)

      def test_test_cannot_target_production_database(self):
          with self.assertRaisesRegex(ValueError, "mongogo"):
              resolve_mongo_connection(environ={
                  "RUNTIME_ENV": "TEST",
                  "MONGO_DB": "mongogo",
              })
  ```

- [ ] Run `uv run python -m unittest -v Detonator.test.test_db`. Verify failure is an import error for `resolve_mongo_connection`, not a MongoDB connection failure.
- [ ] Add this exact public resolver shape and keep `make_db_connection`'s existing parameters:

  ```python
  def resolve_mongo_connection(
      *,
      db: str = DEF_MONGO_DB,
      host: str = DEF_MONGO_HOST,
      port: int = DEF_MONGO_PORT,
      environ: Mapping[str, str] | None = None,
  ) -> tuple[str, str, int]:
      values = os.environ if environ is None else environ
      runtime_env = values.get("RUNTIME_ENV", "PROD" if is_prod() else "DEV")
      if runtime_env not in {"PROD", "TEST", "DEV"}:
          raise ValueError(f"Unsupported RUNTIME_ENV: {runtime_env}")
      resolved_db = values["MONGO_DB"] if "MONGO_DB" in values else (db if runtime_env == "PROD" else "mongogo-test")
      resolved_host = values["MONGO_HOST"] if "MONGO_HOST" in values else (host if runtime_env == "PROD" else "localhost")
      raw_port = values["MONGO_PORT"] if "MONGO_PORT" in values else str(port)
      try:
          resolved_port = int(raw_port)
      except ValueError as error:
          raise ValueError("MONGO_PORT must be an integer") from error
      if not resolved_host or not resolved_db:
          raise ValueError("MONGO_HOST and MONGO_DB must be non-empty")
      if not 1 <= resolved_port <= 65535:
          raise ValueError("MONGO_PORT must be between 1 and 65535")
      if runtime_env in {"TEST", "DEV"} and resolved_db == "mongogo":
          raise ValueError("TEST and DEV cannot use mongogo")
      return resolved_db, resolved_host, resolved_port
  ```

- [ ] Resolve and validate the target before the current healthy-connection early return. Reuse an alias only when its database name and selected `(host, port)` match the resolved target and ping succeeds; otherwise disconnect and reconnect it. Export the resolver from `detonator.__init__`, and rerun `uv run python -m unittest -v Detonator.test.test_db`.
- [ ] Rerun only `uv run python -m unittest -v Detonator.test.test_db`; the pre-existing Detonator discovery suite contains a multi-hour scheduler test and is not this task's harness. Commit with `git add Detonator/detonator/_db.py Detonator/detonator/__init__.py Detonator/test/test_db.py && git commit -m 'feat: honor explicit MongoDB connection settings'`.

### Task 2: Define domain contracts, errors, and deterministic symbol normalization

**Estimate:** 35–50 minutes

**Files:**

- Create: `DataMiner/dataminer/market_data/__init__.py`
- Create: `DataMiner/dataminer/market_data/_contracts.py`
- Create: `DataMiner/dataminer/market_data/_errors.py`
- Create: `DataMiner/dataminer/market_data/_symbols.py`
- Create: `DataMiner/test/market_data/__init__.py`, `DataMiner/test/market_data/test_contracts.py`
- Modify: `DataMiner/dataminer/__init__.py`

**Interfaces:** All later DataMiner modules consume these immutable types. MinerMCP imports only this public package, never MongoEngine models.

- [ ] Write failing tests for ASCII whitespace trimming, ASCII uppercase, `BRK-B` to `BRK.B`, duplicate-safe normalized equality, rejected Unicode whitespace, rejected punctuation, aware UTC timestamps, periods `2..2000`, `fast < slow`, and market-data limit `1..2000`.

  ```python
  class SymbolContractTestCase(unittest.TestCase):
      def test_normalizes_repository_hyphen_form(self):
          self.assertEqual("BRK.B", normalize_symbol("  brk-b\t"))

      def test_rejects_unicode_whitespace(self):
          with self.assertRaises(InvalidArgumentError):
              normalize_symbol("\u00a0AAPL")

      def test_rejects_naive_canonical_timestamp(self):
          with self.assertRaises(InvalidArgumentError):
              CanonicalBar(
                  timestamp=datetime(2026, 8, 7, 20, 0),
                  session_date=date(2026, 8, 7),
                  source_dependency_start=datetime(2026, 8, 7, 20, 0, tzinfo=UTC),
                  source_dependency_end=datetime(2026, 8, 7, 20, 0, tzinfo=UTC),
                  open=1.0, high=2.0, low=0.5, close=1.5,
                  volume=100.0, amount_estimate=133.3333333333,
                  period_closed=True,
              )
  ```

- [ ] Run `uv run python -m unittest -v DataMiner.test.market_data.test_contracts`. Verify `ModuleNotFoundError: dataminer.market_data`.
- [ ] Implement and export `IndexId`, `NativeInterval`, internal `MarketInterval` with `1wk`, `CanonicalBar`, `PeriodIndicatorSpec`, `MacdSpec`, `MarketDataRequest`, `MarketDataRow`, `MarketDataPage`, `IndexConstituentResult`, `StableRevision`, `IndexBoundaryCoverage`, `DomainCapabilities`, `MarketDataReadiness`, and constants `bars-v1`, `ta-v1`, revision protocol `1`, and max cache points `2000`. `StableRevision` includes the committed revision number and immutable commit timestamp used as the observation cutoff for open native bars. Freeze `IndexConstituentResult` to every field in design section 7.4; freeze `MarketDataPage` to rows, indicator columns, revision/source/partial/version/cache/build metadata; freeze capabilities to supported indexes/intervals, history mode, live boundary records, version namespaces, and revision semantics; freeze readiness to `ready`, safe reason codes, active mutations, and unrecoverable mutations.
- [ ] Define and test the exact safe domain exceptions `MarketDataDomainError`, `InvalidArgumentError`, `CoverageUnavailableError`, `DataNotFoundError`, `RevisionChangedError`, `ResourceBusyError`, and `DependencyUnavailableError`. Each carries a bounded safe message and nullable safe field; no persistence exception text crosses the facade.

  ```python
  @dataclass(frozen=True, slots=True)
  class CanonicalBar:
      timestamp: datetime
      session_date: date
      source_dependency_start: datetime
      source_dependency_end: datetime
      open: float | None
      high: float | None
      low: float | None
      close: float | None
      volume: float | None
      amount_estimate: float | None
      period_closed: bool

      def __post_init__(self) -> None:
          if self.timestamp.tzinfo is None or self.timestamp.utcoffset() is None:
              raise InvalidArgumentError("timestamp must be timezone-aware")
          if self.timestamp.utcoffset() != timedelta(0):
              raise InvalidArgumentError("timestamp must be UTC")
          dependencies = (self.source_dependency_start, self.source_dependency_end)
          if any(value.tzinfo is None or value.utcoffset() != timedelta(0) for value in dependencies):
              raise InvalidArgumentError("source dependency bounds must be aware UTC")
          if self.source_dependency_start > self.source_dependency_end:
              raise InvalidArgumentError("source dependency bounds are reversed")
  ```

- [ ] Implement `normalize_symbol()` with `_ASCII_WHITESPACE = " \t\r\n\f\v"`, an ASCII check before uppercase/conversion, the allowed source alphabet `A-Z0-9.^-`, maximum length 32, and `-` to `.` conversion. Do not import the SEC-backed ticker regulator.
- [ ] Run `uv run python -m unittest -v DataMiner.test.market_data.test_contracts` and then `uv run python -m compileall -q DataMiner/dataminer/market_data`. Commit with `git add DataMiner/dataminer/__init__.py DataMiner/dataminer/market_data DataMiner/test/market_data && git commit -m 'DataMiner: add market data contracts and symbol normalization'`.

### Task 3: Implement retained valid-through index membership resolution

**Estimate:** 30–45 minutes

**Files:**

- Create: `DataMiner/dataminer/market_data/_membership.py`
- Create: `DataMiner/test/market_data/test_membership.py`
- Modify: `DataMiner/dataminer/market_data/__init__.py`

**Interfaces:** `resolve_index_constituents()` consumes stored `IndexTickers` boundaries plus an XNYS session calendar and returns `IndexConstituentResult`. The operations facade will own the Mongo query.

- [ ] Write tests for an omitted date, a date before coverage, dates on and between retained boundaries, a date after coverage, empty storage, stable symbol order, normalization-created duplicates, and `latest_boundary_age_sessions` where same-session age is zero.

  ```python
  def test_resolves_earliest_valid_through_boundary(self):
      result = resolve_index_constituents(
          index="spx",
          as_of_date=date(2026, 3, 20),
          boundaries=(
              StoredMembership(date(2026, 3, 18), ("AAPL", "BRK-B")),
              StoredMembership(date(2026, 4, 1), ("AAPL", "BRK.B", "MSFT")),
          ),
          latest_closed_session=date(2026, 4, 2),
          session_counter=lambda start, end: 1,
      )
      self.assertEqual(date(2026, 4, 1), result.resolved_boundary_date)
      self.assertEqual(("AAPL", "BRK.B", "MSFT"), result.tickers)
      self.assertFalse(result.stale)
  ```

- [ ] Run `uv run python -m unittest -v DataMiner.test.market_data.test_membership`. Verify failure names the missing resolver.
- [ ] Implement the exact selection rules: before earliest raises `CoverageUnavailableError`; in-range selects the first boundary greater than or equal to the request; after latest selects latest and sets only `stale=True`; omitted date selects latest with `requested_date=None` and `stale=False`; empty boundaries raise `DataNotFoundError`.
- [ ] Normalize and de-duplicate tickers in stored order, keeping the first occurrence. Count XNYS sessions strictly after the latest boundary through the latest closed session.
- [ ] Rerun the membership test and `uv run python -m unittest -v DataMiner.test.market_data.test_contracts DataMiner.test.market_data.test_membership`. Commit with `git add DataMiner/dataminer/market_data DataMiner/test/market_data/test_membership.py && git commit -m 'DataMiner: add retained-boundary index resolution'`.

### Task 4: Canonicalize XNYS source bars and request bounds

**Estimate:** 60–90 minutes

**Files:**

- Create: `DataMiner/dataminer/market_data/_calendar.py`
- Create: `DataMiner/dataminer/market_data/_source.py`
- Create: `DataMiner/test/market_data/_mongo.py`
- Create: `DataMiner/test/market_data/test_source.py`
- Create: `DataMiner/test/market_data/test_source_integration.py`
- Modify: `DataMiner/dataminer/market_data/__init__.py`

**Interfaces:** `XnysCalendar` provides official opens/closes and bound normalization. `MarketDataSourceRepository.read_native()` consumes a normalized ticker, resolved raw-ticker aliases, native interval, expanded source range, stable revision commit time, and request evaluation time and yields chronological unique `CanonicalBar` objects. Pagination is applied only after target-interval materialization in Task 11.

- [ ] Write pure tests for the earliest 1962 daily history, January standard time, July daylight time, the 2024-07-03 early close, date-only inclusive sessions, explicit-offset timestamp bounds, rejection of naive datetimes, regular-session filtering, period-end labels, open native 5-minute and daily observation cutoffs, canonical `BRK.B` matching legacy stored `BRK-B`, null amount inputs, and amount `((high + low + close) / 3) * volume`.

  ```python
  def test_native_five_minute_bar_uses_period_end_in_winter(self):
      source = IntradaySourceRow(
          ticker="AAPL", interval="5m",
          timestamp=int(datetime(2024, 1, 8, 14, 30, tzinfo=UTC).timestamp()),
          open=10.0, high=12.0, low=9.0, close=11.0, volume=100.0,
      )
      bar = canonicalize_intraday(source, calendar=self.calendar, now_utc=self.now)
      self.assertEqual(datetime(2024, 1, 8, 14, 35, tzinfo=UTC), bar.timestamp)
      self.assertEqual(date(2024, 1, 8), bar.session_date)
      self.assertAlmostEqual(1066.6666666666665, bar.amount_estimate)
  ```

- [ ] Write the disposable-Mongo fixture to require `DATAMINER_TEST_MONGO_URI`, generate a database name beginning `miner_market_data_test_`, and use MongoEngine's default alias because the existing source models are bound to it. Run integration modules in a dedicated process, disconnect any default connection before connecting, verify the generated database prefix again before teardown, drop only that database, and disconnect. Seed only `TickerDailyInfo` and `Bar` documents.
- [ ] Run pure tests with `uv run python -m unittest -v DataMiner.test.market_data.test_source` and verify the missing calendar/source functions fail. Start disposable Mongo and run `DATAMINER_TEST_MONGO_URI=mongodb://127.0.0.1:27028 uv run python -m unittest -v DataMiner.test.market_data.test_source_integration`; verify the repository class is missing.
- [ ] Implement XNYS schedule lookup with an explicit start no later than `1960-01-01` and an end at least two calendar years after the injected current date; do not rely on exchange-calendars' default rolling window. Convert intraday source start labels to 5-minute exclusive period ends; map daily `trade_date` to official session close; filter date-only bounds by session date and timestamp bounds by inclusive UTC instant; exclude extended-hours rows. For an open native bar, label output with `min(scheduled_period_end, stable_revision.committed_at, now_utc)` while retaining the scheduled canonical period end in its dependency bounds. This makes the label nonfuture and stable for a fixed source revision. Prove a stored 1962 session resolves without relying on the library's default rolling window.
- [ ] Query native rows ordered ascending, project only source fields, and calculate amounts without consulting stored `Bar.amount`. Resolve stored spellings through the bootstrap alias set plus reversible canonical dot/hyphen candidates, without rewriting historical source rows; group every raw spelling under one normalized ticker/revision key. Enforce one logical row per interval/period-end and fail safely on conflicting legacy aliases rather than selecting one silently. For each native bar set both dependency bounds to its canonical native period end. Support chunked iteration over the complete expanded source window; do not apply output pagination or `after_timestamp` before resampling and indicator warm-up.
- [ ] Run both source test modules and stop the disposable database. Commit with `git add DataMiner/dataminer/market_data DataMiner/test/market_data && git commit -m 'DataMiner: add canonical native bar reads'`.

### Task 5: Add session-aware derived resampling

**Estimate:** 60–90 minutes

**Files:**

- Create: `DataMiner/dataminer/market_data/_resample.py`
- Create: `DataMiner/test/market_data/test_resample.py`
- Modify: `DataMiner/dataminer/market_data/__init__.py`

**Interfaces:** `materialize_interval()` consumes complete native `CanonicalBar` sequences, an internal target interval, request bounds, the XNYS calendar, `include_partial`, and `now_utc`; it returns derived bars and a partial-included flag.

- [ ] Write table-driven tests for `10m`, `15m`, `30m`, `65m`, `98m`, `130m`, `1wk`, and `1mo`; DST anchors; normal and early closes; null aggregation; missing bars; complete-bucket materialization before range filtering; native 5-minute/daily and derived open-period include/exclude behavior; and stable nonfuture open timestamps for a fixed revision cutoff.

  ```python
  def test_ninety_eight_minute_assignment_uses_source_period_end(self):
      bars = regular_session_five_minute_bars(date(2026, 8, 7), volume=1.0)
      derived, partial = materialize_interval(
          bars=bars,
          interval="98m",
          start=date(2026, 8, 7),
          end=date(2026, 8, 7),
          include_partial=False,
          now_utc=datetime(2026, 8, 8, tzinfo=UTC),
          calendar=self.calendar,
      )
      self.assertEqual([19.0, 20.0, 19.0, 20.0], [row.volume for row in derived])
      self.assertEqual(datetime(2026, 8, 7, 20, 0, tzinfo=UTC), derived[-1].timestamp)
      self.assertFalse(partial)
  ```

- [ ] Run `uv run python -m unittest -v DataMiner.test.market_data.test_resample`. Verify the winter-anchor and 98-minute cases fail against any attempted reuse of `detonator.resample_ohlcv`.
- [ ] Implement session-local bucket assignment with the right-closed source-period-end rule. Cap each output timestamp at official close. Aggregate first stored open including null, non-null extrema, last stored close including null, non-null sums, and null when every summand is null. Propagate each derived bar's native dependency start from its first source bar and dependency end from its last source bar.
- [ ] Derive weekly bars from daily bars by XNYS exchange week and monthly bars by New York calendar month. Use the last included session close and session date. Never create synthetic rows or truncate the source bucket at the request boundary.
- [ ] Mark periods closed from the calendar and `now_utc`; when an open derived period is included, label it with the last included source bar's observation-cutoff timestamp. Never emit a native or derived timestamp after `now_utc`, and never persist an open bar or its checkpoint. Rerun the resampling test plus source tests.
- [ ] Commit with `git add DataMiner/dataminer/market_data/_resample.py DataMiner/dataminer/market_data/__init__.py DataMiner/test/market_data/test_resample.py && git commit -m 'DataMiner: add exchange-session bar transformation'`.

### Task 6: Implement `ta-v1` dynamic indicators and checkpoints

**Estimate:** 75–105 minutes

**Files:**

- Create: `DataMiner/dataminer/market_data/_indicators.py`
- Create: `DataMiner/test/market_data/test_indicators.py`
- Modify: `DataMiner/dataminer/market_data/__init__.py`

**Interfaces:** `compute_indicator()` consumes one normalized indicator specification, chronological materialized bars, and an optional prior checkpoint; it returns ordered named values, a resumable checkpoint, and finite dependency bounds. Cache code persists only checkpoints whose final bar is closed.

- [ ] Write fixed golden-vector tests, full-run versus split-at-checkpoint equivalence tests, and missing-input tests. Assert SMA(3) over `1,2,3,4` is `None,None,2,3`; EMA(3) is `1,1.5,2.25,3.125`; RSI(2) over `1,2,3,2,2` is `None,None,100,50,50`; ATR(3) over true ranges `2,2,4,2` is `None,None,8/3,22/9`.

  ```python
  def test_checkpoint_resume_matches_full_ema(self):
      spec = PeriodIndicatorSpec(name="ema", period=3)
      full = compute_indicator(spec, close_bars([1.0, 2.0, 3.0, 4.0]))
      first = compute_indicator(spec, close_bars([1.0, 2.0]))
      second = compute_indicator(
          spec,
          close_bars([3.0, 4.0], start_index=2),
          checkpoint=first.checkpoint,
      )
      self.assertEqual(full.values[2:], second.values)
      self.assertEqual(full.checkpoint, second.checkpoint)
  ```

- [ ] Run `uv run python -m unittest -v DataMiner.test.market_data.test_indicators`. Verify failure identifies the missing engine rather than the legacy `dataminer._indicators` module.
- [ ] Implement SMA with the last `N` chronological closes, including null positions: any null in the exact `N`-row window makes that row's SMA null, and the window still advances. Implement EMA with `alpha = 2 / (period + 1)` and first valid close seeding, exactly matching pandas `ewm(span=N, adjust=False)` on non-null sequences; implement MACD with fast/slow EMA state plus signal EMA state; implement RSI and ATR with Wilder seed sums and `alpha = 1 / period`.
- [ ] Persist checkpoint fields exactly: EMA last value and valid count; MACD fast, slow, signal values and counts; RSI previous valid close, seed count/sums, and seeded averages; ATR previous valid close, seed count/sum, and seeded ATR. For recursive EMA/MACD/RSI/ATR, a required null input emits null and does not advance state; ATR retains its previous valid close. SMA still advances its chronological window as specified above.
- [ ] Emit columns in `sma:N`, `ema:N`, `rsi:N`, `atr:N`, and MACD line/signal/histogram order. Reject non-finite inputs and outputs at the domain boundary.
- [ ] Rerun indicator, contract, and resampling tests. Commit with `git add DataMiner/dataminer/market_data/_indicators.py DataMiner/dataminer/market_data/__init__.py DataMiner/test/market_data/test_indicators.py && git commit -m 'DataMiner: add versioned dynamic indicators'`.

### Task 7: Add the standalone MongoDB revision barrier and durable recovery

**Estimate:** 4–6 hours

**Files:**

- Create: `DataMiner/dataminer/models/_market_data_revision.py`
- Create: `DataMiner/dataminer/market_data/_revision.py`
- Create: `DataMiner/test/market_data/test_revisions_integration.py`
- Modify: `DataMiner/dataminer/models/__init__.py`
- Modify: `DataMiner/dataminer/market_data/__init__.py`

**Interfaces:** `MarketDataRevisionStore.read_stable()`, `assert_unchanged()`, and `events_after()` protect readers. `begin_mutation()` and `commit_mutation()` protect normal writers; `close_writer_gate()`, `recover_pending(writers_quiesced=True)`, and `open_writer_gate()` are maintenance-only. Every mutation payload is journaled before the state CAS. Lease expiry is never authorization for concurrent takeover.

- [ ] Start a process-unique disposable database container on `127.0.0.1:27028`, record successful creation before enabling its exact-name cleanup trap, and poll a bounded `mongosh` ping loop before running tests. Write integration tests for stable-to-mutating CAS, atomic absent-to-mutating first insert, concurrent absent read/first insert, one winner among concurrent writers, reader deadline, event uniqueness, stale final checks, crash before CAS, crash after CAS but before journal promotion, crash after source write, crash after event insertion, expired-owner takeover rejection while the gate is open, closed-gate rejection of new writers, quiesced recovery, old-epoch writer rejection after reopening, losing-writer cleanup, missing journal, and hash mismatch.

  ```python
  def test_reader_rejects_revision_changed_after_snapshot(self):
      snapshot = self.store.read_stable(
          SourceKey("AAPL", "1d"),
          deadline_monotonic=time.monotonic() + 1.0,
      )
      self.commit_append(revision=snapshot.revision + 1)
      with self.assertRaises(RevisionChangedError):
          self.store.assert_unchanged(snapshot)
  ```

- [ ] Run `DATAMINER_TEST_MONGO_URI=mongodb://127.0.0.1:27028 uv run python -m unittest -v DataMiner.test.market_data.test_revisions_integration`. Verify missing model/store failures.
- [ ] Define `MarketDataRevision` with unique `(ticker, source_interval)` and `(status, lease_expires_at)` indexes plus the committed revision's aware-UTC `committed_at`; `MarketDataRevisionEvent` with unique `(ticker, source_interval, revision)` and globally unique `mutation_id`, the same immutable commit instant, and signed `cardinality_delta`; `MarketDataMutationJournal` with unique mutation/chunk identity, `prepared|active|committed|aborted|failed` state, lease index, terminal TTL, payload SHA-256, and normalized payload chunks of at most 1,000 records; `RevisionWriterGate` with one `open|quiescing` singleton and monotonic epoch; `RevisionProtocolMarker` with a unique key and writer set.
- [ ] Implement journal-before-CAS mutation flow. A writer captures an open gate epoch, allocates `pending_revision = committed_revision + 1` atomically, or creates an absent key as `mutating` with committed revision `0` and pending revision `1`. Promote only the winning journal from `prepared` to `active`, mark every CAS loser `aborted`, heartbeat the lease, and revalidate mutation ownership plus unchanged open gate epoch before every source chunk and final commit. Block readers while `mutating`, insert events idempotently, stabilize only by matching mutation ID and pending revision, and poll only within the passed monotonic deadline. Closing the gate increments its epoch and prevents every captured old epoch from starting another chunk.
- [ ] Make an absent state a revision-0 read snapshot only after the protocol marker is active: read source rows, recheck state absence, and accept empty only if it remains absent. Never auto-recover merely because a lease expires. `recover_pending(writers_quiesced=True)` must require the gate to be closed and a caller assertion that all writer processes were terminated; it adopts and replays a `prepared` journal when state references its exact mutation ID/pending revision, aborts only unreferenced prepared journals, and resolves every pending mutation regardless of nominal lease age. For active/adopted journals, reload and hash every chunk, replay or verify the idempotent source operation, ensure the event exists, complete the state CAS, and mark the journal terminal. Missing/mismatched data or absent quiescence proof returns an unhealthy report rather than guessing; do not reopen the gate after failed recovery.
- [ ] Invoke recovery twice inside the integration test to prove same-database idempotency, then rerun the module. Commit with `git add DataMiner/dataminer/models DataMiner/dataminer/market_data DataMiner/test/market_data/test_revisions_integration.py && git commit -m 'DataMiner: add standalone source revision protocol'`.

### Task 8: Implement revision-aware source upserts and deletes

**Estimate:** 2–3 hours

**Files:**

- Modify: `DataMiner/dataminer/market_data/_source.py`
- Create: `DataMiner/test/market_data/test_source_writer_integration.py`
- Modify: `DataMiner/dataminer/market_data/__init__.py`

**Interfaces:** `MarketDataSourceWriter.upsert_daily()`, `upsert_intraday()`, and `delete_daily()` consume normalized DTOs and return committed mutation records grouped by ticker/native interval. Maintenance recovery remains exclusively on `MarketDataRevisionStore.recover_pending(writers_quiesced=True)`.

- [ ] Write integration tests for rejection before protocol activation or while the writer gate is closed, exact-key upserts, a first post-activation insert with no pre-existing revision state committing revision 1, unchanged-row replay, partial replay, preservation of unrelated daily fields, delete replay by ObjectId, canonical native-period-end dirty ranges, append-versus-correction classification, exact event `cardinality_delta`, latest-source timestamp updates, mixed-ticker grouping, and 1,001 rows producing two journal chunks. Use a fake clock/barrier to pause between those two chunks, expire the lease, and prove recovery/newer writers remain blocked until the writer gate closes and the old writer is terminated; after the gate epoch advances, the stale writer handle must be unable to issue its second chunk.

  ```python
  def test_daily_upsert_preserves_fundamental_fields(self):
      existing = self.seed_daily(currentPrice=177.0, close=170.0)
      self.writer.upsert_daily(
          [daily_row(existing, close=171.0)],
          writer_id="test.daily",
          deadline_monotonic=time.monotonic() + 5.0,
      )
      stored = TickerDailyInfo.objects.get(id=existing.id)
      self.assertEqual(171.0, stored.close)
      self.assertEqual(177.0, stored.currentPrice)
  ```

- [ ] Run the source-writer test with `DATAMINER_TEST_MONGO_URI=mongodb://127.0.0.1:27028`. Verify failures name missing writer methods.
- [ ] Convert daily rows to `UpdateOne` operations keyed by `(resolved_storage_ticker, trade_date, interval)` and intraday rows keyed by `(resolved_storage_ticker, interval, timestamp)`. The logical writer key remains the normalized ticker; after Task 12 supplies a bootstrap alias set, update an existing legacy spelling rather than creating a duplicate canonical row, and use the canonical spelling for genuinely new rows. `$set` only source-owned fields and use `upsert=True`; never replace a whole `TickerDailyInfo` document.
- [ ] Require the active version-1 protocol marker and open writer gate before any public source write. Group each operation by normalized ticker and native interval, convert daily source dates to official close and intraday start labels to `+5m` canonical period ends, then derive dirty bounds in that common coordinate. Under the per-source-key writer barrier, resolve target aliases/ObjectIds and journal whether each logical key existed before execution; this makes signed `cardinality_delta` reproducible after a crash. Create a UUID mutation ID, write journal chunks, heartbeat and revalidate the Task 7 owner/gate epoch before each chunk, and use ObjectId lists for idempotent deletes. Persist the delta in the event. Classify a pure range strictly after the previous latest period end as `append`, any overlapping upsert as `correction`, and deletes as `delete`; update `latest_source_timestamp` on commit.
- [ ] Rerun writer and revision tests. Commit with `git add DataMiner/dataminer/market_data DataMiner/test/market_data/test_source_writer_integration.py && git commit -m 'DataMiner: add revision-aware source writer'`.

### Task 9: Route every OHLCV mutation path through the shared writer

**Estimate:** 45–70 minutes

**Files:**

- Modify: `DataMiner/dataminer/_market_data_shovel.py`
- Modify: `Misc/maintain_ticker_daily_info.py`
- Modify: `Misc/maintain_ticker_daily_info_v2.py`
- Create: `DataMiner/test/market_data/test_writer_migration.py`

**Interfaces:** Existing scraper and maintenance entry points retain their signatures. They construct source DTOs and call one shared writer with fixed writer IDs.

- [ ] Write mock-based tests that feed provider DataFrames and duplicate groups into all four entry points. Assert DTO values, ticker grouping, no writes in dry-run mode, and exact writer IDs `market_data_shovel.daily`, `market_data_shovel.intraday`, `maintain_ticker_daily_info.v1`, and `maintain_ticker_daily_info.v2`.
- [ ] Run `uv run python -m unittest -v DataMiner.test.market_data.test_writer_migration`. Verify it fails because the entry points still call `df_2_mongo` or `doc.delete()`.
- [ ] Replace only daily source insert at `_market_data_shovel.py:352`, intraday insert at `_market_data_shovel.py:571`, and duplicate deletes at the two maintenance call sites. Keep the fundamental update near `_market_data_shovel.py:357`, legacy indicator writes, and wedge-status writes unchanged.
- [ ] Add a static AST assertion to the test that the two source-ingestion methods contain no `df_2_mongo` call and the two duplicate-removal methods contain no direct `delete` call. Rerun the migration and source-writer tests.
- [ ] Commit with `git add DataMiner/dataminer/_market_data_shovel.py Misc/maintain_ticker_daily_info.py Misc/maintain_ticker_daily_info_v2.py DataMiner/test/market_data/test_writer_migration.py && git commit -m 'DataMiner: route source mutations through revision protocol'`.

### Task 10: Add revision-aware persistent indicator cache

**Estimate:** 4–6 hours

**Files:**

- Create: `DataMiner/dataminer/models/_indicator_series_cache.py`
- Create: `DataMiner/dataminer/market_data/_cache.py`
- Create: `DataMiner/test/market_data/test_cache_policy.py`
- Create: `DataMiner/test/market_data/test_cache_integration.py`
- Modify: `DataMiner/dataminer/models/__init__.py`
- Modify: `DataMiner/dataminer/market_data/__init__.py`

**Interfaces:** `IndicatorCache.lookup_or_lease()`, `publish()`, `release_failed()`, `promote()`, and `maintain_budget()` consume cache keys, stable revisions, revision events, and closed indicator points. Source bars remain outside cache documents.

- [ ] Write pure policy tests for SMA finite dependencies, a Monday native correction invalidating a weekly SMA whose output ends Friday, a historical prepend/cardinality change invalidating every later position-based chunk, recursive correction invalidation, append promotion, missing event, version isolation, 2,000-point partitioning, underfilled terminal extension, open-period rejection, and logical-size eviction to 90 percent.
- [ ] Write integration tests for hit/miss, competing per-chunk lease owners, expired lease recovery, compare-and-set publication, intervening revision rejection, access/TTL refresh, LRU eviction, persistence bypass when capacity cannot be recovered, two distinct cold builders attempting concurrent publication near the global byte limit without jointly exceeding it, and a publisher paused until after its reservation is revoked being unable to make its candidate readable.

  ```python
  def test_missing_revision_event_forces_miss(self):
      decision = classify_cached_chunk(
          spec=PeriodIndicatorSpec("ema", 20),
          chunk=self.chunk_at_revision(4),
          current_revision=6,
          intervening_events=(self.event(6, change_type="append"),),
      )
      self.assertEqual(CacheDecision.MISS, decision)
  ```

- [ ] Run pure and integration cache tests; verify missing model/cache failures.
- [ ] Define the unique logical index `(ticker, output_interval, spec_hash, bar_transform_version, algorithm_version, chunk_start, chunk_end)`, overlap lookup, lease, LRU, and TTL indexes. Store ordered timestamps, scalar or three-value arrays, exact checkpoint, built revision, dependency/coverage bounds, state `building|publishing|ready|failed`, safe failure fields, BSON-derived logical bytes, publication reservation ID, and timestamps. Add one `IndicatorCacheBudget` singleton with committed bytes, reserved bytes, bounded reservation records in `active|committed|revoked` states, and an eviction/reconciliation lease. Set idle expiry to 14 days and extend it on every successful hit; maintenance removes expired failures and obsolete algorithm namespaces without making correctness depend on immediate deletion.
- [ ] Implement contiguous-event validation and compare-and-set promotion in canonical native-period-end coordinates. Build chunk dependency bounds from every contributing bar's propagated native provenance, including SMA warm-up bars. For zero-cardinality corrections, invalidate SMA on native dependency intersection; for any nonzero `cardinality_delta`, invalidate every chunk where `dirty_start <= native_dependency_end` because series-inception partition positions shift. Invalidate EMA/MACD/RSI/ATR when a dirty start is at or before the native dependency end. Promote an append, including its positive cardinality delta, only when its dirty start is strictly after the closed chunk dependency end. Never treat a missing event as a hit.
- [ ] Partition from series inception into full 2,000-observation blocks. Extend an underfilled terminal closed block by atomically updating its arrays, checkpoint, chunk end, dependencies, and revision under the same lease. Reject every point or checkpoint whose period is still open.
- [ ] Calculate `logical_size_bytes` from `len(BSON.encode(document))`. Before publication, atomically add a unique expiring `active` reservation only when `committed_bytes + reserved_bytes + candidate_bytes <= cache_max_bytes`; two builders therefore cannot jointly over-reserve. A builder may stage only a non-readable `publishing` candidate carrying that token. Budget finalization atomically changes the token from `active` to `committed` and transfers its bytes from reserved to committed; only then may a compare-and-set make the candidate `ready`. Reconciliation CAS-revokes an expired active token before releasing bytes: a paused publisher can still create only a non-readable candidate, and its later finalization fails because the token is no longer active. If a publishing candidate already exists, reconciliation commits its reservation before promoting it. On reservation failure, serialize reconciliation/eviction, recompute authoritative BSON totals, delete ready chunks oldest-accessed first to the 90-percent target, update the counter conservatively, and retry once. Test writes at 89 percent, 95 percent, above 100 percent, crash-before/after-stage/finalize recovery, revoked-publisher resumption, and two simultaneous distinct candidates whose combined size would exceed capacity. Skip persistence, but not calculation, if capacity remains unavailable.
- [ ] Rerun both cache modules and revision tests. Commit with `git add DataMiner/dataminer/models DataMiner/dataminer/market_data DataMiner/test/market_data/test_cache_policy.py DataMiner/test/market_data/test_cache_integration.py && git commit -m 'DataMiner: add revision-aware indicator cache'`.

### Task 11: Build the revision-safe market-data operations facade

**Estimate:** 2–3 hours

**Files:**

- Create: `DataMiner/dataminer/market_data/_operations.py`
- Create: `DataMiner/test/market_data/test_operations_integration.py`
- Modify: `DataMiner/dataminer/market_data/__init__.py`

**Interfaces:** This is the only domain service MinerMCP consumes. Export `create_market_data_operations(*, cache_max_bytes: int = 536_870_912) -> MarketDataOperations`. Its four exact operations are `get_index_constituents(index, as_of_date, now_utc) -> IndexConstituentResult`, `get_market_data(request, now_utc, deadline_monotonic) -> MarketDataPage`, `get_capabilities(deadline_monotonic) -> DomainCapabilities`, and `check_readiness(deadline_monotonic) -> MarketDataReadiness`.

- [ ] Write integration tests for index Mongo lookup, live capability boundary ranges, native and derived pages, `limit + 1` lookahead, no-indicator final revision check, mutation during source read, mutation immediately before cache publication, mutation during cache build, second pre-return check, cold/warm equality, expected revision mismatch, open-period no-persist, a cold EMA/RSI/ATR request beginning before the calendar library's default 20-year window, and a barrier-synchronized two-slot cold-build coordinator whose third caller receives `ResourceBusyError` immediately.
- [ ] Run the operations integration module and verify failure identifies the missing facade.
- [ ] Implement read flow: obtain stable revision and its immutable commit timestamp; expand the native source range far enough to materialize complete target buckets and indicator warm-up; materialize before applying `after_timestamp` or page limits; check revision; resolve/promote/build closed cache points; assert the revision again immediately before cache publication; assemble rows; assert it again immediately before return. Read at least `N-1` prior output bars for SMA; resume recursive indicators from a valid checkpoint or read from series inception on a cold start. Retry changed snapshots only while the deadline remains.
- [ ] Create one `ThreadPoolExecutor(max_workers=2)` and nonblocking two-slot gate inside `MarketDataOperations`. Only cold indicator calculation uses it: two callers may compute, a third cache miss gets `ResourceBusyError` instead of queueing, and warm hits do not consume a cold slot. Respect the absolute deadline while waiting, and expose `close()` so lifespan shuts the executor down.
- [ ] Return at most `request.limit + 1` chronological rows so MinerMCP can apply byte limits and determine `has_more`. Include source revision, native interval, native/derived source, partial-period flag, versions, indicator columns, cache hit/miss counts, cold-build duration, and active lease count. Implement capabilities from live `IndexTickers` retained boundaries plus the same constants and limits enforced by operations.
- [ ] Ensure a first-page empty range raises `DataNotFoundError`; an expected revision mismatch raises `RevisionChangedError`; and no-indicator calls execute both revision checks.
- [ ] Rerun operations, cache, source, resampling, and indicator tests. Commit with `git add DataMiner/dataminer/market_data DataMiner/test/market_data/test_operations_integration.py && git commit -m 'DataMiner: add market data operations facade'`.

### Task 12: Bootstrap revisions, activate migrated writers, and gate readiness

**Estimate:** 2–3 hours plus the one-time test scan

**Files:**

- Create: `DataMiner/dataminer/market_data/_migration.py`
- Create: `DataMiner/dataminer/market_data/__main__.py`
- Create: `DataMiner/test/market_data/test_migration_integration.py`
- Modify: `DataMiner/dataminer/models/_market_data_revision.py`
- Modify: `DataMiner/dataminer/market_data/_source.py`
- Modify: `DataMiner/dataminer/market_data/_operations.py`
- Modify: `DataMiner/README.md`

**Interfaces:** `bootstrap_revisions()` creates revision-1 state/events plus a frozen pre-activation source-key manifest without changing source rows. `activate_revision_protocol()` writes the marker only while writers are quiesced, after the code-level migrated-writer manifest exactly matches all four required IDs, bootstrap coverage is complete, every pending mutation is resolved, and indexes exist; only successful activation reopens the writer gate. Readiness requires the marker, an open writer gate, required indexes, and no expired mutation; a legitimate unexpired writer lease does not make the whole service unready.

- [ ] Write integration tests for closed-gate/quiescence enforcement, status exit `0` only for a marker/open-gate/zero-pending state, status exit `10` for missing/incomplete activation or any pending mutation, idempotent bootstrap, frozen pre-activation key manifests, legacy `BRK-B`/canonical `BRK.B` aliases sharing one revision lineage, a post-bootstrap canonical write updating the legacy row without creating a second spelling, revision-1 full-history ranges, deterministic bootstrap mutation IDs, bootstrap then revision-2 mutation then bootstrap again without reset, activation-before-bootstrap rejection, partial source-key coverage rejection, pending-mutation activation rejection regardless of lease age, missing-marker readiness failure, incomplete writer-set rejection, active unexpired mutation remaining ready after activation, unrecoverable expired mutation becoming unready, successful activation, a valid post-activation first insert, idempotent re-activation after that insert, and index verification.
- [ ] Run `DATAMINER_TEST_MONGO_URI=mongodb://127.0.0.1:27028 uv run python -m unittest -v DataMiner.test.market_data.test_migration_integration`. Verify missing migration entry points.
- [ ] Require the closed writer gate and explicit quiescence assertion before a first bootstrap. Normalize every stored raw ticker before grouping each source collection by canonical ticker/native interval; preserve the complete raw-spelling alias set in its `RevisionBootstrapKey`, so `BRK-B` history is addressed by canonical `BRK.B` without rewriting source rows. Determine earliest/latest source timestamps across all aliases. Convert daily dates to official closes and intraday start labels to `+5m` period ends before storing revision-1 dirty/latest bounds. Use insert-only `$setOnInsert` semantics for state/events and one manifest record per canonical pre-activation source key; on rerun before activation, verify and leave any existing revision unchanged, including revision `2+`. Once a protocol marker exists, bootstrap becomes verification-only and never classifies a later writer-created key as a bootstrap key. Never load all source rows into Python or overwrite live history.
- [ ] Define one immutable migrated-writer manifest containing exactly the four Task 9 IDs and test it against all call sites. Before first activation, compare the current source-key aggregate with the frozen bootstrap-key records and prove each manifested `(ticker, native_interval)` has revision state plus its deterministic revision-1 bootstrap event; store the manifest count and digest in the marker. Also verify the writer manifest, required indexes, and zero pending mutations of any lease age. On idempotent re-activation, verify the immutable marker/digest and accept post-marker keys only when their events form a valid contiguous lineage created by a migrated writer. Treat `--writer-id market-data-v1` as the audit actor, not as the migrated-writer set. Make commands nonzero on incomplete bootstrap coverage/recovery, missing indexes, an open gate during first activation, or an invalid target database.
- [ ] Document and verify the commands:

  ```bash
  uv run python -m dataminer.market_data revision-protocol-status
  uv run python -m dataminer.market_data close-writer-gate
  uv run python -m dataminer.market_data recover-pending --writers-quiesced
  uv run python -m dataminer.market_data bootstrap-revisions \
      --writers-quiesced --writer-id market-data-v1
  uv run python -m dataminer.market_data activate-revision-protocol \
      --writers-quiesced --writer-id market-data-v1
  ```

- [ ] Run every pure DataMiner market-data test, then all disposable-Mongo integration modules. Stop the exact test container with `docker stop miner-dataminer-mongo-test`.
- [ ] Commit with `git add DataMiner/dataminer/market_data DataMiner/test/market_data/test_migration_integration.py DataMiner/README.md && git commit -m 'DataMiner: add revision bootstrap and readiness gate'`.

---

## Phase B — MinerMCP protocol service

### Task 13: Create the package, workspace entry, runtime settings, and normative schemas

**Estimate:** 60–90 minutes plus dependency resolution

**Files:**

- Create: `MinerMCP/pyproject.toml`
- Create: `MinerMCP/src/miner_mcp/__init__.py`, `MinerMCP/src/miner_mcp/_version.py`
- Create: `MinerMCP/src/miner_mcp/config.py`, `MinerMCP/src/miner_mcp/schemas.py`
- Create: all four files under `MinerMCP/src/miner_mcp/schemas/`
- Create: `MinerMCP/test/__init__.py`, `MinerMCP/test/test_config.py`, `MinerMCP/test/test_schemas.py`
- Modify: `pyproject.toml`, `uv.lock`

**Interfaces:** `TransportSettings.from_env()` validates only Host/Origin values and is safe at module import. `Settings.from_env()` validates secret-bearing lifespan settings. `SchemaRegistry` loads immutable JSON resources and explicitly validates tool inputs and structured outputs.

- [ ] Write config tests for a valid 43-character unpadded base64url secret that decodes to 32 bytes; every invalid alphabet, padding, decoded length, origin, cache budget, deadline, and rate; defaults for hosts, origins, limits, and rates. Write schema tests that run `Draft202012Validator.check_schema`, enable `FormatChecker`, reject unknown fields, and assert raw file SHA-256 values.

  ```python
  EXPECTED_SCHEMA_HASHES = {
      "get_index_constituents.input.json": "0ab8f55863c1a83766dbfcfb11cda81c0ead55101a05e8f2fc4bf7e894c34bdc",
      "get_index_constituents.output.json": "ad8da51f3b77ad5a55ed741f9ff4b738845a89198fd1f042c0e7c8f95f44b990",
      "get_market_data.input.json": "95ffa8955b2b20a9be0823a027c1496ffda55238ff3e3f62e9e0c1ff848920f3",
      "get_market_data.output.json": "f72aa796e61861ccceb5eac5f3d6260333263a1a0bed91640a4477a780408714",
  }
  ```

- [ ] Run the new tests using `PYTHONPATH=MinerMCP/src uv run python -m unittest -v MinerMCP.test.test_config MinerMCP.test.test_schemas`. Verify package/config imports fail before implementation.
- [ ] Create the `src`-layout package with dependencies `dataminer`, `mcp==2.0.0`, `jsonschema[format-nongpl]==4.26.0`, `rfc8785==0.1.4`, and `prometheus-client==0.24.1`. Add package data for `schemas/*.json`. Add `miner-mcp` to root dependencies and sources and `MinerMCP` to workspace members.
- [ ] Copy the four normative JSON blocks byte-for-byte from section 8.9 of the approved specification. Implement `SchemaRegistry.load()`, `input_schema()`, `output_schema()`, `validate_input()`, and `validate_output()` using Draft 2020-12 with format assertion.
- [ ] Implement immutable settings for cursor key, allowed hosts/origins, the 536,870,912-byte (512 MiB) cache budget, the two four-value rate policies, 120-second deadline, 3,600-second cursor TTL, 50,000 cells, 4,194,304 structured bytes, 2,048 text bytes, 16 shared gateway slots, and two DataMiner cold-calculation threads. Default hosts are `miner-mcp`, `miner-mcp:8000`, `localhost`, `localhost:8000`, `127.0.0.1`, and `127.0.0.1:8000`; the default Origin is `http://miner-mcp:8000`. Freeze the eight override names as `MCP_INDEX_PER_CLIENT_PER_MINUTE`, `MCP_INDEX_PER_CLIENT_BURST`, `MCP_INDEX_GLOBAL_PER_MINUTE`, `MCP_INDEX_GLOBAL_BURST`, and their `MCP_MARKET_` counterparts; reject nonpositive values.
- [ ] Run `uv lock`, `uv lock --check`, `uv sync --package miner-mcp`, and `uv run --package miner-mcp python -m unittest -v test.test_config test.test_schemas` from `MinerMCP`. Commit with `git add MinerMCP pyproject.toml uv.lock && git commit -m 'build: add MinerMCP package and normative schemas'`.

### Task 14: Apply defaults and prepare semantically valid requests

**Estimate:** 75–105 minutes

**Files:**

- Create: `MinerMCP/src/miner_mcp/requests.py`
- Create: `MinerMCP/test/test_requests.py`

**Interfaces:** `prepare_index_request()` and `prepare_market_request()` consume raw MCP arguments after structural schema validation. They return DataMiner query contracts plus the exact public fingerprint payload, columns, format, size, and cursor token.

- [ ] Write tests for every default, date-only and offset timestamp parsing, missing offsets, `start <= end`, ticker normalization, public `1w` to internal `1wk`, MACD ordering, exact duplicate removal, first-occurrence order, 50 raw groups, 200 expanded raw entries, 50 unique configurations, 158 emitted columns, and fingerprint payload excluding only `cursor`.

  ```python
  def test_indicator_normalization_preserves_first_occurrence(self):
      prepared = prepare_market_request({
          "ticker": "aapl",
          "start": "2026-01-01",
          "end": "2026-08-07",
          "interval": "1d",
          "indicators": [
              {"name": "ema", "periods": [20, 10, 20]},
              {"name": "macd", "configs": [
                  {"fast": 12, "slow": 26, "signal": 9},
              ]},
          ],
      })
      self.assertEqual(
          ("ema:20", "ema:10", "macd:12/26/9.line", "macd:12/26/9.signal", "macd:12/26/9.histogram"),
          prepared.indicator_columns,
      )
      self.assertNotIn("cursor", prepared.fingerprint_payload)
  ```

- [ ] Run `uv run --package miner-mcp python -m unittest -v test.test_requests` from `MinerMCP`. Verify the missing preparation module fails.
- [ ] Apply schema defaults explicitly before semantic checks. Distinguish ISO dates from RFC 3339 datetimes, require an explicit offset for datetimes, preserve the normalized bound form for metadata/fingerprints, and construct DataMiner's immutable request contracts.
- [ ] Count raw groups and expanded entries before de-duplication; de-duplicate exact normalized specifications; derive base plus indicator columns; fail before any source access if configs or columns exceed their limits.
- [ ] Rerun request and schema tests. Commit with `git add MinerMCP/src/miner_mcp/requests.py MinerMCP/test/test_requests.py && git commit -m 'feat(mcp): normalize and validate tool requests'`.

### Task 15: Add RFC 8785 fingerprints and signed cursors

**Estimate:** 50–75 minutes

**Files:**

- Create: `MinerMCP/src/miner_mcp/cursor.py`
- Create: `MinerMCP/test/test_cursor.py`

**Interfaces:** `CursorCodec.fingerprint()`, `issue()`, and `verify()` consume canonical JSON-compatible values and a frozen clock. `CursorState` contains schema version, query fingerprint, last period end, source revision, versions, format, issue/evaluation time, and expiry. The signed issue time is the frozen market-data evaluation instant for every later page.

- [ ] Write deterministic tests for the same logical JSON ordering, issue/verify round trip, preserved evaluation time, one-bit signature tampering, malformed base64, padding rejection, malformed JSON, expiry boundary, query mismatch, output-format mismatch, and stale bars/algorithm versions.

  ```python
  def test_tampered_cursor_is_invalid(self):
      token = self.codec.issue(self.state)
      replacement = "A" if token[-1] != "A" else "B"
      with self.assertRaises(CursorInvalidError):
          self.codec.verify(
              token[:-1] + replacement,
              expected_fingerprint=self.state.fingerprint,
              expected_bar_transform_version="bars-v1",
              expected_algorithm_version="ta-v1",
              expected_output_format="columnar",
          )
  ```

- [ ] Run `uv run --package miner-mcp python -m unittest -v test.test_cursor` and verify the missing codec failure.
- [ ] Hash `rfc8785.dumps(fingerprint_payload)` with SHA-256. Encode cursor payload and HMAC-SHA256 signature as two unpadded base64url segments separated by a dot. Decode strictly, compare with `hmac.compare_digest`, and never log token or key material.
- [ ] Classify malformed/signature/expiry/fingerprint failures as `cursor_invalid` and bar/algorithm/source revision mismatches as `cursor_stale`. Keep the source-revision comparison callable after DataMiner returns its stable snapshot.
- [ ] Rerun cursor and request tests. Commit with `git add MinerMCP/src/miner_mcp/cursor.py MinerMCP/test/test_cursor.py && git commit -m 'feat(mcp): add signed revision-aware cursors'`.

### Task 16: Enforce atomic rate limits and stable error envelopes

**Estimate:** 60–90 minutes

**Files:**

- Create: `MinerMCP/src/miner_mcp/rate_limit.py`
- Create: `MinerMCP/src/miner_mcp/errors.py`
- Create: `MinerMCP/test/test_rate_limit.py`, `MinerMCP/test/test_errors.py`

**Interfaces:** `ToolRateLimiter.check(client_ip, tool_name)` atomically evaluates per-client and global buckets. Error helpers map known domain failures to validated `CallToolResult` values and raise sanitized `MCPError` for unexpected failures.

- [ ] Write a fake-clock rate matrix for both tools, burst exhaustion, proportional refill, independent client/tool keys, global exhaustion, retry timing, and the invariant that neither bucket consumes if either one rejects. Make the global-rejection test use client `1/minute, burst 2` versus global `60/minute, burst 1`, advance one second, and prove the preserved client token allows the next request; add the reciprocal client-rejection test. Write mappings for all eight public codes and exact retryability.

  ```python
  def test_global_rejection_does_not_consume_client_token(self):
      limiter = limiter_with(
          client_per_minute=1,
          client_burst=2,
          global_per_minute=60,
          global_burst=1,
      )
      self.assertTrue(limiter.check("10.0.0.1", "get_market_data").allowed)
      self.assertFalse(limiter.check("10.0.0.1", "get_market_data").allowed)
      self.clock.advance(1.0)
      self.assertTrue(limiter.check("10.0.0.1", "get_market_data").allowed)
  ```

- [ ] Run both new modules and verify missing limiter/error helpers.
- [ ] Refill and evaluate the client and global token buckets under one lock. Return integer `retry_after_ms`; keep rate state process-local. Default index rates are `120/20` client and `600/100` global per minute/burst; market rates are `60/10` and `240/40`.
- [ ] Build expected errors with bounded text content, closed structured error content, `is_error=True`, and `result_type="complete"`. Put the safe JSON input path in `field` for validation failures and `null` otherwise. Map `invalid_argument`, `coverage_unavailable`, `data_not_found`, and `cursor_invalid` non-retryable; map `cursor_stale`, `resource_busy`, `rate_limited`, and `dependency_unavailable` retryable.
- [ ] For unexpected exceptions, log the stack with correlation ID and raise `MCPError(code=types.INTERNAL_ERROR, message="Internal server error", data={"correlation_id": correlation_id}) from None`. Never place exception text in protocol data.
- [ ] Rerun rate/error/config tests. Commit with `git add MinerMCP/src/miner_mcp/rate_limit.py MinerMCP/src/miner_mcp/errors.py MinerMCP/test/test_rate_limit.py MinerMCP/test/test_errors.py && git commit -m 'feat(mcp): enforce tool limits and stable errors'`.

### Task 17: Execute domain calls off-loop and present bounded pages

**Estimate:** 2–3 hours

**Files:**

- Create: `MinerMCP/src/miner_mcp/gateway.py`
- Create: `MinerMCP/src/miner_mcp/presenters.py`
- Create: `MinerMCP/test/fakes.py`, `MinerMCP/test/test_gateway.py`, `MinerMCP/test/test_presenters.py`

**Interfaces:** `DomainGateway` receives one process-wide fixed 16-worker executor and worker-owned admission controller created during lifespan and wraps synchronous `MarketDataOperations` with the 120-second response deadline. A timed-out response does not release admission until its worker actually exits. DataMiner separately owns the two-thread cold-calculation executor and nonblocking two-build gate. Presenters convert immutable domain results to schema-valid JSON and choose the largest safe page.

- [ ] Write gateway tests proving the event loop remains responsive, one shared executor caps live/abandoned workers at 16, a timed-out worker retains its admission slot until completion, the seventeenth call cannot start early, and deadline/dependency/domain exceptions map correctly. Keep the separate two-cold-build invariant in Task 11. Write presenter tests for columnar/object equivalence, canonical field order, nulls, strict timestamp order, dynamic columns, the complete metadata contract, 50,000 cells, 4 MiB bytes, 2,048 text bytes, and next-cursor placement.

  ```python
  def test_158_columns_reduce_page_to_316_rows(self):
      result = present_market_result(
          request=request_with_50_macd_configs(page_size=2000),
          page=market_page(row_count=400),
          cursor_codec=self.codec,
          issued_at=1_786_152_000,
          limits=self.settings,
      )
      self.assertEqual(316, result["metadata"]["effective_page_size"])
      self.assertEqual(316, len(result["data"]))
      self.assertIsNotNone(result["next_cursor"])
  ```

- [ ] Run both modules and verify missing gateway/presenters.
- [ ] Create one `ThreadPoolExecutor(max_workers=16)` plus one 16-slot admission controller during lifespan, matching the existing Mongo pool ceiling, and inject both into every `DomainGateway`. Acquire a work-ID slot before submitting; attach slot release to the future's completion callback, never to request cancellation. Await the shielded future only until the response deadline, return retryable `dependency_unavailable` on timeout, and let the bounded worker finish cooperatively using the same absolute deadline passed into DataMiner. New calls wait only within their own deadline for a slot. Do not use `abandon_on_cancel=True` with an AnyIO limiter, because that releases admission while its thread still runs.
- [ ] Compute `min(requested_size, 2000, 50000 // column_count)`. Binary-search the largest row prefix whose complete `{"ok":true,"result":candidate_result}` serialization, including cursor and metadata, is at most 4,194,304 bytes with `allow_nan=False`.
- [ ] Emit the exact common metadata fields: normalized `requested_start`/`requested_end`, `returned_start`/`returned_end`, `row_count`, requested/effective page size, native source interval, native/derived interval source, timezone `America/New_York`, timestamp semantics `period_end`, price adjustment `stored_adjusted`, adjustment provenance `operator_asserted`, amount field `amount_estimate`, amount method `typical_price_times_volume`, include/actual partial flags, missing-bar policy `stored_as_is`, source completeness `not_evaluated`, source revision, bar/algorithm versions, and normalized indicator specifications. Return stored OHLC unchanged.
- [ ] Issue the cursor at the final emitted period end whenever DataMiner has more rows or the presenter trims rows. Validate exact dynamic columns, row widths, metadata counts, finite values, and the final structured envelope before returning it.
- [ ] Generate a bounded human summary rather than duplicating arrays in text content. Rerun gateway/presenter/cursor/schema tests. Commit with `git add MinerMCP/src/miner_mcp/gateway.py MinerMCP/src/miner_mcp/presenters.py MinerMCP/test/fakes.py MinerMCP/test/test_gateway.py MinerMCP/test/test_presenters.py && git commit -m 'feat(mcp): present bounded market data pages'`.

### Task 18: Register low-level MCP tools and verify wire contracts

**Estimate:** 90–120 minutes

**Files:**

- Create: `MinerMCP/src/miner_mcp/handlers.py`
- Create: `MinerMCP/test/test_handlers.py`, `MinerMCP/test/test_mcp_contract.py`

**Interfaces:** Use constructor-registered MCP SDK 2.0 handlers. Python fields are snake case and serialize to MCP camel-case aliases. Inject a capabilities-text callable into `MCPHandlers` so tool/resource contract tests remain complete before Task 19 installs the live builder.

- [ ] Write handler tests for discovery schemas/descriptions, successful tools, every expected error, unknown tool, malformed parameters, output-validation failure, unexpected exception sanitization, rate-limit keying, and correlation IDs. Add cursor tests that consume the signed last period end as `after_timestamp`, pass the signed revision as `expected_source_revision`, reuse the signed issue time as `now_utc`, reject a changed repeated query, return the next distinct page, remain deterministic when wall time crosses a period close without a source mutation, and produce `cursor_stale` after revision change. Use a Starlette `Request` with a fixed client address and prove `X-Forwarded-For` is ignored.
- [ ] Write direct official-client contract tests for columnar and object success, multi-page pagination, every expected structured tool error, unknown tool/resource protocol errors, cell/byte page reduction, the 2,048-byte text ceiling, per-client/global rate errors, and `cursor_stale` after revision change. Retain this minimal happy-path assertion:

  ```python
  async with Client(server, mode="2026-07-28") as client:
      tools = await client.list_tools()
      result = await client.call_tool("get_market_data", arguments)
      self.assertEqual("complete", result.result_type)
      self.assertFalse(result.is_error)
      self.assertTrue(result.structured_content["ok"])
  ```

- [ ] Run both modules and verify missing handler/server construction failures.
- [ ] Implement `MCPHandlers.list_tools(ctx, params)`, `call_tool(ctx, params)`, `list_resources(ctx, params)`, and `read_resource(ctx, params)` using `ServerRequestContext` and the SDK result types. Validate raw input before defaults and prepare the normalized request. Fingerprint it; for a first page, freeze the codec clock's integer UTC second for the signed cursor and pass `datetime.fromtimestamp(evaluation_epoch, UTC)` as domain `now_utc`. When a cursor is present, verify it, set `after_timestamp` from its last period end, set `expected_source_revision` from its signed revision, and convert its signed issue epoch to the same aware-UTC domain datetime. Compare the returned stable revision with the signed revision before presenting a page; a changed revision or an unexpectedly empty later page is `cursor_stale`, never successful empty data. Validate every expected structured output.
- [ ] Derive the rate key from `ctx.request.client.host` when `ctx.request` is a Starlette `Request`; use stable sentinels `in-process` and `unknown-http` only when the request or peer is absent. Do not trust forwarding headers.
- [ ] Raise `MCPError(types.INVALID_PARAMS, safe_message)` for unknown tool/resource and protocol parameter errors. Return expected domain failures as tool errors. For unexpected failures, raise the sanitized internal-error `MCPError` from Task 16; never return the integer constant.
- [ ] Rerun all MinerMCP tests created through Task 18. Commit with `git add MinerMCP/src/miner_mcp/handlers.py MinerMCP/test/test_handlers.py MinerMCP/test/test_mcp_contract.py && git commit -m 'feat(mcp): expose validated market data tools'`.

### Task 19: Publish canonical live capabilities

**Estimate:** 45–70 minutes

**Files:**

- Create: `MinerMCP/src/miner_mcp/capabilities.py`
- Create: `MinerMCP/test/test_capabilities.py`
- Modify: `MinerMCP/src/miner_mcp/handlers.py`

**Interfaces:** `build_capabilities()` combines immutable settings with live DataMiner coverage. `capabilities_json()` emits canonical JSON in one `TextResourceContents` item.

- [ ] Write tests that freeze the required top-level sections, compare every advertised limit/enum/version/rate with actual validators, verify live per-index retained boundaries, and reject stale hard-coded coverage.
- [ ] Run `uv run --package miner-mcp python -m unittest -v test.test_capabilities test.test_handlers` and verify missing builder/resource failures.
- [ ] Import `HANDSHAKE_PROTOCOL_VERSIONS`, `LATEST_MODERN_VERSION`, and `MODERN_PROTOCOL_VERSIONS` from `mcp.types.version`; report the latest modern value as preferred and concatenate the two nondeprecated version tuples as supported.
- [ ] Include service/version, indexes/history/coverage, intervals, indicators, pagination, formats, `price_adjustment=stored_adjusted`, `adjustment_provenance=operator_asserted`, `amount_field=amount_estimate`, `amount_method=typical_price_times_volume`, timezone/time/partial semantics, `missing_bar_policy=stored_as_is`, `source_completeness=not_evaluated`, source revision, algorithm/bar versions, configured rate limits, and all enforced row/cell/byte/cache/concurrency limits. Serialize with `rfc8785.dumps(document).decode("utf-8")`.
- [ ] Return `types.ReadResourceResult(contents=[types.TextResourceContents(uri="market://capabilities", mime_type="application/json", text=canonical_json)])`. Rerun capabilities, handlers, schemas, and requests tests. Commit with `git add MinerMCP/src/miner_mcp/capabilities.py MinerMCP/src/miner_mcp/handlers.py MinerMCP/test/test_capabilities.py && git commit -m 'feat(mcp): publish market capabilities resource'`.

### Task 20: Add runtime lifespan, health routes, and secure Streamable HTTP

**Estimate:** 90–120 minutes

**Files:**

- Create: `MinerMCP/src/miner_mcp/observability.py`, `MinerMCP/src/miner_mcp/app.py`
- Create: `MinerMCP/test/test_observability.py`, `MinerMCP/test/test_app.py`, `MinerMCP/test/run.sh`

**Interfaces:** A module-level `app` supports the approved Uvicorn command. SDK lifespan creates settings, the explicit Mongo connection, DataMiner operations, gateway, codecs, and limiters. Importing `miner_mcp.app` does not require a secret or MongoDB.

- [ ] Write tests for import without environment state, lifespan startup failure with invalid settings, `/healthz` process-only success, `/readyz` false before/without Mongo and true after DataMiner readiness, unavailable-Mongo readiness returning 503 in under four seconds, one-time app/session-manager construction, allowed/rejected Host, absent/present Origin behavior, protocol negotiation, internal Prometheus output, and label values that exclude ticker/row/cursor data.
- [ ] Run `uv run --package miner-mcp python -m unittest -v test.test_app` and verify the missing app failure.
- [ ] Construct the low-level server exactly through `Server[AppContext]("miner-mcp", version=version, lifespan=lifespan, on_list_tools=handlers.list_tools, on_call_tool=handlers.call_tool, on_list_resources=handlers.list_resources, on_read_resource=handlers.read_resource)`.
- [ ] Build ASGI with `server.streamable_http_app(streamable_http_path="/mcp", json_response=True, stateless_http=True, host="0.0.0.0", transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=True, allowed_hosts=list(transport_settings.allowed_hosts), allowed_origins=list(transport_settings.allowed_origins)), custom_starlette_routes=[healthz, readyz, metrics])`. Construct `transport_settings` without reading the cursor key. Default allowed hosts and origins must exactly match the approved design; accept absent Origin and reject a present unlisted Origin. Configure no event store, replay, resumability, request streaming, or progress channel.
- [ ] Defer secret validation and runtime construction to lifespan, but do not terminate the process merely because MongoDB is temporarily unavailable. Build reconnectable DataMiner operations and the shared fixed gateway executor/admission controller. Readiness performs an off-loop ping through a dedicated short-timeout PyMongo client (`connectTimeoutMS`, `serverSelectionTimeoutMS`, and `socketTimeoutMS` each at most 2,000), caps the complete readiness check below four seconds, then verifies source/cache indexes, the open writer gate, protocol marker, and pending/expired revisions without taking them over. Recovery is maintenance-only because the HTTP process cannot prove all writers are terminated. On lifespan exit, close both gateway and DataMiner executors. Invalid static settings still fail startup; liveness never touches dependencies.
- [ ] Emit one structured request log containing correlation ID, method/resource, normalized ticker/index, interval, requested rows, indicator count, cache counts, source revision, elapsed milliseconds, status, and stable error code. Never log rows, constituents, credentials, environment dumps, or cursors.
- [ ] Expose Prometheus counters/histograms/gauges for request count/latency, result rows, cache hits/misses, cold-build duration, active leases, stale cursors, Mongo readiness, and the standard `process_resident_memory_bytes` metric. Keep `/metrics` private with the service network and use bounded labels only.
- [ ] Add executable `test/run.sh`; run `uv lock --check` and `uv run --package miner-mcp python -m unittest discover -s MinerMCP/test -p 'test_*.py' -v`. Commit with `git add MinerMCP/src/miner_mcp/observability.py MinerMCP/src/miner_mcp/app.py MinerMCP/test/test_observability.py MinerMCP/test/test_app.py MinerMCP/test/run.sh && git commit -m 'feat(mcp): serve observable stateless Streamable HTTP'`.

---

## Phase C — Docker deployment and acceptance

### Task 21: Package MinerMCP in the existing release-staging pattern

**Estimate:** 45–70 minutes plus image build

**Files:**

- Create: `Deploy/mcp/Dockerfile`, `Deploy/mcp/.dockerignore`, `Deploy/mcp/.gitignore`
- Create: `Deploy/test/test_mcp_image.py`
- Modify: `Deploy/deploy.sh`

**Interfaces:** `Deploy/deploy.sh` creates `Deploy/mcp/release`, copies only Detonator/DataMiner/MinerMCP, and always removes it through the existing EXIT cleanup. Compose supplies the process command.

- [ ] Write a static test that requires the non-root user, the three local installs, no secret/build argument, no second entrypoint, and MCP release creation/copy/cleanup in `deploy.sh`.

  ```python
  class MCPImageContractTestCase(unittest.TestCase):
      def test_runtime_image_installs_only_required_local_packages(self):
          dockerfile = Path("Deploy/mcp/Dockerfile").read_text()
          self.assertIn("USER miner", dockerfile)
          self.assertIn("/miner_release/Detonator", dockerfile)
          self.assertIn("/miner_release/DataMiner", dockerfile)
          self.assertIn("/miner_release/MinerMCP", dockerfile)
          self.assertNotIn("ENTRYPOINT", dockerfile)
          self.assertNotIn("MCP_CURSOR_HMAC_SECRET", dockerfile)
  ```

- [ ] Run `uv run python -m unittest -v Deploy.test.test_mcp_image`. Verify it fails because `Deploy/mcp/Dockerfile` does not exist.
- [ ] Change the script shebang to `#!/usr/bin/env bash`, matching its existing arrays, `source`, `local`, and indirect expansion. Add a quoted `MCP_RELEASE_DIR`, recreate it with the other release directories, copy the three projects, and remove it in `cleanup()` on success and failure.
- [ ] Create the Dockerfile from `miner-base:latest`, switch to `USER miner`, copy release as `miner`, install the three local packages with `uv pip install`, and remove release and package-manager caches. Do not copy tests or add an entrypoint. Add `/release/` to `Deploy/mcp/.gitignore`.
- [ ] Run `bash -n Deploy/deploy.sh`, the static test, and `docker image inspect miner-base:latest`. Use a cleanup trap, a run-unique image tag, and only `Deploy/mcp/release` to stage the three projects; build and inspect the image, then remove the exact staged directory and image tag.
- [ ] Commit explicit files with `git add Deploy/deploy.sh Deploy/mcp/Dockerfile Deploy/mcp/.dockerignore Deploy/mcp/.gitignore Deploy/test/test_mcp_image.py && git commit -m 'build: package MinerMCP for container use'`; verify no `Deploy/mcp/release` path is staged.

### Task 22: Validate deployment environment and manage the cursor secret safely

**Estimate:** 75–105 minutes

**Files:**

- Create: `Deploy/deploy_env.sh`, `Deploy/test/test_deploy_env.sh`
- Modify: `Deploy/deploy.sh`, `Deploy/.env.example`

**Interfaces:** The sourceable helper validates `MINER_ENV`, exports the resolved Mongo database, generates or rotates one cursor secret, and returns without launching Docker. Routine deployments reuse the same key.

- [ ] Write shell tests using a `mktemp -d` directory and captured output. Cover missing/unreadable/nonregular files, PROD/TEST/DEV database mapping, TEST/DEV production rejection, secret create-once, routine reuse, one invocation-only rotation, invocation-only revision-maintenance acknowledgements, rejection of any persisted one-shot flag in `MINER_ENV`, duplicate assignment, invalid alphabet/length, mode `0600`, and absence of a known secret in stdout/stderr.
- [ ] Run `bash Deploy/test/test_deploy_env.sh`. Verify missing helper assertions fail before any Docker command.
- [ ] Before sourcing `MINER_ENV`, capture the caller's `ROTATE_MCP_CURSOR_HMAC_SECRET`, `MCP_REVISION_MAINTENANCE_APPROVED`, and `MCP_EXTERNAL_WRITERS_QUIESCED` into private one-shot variables and unset all three public names. Reject an assignment of any one-shot name inside the environment file. Generate exactly 32 CSPRNG bytes with OpenSSL, convert to unpadded base64url, and validate exactly 43 allowed characters plus a 32-byte decode. Append a missing assignment under `umask 077`; rotate only once when the captured invocation value is `1`, using a same-directory mode-0600 temporary file and atomic rename, then unset the private rotation value. Persisted flags can never rotate a key or authorize a later maintenance window.
- [ ] Derive and export `MONGO_DB=mongogo` for PROD and `mongogo-test` for TEST/DEV only when absent. Reject unknown runtime environments, TEST/DEV with `mongogo`, invalid cache/rate values, and a `MINER_ENV` file that cannot be secured to mode `0600`.
- [ ] Replace GitHub token and mail password value logs with presence-only `SET`/`NOT SET` status. Never print the cursor secret. Add documented MCP, Mongo, Origin, cache, and rate variables to `.env.example` without putting a real secret in Git.
- [ ] Run `bash -n Deploy/deploy.sh Deploy/deploy_env.sh Deploy/test/test_deploy_env.sh`, then `! rg -n 'echo .*\$(GITHUB_TOKEN|MAIL_SENDER_PWD|MCP_CURSOR_HMAC_SECRET)' Deploy/deploy.sh Deploy/deploy_env.sh`. Commit with `git add Deploy/deploy.sh Deploy/deploy_env.sh Deploy/.env.example Deploy/test/test_deploy_env.sh && git commit -m 'deploy: validate MCP environment and cursor secret'`.

### Task 23: Add private Compose topology and prove the trading lifecycle

**Estimate:** 2–3 hours

**Files:**

- Modify: `Deploy/compose.yaml`, `Deploy/deploy.sh`
- Modify: `docs/superpowers/specs/2026-08-08-market-data-mcp-server-design.md`
- Create: `Deploy/test/test_compose.py`, `Deploy/test/compose.profile-fixture.yaml`, `Deploy/test/test_profiles.sh`

**Interfaces:** Default Compose selects MinerMCP and never selects trading-profile services. A fully active, zero-pending routine deployment does not quiesce writers. First activation or pending-revision repair is a declared maintenance window: build migrated images, start only dependencies, close the writer gate, stop and remove every Compose writer after external writers are disabled, recover, bootstrap/verify, activate/reopen, and only then recreate writers and start MinerMCP. Trading containers are never selected, stopped, removed, or restarted.

- [ ] Write `test_compose.py` to render `docker compose config --format json` and assert Mongo/MCP healthchecks, dependency condition, `platform=linux/amd64`, memory/CPU limits, every Mongo/MCP/rate environment value, one worker, private `expose`, no `ports`, and no MCP profile. Add static deploy tests for exact status exit handling, both invocation-only maintenance acknowledgements, failure-handler arming before gate closure, all three Compose writers stopped and removed, pending recovery before bootstrap, disarming only after activation, final up ordering, routine-path non-quiescence, and fail-closed EXIT-handler invocation before cleanup. Write the isolated profile script to prove default-create, explicit-start, running-preservation, stop, and stopped-preservation behavior.
- [ ] Run the static test with safe dummy variables and `bash Deploy/test/test_profiles.sh`. Verify failures identify missing service/health/profile behavior.
- [ ] Add Mongo health with `quit(db.adminCommand({ping: 1}).ok ? 0 : 1)`. Mark the accepted design `Approved` and change only its incorrect failure code from reserved `2` to `1`.
- [ ] Add `miner-mcp` with explicit amd64, build context `./mcp`, restart policy, 1536 MiB/2 CPU limits, healthy-Mongo dependency, Uvicorn command on `0.0.0.0:8000` with one worker, `RUNTIME_ENV`, `MONGO_HOST=mongodb`, `MONGO_PORT=27017`, required `MONGO_DB` and cursor secret, allowed origins, cache settings, all eight `MCP_INDEX_*`/`MCP_MARKET_*` overrides, `expose: ["8000"]`, readiness healthcheck, no host port, and no profile.
- [ ] Keep the explicit trading image build because it does not start containers, and build MinerMCP plus all three writer-bearing images before the status check. Start and health-wait only `mongodb`, `redis`, and `rabbitmq`; do not start source writers or MinerMCP yet. Define `revision-protocol-status --require-active` as exit `0` only when the marker is active, the gate is open, and there are zero pending mutations; use exit `10` when quiesced activation/recovery is required, and treat any other nonzero status as a dependency/configuration failure.
- [ ] For status `10`, require invocation-only `MCP_REVISION_MAINTENANCE_APPROVED=1` and `MCP_EXTERNAL_WRITERS_QUIESCED=1`. The latter asserts the schedulers for `Misc/maintain_ticker_daily_info.py` and `Misc/maintain_ticker_daily_info_v2.py` are disabled for the entire window; additionally fail if either process is currently present. Arm maintenance failure handling before closing the gate. Warm-stop `browserscraper`, `maintainer`, and `miner` with a bounded timeout, prove all three are stopped, then remove exactly those three containers so Docker restart policies cannot revive old code during the scan. Recover every pending mutation regardless of lease age, bootstrap/verify, and activate. Disarm only after activation successfully reopens the gate. For status `0`, skip the maintenance branch entirely.
- [ ] Extend the existing EXIT handler: while `MCP_REVISION_MAINTENANCE_ARMED=1`, any nonzero exit best-effort closes the gate, stops and removes exactly the three writer services, verifies none remains, and then performs normal release-directory cleanup. It must never touch MongoDB data, trading services, or external containers. If gate closure is unavailable, removing the writer containers plus the asserted-disabled external schedulers still leaves source writes quiescent. Print that those stateless service containers were removed and will be recreated by the next successful deploy.
- [ ] Encode this dependency and maintenance order, followed by one all-default deployment:

  ```bash
  MCP_REVISION_MAINTENANCE_ARMED=0

  fail_closed_revision_maintenance() {
      if [[ "$MCP_REVISION_MAINTENANCE_ARMED" == "1" ]]; then
          set +e
          COMPOSE_PROFILES= docker compose --project-name miner run \
              --rm --no-deps miner-mcp python -m dataminer.market_data \
              close-writer-gate
          COMPOSE_PROFILES= docker compose --project-name miner stop \
              --timeout 600 browserscraper maintainer miner
          COMPOSE_PROFILES= docker compose --project-name miner rm \
              --force --stop browserscraper maintainer miner
          MCP_WRITERS_REMAINING="$(COMPOSE_PROFILES= docker compose \
              --project-name miner ps --all --quiet \
              browserscraper maintainer miner)"
          if [[ -n "$MCP_WRITERS_REMAINING" ]]; then
              echo "Revision maintenance left writer containers present" >&2
          fi
          set -e
      fi
  }

  # The existing EXIT callback invokes fail_closed_revision_maintenance
  # before release-directory cleanup whenever its captured status is nonzero.

  COMPOSE_BAKE=true COMPOSE_PROFILES= \
  docker compose --project-name miner build \
      ib-gateway trader browserscraper maintainer miner miner-mcp

  COMPOSE_PROFILES= \
  docker compose --project-name miner up \
      --detach --wait --wait-timeout 420 mongodb redis rabbitmq

  set +e
  COMPOSE_PROFILES= \
  docker compose --project-name miner run --rm --no-deps miner-mcp \
      python -m dataminer.market_data revision-protocol-status \
      --require-active
  MCP_PROTOCOL_STATUS=$?
  set -e

  case "$MCP_PROTOCOL_STATUS" in
      0)
          ;;
      10)
          [[ "${MCP_REVISION_MAINTENANCE_APPROVED_ONCE:-}" == "1" ]]
          [[ "${MCP_EXTERNAL_WRITERS_QUIESCED_ONCE:-}" == "1" ]]
          ! pgrep -f '[m]aintain_ticker_daily_info(_v2)?\.py'
          MCP_REVISION_MAINTENANCE_ARMED=1
          COMPOSE_PROFILES= docker compose --project-name miner run \
              --rm --no-deps miner-mcp python -m dataminer.market_data \
              close-writer-gate
          COMPOSE_PROFILES= docker compose --project-name miner stop \
              --timeout 600 browserscraper maintainer miner
          [[ -z "$(COMPOSE_PROFILES= docker compose --project-name miner ps \
              --status running --services browserscraper maintainer miner)" ]]
          COMPOSE_PROFILES= docker compose --project-name miner rm \
              --force --stop browserscraper maintainer miner
          [[ -z "$(COMPOSE_PROFILES= docker compose --project-name miner ps \
              --all --quiet browserscraper maintainer miner)" ]]
          COMPOSE_PROFILES= docker compose --project-name miner run \
              --rm --no-deps miner-mcp python -m dataminer.market_data \
              recover-pending --writers-quiesced
          COMPOSE_PROFILES= docker compose --project-name miner run \
              --rm --no-deps miner-mcp python -m dataminer.market_data \
              bootstrap-revisions --writers-quiesced \
              --writer-id market-data-v1
          COMPOSE_PROFILES= docker compose --project-name miner run \
              --rm --no-deps miner-mcp python -m dataminer.market_data \
              activate-revision-protocol --writers-quiesced \
              --writer-id market-data-v1
          MCP_REVISION_MAINTENANCE_ARMED=0
          ;;
      *)
          exit "$MCP_PROTOCOL_STATUS"
          ;;
  esac

  COMPOSE_BAKE=true COMPOSE_PROFILES= \
  docker compose --project-name miner up \
      --build --detach --wait --wait-timeout 420
  ```

- [ ] Never run `down`, `--remove-orphans`, or a stop/remove against trading services. The only production `stop`/`rm` targets exactly the three source-writer services inside the acknowledged revision-maintenance branch. Rerun static/profile tests, then render services from the repository root with `RUNTIME_ENV=TEST MONGO_DB=mongogo-test MCP_CURSOR_HMAC_SECRET=AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA MINER_ROOT=/tmp/miner-compose-config docker compose -f Deploy/compose.yaml --project-name miner config --services`; verify MCP appears and trading services require an explicit profile.
- [ ] Commit with `git add Deploy/compose.yaml Deploy/deploy.sh Deploy/test/test_compose.py Deploy/test/compose.profile-fixture.yaml Deploy/test/test_profiles.sh docs/superpowers/specs/2026-08-08-market-data-mcp-server-design.md && git commit -m 'deploy: add private healthy MinerMCP service'`.

### Task 24: Add container smoke, performance acceptance, and runbooks

**Estimate:** 2–3 hours plus deployment and cold-build time

**Files:**

- Create: `Deploy/test/compose.acceptance.yaml`, `Deploy/test/run_mcp_acceptance.sh`, `Deploy/test/smoke_mcp.sh`, `Deploy/test/performance_mcp.sh`
- Create: `MinerMCP/test/performance_acceptance.py`
- Create: `Deploy/README.md`
- Modify: `README.md`

**Interfaces:** One acceptance runner owns a run-unique Compose project, cleanup trap, container names, database, named volume, and project network. Smoke and performance scripts operate only inside that validated project. No acceptance test touches the persistent `miner` project, its bind-mounted MongoDB, or a MinerMCP host port.

- [ ] Create an acceptance override that assigns required run-ID-based Mongo/MCP container names, sets both restart policies to `"no"`, replaces the base Mongo bind with `volumes: !override` and a project-scoped named volume with no driver options, and removes the base host publication with `ports: !reset []`. The runner always supplies explicit `mongodb`/`miner-mcp` service names, never a default all-service up. `run_mcp_acceptance.sh` must generate and validate a project name beginning `miner-mcp-accept-` plus a database beginning `miner_mcp_accept_`, prove the exact container names/project do not already exist, then arm its exact-project cleanup trap before the first mutating Compose command. `down` is safe against the validated collision-free unique project even after partial creation. Both child scripts must repeat those guards and refuse unvalidated state.
- [ ] Start only MinerMCP with `--no-deps` against the not-yet-running `mongodb` service; verify the container stays live, runs as `miner`, `/healthz` is 200, and `/readyz` is 503. Start MongoDB and wait for its healthcheck; readiness must remain 503 because the protocol marker is absent. The isolated project has no other writers: from one-off MinerMCP containers close the writer gate, recover pending mutations with the quiescence assertion, bootstrap, and activate. Verify the original MCP container becomes ready without restart only after activation reopens the gate.
- [ ] After readiness, assert URL-based MCP discovery, tools/resources/capability read, valid Host, rejected Host/Origin, no host port, default MCP selection, and explicit-only trading selection.

  ```python
  async with Client(
      "http://miner-mcp:8000/mcp",
      mode="auto",
      read_timeout_seconds=130.0,
      cache=None,
  ) as client:
      self.assertEqual(LATEST_MODERN_VERSION, client.protocol_version)
      tools = await client.list_tools()
      await client.list_resources()
      await client.read_resource("market://capabilities")
      self.assertEqual(
          {"get_index_constituents", "get_market_data"},
          {tool.name for tool in tools.tools},
      )
  ```

- [ ] Write performance setup with a pre-mutation guard requiring `RUNTIME_ENV=TEST`, `MONGO_HOST=mongodb`, an acceptance project prefix, and the run-unique `miner_mcp_accept_` database prefix. After activation, seed deterministic daily data through `MarketDataSourceWriter` with writer ID `market_data_shovel.daily` so the absent-state first-insert path commits revision 1; seed retained index boundaries needed by capability/tool checks and prepare 50 unique MACD configurations for 158 columns. Do not bootstrap or activate inside the performance setup.
- [ ] Measure through `Client(url, mode=LATEST_MODERN_VERSION, read_timeout_seconds=130.0, cache=None)` after untimed tool discovery. Assert cold first page at most 15 seconds, warm repeat at most 1 second, at most 316 rows/50,000 cells, result at most 4 MiB, and RSS below 1536 MiB. Release three distinct cold requests from one async barrier and assert exactly two builds plus one `resource_busy`.
- [ ] Have the shell runner sample Prometheus `process_resident_memory_bytes` from the private `/metrics` route repeatedly in the background for the complete cold and concurrency window, retain the maximum process RSS sample, and stop the sampler through the cleanup trap. Record host architecture, container architecture, native/emulated status, rows, cells, bytes, latency, and peak process RSS; treat a threshold miss as a failing exit status. If `docker stats` is also recorded diagnostically, label it peak container/cgroup memory rather than RSS.
- [ ] Have `run_mcp_acceptance.sh` generate a run ID, safe secret, project `miner-mcp-accept-$RUN_ID`, database `miner_mcp_accept_$RUN_ID`, and matching container names; orchestrate startup, bootstrap, activation, readiness verification, seeding, smoke, and performance in that order. Its trapped `docker compose -f Deploy/compose.yaml -f Deploy/test/compose.acceptance.yaml --project-name "$MCP_ACCEPTANCE_PROJECT" down --volumes --remove-orphans` may remove only the project whose creation flag and validated names belong to this process.
- [ ] Document the internal URL, environment preparation, one-time secret generation, deliberate rotation/cursor invalidation, invocation-only revision-maintenance acknowledgements, external-writer shutdown, the exact three stateless containers removed/recreated during maintenance, bootstrap/activation, deployment, health, smoke, performance, and explicit trading-profile commands in `Deploy/README.md`. Add MinerMCP to root project/service lists and remove only the completed MCP roadmap item.
- [ ] Rerun the isolated acceptance runner after documentation changes. Commit with `git add Deploy/test/compose.acceptance.yaml Deploy/test/run_mcp_acceptance.sh Deploy/test/smoke_mcp.sh Deploy/test/performance_mcp.sh MinerMCP/test/performance_acceptance.py Deploy/README.md README.md && git commit -m 'test: add MinerMCP deployment acceptance coverage'`.

---

## Final Verification Gate

- [ ] Run the exact pure suites below. Expected result is zero failures and zero unexpected skips; record each runner's discovered test count.

  ```bash
  uv lock --check
  uv run python -m unittest -v Detonator.test.test_db
  uv run python -m unittest -v \
      DataMiner.test.market_data.test_contracts \
      DataMiner.test.market_data.test_membership \
      DataMiner.test.market_data.test_source \
      DataMiner.test.market_data.test_resample \
      DataMiner.test.market_data.test_indicators \
      DataMiner.test.market_data.test_cache_policy \
      DataMiner.test.market_data.test_writer_migration
  uv run --package miner-mcp python -m unittest discover \
      -s MinerMCP/test -p 'test_*.py' -v
  ```

- [ ] Start the exact disposable Mongo container, run the exact integration modules, and stop that container through a trap. Every fixture database must retain the `miner_market_data_test_` prefix check.

  ```bash
  set -euo pipefail
  MONGO_TEST_CONTAINER="miner-dataminer-mongo-test-$$"
  MONGO_TEST_STARTED=0
  cleanup_dataminer_mongo() {
      if [[ "$MONGO_TEST_STARTED" == "1" ]]; then
          docker stop "$MONGO_TEST_CONTAINER" >/dev/null 2>&1 || true
      fi
  }
  trap cleanup_dataminer_mongo EXIT

  docker run --rm -d --name "$MONGO_TEST_CONTAINER" \
      -p 127.0.0.1:27028:27017 \
      mongo:8.0.5 --wiredTigerCacheSizeGB 0.25
  MONGO_TEST_STARTED=1

  MONGO_TEST_READY=0
  for MONGO_TEST_ATTEMPT in $(seq 1 30); do
      if docker exec "$MONGO_TEST_CONTAINER" mongosh --quiet --eval \
          'quit(db.adminCommand({ping: 1}).ok ? 0 : 1)'; then
          MONGO_TEST_READY=1
          break
      fi
      sleep 1
  done
  [[ "$MONGO_TEST_READY" == "1" ]]

  DATAMINER_TEST_MONGO_URI=mongodb://127.0.0.1:27028 \
  uv run python -m unittest -v \
      DataMiner.test.market_data.test_source_integration \
      DataMiner.test.market_data.test_revisions_integration \
      DataMiner.test.market_data.test_source_writer_integration \
      DataMiner.test.market_data.test_cache_integration \
      DataMiner.test.market_data.test_operations_integration \
      DataMiner.test.market_data.test_migration_integration
  docker stop "$MONGO_TEST_CONTAINER"
  MONGO_TEST_STARTED=0
  trap - EXIT
  ```

- [ ] Run syntax and deployment contract checks with exact inputs:

  ```bash
  bash -n Deploy/deploy.sh Deploy/deploy_env.sh \
      Deploy/test/test_deploy_env.sh Deploy/test/test_profiles.sh \
      Deploy/test/run_mcp_acceptance.sh \
      Deploy/test/smoke_mcp.sh Deploy/test/performance_mcp.sh \
      MinerMCP/test/run.sh
  bash Deploy/test/test_deploy_env.sh
  RUNTIME_ENV=TEST MONGO_DB=mongogo-test \
  MCP_CURSOR_HMAC_SECRET=AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA \
  MINER_ROOT=/tmp/miner-compose-config \
  uv run python -m unittest -v \
      Deploy.test.test_mcp_image Deploy.test.test_compose
  bash Deploy/test/test_profiles.sh
  ```

- [ ] Run `bash Deploy/test/run_mcp_acceptance.sh`. Capture architecture, native/emulated state, cold/warm latencies, row/cell/byte counts, sampled peak RSS, and the barrier-synchronized two-build/one-busy result; confirm the cleanup trap leaves no acceptance container or volume.
- [ ] Run `rg -n 'TO[D]O|TB[D]|FIXM[E]|\.{3}' MinerMCP DataMiner/dataminer/market_data Deploy/mcp Deploy/test docs/superpowers/plans/2026-08-08-market-data-mcp-server.md` and resolve every hit introduced by this feature. Recompute all four schema hashes and compare them with Task 13.
- [ ] Inspect `git status --short`, `git diff --check`, and the commit series. Use `superpowers:requesting-code-review` for an internal review without posting externally, address only verified findings, rerun affected tests, and leave the branch unpushed pending user confirmation.

## Execution Handoff

The full implementation is expected to take roughly 6–8 focused engineering days, plus the one-time bootstrap duration over the existing 17-million-row daily collection. Execute tasks strictly in order because each phase consumes the contracts and safety barriers established by the prior phase.
