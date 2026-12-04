# Momentum Research Program (steps 1–4) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build and run the walk-forward research program: faithful baseline B0, a pre-registered 144-point grid of
the method's flexible rules, six filters tested one at a time with Holm correction, out-of-sample results by market
environment and evidence tier, and a one-shot 12-month holdout.

**Architecture:** First principles. Trades are causal, so each (setup set × simulation setting) is simulated once
over the whole sample and stored as a trade table carrying its parameters; folds are views on that table (ownership
by signal day, training purged by exit date). Only learned inputs (RVOL profile, venue ADV) are refitted per fold.
Everything pre-registered — grid, filters, fold calendar, thresholds, base config — lives in one registry file that
the freeze lock covers. New code goes into `_walkforward.py` (folds, plateau, Holm, environments, verdict) and
`_program.py` (registry parsing, grid/filter specs, trade tables); `_sim.py` gains the uncapped fill.

**Tech Stack:** Python 3.14 / pandas 3 and 3.12 / pandas 2.3, unittest (`DataMiner/test/run.sh`), PyYAML,
Databento minute store, read-only MongoDB `mongogo`.

**Spec:** `docs/superpowers/specs/2026-12-03-momentum-research-program-design.md` — the "Resolutions" and "User
decisions" sections override earlier sections of that document. Phase A spec stays authoritative where both are
silent.

## Global Constraints

- B0 = `orh_minutes 5, reduce_day 4, reduce_frac 0.5, trend_sma 10, rs_min 0.98, impulse_min 0.30`, fill
  `stop_market` (uncapped),
  regime off, `adr_min 0`, gap rule off, no Emax cap, no RVOL, no trend filter; $5 floor, $5M ADDV, costs kept.
- Grid: `orh_minutes {1,5,30}`, `reduce_day {3,4,5}`, `reduce_frac {1/3,1/2}`, `trend_sma {10,20}`,
  `rs_min {0.98,0.99}`, `impulse_min {0.30,0.50}` — 144 points, all reported.
- Plateau: cell eligible with ≥ 20 completed training trades; neighbours differ in one parameter by one step;
  score = median mean-R over cell + eligible neighbours; ties → fewest parameters ≠ B0 → lowest grid index.
- Filters: regime (SPY and QQQ), ADR ≥ 4%, Emax cap (skip if fill > T×(1+max(0.5%, 0.2×ADR20))), gap rule,
  RVOL ≥ 1.5 (closed minutes, fold-local profile), trend leader (close > SMA50 > SMA200, SMA200 > SMA200[t−21],
  close ≥ 0.75×252-high, close ≥ 1.30×252-low). Holm at 5% on confirmatory windows; combination exploratory.
- Folds: train from 2018-05-01 (anchored), 63-session embargo, test windows = calendar half-years from 2020-07-01;
  last pre-holdout window 2025-07-01…2025-11-30; holdout 2025-12-01…2026-11-30. Tier: development < 2023-08-01 ≤
  confirmatory.
- Ownership: trade belongs to the window of its signal day; training uses trades with exit ≤ cutoff; test trades
  held to their real exit.
- Coverage: comparisons use only setups whose entry day has minute bars matching the daily bar; same setup set in
  both arms; daily-proxy trades reported separately.
- Verdict: over all calendar months in the tier (zero-trade months count): lo95 > 0, 2×-cost mean > 0, positive in
  every counted environment (≥ 6 months and ≥ 15 trades) with ≥ 2 counted; < 2 counted → inconclusive.
- Environment of a month: SPY at the prior month end above a rising SMA200 (vs 21 sessions earlier) = bull; below a
  falling one = bear; else range.
