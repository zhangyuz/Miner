# Intel scoring Epic (WP5.1, WP5.3, WP5.4, WP6.1, WP7.1 lists) — plan

**Goal:** hourly theme attention metrics, an after-close daily row per theme (attention + price confirmation
+ lifecycle stage + rise/fade scores with reasons), rise/fade calls graded 5/20 sessions later, and the brief /
close report lists filled from Mongo. No LLM, no new cost.

**Architecture:** pure functions with an explicit `as_of` in `intel/scoring/` (`attention.py`, `lifecycle.py`,
`scores.py`, `calls.py`) and `intel/evaluate/forward.py`; thin loaders read Mongo through `intel.store`
(`find`/`get`) and write through `upsert`/`insert_new`/`set_fields`. Round entry points:
`attention.run_theme_metrics_round`, `daily.run_after_close_round`, `forward.run_grade_calls_round`
(wired in `tasks/process.py`), `gdelt_breadth.run_gdelt_breadth_round` (for the integrator to wire into
`tasks/ingest.run_gdelt_round`, a file this batch does not own). Price confirmation and forward excess come
from WP5.2 `scoring/price.py` unchanged.

**Tech stack:** Python 3.12-compatible, pydantic 2, pymongo; tests on test Mongo 27028 (`IntelDbTestCase`).

**Spec:** v2 design §2.3 (indicator table), §3.3 (cadence), §6 (calibration), §9; master plan WP5.1/5.3/5.4/
6.1/7.1 and Acceptance 4–7.

## Global constraints (this batch)

Contracts and `store/*` frozen. Config: new sections at the end of `config/defaults.py` (`AttentionCfg`,
`LifecycleCfg`, `ScoreCfg`, `CallCfg`), fields `attention`, `lifecycle`, `scores`, `calls` last in
`IntelSettings`; every threshold/weight there, docstrings say uncalibrated. Clock only via `utcnow()`;
datetimes naive UTC. No `#` comments.

## Decisions (rulings)

1. **Hourly row = window `[ts, ts+1h)`, `as_of = ts+1h`.** Items count by `published_at < as_of`.
   Annotation stance and story→theme assignment are processing results of those items, not later
   information, so they are read as stored now; the newest `attention.refresh_hours` rows are recomputed
   every round so late annotations/assignments land. A planted item published at or after `as_of` changes
   nothing (test).
2. **Theme membership.** An item counts for theme T when its live story's primary theme (weight 1) or a
   secondary theme (weight `secondary_weight`) is T or a theme merged into T (followed through
   `merged_into`). Merged themes get no rows. Dormant themes get no hourly rows (their missing rows read as
   zero mentions) and one daily row with stage `dormant` on the day they turn dormant.
3. **Weighted mentions.** One count per author per hour: the author-hour's weight is the largest
   `source weight × theme weight` among its items. Author identity = lower-cased `author`, or the
   `source_key` when the author is blank (news feeds without bylines). Daily `mentions_w` = sum of its 24
   author-hours.
4. **Diffusion.** Voice tiers: X niche (< `big_account_followers`), X big, news (RSS/GDELT items), YouTube.
   `source_kinds` = tiers present (0..4); `diffusion` = share of `mentions_w` from the three mainstream tiers
   (None for an empty window).
5. **Sentiment.** Each author-hour with annotated items votes its stance fractions with its weight:
   `sentiment` = bull / (bull + bear); `disagreement` = 2·min(bull, bear)/(bull + bear);
   `sentiment_extreme` = (bull − bear)/(bull + bear + neutral) (one-sided bullish → 1). None below
   `min_directional_weight`.
6. **Trend from stored hourly rows.** `attn_ratio` = EWMA(short half-life)/EWMA(long half-life) of the
   hourly `mentions_w` series (hours without a row after the theme's first hour = 0; EWMA starts at 0 at the
   series start, `baseline_days + 1` days back); None while the long EWMA is below `min_long_ewma`.
   `attn_accel` = ratio now − ratio `accel_lag_hours` earlier. `attn_z30` = (last 24 h sum − mean of the
   preceding `baseline_days` 24 h sums) / max(pstdev, `z_std_floor`), None with fewer than
   `min_baseline_days` blocks ending after the theme's first hour. Missing hourly rows are backfilled up to
   `backfill_hours` back (outage, newly discovered theme); older gaps read as zero (cold-start caveat).
