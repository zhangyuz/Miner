# Kell Entry Research — Stage 1 (Explore + Freeze) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Measure the 8 candidate entry features on pre-2018 data as lift over matched controls. Apply the stage-1
pick rule, and freeze the picks once in `entry_picks.json`.

**Architecture:** The work is split into three pure modules under `dataminer/pit/`:

- `_features.py`: the features per bar.
- `_lift.py`: the tradable E0 trade and the frozen control matching.
- `_select.py`: quintiles, monotonicity, the date-block bootstrap and the write-once picks.

The runner `examples/pit_data/explore_entries.py` reads Mongo (read-only) through `kell_validation/validate.py`'s
`frames`/`universe`, builds the signal and control tables, and writes the analysis and the picks.

**Tech Stack:** Python 3.14 (conda env `miner`), numpy, pandas, pymongo (read-only), unittest.

**Spec:** `docs/superpowers/specs/2026-12-06-kell-entry-research-design.md` (rev 8). Read these sections: Three stages,
Signals/trades/lift, Candidate features, Decision rules (Stage 1).

**Scope:** stage 1 only. Stage-2 PIT data preparation and replication get their own plan, after the user's decision
on buying `statistics`. Stage 3 gets a reviewed protocol later.

## Global Constraints

- **Mongo is read-only**: `mongodb://127.0.0.1:27017`, db `mongogo`.
- **Tests never touch Mongo or Redis**, and never run `test_wedge_pop.py` or `test_ishare_scraper.py`.
- **Explore data:**
  - signal date < `2018-03-01`, and the trade's exit date < `2018-05-01`;
  - universes `design`, `explored`, `mid` (from `validate.universe`);
  - nothing dated ≥ 2018-05-01 is read for returns.
- **Signals:**
  - production `kell_frame(raw, market_ok=market_uptrend(spx), rs_rank=ranks[t], market_close=spx)`;
  - the RS-line filter is on;
  - stage = `wedge_pop` if a pop, else `ema_crossback`.
- **Exit:** E0 = `loose_exit(..., trail='ema20', cap=30)`. The diagnostic exit `sma50/120` is reported, never decides.
- **Tradable fill:** the fill is open × (1 + `cost_per_side(dv)`); the outcome is `net_r` with 2 × `cost_per_side`
  on top.
- **Taking trades:** `one_at_a_time` on the unfiltered signals, using E0 exit bars. Filters only label these trades.
- **Controls:**
  - candidates are same-day, same-universe names that:
    - are in an uptrend (close > SMA200 and SMA50 > SMA200);
    - are not signalling;
    - have |rs − signal rs| ≤ 0.10;
    - are at bar index ≥ 252;
  - candidates are sorted by ticker, then shuffled with
    `np.random.default_rng(zlib.crc32(f'{ticker}{date:%Y-%m-%d}'.encode('utf-8')))`;
  - the first 10 finished trades are used; `skip`/no-fill controls are passed over;
  - signals with 0 controls are excluded and counted.
- **Pick rule:**
  - quintile cutoffs come from the pooled explore distribution of the feature (design + explored + mid);
  - ties go to the lower quintile;
  - favourable = the 2 quintiles in the hypothesised direction;
  - picked if:
    - lift is monotone across quintiles in the hypothesised direction in **design** and in **explored**;
    - the pooled favourable-vs-other difference has a 40-session date-block bootstrap one-sided p < 0.025, with
      10,000 draws and seed `20261206`;
  - an empty quintile in design or explored → "inconclusive", not picked;
  - F8 is report-only and never picked.
- **Bootstrap:**
  - a required group that is empty before resampling → "inconclusive";
  - a draw with an empty group is redrawn;
  - a redraw share above 1% → "inconclusive".
- **`entry_picks.json`** is written once; a second write raises `FileExistsError`. It holds the direction, cutoffs,
  commit hash and freeze date per pick.
- **Outputs** go to `~/miner-data/research/kell_entry/`.
- **Tests run with**
  `conda run -n miner python -m unittest test.test_pit_features test.test_pit_lift test.test_pit_select test.test_pit_daily`
  from `DataMiner/`.
- **Commit trailer:**

  ```
  Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>
  Claude-Session: https://claude.ai/code/session_01KBk7g4XxsRJbdVmvjAVU3v
  ```

## Review Focus

1. **Features near the start of a series** (fewer than 252/126/50 bars). The value is NaN, and the signal is
   excluded from that feature's test and counted, never filled with 0. Pinned in Task 1.
2. **A feature value exactly on a cutoff.** It lands in the lower quintile, including for F2, F4 and F7, where
   "favourable" is low. Pinned in Task 3.
