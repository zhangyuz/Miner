# Kell book rules — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Measure, under rules fixed in the spec, whether six book-derived changes to the Kell Wedge Pop / EMA Crossback improve lift over matched controls, and report which pass the adoption rules.

**Architecture:** Pure rule functions in a new `dataminer/swing/_kell_book.py` add tag columns on top of production `kell_frame`. Pure research helpers in `dataminer/swing/_kell_research.py` turn signals into R outcomes with matched controls, and hold the statistics: clustered tests, two-way-clustered fixed-effects regression, Holm, dose-response. Two scripts in `DataMiner/examples/kell_validation/` read production Mongo read-only, write pickles and print the decision table. Production `kell_frame`, the scan and the email are not touched.

**Tech Stack:** Python 3.14 (conda env `miner`), pandas 3, numpy, scipy 1.18 (no statsmodels), unittest via `test/run.sh`.

**Spec:** `docs/superpowers/specs/2026-12-05-kell-book-rules-design.md`

## Global Constraints

- Every threshold is the spec's: first reclaim = none in the previous **10** sessions. EMA gap bottom **20%** of the stock's previous **250** sessions, and smaller than **10** sessions earlier. Crossback reclaim within **15** sessions. Extension = close ≥ EMA10 + **2** ATR, reset by a close below SMA50, late = **≥ 2** episodes before the signal. Liquid = close ≥ **$10** and 50-day mean share volume ≥ **1,000,000**. `qqq_ok` = QQQ close > its EMA20. Median pop volume ≥ **2×** median of the previous **50** sessions.
- Adoption: lift difference in R > 0 in `design` and `mid`. Same sign in ≥ 1 of `explored`/`fresh`. Kept group's `mid` lift > 0. Pooled design+mid one-sided p survives Holm over **7** decisions at family-wise **10%**. Fewer than **30** `mid` signals = "too few to judge".
- Controls: up to **10** per signal, same date, RS within **±0.10**, same stop distance in ATR. Uptrend signals use uptrend controls; non-uptrend (bottoming) pops use controls without the uptrend requirement. Costs from `dataminer.momentum.cost_per_side`. SE clustered by calendar month.
- Measurement start `2000-01-01`. Periods 2000–12, 2013–19, 2020–26.
- Tests never touch Mongo or Redis. Research scripts read `mongodb://127.0.0.1:27017` db `mongogo` read-only.
- No production change, deploy or email change in this plan.
- Never run `test/test_wedge_pop.py` or `test_ishare_scraper.py`.
- Commits end with the session trailer (Co-Authored-By / Claude-Session lines).

## Review Focus

1. A ticker with fewer than 250 bars of history, or a NaN ATR: the EMA-gap percentile and every new flag must be False/NaN, never raise.
2. Zero-volume or flat days (median volume 0, high == low): `rvol_median` must be NaN or inf-safe and must not create a pop.
3. A signal date with no eligible control: the signal is dropped from lift tables, not given lift = its own return.
4. A group that is empty in one universe: the decision row says "too few to judge" rather than raising or reporting NaN as a pass.
5. Two definitions firing on the same bar (crossback_book and ema_pullback; qqq_ok and spx_ok): each definition keeps its own one-trade-at-a-time sequence, and the overlap table counts the shared bars once.

---

### Task 1: Book Wedge Pop rules (changes 1, 2, 6)

**Files:**
- Create: `DataMiner/dataminer/swing/_kell_book.py`
- Test: `DataMiner/test/test_kell_book.py`

**Interfaces:**
- Consumes: `kell_frame(bars, *, market_ok=None, rs_rank, market_close)` from `_kell.py` (market filter off; the research applies filters itself). `ohlcv`, `wedge_pop_bars`, `crossback_bars` from `test_swing_kell` (same directory).
- Produces: `book_frame(bars: DataFrame, *, rs_rank: Optional[pd.Series], market_close: Optional[pd.Series]) -> DataFrame`. It returns `kell_frame` output plus these columns:
  - `reclaim` (bool);
  - `wedge_pop_book` (bool);
  - `pop_uptrend` (bool: close > SMA200 and SMA50 > SMA200);
  - `ema_gap` (float, |EMA10−EMA20|/ATR);
  - `ema_gap_pct` (float in [0,1], percentile against the previous 250 bars, NaN before);
  - `ema_tight` (bool);
  - `rvol_median` (float);
  - `wedge_pop_median` (bool).

