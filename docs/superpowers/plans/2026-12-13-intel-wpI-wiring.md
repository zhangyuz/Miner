# Intel WP-I — integration wiring (Wave 2)

**Goal:** everything Wave 1 built runs inside `miner-intel` once deployed: collectors, enrichment
(ticker linking + embedding), health, the container's env and persistent paths. Deployment itself is
not part of this WP.

**Architecture:** Celery tasks stay thin (`intel/tasks/*` → `run_stage`). Lane functions are imported
lazily inside the `run_*` hooks so beat and the ingest worker never import fastembed/onnxruntime.
Per-process heavy objects (embedder, Qdrant store, ticker linker) live in `intel/tasks/_resources.py`,
created lazily on first use in the worker child and re-created when the process id changes (fork).
Container paths come from env, applied once to the settings in `run_stage` (`intel/tasks/_env.py`).

**Tech stack:** Celery 5.7 (prefork), fastembed 0.9.1, qdrant-client 1.20.1, pydantic 2.

**Spec:** `docs/superpowers/specs/2026-12-13-market-intel-v2-design.md` §3.2/§3.3, Wave 2 addendum
(GDELT daily ~06:00 UTC, D−1 breadth).

## Global constraints
Master plan Global Constraints; lane rules + Wave 2 addendum. No production access; tests on test
Mongo 27028 / Qdrant 6343 only; no new dependencies; Python 3.12-compatible code.

## Decisions
1. **Lazy lane imports** in `run_x_round`/`run_news_round`/`run_youtube_round`: twscrape, feedparser
   and youtube clients are imported only by the ingest worker child that runs them.
2. **GDELT daily at `runtime.gdelt_time_utc` = 06:00 UTC, every day** (`UtcCrontab`: a crontab whose
   timezone is UTC, the Celery app being America/Toronto; no DST drift). `runtime.gdelt_minutes`
   removed (nothing stored overrides it: never deployed). Round stays `NotWired('WP5.1 GDELT daily
   breadth')` until themes exist.
3. **Enrichment = ordered stage list** `ENRICH_STAGES` in `intel/tasks/process.py`: `tickers`
   (`link_items` with the process linker) then `embed` (`embed_pending`). Every stage runs even when an
   earlier one failed (embedding does not need tickers; clustering only reads embedded items); the
   round is ok only if all stages are; errors are prefixed with the stage name, `saved` is the sum.
   Hook points (one line each at merge): WP3.1 appends `('stories', run_story_stage)` to
   `ENRICH_STAGES`; WP2.3 replaces the bodies of `count_annotation_backlog` and `run_annotate_round`.
4. **Per-process resources** (`_resources.py`): one `FastEmbedder` keyed by `EmbedCfg`, one
   `VectorStore` keyed by (url, dim, timeout) with `ensure_collections()` once (retried next round if
   it raised), one `Linker` rebuilt after `runtime.linker_max_age_hours` (24) or when `TickerCfg`
   changes. Each cache remembers `os.getpid()`; a different pid discards it (an object made before a
   fork is never used by the child). Nothing is created at import or in `worker_ready`.
5. **Enrich backstop schedule** `cadence.enrich_minutes` = 15: enrich is chained after ingest rounds
   that saved items, but a failed embed batch, a quiet night or a dropped chain message would leave
   the backlog and make the `enrich` health threshold meaningless. Lease keeps it from overlapping.
6. **Env paths** (`with_env_paths`): `INTEL_EMBED_CACHE_DIR` → `embed.cache_dir`,
   `INTEL_GDELT_CACHE_DIR` → `gdelt_client.cache_dir`, `INTEL_X_POOL_DB` → `x.pool_db` (x.py also
   reads it). Blank/unset = config value. Applied in `run_stage`, so other lanes' sections are not
   edited and tests (no env) keep temp dirs.
7. **Health:** `stale_minutes` gains `enrich` = 60 (4 backstop intervals). Skipped notes
   (`RoundResult.skipped`) do not affect ok; each distinct note per stage is announced once through
   the health alert claim (`alert_id health:<stage>:skip:<note>`, ref `<stage>:skipped`) — email when
   receivers exist, else log; config `health.notify_skipped` (default on). A disabled X (no burner
   accounts) therefore records ok every round (no stale alert) and is announced once.
