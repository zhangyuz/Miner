# Kell Loose Exits Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Measure whether longer trails and holding caps (horizons A = 60, B = 120 and C = no cap)
raise net R per trade over E0. Pick a trail per horizon on `design` + `explored`, confirm it on
`mid` + `fresh`, and report how trade frequency and concurrent positions change.

**Architecture:** Pure functions live in a new `dataminer/swing/_kell_loose.py`:

- the exit simulator;
- the pick and the verdict;
- per-stage policies under one trade per ticker at a time;
- concurrency and tail share.

A runner stores every signal × 8 exits per universe in one pass. Choosing the trades
(the paired E0 set, realistic per exit, realistic per horizon policy) happens afterwards in the
analysis, so the confirmation needs no second pass over Mongo. The analysis has two commands:

- `explore` writes `picks.json` from design + explored only, and refuses to overwrite it;
- `confirm` reads it and judges mid + fresh.

**Tech Stack:** Python 3.14 (env `miner`), numpy, pandas 3, scipy, unittest.

**Spec:** `docs/superpowers/specs/2026-12-06-kell-loose-exits-design.md`

## Global Constraints

- Read-only production Mongo for the runner; tests use no Mongo and no Redis.
- No production, email, tracking or deploy change. `_kell.py` is untouched.
- Signal dates `START` (2000-01-01) … `END = 2026-05-31`.
- Grid: trails `ema20`, `sma50` (= min(EMA20, SMA50)) × caps 30, 60, 120, None.
  `HORIZONS = {'A': 60, 'B': 120, 'C': None}`.
- Fills, exactly as in E0:
  - the stop fills intraday at min(stop, open);
  - a trail close sells at the next open;
  - the cap sells at the next open after the close of bar `i + cap`.
- Holm over 6 decisions at 10%; `min_changed = 30` mid trades.
- Output `~/miner-data/research/kell_loose_exits/`.
- Commit trailer:
  `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>` and
  `Claude-Session: https://claude.ai/code/session_01KBk7g4XxsRJbdVmvjAVU3v`.

## Review Focus

1. **NaN SMA50 on early bars.** min(EMA20, NaN) must fall back to EMA20 (use `np.fmin`).
   NaN must not mean "never trail". Test: `test_sma50_nan_falls_back_to_ema20` (Task 1).
2. **No-cap trades that run to the end of the data.** These must return `reason='open'`, never
   a fill on the last bar. Test: `test_no_cap_runs_to_data_end_is_open` (Task 1).
3. **`picks.json` written twice, or missing at confirm.** `explore` refuses to overwrite it.
   `confirm` fails with a clear message when it is missing. Test:
   `test_write_picks_refuses_overwrite` (Task 2).
4. **A mixed per-stage policy.** A crossback that fires while a pop is held under `sma50/120`
   must be skipped until the pop's own exit bar. Test: `test_policy_blocks_with_stage_exit`
   (Task 2).
5. **Unfinished under any exit.** The paired set drops the trade from all 8 exits, including
   E0. Test: `test_paired_set_drops_unfinished_everywhere` (Task 2).

---

### Task 1: Loose exit simulator

**Files:**
- Create: `DataMiner/dataminer/swing/_kell_loose.py`
- Test: `DataMiner/test/test_kell_loose.py`

**Interfaces:**
- Consumes: `ExitResult`, `trade_r` from `_kell_research`; `MIN_RISK_ATR` from `_kell`.
- Produces:
  - `TRAILS = ('ema20', 'sma50')`, `CAPS = (30, 60, 120, None)`,
    `HORIZONS = {'A': 60, 'B': 120, 'C': None}`;
  - `GRID: tuple[str, ...]` — names `f'{trail}/{cap or "none"}'`, E0 = `'ema20/30'`;
  - `parse(name) -> tuple[str, Optional[int]]`;
  - `loose_exit(o, lo, c, ema20, sma50, atr, i: int, stop: float, trail: str,
    cap: Optional[int]) -> ExitResult`.