- [ ] **Step 1: Write the failing tests** in `test_kell_book.py`, class `BookPopTest`:
  - `test_pop_in_uptrend_is_a_book_pop`: `book_frame(wedge_pop_bars(), rs_rank=None, market_close=None)` → last row `wedge_pop_book` and `pop_uptrend` both True.
  - `test_bottoming_pop_needs_no_uptrend`: the same as `wedge_pop_bars(trend=-1)` (a downtrend, so production `wedge_pop` is False) → `wedge_pop_book` True, `pop_uptrend` False.
  - `test_second_reclaim_within_10_sessions_is_not_a_book_pop`: build bars where a reclaim happens 5 bars before the pop → last-row `wedge_pop_book` False.
  - `test_ema_tight_uses_own_history`: synthetic frame where the gap on the bar before the pop is the smallest of the previous 250 and smaller than 10 bars earlier → `ema_tight` True. Multiply every price by 10 → still True (scale-free).
  - `test_short_history_has_no_gap_percentile`: 200 bars → `ema_gap_pct` all NaN, `ema_tight` all False.
  - `test_median_volume_ignores_one_spike`: `wedge_pop_bars(pop_volume=2.5e6)` with one 50e6 day 20 bars before the pop → `wedge_pop_median` True and production `wedge_pop` False, since the spike lifts the mean above 1.25e6.
  - `test_zero_volume_history_is_not_a_pop`: 50 previous volumes of 0 → `rvol_median` not finite-positive → `wedge_pop_median` False.

- [ ] **Step 2: Run and see them fail**

Run: `cd DataMiner && PYTHON=/Users/yuz/bin/conda/envs/miner/bin/python test/run.sh test_kell_book`
Expected: ImportError / `ModuleNotFoundError: dataminer.swing._kell_book`.

- [ ] **Step 3: Implement `book_frame` in `_kell_book.py`.**
  - `reclaim` is production `cross_up`.
  - `wedge_pop_book` = wedge & reclaim & clv ≥ 0.5 & rvol ≥ `POP_RVOL` & RS-line high & history ≥ `MIN_HISTORY` & no `reclaim` in the previous 10 bars. There is no uptrend term.
  - `ema_tight` is evaluated on the bar *before* the pop (shift 1): `ema_gap_pct ≤ 0.20` and `ema_gap < ema_gap.shift(10)`. `ema_gap_pct` is the fraction of the previous 250 `ema_gap` values that are ≤ the current one; use `rolling(251)` over the window that ends at the current bar, and exclude the current value.
  - `rvol_median` = volume / median of the previous 50 volumes; a median ≤ 0 gives NaN.
  - `wedge_pop_median` = `wedge_pop_book` with `rvol_median ≥ 2` in place of `rvol ≥ 2`.
  - Reuse the private helpers of `_kell.py` (`_rolling_slope`, `rs_line_high`). Do not copy them.

- [ ] **Step 4: Run the tests**, then the existing Kell tests

Run: `test/run.sh test_kell_book test_swing_kell`
Expected: all pass.

- [ ] **Step 5: Commit** `feat(kell): book Wedge Pop context, EMA convergence and median pop volume (research tags)`

### Task 2: Book Crossback, trend stage and filter tags (changes 3, 4, 5)

**Files:**
- Modify: `DataMiner/dataminer/swing/_kell_book.py`
- Test: `DataMiner/test/test_kell_book.py`

