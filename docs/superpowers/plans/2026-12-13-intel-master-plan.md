# Market Intel Tool — Master Plan (work breakdown, dependencies, parallel waves)

> **For agentic workers:** this is the program-level plan. Each work package (WP) below gets its own detailed TDD plan
> (superpowers:writing-plans) right before its wave starts, written against the then-frozen contracts. Execute WPs with
> superpowers:subagent-driven-development (parallel lanes, one worktree each) and integrate on branch `intel`.

**Goal:** Build the personal market-intel tool of the v2 design: collect X/YouTube/news/GDELT, enrich locally, cluster into
stories and themes, score theme lifecycle ("about to rise" / "about to fade") with price confirmation, log and grade every
call, deliver by email/Discord/MCP/API, verified by an offline end-to-end replay and a 24 h production smoke.

**Spec:** `docs/superpowers/specs/2026-12-13-market-intel-v2-design.md` (v2; supersedes §2/§7 of the 2026-12-12 spec).
**Supersedes:** `docs/superpowers/plans/2026-12-13-intel-collection.md` — its Tasks 1–6 become WP0.1/WP1.1–1.3/WP0.3 below
(their tests and values carry over unchanged unless a WP plan says otherwise).

## Global Constraints

- No paid data services. LLM: Claude by default (user, 2026-12-13: already paid) through the official `anthropic` SDK (pinned), Gemini an optional adapter. Model per purpose in config (spec §4.4, user chose plan B: annotation `claude-haiku-5-5` via Batches, judgment purposes `claude-opus-5-5`). Annotation through the Message Batches API; system prompts cached; structured output via `messages.parse()` + pydantic; sync calls send `fallbacks: "default"` (beta `server-side-fallback-2026-07-01`); check `stop_reason` (`refusal`, `max_tokens`) before reading content. `intel_llm_usage` ledger records tokens and USD per call; per-purpose daily USD caps; over cap or 429/529 → back off, local stages continue.
- Scope: US stocks only (user, 2026-12-13). Ticker universe = `ticker` collection; benchmark SPY.
- Never read `Deploy/.env`, `~/.config/databento/key` or any secret; never log cookies, keys or email addresses. Codex/subagent prompts must say: "Never read ~/.config/databento/key, Deploy/.env or any secrets. Do not call any paid Databento API."
- Mongo is the source of truth; Qdrant is a rebuildable index. Every write idempotent (unique keys, upserts). All datetimes naive UTC; schedules in ET (Celery timezone `America/Toronto`).
- Layers talk only through Mongo documents shaped by `intel/contracts.py`, written only through `intel.store` (`upsert`, `insert_new`, `save_items`, `set_fields`, `increment`, `add_to_set`); no raw collection writes. The clock is read only through `intel.contracts.utcnow()`. Only the integrator (main session) changes contracts; a WP that needs a change stops and asks.
- External services only behind adapters (`ingest/*`, `llm/*`, `store/vectors.py`); no config literals in code (thresholds, weights, caps in `intel/config/defaults.py`, overridable from the `intel_setting` document).
- Tests: no network, no production Mongo (27017) / Redis / Qdrant. Test Mongo `mongodb://127.0.0.1:27028` (`miner-mcp-test-mongo`), test Qdrant `http://127.0.0.1:6343` (`miner-intel-test-qdrant`, started by the integrator). LLM in tests = recorded responses (`FakeLLM` replaying fixture JSON). Run: `cd Intel/test && PYTHON=/Users/yuz/bin/conda/envs/miner/bin/python ./run.sh <module>`.
- Intel data never enters the public repo or the GitHub Pages export. No list IDs, accounts or channel lists in code or fixtures committed (fixtures are synthetic or anonymized).
- Production deploys and production writes need the user's explicit approval. `miner-intel`/`miner-qdrant` alone may deploy any time (`docker compose up -d --build intel qdrant`); a full `deploy.sh` obeys the 17:00 ET → chain-end rule, `celery inspect active` first, `docker builder prune -af` and disk check after.
- Containers: `miner-intel` native arm64 from `python:3.12-slim` (not the amd64 miner-base), mem 3.5 GB (measured 2026-12-14 on a full synthetic day: container anonymous memory peaks ~2.7 GB at model load, ~2.6 GB steady; one model per container, CLIs that load it run as one-off containers); `miner-qdrant` `qdrant/qdrant` pinned tag, mem 1 GB, 127.0.0.1 only.
- Each WP: detailed plan → TDD → per-WP review (fresh reviewer) → merge into `intel`. Each release: whole-branch review → e2e → user approval → deploy.