- [ ] **Step 1: Write the failing tests** in `test_kell_loose.py`:
  - `test_e0_parity_with_trade_r`: on 300 seeded random walks, call `kell_frame(…, None, None,
    None)` and take every bar with `i >= 250`. `loose_exit(..., 'ema20', 30)` must equal
    `trade_r` on (ret, risk) within 1e-12, with NaN equal to NaN.
  - `test_sma50_holds_through_ema20_break`: the close goes below EMA20 but stays above SMA50
    while EMA20 > SMA50. `ema20/60` exits at the next open; `sma50/60` holds and exits on the
    first close below SMA50, with `reason == 'trail'`.
  - `test_sma50_trail_is_min_of_both`: the signal closes above EMA20 but below SMA50. Under
    `sma50`, the trade sells on the first close below EMA20, the same bar as `ema20`.
  - `test_sma50_nan_falls_back_to_ema20`: SMA50 is NaN on every bar. `sma50/60` must equal
    `ema20/60`.
  - `test_cap_time_exit`: the close never breaks the trail. Cap 60 gives `exit == i + 61` and
    `reason == 'time'`. Cap 120 gives `exit == i + 121`.
  - `test_no_cap_runs_past_120`: the trail breaks at `i + 200`, so `exit == i + 201` and
    `reason == 'trail'`.
  - `test_no_cap_runs_to_data_end_is_open`: the trail never breaks, so `reason == 'open'`,
    `exit == -1` and ret is NaN.
  - `test_stop_fills_at_min_stop_open`: a gap below the stop fills at the open, with
    `reason == 'stop'`.
  - `test_skipped_within_quarter_atr`: entry − stop < 0.25 ATR gives `reason == 'skipped'`.
  - `test_unknown_trail_raises`: `ValueError`.

- [ ] **Step 2: Run** `cd DataMiner && python -m pytest test/test_kell_loose.py -q`.
  Expected: errors on import (`_kell_loose` missing).

- [ ] **Step 3: Implement** `loose_exit` in `_kell_loose.py`. Use E0's bar loop: for `j` from
  `i + 1` to `min(i + cap, n − 1)`, or to `n − 1` when the cap is None. On each bar:
  - check the stop first;
  - then check `c[j] < line[j] or j == i + cap`, where `line` = ema20, or
    `np.fmin(ema20, sma50)`;
  - on a sell at `j + 1 >= n`, return `'open'`.

  Write `parse` and `GRID` from `TRAILS × CAPS`.

- [ ] **Step 4: Run** the same command. Expected: all pass.

- [ ] **Step 5: Commit** `feat(kell): loose exit simulator — EMA20/SMA50 trail, 30/60/120/no cap`.

### Task 2: Selection, verdicts, policies, concurrency

**Files:**
- Modify: `DataMiner/dataminer/swing/_kell_loose.py`
- Test: `DataMiner/test/test_kell_loose.py`

**Interfaces:**
- Consumes: Task 1 names; `one_at_a_time` (`_kell`); `clustered_mean`, `holm` (`_kell_research`).
- Produces:
  - Signal table `S`: one row per (universe, ticker, i, exit). Columns are `universe`,
    `ticker`, `i`, `date` (signal), `stage`, `exit` (name), `exit_bar`, `exit_date`
    (NaT if open), `reason`, `ret`, `risk`, `net_r`, `dv`. `entry_date` is the next bar's date.
  - `paired_set(S) -> DataFrame`. It keeps the trades E0 takes under one trade per ticker at a
    time over the combined stream. It then drops each such trade whose reason is not in
    `('stop', 'trail', 'time')` under any exit. It returns those rows for all exits, with
    `r0` (E0 net R) and `dr = net_r − r0`.
  - `policy_trades(S, policy: dict[str, str]) -> DataFrame`. `policy` maps stage → exit name.
    For each ticker, each signal uses its own stage's exit. Unfinished signals have exit −1.
    `one_at_a_time` runs over the combined stream, and the taken rows are returned.
  - `pick_trails(d) -> dict[str, dict[str, str]]`, `{horizon: {stage: exit name}}`. For each
    stage, compare `ema20/<cap>` with `sma50/<cap>` on the pooled mean `dr` of `d` (the caller
    passes design + explored). The larger wins; ties go to `ema20`; negatives are still picked.
  - `write_picks(picks, path)`: raises `FileExistsError` if `path` exists.
    `read_picks(path)`: raises `FileNotFoundError` with the message
    `"run loose_analyze.py explore first"`.
  - `confirm_verdicts(d, picks, alpha=0.10, min_changed=30) -> DataFrame`. One row per
    (horizon, stage), 6 in all, with these columns:
    - `exit`, `dr_mid`, `t_mid`, `dr_fresh`, `t_fresh`;
    - `changed_mid`, the count of mid rows with `dr != 0`;
    - `dr_pool` and `t_pool` (mid + fresh, month-clustered);
    - `p = norm.sf(t_pool)`;
    - `holm`, over the 6;
    - `verdict`: `'ADOPT'`, `'reject'` or `'too few to judge'`;
    - `failed`.
  - `concurrency(trades, days: pd.DatetimeIndex) -> tuple[float, float]`. Mean and 95th
    percentile over `days` of the number of trades with `entry_date <= day <= exit_date`.
  - `top_share(r, q=0.05) -> float`. The sum of the top `ceil(q·n)` values of `r` over
    `r.sum()`.