3. **A trade signalled before 2018-03-01 that exits on or after 2018-05-01.** It is excluded from the explore set.
   Pinned in Task 4 (`explore_window`).
4. **Bootstrap groups:** a group empty before resampling, or empty in a draw. The first gives "inconclusive"; the
   second is redrawn and the redraw share is reported. Pinned in Task 3.
5. **Re-running the explore after picks exist.** It must not overwrite `entry_picks.json`. Pinned in Task 3.

---

### Task 1: Entry features

**Files:**
- Create: `DataMiner/dataminer/pit/_features.py`
- Test: `DataMiner/test/test_pit_features.py`

**Interfaces:**
- Produces:
  - `FEATURES = ('F1', 'F2', 'F3', 'F4', 'F5', 'F6', 'F7', 'F8')`
  - `DIRECTION = {'F1': +1, 'F2': -1, 'F3': +1, 'F4': -1, 'F5': +1, 'F6': +1, 'F7': -1, 'F8': +1}`
  - `entry_features(bars: DataFrame) -> DataFrame`: same index; columns F1-F7 from OHLCV.
  - `sector_breadth(closes: DataFrame, sectors: dict[str, str]) -> DataFrame`: dates × sector, the share of that
    sector's names with close > SMA50 (names with < 50 bars are not counted).

**Feature definitions** (spec table, exact):

| Feature | Definition |
|---|---|
| F1 | close / high.rolling(252).max() |
| F2 | volume.shift(1).rolling(5).mean() / volume.shift(1).rolling(50).mean() |
| F3 | volume / volume.shift(1).rolling(50).mean() |
| F4 | abs(open / close.shift(1) − 1) |
| F5 | (close − low)/(high − low), 0.5 when high == low |
| F6 | close / close.shift(126) − 1 |
| F7 | sessions since the last bar whose high equals high.rolling(252).max(); NaN before 252 bars |

F8 is looked up by the runner from `sector_breadth`.

- [ ] **Step 1: Write the failing tests**

  - `test_f1_is_one_on_a_new_252_high`: a rising series → F1 at the last bar == 1.0.
  - `test_f2_ignores_the_signal_bar`: a 10× volume spike on the last bar leaves F2 unchanged from the bar before;
    F3 on that bar ≈ 10.
  - `test_f4_is_absolute_gap`: open = 0.97 × prior close → F4 == 0.03; open = 1.03 × prior close → 0.03.
  - `test_f5_flat_bar_is_half`: high == low → 0.5.
  - `test_f7_counts_sessions_since_high`: the 252-high is set at bar 300, then the series falls; F7 at bar 310 == 10.
  - `test_short_history_is_nan`:
    - with 100 bars: F1, F6 (needs 127) and F7 are NaN at the last bar;
    - F2 and F3 are NaN before bar 51.
  - `test_sector_breadth_share`: 3 names in sector "A" (2 above SMA50) → 2/3; a name with 30 bars is not counted.

- [ ] **Step 2: Run** `conda run -n miner python -m unittest test.test_pit_features` from `DataMiner/`.
  Expected: ImportError, because `dataminer.pit._features` does not exist yet.

- [ ] **Step 3: Implement** `entry_features` and `sector_breadth` in `_features.py`, vectorised with pandas.

- [ ] **Step 4: Run the same command.** Expected: OK, 7 tests.

- [ ] **Step 5: Commit.**
  `git add DataMiner/dataminer/pit/_features.py DataMiner/test/test_pit_features.py`, message
  `feat(pit): stage-1 entry features F1-F8`.

### Task 2: Tradable E0 trade and frozen control matching

**Files:**
- Create: `DataMiner/dataminer/pit/_lift.py`
- Test: `DataMiner/test/test_pit_lift.py`

**Interfaces:**
- Consumes:
  - `dataminer.swing._kell_loose.loose_exit(o, lo, c, ema20, sma50, atr, i, stop, trail, cap) -> ExitResult(ret,
    risk, exit, reason)`;
  - `dataminer.swing._kell_research.net_r(ret, risk, cost)`;
  - `dataminer.momentum.cost_per_side(dv)`.