8. **Migrations:** `x.py` DISABLED and page-overflow notes → `result.skip()`; `news.py` sets
   `date_estimated=True` when the entry has no date or a future date (both store fetch time).
9. **Compose:** env names only; `INTEL_X_POOL_DB=/home/miner/intel/x_accounts.db`,
   `INTEL_GDELT_CACHE_DIR=/home/miner/intel/gdelt` (intel-data volume),
   `INTEL_EMBED_CACHE_DIR=/home/miner/models/fastembed` (intel-models volume), `TWS_TELEMETRY=0`,
   `INTEL_QDRANT_URL` (already set).

## Review focus
1. A model or Qdrant client created in the prefork parent and shared by children (fork safety).
2. Beat/ingest worker importing fastembed (memory) or the embed task landing on `intel_ingest`.
3. Disabled X / never-run stages causing an alert every 10 minutes.
4. GDELT time drifting an hour with DST, or running on weekdays only.
5. Container paths not on a volume (model re-downloaded on each deploy; X pool lost).

## Tasks
### T1 Migrations (x.py, news.py)
- `test_ingest_x.test_disabled_without_accounts`: `(ok, saved, errors, skipped) == (True, 0, [], [DISABLED])`.
- `test_page_limit_overflow_is_a_note_not_a_failure`: `errors == []`, `skipped == [note]`.
- `test_news.test_dates_offset_undated_and_future`: undated and future items `date_estimated` True,
  dated item False.

### T2 Config (Cadence.enrich_minutes, Runtime.gdelt_time_utc/linker_max_age_hours, StaleMinutes.enrich, Health.notify_skipped)
- `test_runtime_config.test_defaults` updated; `gdelt_minutes` override rejected.

### T3 Schedules
- `test_tasks`: `intel-gdelt` is `UtcCrontab` hour {6} minute {0}, all 7 days, tz UTC, due at
  06:00 UTC in both winter and summer; `intel-enrich` every 15 min → `process.enrich`.

### T4 Env paths (`intel/tasks/_env.py`)
- `with_env_paths(settings, environ)`: overrides the three paths; blank ignored; unset = same object.
- `run_stage` passes env-resolved settings to the round.

### T5 Per-process resources (`intel/tasks/_resources.py`)
`embedder(cfg)`, `vector_store(cfg)`, `linker(db, settings, now)`, `reset()`.
- same object on second call; new one after pid change; new embedder when cfg changes;
  `ensure_collections` called once, retried after a failure; linker rebuilt after max age.

### T6 Enrichment round
`run_enrich_round(db, settings)` over `ENRICH_STAGES`.
- order tickers→embed; stage exception → round failed, later stages still run; skipped merged.
- integration (test Mongo + test Qdrant + FakeEmbedder): items linked and embedded, points in Qdrant.

### T7 Ingest wiring
- `run_x_round`/`run_news_round`/`run_youtube_round` call the lane functions (patched);
  `run_gdelt_round` raises `NotWired`.

### T8 Health skip notes
- `note_skipped` announces a note once (second round sends nothing), separately per stage;
  `run_stage` with a skipped note records ok and calls it; failure to announce never fails the stage.

### T9 Compose/Docker + image check
- env names, volumes; local image build `miner-intel:wave2-test`, offline model load and 32×500-char
  Chinese embed with `--memory 2500m`; peak RSS reported.

## Added during implementation
10. **Linker below `tickers.min_universe` is not cached** (ticker collection empty or refilling):
    used once, rebuilt next round, instead of failing linking for 24 h.
11. **Memory (measured in the arm64 image, offline, `--memory 2500m`):** the embedding process
    peaks at ~1.97-2.07 GB during model load and holds 1.62-1.67 GB after 32 × 500-char Chinese
    texts (1.77 GB with onnxruntime's CPU arena on; vectors identical). `runtime.embed_mem_arena`
    = False; compose `mem_limit` 2560m → 3072m (beat + worker parents + ingest children ~0.13 GB
    each left almost no headroom at model load).