- Reports always state: evidence tier, interpretations (labelled), survivorship caveat (results conditional on
  today's universe), R per calendar month, result without top 2 trades, power (bootstrap half-width).
- Databento: estimate first; buy ≤ $15 without asking; above $15 ask. Read-only prod Mongo; tests never touch it;
  never read `Deploy/.env` or `~/.config/databento/key`.
- Freeze and holdout each need the user's go-ahead; holdout runs once.
- Tests green on `miner314` and `miner`; TDD; CRAP < 10; dryer; mutator survivors killed or ruled.

## Review Focus

1. A fold whose training window has no eligible grid cell (< 20 trades everywhere) — falls back to B0, logged; no
   crash. Test: Task 4 `test_no_eligible_cell_falls_back_to_b0`.
2. A trade whose exit is after the training cutoff — excluded from that fold's selection but counted in its own test
   window. Test: Task 4 `test_training_purges_trades_exiting_after_cutoff`.
3. Changing data after a fold's cutoff (prices, minute volume) — that fold's selection and RVOL profile unchanged.
   Test: Task 5 `test_post_cutoff_data_cannot_change_selection`.
4. An environment with too few months or trades, or a holdout with one environment — inconclusive, not pass/fail.
   Test: Task 6 `test_one_counted_environment_is_inconclusive`.
5. A minute that gaps above the trigger — filled at its open with no cap (B0); skipped under the Emax-cap filter.
   Test: Task 1 `test_uncapped_fill_takes_the_gap`.

---

### Task 1: Execution semantics for B0 (uncapped fill) and the trend predicate

**Files:** Modify `dataminer/momentum/_config.py`, `_sim.py`, `_features.py`; Create `_trend.py`;
Test `test/test_momentum_sim.py`, `test/test_momentum_trend.py`.

**Interfaces — Produces:**
- New fill `'stop_market'` in `FILLS` (Phase A's `'emax'` and `'trigger'` keep their exact behaviour, so Phase A
  results stay reproducible). `MomentumConfig.emax_cap: bool = False` (only read by `'stop_market'`),
  `trend_filter: bool = False`.
- `'stop_market'`: entry minute = first allowed minute with high ≥ T' (no Emax condition); fill = max(T', open_j);
  risk check `(fill − stop)/fill ≤ adr20`. With `emax_cap=True` the trade is skipped when that fill >
  `emax_price(T', adr20, cfg)`.
- `add_features` adds `sma200`, `hi252`, `lo252` (NaN unless 252 present). `is_trend_leader(bars, t) -> bool`.

- [ ] **Step 1: failing tests**

```python
def test_uncapped_fill_takes_the_gap(self):  # minute opens 51.00 above T 50.01 → fill 51.00, stop from lows before
def test_uncapped_risk_is_measured_from_the_fill(self):  # (fill − stop)/fill > adr20 → no trade
def test_emax_cap_skips_a_fill_above_emax(self):         # same gap, fill='stop_market', emax_cap=True → None
def test_phase_a_fills_unchanged(self):                  # 'emax' and 'trigger' give the Phase A results
def test_steady_uptrend_is_a_leader(self) / test_each_condition_alone_rejects(self)
def test_short_history_is_not_a_leader(self) / test_missing_session_in_window_is_not_a_leader(self)
def test_bounds_are_inclusive_for_high_and_low(self) / test_sma200_equal_to_21_sessions_ago_is_not_rising(self)
```

- [ ] **Step 2:** run `test_momentum_sim test_momentum_trend` — Expected: failures/ImportError.
- [ ] **Step 3:** implement.
- [ ] **Step 4:** run the full momentum list on both Pythons — Expected: OK.
- [ ] **Step 5:** commit `feat(momentum): uncapped stop-market fill and trend-leader predicate`.

### Task 2: Program registry, grid points and filter specs

**Files:** Create `dataminer/momentum/_program.py`, `examples/momentum_validation/program.yaml`;
Test `test/test_momentum_program.py`.

**Interfaces — Produces:**
- `GridPoint` (frozen dataclass: orh_minutes, reduce_day, reduce_frac, trend_sma, rs_min, impulse_min) with
  `.config(base: MomentumConfig) -> MomentumConfig` and `.setup_key -> tuple[rs_min, impulse_min]`.