- Produces:
  - `tradable(ret: float, risk: float, cost: float) -> tuple[float, float]`
    - entry raised by (1 + cost), so `ret' = (1 + ret)/(1 + cost) − 1`;
    - `risk' = 1 − (1 − risk)/(1 + cost)`; risk is the stop distance as a fraction of the raw entry;
    - nan in → nan out.
  - `Arrays = dict[str, dict[str, np.ndarray]]`, keyed by ticker. The keys are `open, low, close, ema20, sma50, atr,
    dv`.
  - `trade(a: dict, i: int, stop: float, trail: str, cap) -> dict | None`
    - returns `{'net_r', 'exit_bar', 'reason'}` from loose_exit + tradable + net_r;
    - returns None unless the reason ∈ {'stop', 'trail', 'time'}.
  - `match(signals: DataFrame, pool: dict[pd.Timestamp, list[tuple[str, int, float]]], arrays: Arrays, trail: str,
    cap, k: int = 10, band: float = 0.10) -> DataFrame`
    - `signals` has the columns ticker, i, date, rs, d_atr, net_r;
    - it returns those columns plus `ctrl_r`, `n_ctrl` and `lift = net_r − ctrl_r`;
    - signals with no control are dropped; their count is in `df.attrs['no_control']`.

- [ ] **Step 1: Write the failing tests**

  - `test_tradable_zero_cost_is_identity`.
  - `test_tradable_raises_entry`: ret 0.10 at cost 0.01 → 0.0891 (±1e-4).
  - `test_trade_matches_loose_exit_at_zero_cost`:
    - on a synthetic random walk with `dv` huge, so that `cost_per_side` = 5 bp, `net_r` equals
      `net_r(*tradable(r.ret, r.risk, c), c)`;
    - for an open trade, `trade(...)` is None.
  - `test_control_order_is_sorted_then_seeded`:
    - two pools with the same candidates in different orders → the same chosen controls;
    - the seed uses the UTF-8 `f'{ticker}{date:%Y-%m-%d}'`.
  - `test_band_and_self_excluded`: a candidate with |Δrs| = 0.11, or the signal's own ticker, is never used.
  - `test_first_k_finished_only`: candidates whose trades are open or skipped are passed over, and exactly k are used
    when more exist.
  - `test_no_control_signal_counted`: a signal with an empty pool is dropped, and `attrs['no_control'] == 1`.

- [ ] **Step 2: Run** `conda run -n miner python -m unittest test.test_pit_lift`. Expected: ImportError.

- [ ] **Step 3: Implement** `tradable`, `trade` and `match` in `_lift.py`.
  - A control uses `stop = close[i] − d_atr × atr[i]` on its own bar.

- [ ] **Step 4: Run.** Expected: OK, 7 tests.

- [ ] **Step 5: Commit.** Message: `feat(pit): tradable E0 trade and frozen matched controls`.

### Task 3: Quintiles, monotonicity, block bootstrap, write-once picks

**Files:**
- Create: `DataMiner/dataminer/pit/_select.py`
- Test: `DataMiner/test/test_pit_select.py`