**Interfaces:**
- Consumes: `book_frame` (Task 1).
- Produces: new keyword arguments `spx_close: Optional[pd.Series] = None, qqq_close: Optional[pd.Series] = None` on `book_frame`, and these new columns:
  - `crossback_book` (bool, before RS and market filters);
  - `ema_pullback` (bool) = production `ema_crossback` with no RS filter (the RS filter is applied in research as `rs > 0.8`);
  - `extensions` (int, completed and ongoing episodes before the signal bar);
  - `liquid_book` (bool);
  - `spx_ok` (bool, ^SPX > SMA200, NaN → False);
  - `qqq_ok` (bool, QQQ > EMA20, NaN → False).

- [ ] **Step 1: Write the failing tests**, class `BookCrossbackTest` and `TagTest`:
  - `test_first_touch_after_reclaim_is_book_crossback`: a reclaim, then 4 bars with lows above EMA10, then a bar with low ≤ EMA10 and close > EMA20 → `crossback_book` True on that bar.
  - `test_touch_16_sessions_after_reclaim_is_not`: the same with 15 bars between → False.
  - `test_second_touch_after_reclaim_is_not`: two touches → only the first is True.
  - `test_pullback_rule_is_production_crossback_without_rs`: on `crossback_bars()`, `ema_pullback` equals `kell_frame(..., rs_rank=None)['ema_crossback']`.
  - `test_extension_episodes_count_and_reset`: two ≥ 2 ATR extension runs, each ended by an EMA10 touch → `extensions` = 2 on the next bar. A close below SMA50 resets the count to 0.
  - `test_liquid_book_needs_price_and_shares`: a price of 9.5 → False; volume 900k → False; 12 and 1.2M → True.
  - `test_index_filters_missing_dates_fail`: `qqq_close` missing a date → `qqq_ok` False on that date; `spx_close=None` → `spx_ok` all True. `None` means "filter off", for tests only.

- [ ] **Step 2: Run and see them fail** (`test/run.sh test_kell_book`; expected: KeyError / TypeError on the new kwargs).

- [ ] **Step 3: Implement.**
  - `crossback_book`: within the previous 15 bars there is a `reclaim` with clv ≥ 0.5. The bars from the one after the latest such reclaim through yesterday all have low > EMA10. Today low ≤ EMA10 and close > EMA20.
  - `extensions`: a cumulative count of episode starts (close ≥ EMA10 + 2 ATR while not already in an episode). An episode ends on a bar with low ≤ EMA10. The count resets to 0 after any close < SMA50. The value on bar i counts starts strictly before i. A simple loop over numpy arrays is fine.

- [ ] **Step 4: Run** `test/run.sh test_kell_book test_swing_kell`. Expected: all pass.

- [ ] **Step 5: Commit** `feat(kell): book Crossback, trend-stage count and book filters (research tags)`

### Task 3: Research helpers — R outcomes, matched controls, statistics

**Files:**
- Create: `DataMiner/dataminer/swing/_kell_research.py`
- Test: `DataMiner/test/test_kell_research.py`

**Interfaces:**
- Consumes: `MAX_HOLD`, `MIN_RISK_ATR` from `_kell.py`; `cost_per_side` from `dataminer.momentum`.
- Produces:
  - `trade_r(o, lo, c, e20, atr, i, stop) -> tuple[float, float]`: (gross return, gross R) with production exits, both NaN when skipped or unfinished. R = (exit − entry) / (entry − stop).
  - `net_r(ret, r, cost) -> float`: R after `2*cost*entry`, i.e. `r - 2*cost * r / ret` when ret ≠ 0. Equivalently compute from entry/stop. Implementer's choice, as long as the test below holds.
  - `match_controls(signals: DataFrame, pool: dict[Timestamp, list[tuple[str,int,float,bool]]], data: dict[str, tuple], k=10, rs_band=0.10) -> DataFrame`:
    - `signals` needs the columns ticker, i, date, rs, d_atr, uptrend, ret, r, dv.
    - Each pool entry is (ticker, bar, rs, in_uptrend).
    - Each `data` value is (o, lo, c, e20, atr, dv).
    - Returns the signals with net_r, ctrl_net_r, net, ctrl_net, n_ctrl, lift_r, lift (%) added. Signals with no control are dropped.
    - Shuffle seeded by `zlib.crc32(ticker+date)`, as validate.py does.
  - `clustered_mean(x, clusters) -> tuple[float, float]`: (mean, t).
  - `clustered_diff(x, kept: np.ndarray[bool], clusters) -> tuple[float, float]`: (mean_kept − mean_other, t) from OLS on [1, kept] with cluster-robust SE.
  - `fe_two_way(y, X, fe, c1, c2) -> tuple[np.ndarray, np.ndarray]`: coefficients and SE after demeaning by `fe`, with Cameron–Gelbach–Miller two-way clustering: V = V(c1) + V(c2) − V(c1∩c2).
  - `holm(p: dict[str, float], alpha=0.10) -> dict[str, bool]`.
  - `dose_response(x, lift, q=5) -> tuple[DataFrame, float, float]`: per-quintile n and mean lift, plus Spearman rho and p (scipy) at the row level.