## Review Focus (program level)

1. Contract drift between layers (a producer adds/renames a field a consumer reads) → caught by contract tests in WP0.1 and the e2e replay.
2. Duplicate side effects on re-run (two breaking alerts for one story, two calls for one theme-day) → every emitter keyed in `intel_alert`/`intel_call`; e2e runs the pipeline twice and asserts no new side effects.
3. Quota exhaustion mid-day → local stages continue, annotation queues, nothing crashes; tested with a `FakeLLM` that returns 429 after N calls.
4. Theme churn (same narrative split into several themes, or IDs changing) → assignment before discovery, LLM merge step, theme IDs never reused or rewritten; e2e checks the planted rising theme is one theme across both days.
5. Look-ahead in scoring/evaluation (using bars or items after the call time) → scoring functions take an explicit `as_of`, evaluation reads only bars strictly after the call date; unit tests pin it.

---

## Work packages

Legend: **Dep** = must be merged first. **Lane** = can run in parallel with others in the same wave. Size S ≤ ½ day, M ≈ 1 day, L ≈ 2 days of agent work.

### M0 Foundation

| WP | Deliverable | Dep | Size |
|---|---|---|---|
| WP0.1 Contracts & store | `Intel/` package; `contracts.py` (pydantic: `ItemIn`, `Annotation`, `Story`, `Theme`, `BasketMember`, `ThemeMetric`, `Call`, `Alert`, `RoundResult`); mongoengine models for all §5.1 collections with unique indexes; `store/` idempotent upsert helpers; `config/` (defaults + `intel_setting` overrides); test harness `_intel_testdb.py` (Mongo) and `_intel_testqdrant.py`; contract round-trip tests; Celery queues `intel_ingest`, `intel_process` + routes | — | M |
| WP0.2 LLM layer | `llm/base.py` `LLMClient` protocol (`annotate_batch(items, schema) -> list[...]`, `generate(prompt, schema)`, `summarize(text, schema)`); `llm/claude.py` on `anthropic` (pinned): `messages.parse()` structured output, Message Batches for `annotate_batch` (submit → poll → results keyed by `custom_id`), prompt caching on the system prompt, refusal fallback; `llm/gemini.py` optional adapter (not built until asked); `llm/fake.py` recorded replay + record mode; `llm/quota.py` ledger (tokens, USD from a price table in config) with per-purpose daily USD caps and 429/529 back-off | WP0.1 | M |
| WP0.3 Runtime & health | `Deploy/intel/` arm64 Dockerfile + entry (two workers + beat), `miner-qdrant` service, compose + `deploy.sh` wiring, `Detonator.send_plain_email`, `health.py` (per-stage `intel_state`, alert once per outage + recovery, thresholds from config), tasks as a package `intel/tasks/ingest.py` (collectors → queue `intel_ingest`) and `intel/tasks/process.py` (everything else → `intel_process`) with the §3.3 schedule table; `worker_ready` handler runs `ensure_indexes(intel_db())`; tests: every ET weekday hour has exactly one X schedule, and every registered `intel.*` task routes to an `intel_*` queue | WP0.1 | M |

### M1 Ingest (one adapter per lane)

