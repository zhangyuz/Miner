# Intel calib Epic — scoring hardening (S1) and GDELT historical replay (S2/S3) — plan

**Goal:** close the 16 deferred minors of the scoring review, then replay ~30 curated past themes day by
day on GDELT daily news share plus our daily bars, grade every call 5/20 sessions later against SPY and
write a calibration report with proposed (not applied) thresholds.

**Architecture:** S1 changes stay inside the existing scoring modules (`scoring/attention.py`, `daily.py`,
`calls.py`, `gdelt_breadth.py`, `evaluate/forward.py`, `scoring/price.py`) plus one additive index in
`store/collections.py`. S2 adds `intel/evaluate/replay.py` (pure replay over in-memory share series and bars,
reusing the WP5.1–5.3 functions) with a CLI (`python -m intel.evaluate.replay`) and a versioned theme file
`intel/evaluate/replay_themes.json` (JSON: Intel declares no YAML dependency). S3 runs it once: GDELT DOC API through `GdeltClient` with an on-disk cache,
bars read-only from production `mongogo.ticker_daily_info`, outputs to files only.

**Tech stack:** Python 3.12-compatible, pydantic 2, pymongo, tests on test Mongo 27028 (`IntelDbTestCase`), no network in tests.

**Spec:** v2 design §2.3, §3.3, §6 (calibration); master plan WP6.2; scoring plan
`2026-12-14-intel-scoring.md` rulings 1–20; review `scoring-review/review.md` (minors).

## Global constraints

`contracts.py` frozen; `store/*` frozen except one additive index (S1.9). Defaults of existing thresholds and
weights unchanged (the owner decides; the report proposes a diff). New config fields go into the existing
scoring sections with docstrings saying hand-set. Clock only via `utcnow()`; naive UTC. No `#` comments.
Tests never touch production; the replay run reads production `ticker_daily_info` only (find), writes
nothing to any Mongo.

## Rulings

1. **Soft time limit re-raised (S1.1).** The per-theme handlers in `daily._score_date` and
   `attention.run_theme_metrics_round` re-raise `celery.exceptions.SoftTimeLimitExceeded` (the ingest
   modules already import it). The date stays unmarked and due; `run_stage` records the timeout.
2. **Holiday only at the last run (S1.2).** No benchmark bar for today is a wait until
   `after_close.last_run_time` (22:15 ET, the last evening run); from then on it is the holiday note. A
   forced date without a bar is "not a session" at once when a later benchmark session exists (proven
   holiday), else it is the same wait/holiday split on its own date. `final_time` keeps its meaning for
   basket coverage only. Cost if wrong: a chain finishing after 22:15 is still noted as a holiday that
   evening and caught up by the next evening's first run (unchanged catch-up).
3. **Late calls are graded from when they existed (S1.3, m4).** A call whose `created_at` falls on a market
   date after its `trade_date` is a catch-up call: its last reason says `补算：M月D日收盘后生成，自该日收盘起评`
   and grading uses the close of the newest benchmark session on or before `created_at`'s market date as the
   base (`forward.grade_base_date`). Inputs stay as of the trade date; the grade measures what the owner
   could act on. On-time calls are unchanged (base = trade date).
4. **Merge rebuilds the survivor's window (S1.4).** The `intel_state` rows `theme_metric_family:<theme id>` keep each
   surviving theme's family (itself + merged-in ids) as of its last full computation. When a theme's family
   differs from the recorded one, its whole known trend window is recomputed once (as for a theme without
   rows), then the family is recorded. A theme never recorded and with no merged members is recorded
   without a rebuild (deploy cost limited to survivors).
5. **Stage-change cooldown (S1.5).** New `calls.stage_call_cooldown_sessions` (default 5): a call triggered
   only by a stage change is not written when the theme has a same-direction call within that many
   benchmark sessions before the trade date. Score-triggered calls are unaffected (spec §6 records every
   call that reaches the threshold). `decide_calls` takes the cooled directions; the daily scorer reads them
   from `intel_call`, the replay from its own call list.