- [ ] **Step 1: Write the failing tests:**
  - `test_trade_r_stop_is_minus_one_r`: entry 100, stop 95, next bar low 94 opening 99 → R = −1.0.
  - `test_trade_r_gap_through_stop`: opens at 93 → R = −1.4.
  - `test_net_r_subtracts_cost_in_r_units`: entry 100, stop 95, exit 110 (R = 2), cost 0.001 → net R = 2 − 0.2/5 = 1.96.
  - `test_controls_same_date_rs_band_and_uptrend_rule`:
    - The pool holds 3 names on the date: rs ±0.05 uptrend, rs +0.3 uptrend, rs ±0.05 not uptrend.
    - An uptrend signal gets 1 control.
    - A non-uptrend signal gets 2 (the RS-out name is still excluded).
  - `test_signal_without_controls_is_dropped`.
  - `test_clustered_diff_matches_two_means`: `diff` equals the difference of group means; with one cluster per row, t equals the HC0 t computed by hand in the test.
  - `test_fe_two_way_recovers_slope_with_date_effects`: y = 3·x + date effect + noise (seed 0, 2000 rows, 50 dates, 40 tickers) → |coef − 3| < 0.1, SE > 0.
  - `test_holm`: p = {a: .01, b: .04, c: .03}, alpha .10 → all True. With alpha .05: a True, b and c False.
  - `test_dose_response_monotone`: lift = x → rho 1.0, quintile means increasing.

- [ ] **Step 2: Run and see them fail.** `test/run.sh test_kell_research`, expected ModuleNotFoundError.

- [ ] **Step 3: Implement** with numpy/scipy only. `clustered_mean` must equal `examples/kell_validation/analyze.py::clustered` on the same input. The test asserts this on a small array.

- [ ] **Step 4: Run** `test/run.sh test_kell_research test_kell_book test_swing_kell`. Expected: all pass.

- [ ] **Step 5: Commit** `feat(kell): research helpers — R outcomes, matched controls, clustered and FE statistics`

### Task 4: Research run — signals and controls per universe

**Files:**
- Modify: `DataMiner/examples/kell_validation/validate.py` (add universe `mid` to `universe()`: latest iwd ∪ iwf minus latest spx ∪ ndx ∪ iwm)
- Create: `DataMiner/examples/kell_validation/book_rules.py`

**Interfaces:**
- Consumes: `frames`, `universe` from `validate.py`; `book_frame` (Tasks 1–2); `trade_r`, `match_controls` (Task 3); `relative_strength_rank`, `one_at_a_time`, `kell_trade_exits`.
- Produces: `book_{universe}.pkl`, a long DataFrame with one row per (definition, signal) and these columns:
  - definition, stage, ticker, date, net_r, ctrl_net_r, lift_r, lift, net, ctrl_net;
  - tags: pop_uptrend, ema_tight, ema_gap_pct, extensions, liquid_book, spx_ok, qqq_ok, rvol, rvol_median, rs, dist200_atr;
  - plus `fe_rows`: signal and control rows (y = net R, signal flag, rs, stop_atr, atr_pct, date, ticker), stored in `book_{universe}_fe.pkl`.