- [ ] **Step 1: Write the failing tests:**
  - `test_paired_set_drops_unfinished_everywhere`: a trade open under `ema20/none` is missing
    from every exit, `ema20/30` included.
  - `test_paired_set_uses_e0_one_at_a_time`: a second signal inside E0's holding window is
    absent, even if a looser exit would have taken it.
  - `test_policy_blocks_with_stage_exit`: the policy is
    `{'wedge_pop': 'sma50/120', 'ema_crossback': 'ema20/120'}`. The pop exits at bar 80 under
    `sma50/120`, so a crossback at bar 40 is skipped and a crossback at bar 85 is taken.
  - `test_pick_larger_mean_and_tie_to_ema20`, and `test_pick_when_both_negative`.
  - `test_write_picks_refuses_overwrite`, and `test_read_picks_missing_message`.
  - `test_confirm_adopt_requires_both_universes`. With `dr_mid > 0` but `dr_fresh < 0`, the
    verdict is `'reject'` and `'fresh>0'` is in `failed`. With fewer than 30 changed mid
    rows, the verdict is `'too few to judge'`. With large positive dr in both, it is `'ADOPT'`.
  - `test_concurrency_counts_overlap`. Two trades overlap on 2 of 5 days, so the
    mean = (1+2+2+1+0)/5 and p95 = 2.
  - `test_top_share`: `top_share([10, 1, -1, -2, …20 values])` matches a hand computation.

- [ ] **Step 2: Run** `python -m pytest test/test_kell_loose.py -q`. Expected: new tests fail
  on missing names.

- [ ] **Step 3: Implement** the functions above.

- [ ] **Step 4: Run** `python -m pytest test/test_kell_loose.py test/test_kell_exits.py
  test/test_kell_research.py test/test_swing_kell.py -q`. Expected: all pass.

- [ ] **Step 5: Commit** `feat(kell): loose-exit picks, verdicts, per-stage policies, concurrency`.

### Task 3: Runner, analysis, full run, results

**Files:**
- Create: `DataMiner/examples/kell_validation/loose_exits.py` (runner)
- Create: `DataMiner/examples/kell_validation/loose_analyze.py` (`explore` | `confirm` | `report`)
- Modify: `docs/plans/2026-12-01-kell-stages.md` (append the results section)

**Interfaces:**
- Consumes: Tasks 1 and 2; `frames`, `universe`, `START` from `validate.py`; `kell_frame`,
  `relative_strength_rank`, `market_uptrend`; `cost_per_side`, `net_r`.
- Produces:
  - `signals_{u}.pkl`, the table `S` for each universe;
  - `picks.json`;
  - `analysis_explore.txt`, `analysis_confirm.txt`.

- [ ] **Step 1: Runner** `python loose_exits.py design|explored|mid|fresh [--limit N]`. Signal
  frames are built as in `exit_rules.py`. Signals are pop | crossback with
  START ≤ date ≤ END. Every signal × `GRID` goes through `loose_exit`. The runner asserts that
  E0 parity with `trade_r` is below 1e-12, prints the share of pops closing below SMA50 at the
  signal, and writes `signals_{u}{suffix}.pkl`.

- [ ] **Step 2: Smoke** `python loose_exits.py design --limit 40 --out /private/tmp/claude-501/s/172480885086/scratchpad/loose`.
  Expected: prints parity < 1e-12, writes the pickle.

- [ ] **Step 3: Analysis.**
  - `explore`:
    - read design and explored only;
    - `paired_set` gives the grid table: per exit × stage × universe, the metrics listed in the
      spec's "Reported" section, and period ΔR;
    - `pick_trails` and `write_picks`.
  - `confirm`:
    - `read_picks`;
    - read mid and fresh;
    - `confirm_verdicts` first;
    - then the full grid table for mid and fresh as diagnostics;
    - then the horizon policies (`policy_trades`) on all four universes beside E0: trades per
      year, total R, mean R, hold, R per session, and concurrency on the ^SPX trading days
      START…END.
  - Smoke both on the limit-40 pickles of all four universes in the scratchpad directory.

- [ ] **Step 4: Commit** `feat(kell): loose-exits runner and analysis`.

- [ ] **Step 5: Full run.** Run the four universes into `~/miner-data/research/kell_loose_exits/`.
  The log goes to `run_2026-12-06.log`. Then run `explore`, and only then `confirm`, both
  tee'd to their analysis files. Expected: parity < 1e-12 everywhere, and a dropped count is
  reported.

- [ ] **Step 6: Results doc.** Append `## Loose exits test (2026-12-06)` to
  `docs/plans/2026-12-01-kell-stages.md`, covering:
  - the picks;
  - the verdict table;
  - the horizon comparison: trades per year, concurrency, R per trade, total R;
  - what the user is asked to decide.

  Commit `docs(kell): loose exits test results`.