7. **New authors** = window authors with no item for the theme in the `new_author_days` before the window
   start. The 30-day sightings come from one read-only `$group` aggregate on `intel_item` (identity → latest
   `published_at`): `store.find` would load whole items for 30 days per theme per hour. Same pattern as
   `annotate.annotation_backlog`'s raw `count_documents`; RSS denominators of `news_share` are a
   `count_documents` too.
8. **GDELT** (`gdelt_volume`) = share (matching / monitored articles) of the UTC day before `as_of`'s UTC
   date, from the `intel_state` row `gdelt_breadth` (written by `run_gdelt_breadth_round` once a day, keeps
   `gdelt_keep_days`). The day is valid only when its `norm` ≥ `gdelt_min_norm_ratio` × median norm of the
   preceding `gdelt_baseline_days` (at least `gdelt_min_baseline_days` of them); otherwise, or when
   missing, None — never 0 as a stand-in. GDELT is stored, not scored (uncalibrated, coverage break).
9. **Daily row** (`period=day`, `ts` = trade date 00:00, the contract's convention): `as_of` = the trade date
   at `cadence.after_close_time` ET, floored to the hour, in UTC. Attention fields over `[as_of − 24 h,
   as_of)`, trend fields from the hourly series at `as_of` (missing hourly rows computed first), price fields
   from `price_confirmation(basket, trade_date)`. Trading day = the benchmark has a bar dated the trade date;
   otherwise, or before `as_of`, the round is a no-op with a fixed skip note.
10. **Stage rules** (first match wins; None inputs never match): dormant (status) → fading (recent daily peak
    ≥ `fading_min_peak_mentions` and (ratio ≤ `fading_max_ratio` or today/peak ≤ `fading_max_peak_share`)) →
    crowded (age ≥ `crowded_min_age_days`, mainstream breadth, `sentiment_extreme` ≥ `crowded_min_extreme`)
    → emerging (ratio ≥ `emerging_min_ratio`, authors ≥ `emerging_min_authors`, diffusion ≥
    `emerging_min_diffusion`) → mainstream (diffusion ≥ `mainstream_min_diffusion`, authors ≥
    `mainstream_min_authors`) → otherwise the previous stage (previous daily row, else the theme's stored
    stage), nascent when that is none or dormant. The theme's `stage` is set after the row and calls.
11. **Scores** = Σ weight × term, each term clipped to [0, 1], weights from config (each set sums to 1).
    A term with any None input is 0. `ThemeMetric.contributions` keys are `rise:<term>` / `fade:<term>`;
    `Call.contributions` holds the call direction's terms unprefixed. Rise terms: `attn_ratio` (acceleration
    × low base), `attn_accel`, `diffusion_gain` (vs `diffusion_lag_days` trading days earlier),
    `new_authors` (share), `disagreement`, `rs_turn` (RS change up, 5-day RS > 0, not overextended),
    `novelty` (young or reactivated). Fade terms: `decel_from_high` (max of ratio drop and drop from the
    recent peak, × high recent peak), `saturation` (mainstream × few new authors), `bullish_crowding`,
    `rs_weakening`, `old_high` (old × high level).
12. **Reasons**: zh text for the terms with the largest contributions (≥ `min_reason_contribution`, at most
    `max_reasons`), built from the row values only (so the brief can rebuild them from a stored row); zero
    terms are never named.
13. **Calls**: per theme/trade date/direction when the score ≥ `rise_min_score`/`fade_min_score`, or the stage
    changed into one of `rise_stages` (emerging) / `fade_stages` (crowded, fading); the stage change is the
    first reason then. Needs a basket (else a fixed skip note) and at least one reason. `insert_new` on the
    unique key: a re-run adds none. Basket snapshot = theme basket; `as_of` = daily `as_of`.
14. **Grading**: `forward_excess` per horizon (5 and 20 sessions, the `Call` grade fields) for calls younger than `max_grade_age_days`
    without that grade. Stored when complete; when the benchmark already has `grade_grace_sessions` more
    sessions and the value exists with partial coverage, stored with a fixed skip note (never silently);
    otherwise left for the next run. Hit rates by direction/stage/horizon are a pure aggregate.
15. **Email**: rise/fade/active-theme lists come from the newest daily rows at or before the window end
    (rise/fade: score ≥ `list_min_score`, best first; active: by `mentions_w`), names from the live theme,
    reasons rebuilt from the row; calls = created or graded in the window. When no daily row exists yet the
    sections stay None (scoring not running), so today's renders are unchanged.