| WP | Deliverable | Dep | Size |
|---|---|---|---|
| WP1.1 X | `ingest/x.py` (twscrape 0.21.1, cookie accounts from env, `raise_when_no_account`, int cursor, empty-timeline = failure, jitter) — P1 plan Task 3 | WP0.1 | M |
| WP1.2 RSS + sources CLI | `ingest/news.py` + `sources.py` CLI with `DEFAULT_RSS` (9 feeds verified 2026-12-13) — P1 plan Tasks 2, 4 | WP0.1 | M |
| WP1.3 YouTube | `ingest/youtube.py` channel RSS + youtube-transcript-api 1.2.6, yt-dlp fallback for auto-subs, pending → transcribed / no_transcript (24 h) — P1 plan Task 5 + fallback | WP0.1 | M |
| WP1.4 GDELT | `ingest/gdelt.py` DOC 2.0 `TimelineVolRaw` client: query → daily/hourly volume series, 1 request / 6 s limiter, disk/Mongo cache, `timespan` up to 1 y; used for a daily D−1 breadth feature (~06:00 UTC, gated: valid only if that day's `norm` ≥ 0.5 × 90-day median, else null) and replay (one-off) — user decision 2026-12-13 | WP0.1 | S |

### M2 Enrichment

| WP | Deliverable | Dep | Size |
|---|---|---|---|
| WP2.1 Embeddings | (a) spike: fastembed candidates bge-m3 / multilingual-e5-large / Qwen3-Embedding-0.6B-Q on native arm64 — 50 zh/en paraphrase pairs + 50 non-pairs (synthetic, committed), report separation (AUC), ms/item, RSS memory → pick; (b) `process/embed.py` batch embedder + `store/vectors.py` Qdrant adapter (`intel_items`, `intel_themes`, payload filters) + `rebuild_vectors` CLI | WP0.1 | M |
| WP2.2 Ticker linker | `process/tickers.py`: cashtag regex, Aho-Corasick company-name dictionary built from `ticker` (3,497 names; suffix stripping; ambiguous common-word names excluded by a stoplist), validation against the universe; dictionary snapshot rebuilt daily | WP0.1 | M |
| WP2.3 LLM annotator | `process/annotate.py`: batches of 100 un-annotated items → `Annotation` (event type, stance, fact/opinion, breaking-likelihood, extra tickers incl. Chinese names, zh summary); validates tickers via WP2.2; queue survives quota exhaustion | WP0.2, WP2.2 interface | M |

### M3 Stories & breaking

| WP | Deliverable | Dep | Size |
|---|---|---|---|
| WP3.1 Story clustering | `process/stories.py`: new item → nearest story in 48 h (Qdrant, threshold from config) → join or create; story stats (items, distinct authors, source types, first seen) | WP2.1 | M |
| WP3.2 Breaking | `process/breaking.py`: rule (≥3 authors / 15 min or flash source) → LLM confirm (new? market-relevant?) → `intel_alert` (once per story, updates appended) → email + Discord hooks via delivery interface | WP3.1, WP2.3 | M |

### M4 Themes

| WP | Deliverable | Dep | Size |
|---|---|---|---|
| WP4.1 Assignment | `themes/assign.py`: story → theme by centroid similarity (Qdrant `intel_themes`), primary + secondary, centroid EWMA update | WP3.1 | M |
| WP4.2 Discovery & naming | `themes/discover.py`: 7-day window of unassigned stories → sklearn HDBSCAN → c-TF-IDF keywords + representative items → LLM: name (zh/en), description, market relevance, duplicate-of-existing → create or merge | WP4.1, WP0.2 | L |
| WP4.3 Maintenance | `themes/maintain.py`: dormancy after 72 h without mentions, reactivation, merges (ID never reused; merged theme points to survivor), basket membership from co-mentioned tickers | WP4.1 | S |

### M5 Scoring

| WP | Deliverable | Dep | Size |
|---|---|---|---|
| WP5.1 Attention metrics | `scoring/attention.py` (pure functions, explicit `as_of`): weighted mentions, distinct authors, EWMA short/long, acceleration, 30-day z-score, diffusion by source type, news share = theme share of our own RSS items (primary), GDELT daily breadth as a secondary nullable feature, sentiment balance & extremeness → `intel_theme_metric` hourly/daily | WP4.1, WP1.4 | M |
| WP5.2 Basket & price confirmation | `scoring/price.py`: basket weights (mention share, capped), equal-weight and weighted basket returns from `ticker_daily_info` (read-only), RS vs SPY 5/20 d and its change, % above 20/50-day MA, volume expansion; no bar after `as_of` | WP0.1 | M |
| WP5.3 Lifecycle & scores | `scoring/lifecycle.py`: stage rules (nascent/emerging/mainstream/crowded/fading/dormant), rise and fade scores = weighted sums with per-term contributions (weights in config) | WP5.1, WP5.2 | M |
| WP5.4 Calls | `scoring/calls.py`: after-close job writes `intel_call` for scores over threshold or stage changes (one per theme/day/direction), with basket snapshot | WP5.3 | S |

### M6 Evaluation

| WP | Deliverable | Dep | Size |
|---|---|---|---|
| WP6.1 Forward grading | `evaluate/forward.py`: for each call, 5 and 20 trading-day basket excess return vs SPY using bars strictly after the call date; hit-rate aggregates by stage/direction/source | WP5.4 | S |
| WP6.2 GDELT replay | `evaluate/replay.py` + report: ~30 curated past themes (query + basket, curated by the integrator, reviewed by the user), daily replay over 2024-01 → mid-Sep 2026 (daily share); Sep–Dec 2026 reported separately as a GDELT coverage break, excluded from fitting through WP5.1–5.3 functions with GDELT as the only attention input; outputs hit rates and suggested thresholds → `docs/superpowers/reports/2026-12-intel-replay.md` | WP1.4, WP5.3 | M |

### M7 Delivery (contract-first: may start with fixtures right after WP0.1, finish after M5)

| WP | Deliverable | Dep | Size |
|---|---|---|---|
| WP7.1 Email briefs & alerts | `deliver/email.py`: zh HTML for breaking alert, pre-market brief (08:30 ET), close report (17:30 ET) incl. rise/fade lists with reasons; `INTEL_MAIL_RECEIVERS` only | WP0.1 (fixtures) → M5 | M |
| WP7.2 Discord bot | `deliver/discord_bot.py` (discord.py): channels `#突发 #简报 #youtube #主题 #预警`, slash commands `/brief /themes /theme /ticker /search /calls /source`; runs as a process in `miner-intel` | WP0.1 → M5 | M |
| WP7.3 API | `MinerService/minerservice/api/v1/intel.py`: items stream (+WebSocket), stories, themes, theme detail with metrics, ticker view, calls, search (Qdrant) — read-only | WP0.1 → M5 | M |
| WP7.4 MCP tools | MinerMCP read-only tools: `intel_search`, `intel_themes`, `intel_theme`, `intel_ticker`, `intel_calls`; source management tools (write `intel_source` only) | WP0.1 → M5 | S |

### M8 End-to-end

| WP | Deliverable | Dep | Size |
|---|---|---|---|
| WP8.1 Corpus | synthetic/anonymized 2-day corpus: ~600 tweets, 40 news items, 3 videos with transcripts; contains one planted breaking event (5 authors in 10 min + a flash source), one slowly rising theme (day 1 niche → day 2 mainstream, basket of 5 tickers with synthetic bars showing RS turning up), one fading theme; recorded LLM responses | WP1.x formats, WP0.2 | M |
| WP8.2 Offline e2e | `Intel/test/test_e2e_replay.py`: runs every stage in order on the corpus against test Mongo + test Qdrant, twice; asserts the acceptance list below | all M1–M7 | M |
| WP8.3 Rollout | per-release production deploy (approved), seeding sources, 24 h smoke checklist, report | release scope | S |

---

## Dependency graph and waves

```
WP0.1 ─┬─ WP0.2 ─────────────┬─ WP2.3 ─┐
       ├─ WP0.3              │         │
       ├─ WP1.1  WP1.2  WP1.3│ WP1.4 ──┼──────────────┬───────────────┐
       ├─ WP2.1 ─ WP3.1 ─┬─ WP3.2 ◄────┘              │               │
       ├─ WP2.2 ─────────┼──────────────► (WP2.3)     │               │
       │                 └─ WP4.1 ─┬─ WP4.2           │               │
       │                           ├─ WP4.3           │               │
       │                           └─ WP5.1 ◄─────────┘               │
       ├─ WP5.2 ─────────────────────────┬─ WP5.3 ─ WP5.4 ─ WP6.1     │
       │                                 └──────── WP6.2 ◄─────────────┘
       └─ WP7.1–7.4 (fixtures first, finish after WP5.4) ─ WP8.1 ─ WP8.2 ─ WP8.3
```

Critical path: WP0.1 → WP2.1 → WP3.1 → WP4.1 → WP4.2 → WP5.1 → WP5.3 → WP5.4 → WP8.2.

| Wave | Runs in parallel | Integrator (main session) | Exit gate |
|---|---|---|---|
| 0 | — | WP0.1 (contracts are the shared foundation; done by the integrator, not a lane) | contracts + models + harness merged |
| 1 | WP0.2, WP0.3, WP1.1, WP1.2, WP1.3, WP1.4, WP2.1, WP2.2, WP5.2 (9 lanes) | start test Qdrant; review/merge lanes as they finish | all merged, suite green |
| 2 | WP2.3, WP3.1, WP7.3 + WP7.4 skeletons, WP8.1 corpus | — | merged |
| 3 | WP3.2, WP4.1 → (WP4.2 ∥ WP4.3), WP7.1 + WP7.2 skeletons | **Release R1** (collect + enrich + stories + breaking alerts by email) after whole-branch review + partial e2e | user approves R1 deploy |
| 4 | WP5.1, WP6.2 harness (on WP5.2 + stub scoring) | WP5.3 | merged |
| 5 | WP5.4 → WP6.1, WP7.1–7.4 finished against real data shapes | — | merged |
| 6 | — | WP8.2 offline e2e, whole-branch review, fixes; WP6.2 replay run + report | **Release R2** (themes, scores, calls, all delivery) — user approves deploy; 24 h smoke (WP8.3) |

Priorities if time or quota is short: R1 (breaking + collection) > themes radar (M4 + WP5.1) > rise/fade scores (WP5.3–5.4) > replay report (WP6.2) > Discord/MCP polish.

## Parallel execution rules

- One lane = one subagent in its own git worktree branched from `intel`; it receives the WP's detailed plan, the v2 design, this file's Global Constraints, and the frozen `contracts.py`.
- A lane never edits `contracts.py`, models, `config/defaults.py` keys it does not own, or another lane's files. Shared files (`tasks.py` schedule table, `pyproject.toml` deps, compose) are edited only by the integrator when merging.
- Each lane finishes with: its tests green, its own review by a fresh reviewer, a ledger of rulings. The integrator merges lanes one at a time, running the whole Intel suite after each merge.

## Acceptance (WP8.2 offline e2e; each line is an assertion)

1. All corpus items stored once; second run stores 0 new; X cursor and YouTube states advanced correctly.
2. Every item embedded in `intel_items`; tickers linked (cashtags and company names) match the corpus key.
3. Planted breaking event → exactly one story flagged breaking, exactly one `intel_alert`, one email payload, one Discord payload; on re-run none new.
4. Planted rising theme → one theme (stable ID across days) with a zh/en name; stage moves nascent → emerging; appears top of the rise list with reasons including attention acceleration and RS turning up; one `intel_call` (rise).
5. Planted fading theme → stage crowded/fading, appears on the fade list, one `intel_call` (fade).
6. Calls graded after synthetic bars advance 5 days; grading uses only bars after the call date.
7. Pre-market brief and close report render (zh) with those sections; sent only to `INTEL_MAIL_RECEIVERS` (fake SMTP).
8. API `/api/v1/intel/themes`, `/themes/{id}`, `/ticker/{sym}`, `/calls`, `/search?q=` return the planted objects; MCP tools return the same.
9. `FakeLLM` switched to 429 (or a `refusal`) halfway → pipeline completes local stages, annotation backlog recorded, no crash; resumes on next run.
10. Health: stopping the X fake for 31 min of simulated time → one alert; restoring → one recovery.

## User inputs needed (and when)

| Input | Needed by | Default if not given |
|---|---|---|
| `ANTHROPIC_API_KEY` (Claude Console key) in `.env` | R1 deploy | LLM stages idle without a key |
| X burner cookies in `.env` (`INTEL_X_ACCOUNTS`), public list ID(s) | R1 deploy | X collector disabled, others run |
| `INTEL_MAIL_RECEIVERS` in `.env` | R1 deploy | alerts logged only |
| Discord application token + private server/channel IDs in `.env` | R2 deploy | Discord disabled |
| Review the ~30 replay themes list | Wave 4 | integrator's list |
| Reddit as a source (crowding signal) | after R2 | not included |