6. **Session-hour trend (S1.6).** The hourly series behind `attn_ratio`/`attn_accel`/`attn_z30` skips hours
   whose market-zone date is a quiet day: Saturday, Sunday, or a weekday before the benchmark's newest
   session without a benchmark bar (holiday). EWMA half-lives, the accel lag and the z blocks then count
   session hours. Window counts (`mentions_w`, authors …) stay calendar 24 h. Cost: a burst confined to a
   weekend is not in the trend (Monday's 24 h window still sees Sunday evening). The replay measures the
   weekday effect on its daily share series and reports it.
7. **Feeds are not authors (S1.7).** An item without a byline still counts one weighted mention per feed per
   hour (mentions_w, diffusion, sentiment) but is not an author: `authors`/`new_authors` count people
   (X handles, YouTube channels, news bylines) only.
8. **One identity rule (S1.8).** The prior-sightings aggregate groups by raw `(author, source_key)`;
   Python applies `author_identity` and keeps the latest sighting per identity.
9. **Index (S1.9).** `intel_item` gets an additive `(story_id, published_at)` index in
   `store/collections.py`; the single `story_id` index stays (indexes are additive).
10. **GDELT catch-up (S1.10).** The breadth round fills every day of the last `attention.gdelt_catch_up_days`
    (default 3) that misses a live theme, with one request per theme covering all of its missing days, oldest
    first. After writing a day's shares it fills `gdelt_volume` of that theme's hourly and daily rows that
    read that day and still hold None.
11. **Old date reruns leave the stage (S1.11).** `Theme.stage` is set only when no daily row of the theme is
    newer than the date being scored.
12. **Hourly retention (S1.12).** New `attention.hourly_keep_days` (default 63, validated to exceed the trend
    window); the hourly round deletes hourly rows older than that. `store` has no delete, so this is one
    raw `delete_many` on `intel_theme_metric` restricted to `period: hour` (same pattern as the raw reads).
13. **Wiring tests assert behaviour (S1.13):** the hooks write hourly rows, score a session and grade a call.
14. **Ungradable calls are closed with a note (S1.14).** When a horizon has ended, the grace sessions have
    passed and the value is still None (coverage below `price.min_coverage`), the grade time is stored with
    `excess` None and a fixed skip note; the call is not retried every evening for 60 days.
15. **No 72 h horizon for gaps (S1.15, m1).** Every missing hour of the known trend window is due, not only
    the last `backfill_hours`; `attention.backfill_hours` is removed (never deployed). The stored rows are read
    from the trend start of the oldest due hour.
16. **DST (S1.16):** an EveningTest in July (UTC−4) pins the evening path.
17. **Replay inputs (S2).** Per theme: `keywords` → `build_query`, a 5–15 symbol basket of symbols present in
    `ticker_daily_info`, equal weights through `basket_weights`, `polarity` (`+1`: theme heat is good for the
    basket, `−1`: bad, e.g. regional-bank stress, tariffs on importers). Window: fetch 2023-10-01 → 2026-12-12
    (gate baseline and EWMA warm-up), fit 2024-01-01 → 2026-09-14, coverage break 2026-09-15 → 2026-12-12
    reported apart. GDELT windows ≤ 365 days; the end lies ≥ 24 h back so every chunk is cached on disk.
18. **Replay attention.** For trade date D (as_of = D at `cadence.after_close_time` ET), the input is the
    gated daily share (`gdelt_breadth.gated_share`) of every UTC day that ended by as_of (≤ D−1).
    `mentions_w` = that day's share × `replay.share_scale` (100 000: articles per 100k monitored); the trend uses
    the same `series_trend` as the hourly path with one step per calendar day (half-lives hours/24). Fields
    GDELT cannot observe (authors, new authors, diffusion, sentiment, disagreement, source kinds, news share)
    and `age_days` are None, as are `reactivated` and novelty.
19. **Two rule sets.** (A) production `stage_for`/`score_both`/`decide_calls` verbatim (with None inputs,
    emerging/mainstream/crowded never match; scores top out at the observable weights); (B) GDELT-adapted:
    emerging on `attn_ratio` alone, fading as production, the score renormalised over the observable terms
    (`Σ contribution / Σ observable weights`). B drives the threshold sweep; both are reported.
20. **Grading and baseline.** Forward 5/20-session excess vs SPY from in-memory bars with the production
    `forward_excess` core (base = D close, end strictly after D). Baseline per call = mean excess of every
    theme basket on the same date and horizon, signed by direction (fade hits when excess < 0); lift =
    call − baseline. Confidence intervals: cluster bootstrap by ISO week (overlapping windows), seeded.
    Polarity is reported as a split, not used to flip calls.
21. **Replay details settled while building it.** (a) The replay trend is always seeded: replay themes existed
    before their data starts, so the first fetched days are not a surge (an unseeded start put every theme in
    emerging during the warm-up, where the sticky stage then hid the real surges). (b) Days whose gated share is
    None are left out of the series, like quiet hours. (c) The live rules call every day a score stays at its
    minimum; the replay grades streak starts (no call of the same theme and direction in the
    `replay.streak_gap_sessions` = 5 sessions before) and reports the raw count beside them. (d) The fit window
    splits at `check_start` (2025-05-01): the sweep selects on the first half by the lower interval bound of
    lift at `replay.suggest_horizon` (20) with at least `replay.min_suggest_calls` (30) calls, and the second
    half checks the pick. (e) The GDELT-adapted stage takes emerging only when the fading rule itself does not
    match (a stage kept from the day before does not block it). (f) Price confirmation in the replay uses the
    live loader logic through `price.confirm_with` with in-memory bars.
22. **Replay intervals and embargo (review I1, minor 2; replaces the bootstrap of ruling 20).** Calls of one
    horizon are grouped in blocks of whole weeks spanning `replay.block_horizons` (2) horizons (2 weeks at 5,
    8 weeks at 20) and the interval is the block t-interval of the mean (block sums as observations). An ISO-week
    bootstrap covered a null mean only 60-80% at 20 sessions; a percentile block bootstrap still about 86% with
    ~20 blocks; the t form covers 90-99% at both horizons in a seeded null simulation (the test). A sweep window
    counts a call only if its forward window ends before the next window starts (selection before
    `check_start`, check and fit before `break_start`), and `grid_points` reports how many points the pick was
    chosen from: its own bound is optimistic, the check window is the honest read.
23. **Level-neutral GDELT scores (review I2).** GDELT share × `replay.share_scale` is not our weighted-mention
    level: big themes sat above `scores.high_level_mentions` every day, which zeroed the rise `attn_ratio` term.
    Rule set B scores level-neutral inputs: the rise `attn_ratio` term is undamped (`mentions_w` 0) and the
    fade `decel_from_high` level factor is 1 (today and the peak rescaled so the peak is at
    `high_level_mentions`). Rule set A stays verbatim. `summary.json` `levels` counts the fit-window theme-days
    at or above `high_level_mentions`, below `fading_min_peak_mentions` (fading closed in both rule sets) and
    without an `attn_ratio` (below `attention.min_long_ewma`).

## Review focus

1. Look-ahead in the replay: a share of UTC day D or any bar after D reaching D's row or price fields; the
   forward window starting at or before D.
2. Stage/score re-entry: cooldown suppressing score calls or the wrong direction; old reruns writing the stage.
3. Soft limit handling: a theme failure still completing the date, while a soft timeout must not.
4. Trend semantics after session hours and full-window backfill: steady themes stay ratio 1, no new
   cold-start artifact, Monday not lower than Friday for steady weekday-only attention.
5. GDELT catch-up: no double request per theme, None never written over a real share, gate unchanged.

## Tasks (TDD, one commit each)

1. Soft limit — `test_after_close.CompletionTest.test_soft_time_limit_leaves_the_date_due`,
   `test_attention_round` same for the hourly round: raises, date unmarked.
2. Holiday at last run — EveningTest: 21:45 no SPY → waiting, 22:15 → holiday; forced date with a later
   session → not a session.
3. Late calls — `test_calls`: reason appended for created_at after the trade date; `test_forward`:
   grade base = created market date.
4. Cooldown — `test_calls`: stage-change call suppressed within N sessions, score call kept, other
   direction kept; after-close reads `intel_call`.
5. Old rerun stage — after-close: forced older date leaves `Theme.stage`.
6. Feeds/identity — `test_attention`: blank byline not an author; non-ASCII upper byline seen before is not new.
7. Gaps/merge/retention/session hours — `test_attention`/`test_attention_round`: a gap older than 72 h is
   filled; merge triggers a full rebuild; hourly rows older than keep pruned; steady weekday-only series reads
   ratio 1 on Monday.
8. GDELT catch-up — `test_gdelt_breadth`: missing D−2 filled with one request; hourly None rows filled.
9. Ungradable — `test_forward`: closed with note after grace.
10. Index — `test_store`: compound index present.
11. Wiring — `test_scoring_wiring` rewritten.
12. DST — EveningTest July.
13. Replay core — `test_replay`: theme file loads and validates; share series and trend at D ignore day D;
    price/forward use bars ≤ D / > D; calls unique per theme/date/direction and cooldown; grading; baseline;
    coverage-break split; CLI with fake client and test-Mongo bars writes the output files.
14. Replay run + report `docs/superpowers/reports/2026-12-intel-replay.md`.