16. **Cold start (review I1).** Collection starts at the earliest item `fetched_at` (one indexed sorted
    read per round); hours before it are unknown, not zero. Trend fields are None until
    `min_history_days` (7) of the trend window are covered. A theme older than its known hours seeds both
    EWMAs with its first known day's mean; a theme born inside them starts at 0 (its earlier zeros are
    real). A theme without any hourly row is backfilled over its whole known window once.
17. **Evening after-close (review C1).** The MinerService chain writes the day's bars from 17:00 ET until
    about 20:30 ET. After-close and grading run every `after_close.retry_minutes` (30) from 17:15 to 22:15
    ET on weekdays. Each run scores, oldest first, the benchmark sessions within `catch_up_sessions` (5)
    past their `as_of` and newer than the newest scored date (fresh install: the newest session only).
    A date is ready when ≥ `min_bar_coverage` (0.95) of the live baskets' symbols have its bar; before
    `final_time` (21:45 ET) an un-ready date waits, from then on it is scored with what exists (note).
    Briefs keep their times and label the theme lists and calls with the scored session
    (`（基于 M月D日收盘）`); calls shown = that session's calls plus calls graded in the window.
18. **Evening waits do not alert (re-review R-I1).** Before the after-close time, no benchmark bar yet
    before `final_time`, and basket bars below the ready share before `final_time` are the normal
    evening: they are logged and returned in `AfterCloseResult.waiting`, never `result.skip` (skip notes
    mail). A forced date before its `as_of` is a wait too. The holiday note (no benchmark bar at
    `final_time`), the partial-bars note and the no-basket note stay skip notes.
19. **Scored means finished (re-review m2).** After the theme loop, `_score_date` adds the date to the
    `intel_state` row `after_close_scored` (`data.dates`, newest `catch_up_sessions * 4` kept, written by
    `upsert`); due dates follow the newest date there. A run killed partway leaves the date due; the
    rerun upserts the rows again and `insert_new` adds no call twice. A theme that raises inside the loop
    is reported (`THEME_FAILED`) and does not hold the date back, so one bad theme cannot re-run the
    whole date every 30 minutes. At deploy the row is missing, so the first run scores the newest
    session again (an idempotent rewrite).
20. **Coverage over trading symbols (re-review m3).** Ready share = basket symbols with a bar on the trade
    date among those with a bar on the benchmark's previous session (1 when there are none). Symbols
    that stopped trading do not hold a date back; a symbol halted on the trade date still counts against.

## Review focus

1. Look-ahead: item/bar after `as_of` read (attention loader, price, grading) — pinned by tests.
2. Re-run side effects: duplicate rows or calls — unique keys, upserts, rerun tests.
3. None/NaN: empty windows, zero baselines, missing price data — no ZeroDivision, no NaN stored.
4. Merged/dormant themes: counted once under the survivor; no rows for merged; dormant once.
5. Reasons naming a term with missing input; contributions not summing to the score.

## Tasks (TDD, one commit each)

1. Config sections + validators — `test_scoring_config.py`: defaults validate; weights keys exact and sum to 1;
   docstrings mention uncalibrated.
2. `attention.py` pure — `test_attention.py`: author-hour weighting, secondary weight, identities, new authors
   boundary, tiers/diffusion, sentiment trio, news share, EWMA ratio/accel/z (floors, None), empty window.
3. `attention.py` loader + `run_theme_metrics_round` — DB tests: rows for active themes, look-ahead item,
   idempotent rerun, merged family, dormant skipped, backfill, empty hour → zeros, no NaN.
4. `gdelt_breadth.py` — norm rule pure tests; round with fake client writes state; metrics read it.
5. `lifecycle.py` — table: one profile per stage, boundary at each threshold, fallback.
6. `scores.py` — contributions sum to score, None → 0 and no reason, reason texts, weights from config.
7. `calls.py` + `daily.py` — after-close: non-trading day no-op, before as_of no-op, daily row + stage update,
   calls threshold / stage change / unique / rerun / basket snapshot / as_of.
8. `evaluate/forward.py` — grading 5/20, bars strictly after, partial window not graded, grace partial,
   idempotent, hit rates.
9. `tasks/process.py` wiring — the three stubs call the rounds.
10. Email loaders — lists from real-shaped rows, empty lists render, None without scoring.