**Interfaces:**
- Produces:
  - `cutoffs(x: np.ndarray) -> np.ndarray`: the 20/40/60/80% quantiles of the non-NaN values.
  - `quintile(x, cuts) -> np.ndarray`: 0-4; `np.searchsorted(cuts, x, side='left')`, so ties go lower; NaN → −1.
  - `favourable(q: np.ndarray, direction: int) -> np.ndarray[bool]`: q ≥ 3 when +1, q ≤ 1 when −1.
  - `monotone(lift: np.ndarray, q: np.ndarray, direction: int) -> bool | None`
    - mean lift per quintile, non-decreasing in the direction;
    - None if any quintile is empty.
  - `block_bootstrap(dates: np.ndarray, x: np.ndarray, kept: np.ndarray, block: int = 40, draws: int = 10_000,
    seed: int = 20261206) -> dict`
    - returns `{'est', 'p', 'redraw_share', 'status'}`;
    - est = mean(x[kept]) − mean(x[~kept]);
    - blocks are consecutive runs of `block` distinct trading dates, resampled with replacement to the same block
      count;
    - p = (1 + #{est* ≤ 0}) / (1 + draws);
    - status is 'ok', or 'inconclusive' when a group is empty before resampling or redraw_share > 0.01.
  - `pick(table: DataFrame) -> dict`
    - `table` has one row per (feature, universe, quintile) plus a pooled row per feature: feature, universe,
      quintile, lift_mean, n, and the pooled p/status;
    - returns `{feature: {'picked': bool, 'reason': str}}`.
  - `write_picks(path, picks: dict) -> None`: raises FileExistsError if the file exists.

- [ ] **Step 1: Write the failing tests**

  - `test_tie_on_cutoff_goes_lower`: cuts [1, 2, 3, 4], x = 2 → quintile 1.
  - `test_favourable_low_direction`: direction −1 → q 0, 1 True; q 2, 3, 4 False.
  - `test_monotone_none_on_empty_quintile`.
  - `test_monotone_direction`: lifts rising in q → True for +1, False for −1.
  - `test_bootstrap_detects_clear_difference`: kept lift 1.0 vs 0.0, plus noise sd 0.1, over 400 dates → p < 0.01.
  - `test_bootstrap_null_is_not_significant`: identical distributions → p > 0.05.
  - `test_bootstrap_empty_group_inconclusive`: all kept → status 'inconclusive'.
  - `test_bootstrap_high_redraw_share_inconclusive`: one kept trade in 400 dates → redraw_share > 0.01 →
    'inconclusive'.
  - `test_pick_requires_both_universes_and_p`: monotone in design only → not picked; both monotone with p 0.03 → not
    picked; both monotone with p 0.01 → picked.
  - `test_f8_never_picked`.
  - `test_write_picks_once`: the second call raises FileExistsError.

- [ ] **Step 2: Run** `conda run -n miner python -m unittest test.test_pit_select`. Expected: ImportError.

- [ ] **Step 3: Implement** `_select.py` as specified.

- [ ] **Step 4: Run.** Expected: OK, 11 tests.

- [ ] **Step 5: Commit.** Message: `feat(pit): stage-1 selection rule, date-block bootstrap, write-once picks`.

### Task 4: Explore runner, run, freeze

**Files:**
- Create: `DataMiner/examples/pit_data/explore_entries.py`, with a pure helper
  `explore_window(signal_date, exit_date) -> bool`, unit-tested in `test_pit_select.py`.
- Modify: `docs/plans/2026-12-01-kell-stages.md`, appending a section "## Entry features stage 1 (2026-12-06)".

**Interfaces:**
- Consumes everything from Tasks 1-3; `validate.frames`, `validate.universe`, `validate.START`; Mongo `ticker`
  (sector per ticker, read-only).
- Produces:
  - in `~/miner-data/research/kell_entry/`:
    - `explore_{design,explored,mid}.pkl`: signal rows with features, stage, exit_bar, exit_date, net_r, lift,
      ctrl_r, n_ctrl and the diagnostic `lift_sma50` (sma50/120);
    - `analysis_explore.txt`;
    - `entry_picks.json`, containing `commit` = `git rev-parse HEAD` and `frozen` = today.

- [ ] **Step 1: Write the failing test.** `test_explore_window` in `test_pit_select.py`:
  - (2018-02-28, 2018-04-30) → True;
  - (2018-02-28, 2018-05-01) → False;
  - (2018-03-01, 2018-03-20) → False.
  Run it and expect ImportError.

- [ ] **Step 2: Implement the runner.** Usage: `python explore_entries.py run <universe>` and
  `python explore_entries.py analyze`. Run it from `examples/pit_data` with
  `PYTHONPATH=../..:../kell_validation`.
  - **`run`:**
    - builds `kell_frame` per ticker (as in `loose_exits.py`), the features, and F8 from `sector_breadth` over the
      universe's closes;
    - takes trades with `one_at_a_time` on the E0 exits;
    - keeps the rows passing `explore_window`;
    - builds the pool;
    - calls `match` for E0 and for `sma50/120`;
    - writes the pkl and prints the counts: signals, taken, outside the window, no control, NaN per feature.
  - **`analyze`:**
    - pools the three universes;
    - computes the cutoffs, quintile tables per universe, `block_bootstrap` on the pooled lift and `pick`;
    - prints the tables, a per-stage breakdown and the sma50 diagnostic to `analysis_explore.txt`;
    - writes `entry_picks.json` through `write_picks`;
    - every pick carries the feature, direction, cutoffs and favourable quintiles.

- [ ] **Step 3: Run the tests.**
  `conda run -n miner python -m unittest test.test_pit_features test.test_pit_lift test.test_pit_select test.test_pit_daily`.
  Expected: OK.

- [ ] **Step 4: Run the research.** For each universe in design, explored, mid:
  `PYTHONPATH=../..:../kell_validation conda run -n miner python explore_entries.py run <u>`. Then run `analyze`.
  - Expected: three pkl files, then `analysis_explore.txt` and `entry_picks.json` are written.
  - The counts show no signal with a date ≥ 2018-03-01.

- [ ] **Step 5: Write up.** Append to the kell-stages doc:
  - the per-feature table: pooled lift by quintile, monotone in design/explored, p, picked or not;
  - the counts;
  - the picks;
  - the reminder that F3 is not independent in stage 2.

- [ ] **Step 6: Commit** the code and doc. The outputs stay in `~/miner-data`, not git. Message:
  `feat(pit): stage-1 entry exploration and frozen picks`.

## Final review

A Codex independent review of the whole branch range from 46a2262 to HEAD (`codex exec -s read-only`), against this
plan and the spec.

- Critical and Important findings are fixed with RED→GREEN tests.
- Minor findings are listed for the user.