- `load_program(path) -> Program` with fields `base: MomentumConfig`, `grid: list[GridPoint]` (fixed order =
  itertools.product over the registry's axis order), `b0: GridPoint`, `filters: dict[str, FilterSpec]`,
  `folds: FoldSpec`, `thresholds` (min_cell_trades 20, holm_alpha 0.05, env_min_months 6, env_min_trades 15,
  min_minute_share), `budget_usd 15`. Unknown keys → `ValueError` naming them.
- `FilterSpec(name, config: dict, regime: str)`; `apply(point_cfg) -> (MomentumConfig, regime)`.
- `neighbours(point, grid) -> list[GridPoint]` (one axis, one step).

- [ ] **Step 1: failing tests** — `test_grid_has_144_points_in_registry_order`, `test_b0_is_a_grid_point`,
  `test_neighbours_differ_in_one_axis_by_one_step` (B0 has exactly 8: orh 1 and 30, day 3 and 5, frac 1/3,
  sma 20, rs 0.99, impulse 0.50), `test_unknown_key_is_refused`,
  `test_filters_map_to_config_and_regime` (emax_cap → `emax_cap=True`; regime → `'both'`; adr → `adr_min=0.04`;
  gap → `gap_rule=True`; rvol → `rvol_min=1.5`; trend → `trend_filter=True`).
- [ ] **Step 2–4:** RED, implement, GREEN.
- [ ] **Step 5:** commit `feat(momentum): research-program registry, grid and filters`.

### Task 3: Coverage set and whole-sample trade tables

**Files:** Modify `_research.py`; add to `_program.py`; Test `test/test_momentum_program.py`.

**Interfaces — Consumes:** Task 1–2, `find_setups`, `simulate_all`, `MinuteSource`.
**Produces:**
- `covered_setups(setups, panel, minutes) -> set[str]` — setup_ids whose entry day has minute bars that pass
  `_matches_daily` (independent of parameters).
- `trade_table(program, universe, minutes, lo, hi) -> DataFrame` — one row per trade for every grid point:
  `point_id, setup_id, ticker, signal_date, entry_date, exit_date, month, r_net, r_net_2x, entry_basis, covered`.
  Setups computed once per `setup_key` (4 sets); simulation 36× per set.
- `filter_table(program, universe, minutes, points: dict[fold_id, GridPoint], lo, hi, profile_for)` — same columns
  plus `filter`, for each fold's selected point with each filter on (RVOL uses `profile_for(cutoff)`).

- [ ] **Step 1: failing tests** — `test_coverage_ignores_parameters`, `test_table_has_one_block_per_point`
  (tiny universe: 144 point_ids present, setups found 4 times — patch-count `find_setups`), `test_exit_date_recorded`.
- [ ] **Step 2–4:** RED, implement, GREEN.
- [ ] **Step 5:** commit `feat(momentum): coverage set and whole-sample trade tables`.

### Task 4: Fold calendar, purging and plateau selection

**Files:** Create `dataminer/momentum/_walkforward.py`; Test `test/test_momentum_walkforward.py`.

**Interfaces — Produces:**
- `Fold(fold_id, train_lo, cutoff, test_lo, test_hi, tier)`; `fold_calendar(sessions, spec) -> list[Fold]`
  (cutoff = 63 sessions before test_lo; tier `'development'` if test_lo < 2023-08-01 else `'confirmatory'`).
- `training_view(table, fold)` (signal in [train_lo, cutoff], exit ≤ cutoff, covered) and
  `test_view(table, fold)` (signal in [test_lo, test_hi], covered).
- `plateau_pick(train: DataFrame, grid, b0, min_trades) -> tuple[GridPoint, dict]` (choice + per-cell scores).

- [ ] **Step 1: failing tests**

```python
def test_calendar_matches_the_spec(self):  # 11 windows, first 2020-07-01, last 2025-07-01..2025-11-30, tiers split at 2023-08-01
def test_training_purges_trades_exiting_after_cutoff(self):
def test_plateau_beats_a_lonely_peak(self):     # isolated +3R cell with poor neighbours loses to a +0.4R plateau
def test_ineligible_cells_are_skipped(self):    # < 20 trades → not chosen, not a neighbour
def test_tie_prefers_closer_to_b0_then_grid_order(self):
def test_no_eligible_cell_falls_back_to_b0(self):
```

- [ ] **Step 2–4:** RED, implement, GREEN.
- [ ] **Step 5:** commit `feat(momentum): walk-forward folds and plateau selection`.

### Task 5: Fold-local learned inputs and filter tests with Holm

**Files:** Modify `_walkforward.py`, `_minute.py`; Test `test/test_momentum_walkforward.py`, `test_momentum_minute.py`.

**Interfaces — Produces:**
- `volume_profile(store, start, end)` already exists; `profile_for(cutoff)` = profile over stored days in
  [sample_start, cutoff]; `VenueDaily.adv` is already causal.
- `filter_increments(base_trades, filter_trades, months, n_boot, seed) -> dict` per filter: paired mean, lo95,
  one-sided bootstrap p = share of draws ≤ 0, using the same months.
- `holm(pvalues: dict[str, float], alpha) -> dict[str, bool]`.

- [ ] **Step 1: failing tests** — `test_post_cutoff_data_cannot_change_selection` (append later bars / later minute
  days to the fixture; fold's pick and profile identical), `test_holm_known_case` (p = 0.01, 0.02, 0.03, 0.2 with
  α 0.05 → pass, pass, pass, fail; and 0.012, 0.013, 0.04 → first two pass), `test_increment_uses_the_same_setups`.
- [ ] **Step 2–4:** RED, implement, GREEN.
- [ ] **Step 5:** commit `feat(momentum): fold-local learned inputs and Holm-corrected filter tests`.

### Task 6: Environments, calendar-month bootstrap and the program verdict

**Files:** Modify `_validate.py`, `_walkforward.py`; Test `test/test_momentum_walkforward.py`, `test_momentum_validate.py`.

**Interfaces — Produces:**
- `block_bootstrap(r, n_boot, seed, months=None)` — when `months` is given, all of them are resampled (zero-trade
  months included; existing callers unchanged).
- `environment_by_month(spy: DataFrame, months) -> dict[Period, str]` ('bull' | 'bear' | 'range').
- `program_verdict(trades, months, envs, thresholds) -> tuple[str, list[str]]` → ('pass'|'fail'|'inconclusive',
  codes: `negative_lo95`, `cost_2x`, `negative_in_<env>`, `too_few_environments`).
- `concentration(trades) -> dict` (mean without top 2, R per calendar month).

- [ ] **Step 1: failing tests** — `test_zero_trade_months_dilute_the_interval`, `test_environment_rules`
  (rising/falling SMA200 cases), `test_pass_needs_all_counted_envs_positive`, `test_one_counted_environment_is_inconclusive`,
  `test_negative_lo95_fails_even_with_good_envs`.
- [ ] **Step 2–4:** RED, implement, GREEN.
- [ ] **Step 5:** commit `feat(momentum): environments, calendar-month bootstrap and program verdict`.

### Task 7: Program runner, report and guards

**Files:** Create `examples/momentum_validation/program.py`; Modify `_runner.py` (report sections, lock);
Test `test/test_momentum_runner.py`.

**Interfaces — Produces:** CLI `program.py --snapshot S --minutes M --out ~/miner-data/momentum-program
(--develop | --freeze | --holdout)`. `--develop`: tables, folds, picks, filters, controls (donchian_20, rs_trend with
B0 entry) → `develop/report.md` + parquet tables; no holdout dates read beyond 2025-11-30. `--freeze`: lock =
sha256 of program.yaml + config + commit + minute digest of the develop run. `--holdout`: refuses unless frozen,
unfinished, coverage ≥ `min_minute_share` and no never-bought days; runs the frozen point + filters once; writes
`holdout.done`. Report sections: tier labels, grid table (144 rows per tier), fold picks, filter table with Holm,
environments, verdict, power, concentration, controls, interpretations, survivorship caveat, minute digest.

- [ ] **Step 1: failing tests** — `test_develop_never_reads_holdout_dates` (fixture panel with poisoned holdout rows
  → identical develop output), `test_holdout_refuses_without_freeze`, `test_holdout_runs_once`,
  `test_report_lists_every_grid_point_and_caveat`.
- [ ] **Step 2–4:** RED, implement, GREEN; full suite both Pythons; crapper, dryer, mutator on `_program.py
  _walkforward.py _sim.py`.
- [ ] **Step 5:** commit `feat(momentum): research-program runner, report and guards`.

### Task 8: Snapshot, data and the development run (user checkpoint)

- [ ] **Step 1:** rebuild the snapshot (`build_snapshot.py`, read-only). Expected: new hash; restore_failed share ≈ 0.
- [ ] **Step 2:** extend `fetch_minutes.py` with `--program program.yaml` (plans the union of all grid points'
  and filters' entry days plus controls, and venue daily for RVOL); dry run. Expected: an estimate. ≤ $15 → buy with
  `--budget 15`; above → stop and ask.
- [ ] **Step 3:** `program.py --develop`. Expected: report with all sections.
- [ ] **Step 4:** report to the user in Chinese (B0, chosen points, filters after Holm, environments, tiers).
  Stop: freeze needs approval.

### Task 9: Freeze, holdout and results (each on the user's go-ahead)

- [ ] **Step 1 (approval):** `--freeze`; commit `chore(momentum): freeze research program <hash>`.
- [ ] **Step 2 (approval):** `--holdout`, once.
- [ ] **Step 3:** `docs/plans/2026-12-xx-momentum-program-results.md`; commit `docs(momentum): research-program results`.
  Step 5 of the user's method (risk and production) only after a pass, with its own design.