Definitions are fixed here; one-trade-at-a-time is applied per definition per ticker.

| definition | mask on `book_frame` | filters |
|---|---|---|
| `pop_old` | production `wedge_pop` (RS-line high on) | spx_ok |
| `pop_book` | `wedge_pop_book` | spx_ok |
| `pop_median` | `wedge_pop_median` | spx_ok |
| `cb_old` | `ema_pullback` & rs > 0.8 | spx_ok |
| `cb_book` | `crossback_book` & rs > 0.8 | spx_ok |
| `all_nofilter` | (`wedge_pop_book` \| `ema_pullback` & rs > 0.8) | none (for 5b; tags carry spx_ok / qqq_ok) |

- [ ] **Step 1: Smoke-test on a small sample.** Add `--limit N` (first N tickers, sorted). Run: `cd DataMiner/examples/kell_validation && /Users/yuz/bin/conda/envs/miner/bin/python book_rules.py design --limit 40`. Expected: it prints counts per definition and writes both pickles. `pop_old` count ≤ `pop_book` count + its repeats.
- [ ] **Step 2: Consistency check (the run's test):** on the 40-ticker sample, the `pop_old` and `cb_old` rows' `lift` (%) must equal `validate.py`'s lift for the same signals to within 1e-9, when both are run with the same pool rule. Run `validate.py` on the same sample with the same `--limit` (add the flag there too). A mismatch is a bug, not a tolerance issue.
- [ ] **Step 3: Full runs:** `design`, `explored`, `fresh`, `mid` in the background, logs to the plan workspace. Expected: the four pickle pairs. `mid` reports about 510 tickers loaded (fewer only where bars < 400).
- [ ] **Step 4: Commit** `feat(kell): research run for the book rules over four universes (mid = R1000 ex SPX/NDX/IWM)` (scripts only; pickles are not committed).

### Task 5: Decisions, report, and write-up

**Files:**
- Create: `DataMiner/examples/kell_validation/book_analyze.py`
- Modify: `docs/plans/2026-12-01-kell-stages.md` (append section "Book rules test (2026-12-05)")

**Interfaces:**
- Consumes: the Task 4 pickles; `clustered_mean`, `clustered_diff`, `fe_two_way`, `holm`, `dose_response` (Task 3).
- Produces: a printed decision table and the doc section.

The 7 decisions (kept vs compared, from the spec):

1. `pop_book` & ~`pop_uptrend`: its own lift > 0, ≥ half of the uptrend pops' lift in design and mid.
2. `pop_book` with `ema_tight` vs without.
3. `cb_book` vs `cb_old`.
4. `early` vs `late`, over `pop_book` ∪ `cb_old`.
5. 5a: `liquid_book` vs not, over `pop_book` ∪ `cb_old`.
6. 5b: `all_nofilter` with qqq_ok vs with spx_ok.
7. `pop_median` vs `pop_book`.

- [ ] **Step 1:** For each decision and universe, print n, mean lift_r, t, and the lift by period. Print the pooled design+mid one-sided p and the Holm verdict, plus the "too few to judge" rule (< 30 `mid` signals). The adoption verdict applies all four spec conditions. Also print:
  - the overlap table for decisions 3 and 6 (shared / only-A / only-B);
  - the FE regression signal coefficient per definition per universe;
  - dose-response for ema_gap_pct, extensions, rvol, rs and dist200_atr on `pop_book` and `cb_old`.
- [ ] **Step 2:** Run it. Read every number, and check that the n per definition matches Task 4's printed counts.
- [ ] **Step 3:** Write the doc section: method (link the spec), the decision table, which changes pass, and the caveats (current-member survivorship in `mid`; overlapping groups in 3 and 6). Commit `docs(kell): book rules test results`.
- [ ] **Step 4:** Report to the user in Chinese, with the verdict for each change. Any production adoption is a separate request.
