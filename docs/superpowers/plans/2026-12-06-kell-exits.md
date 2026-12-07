# Kell exits Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Measure whether the book's exits (E1 ignition-bar stop, E2 reconfirmation stop, E3
adaptive trail, E4 all three) raise the average net R of the production Kell trades. Judge
each against the pre-registered adoption rules.

**Architecture:**

- `exit_trade`, a pure exit simulator, lives in `dataminer/swing/_kell_research.py`, beside
  `trade_r`.
- `paired_verdicts`, a pure decision function, lives there too.
- Two research scripts, `examples/kell_validation/exit_rules.py` and `exit_analyze.py`, run
  the universes and apply the decisions.
- Production `_kell.py` is not touched.

**Tech Stack:** Python 3.14 (conda env `miner`), numpy, pandas 3, scipy, unittest via
`test/run.sh`.

**Spec:** `docs/superpowers/specs/2026-12-06-kell-exits-design.md`

## Global Constraints

- Read-only production Mongo for research scripts. Tests use no Mongo and no Redis.
- No production, deploy or e-mail change. `_kell.py`, `_scan.py` and the e-mail are untouched.
- Never run `test/test_wedge_pop.py` or `test/test_ishare_scraper.py`.
- R is always measured against the *initial* risk `(entry − initial stop) / entry`, net of
  `cost_per_side(dv[i])` on each side, as in `match_controls`.
- E0 must reproduce `trade_r` (return and risk) and the `kell_trade_exits` exit bar exactly.
- Constants are fixed by the spec:
  - ignition range ≥ 1.5 × ATR[j−1], or `rvol ≥ 2.0` (= `POP_RVOL`);
  - rest ≥ 3 sessions;
  - extension close ≥ EMA10 + 2.0 × ATR;
  - `MAX_HOLD` = 30;
  - Holm family = 8 decisions at α = 10%;
  - at least 30 changed `mid` trades per decision.
- Outputs go to `~/miner-data/research/kell_exits/`.
- The momentum holdout (2025-12..2026-11) is not touched.
- **Ordering (user, 2026-12-06):** Task 5 (full run and write-up) starts only after the
  independent whole-branch review of Tasks 1–4 is clean.

## Review Focus

1. **Same-bar ordering.** On bar `j`, the stop check comes first, then the close signal,
   then the ratchet updates. A ratchet set on `j` must never stop out bar `j` itself.
2. **Gaps through a raised stop.** A gap fills at `open[j]`, and the reason is `ratchet`, not
   `stop`.
3. **Zero-range bars.** For `high == low`, clv is undefined, so the bar is not an ignition
   bar and must not raise an error.
4. **Unfinished trades in the realistic check.** An unfinished trade under one rule must not
   block later signals (exit −1, as `one_at_a_time` expects). The paired set drops trades
   unfinished under any rule.
5. **Universes with an empty stage, or < 2 months of rows.** The analysis must print `nan`
   or "too few to judge", not crash.

Tests pinning 1–3 are in Task 1, and 5 is in Task 2. Item 4 is checked in Task 3, Step 3.

---

### Task 1: `exit_trade` simulator

**Files:**
- Modify: `DataMiner/dataminer/swing/_kell_research.py` (append after `net_r`)
- Test: `DataMiner/test/test_kell_exits.py` (new)

**Interfaces:**
- Consumes: `MAX_HOLD`, `MIN_RISK_ATR`, `POP_RVOL` from `._kell`; `kell_frame` columns
  `open, high, low, close, ema10, ema20, atr, rvol`.
- Produces:
  - `class ExitBars(NamedTuple)`: `open, high, low, close, ema10, ema20, atr, rvol`, each an
    `np.ndarray` of float.
  - `def exit_bars(frame: DataFrame) -> ExitBars`.
  - `class ExitResult(NamedTuple)`: `ret: float` (gross), `risk: float`, `exit: int` (−1 if
    none), `reason: str`. The reason is one of `'stop'`, `'ratchet'`, `'trail'`, `'time'`,
    `'open'`, `'skipped'`.
  - `def exit_trade(b: ExitBars, i: int, stop: float, rule: str) -> ExitResult`.
  - `RULES = ('E0', 'E1', 'E2', 'E3', 'E4', 'wedge_drop', 'ema10')`.
  - `DECIDED = ('E1', 'E2', 'E3', 'E4')`.
  - The constants `IGNITION_RANGE_ATR = 1.5`, `REST_SESSIONS = 3` and
    `EXTENSION_ATR = 2.0`.

Algorithm, which neither the signature nor the tests determine:

```
entry = open[i+1]; skip ('skipped', nan, nan, -1) unless entry - stop >= MIN_RISK_ATR * atr[i]
risk = (entry - stop) / entry; initial = stop; H, h = high[i], i; extended = False
for j in i+1 .. min(i+MAX_HOLD, n-1):
    if low[j] <= stop: return (min(stop, open[j]) / entry - 1, risk, j, 'stop' if stop == initial else 'ratchet')
    trail = close[j] < ema20[j]                          # E0, E1, E2
            close[j] < ema10[j] or trail if extended     # E3, E4 (extended from an EARLIER bar)
            close[j] < ema10[j]                          # ema10
            close[j] < min(ema10[j], ema20[j])           # wedge_drop
    if trail or j == i + MAX_HOLD:
        j+1 < n ? (open[j+1]/entry - 1, risk, j+1, 'trail' if trail else 'time') : open result
    # updates known at j's close, effective from j+1
    E1/E4: ignition(j) -> stop = max(stop, low[j])
    E2/E4: if high[j] > H: (if j - h - 1 >= REST_SESSIONS: stop = max(stop, min(low[h+1:j]))); H, h = high[j], j
    E3/E4: if close[j] >= ema10[j] + EXTENSION_ATR * atr[j]: extended = True
return open result ('open', nan, nan, -1)
ignition(j) = close[j] > close[j-1] and high[j] > low[j] and (close[j]-low[j])/(high[j]-low[j]) >= 0.5
              and (high[j]-low[j] >= IGNITION_RANGE_ATR * atr[j-1] or rvol[j] >= POP_RVOL)
```

Unknown rule → `ValueError`.

- [ ] **Step 1: Write the failing tests** in `test/test_kell_exits.py`.

  Use the helper `bars(o, h, l, c, ema10=None, ema20=None, rvol=None)`. Defaults: ATR is 1.0
  everywhere, `ema10` and `ema20` are 0 (no trail), and `rvol` is 1.0. Array entries are
  per bar. Signal bar `i = 0` in every test.

  - `test_e0_matches_trade_r_and_production_exit`:
    - Build 300 seeded random walks (`np.random.default_rng(7)`), 80 bars each.
    - Use `kell_frame(..., market_ok=None, rs_rank=None, market_close=None)` on each walk.
    - For every bar `i` with a finite ATR, and stop `low[i] − 0.5·atr[i]`:
      - `exit_trade(exit_bars(f), i, stop, 'E0')` gives `(ret, risk)` equal to
        `trade_r(o, lo, c, e20, atr, i, stop)`, with both NaN together;
      - its `exit` equals `kell_trade_exits(f, stops=full_array)[1][i]` whenever the
        return is finite.
  - **`test_ignition_bar_raises_stop_from_next_bar`.** Stop 95, five bars:

    | Bar | O | H | L | C |
    |---|---|---|---|---|
    | 0 | 100 | 101 | 99 | 100 |
    | 1 | 100 | 103 | 100 | 102.5 |
    | 2 | 102 | 102 | 99.5 | 101 |
    | 3 | 101 | 101 | 100.5 | 101 |
    | 4 | 101 | 101 | 101 | 101 |

    Set `ema20[3] = 200`. Expected:
    - E1 → `exit=2`, `reason='ratchet'`, `ret ≈ 0.0`, `risk ≈ 0.05`;
    - E0 → `exit=4`, `'trail'`, `ret ≈ 0.01`.
  - **`test_ignition_by_volume_alone`:** as above, but bar 1 is H101 L100 C100.8, with
    `rvol[1] = 2.0`. Expected: E1 exits at bar 2, `'ratchet'`.
  - **`test_not_ignition_below_both_thresholds`:** bar 1 is H101.4 L100 C101.2, with
    `rvol[1] = 1.9`. Expected: E1 equals E0.
  - **`test_down_close_or_zero_range_is_not_ignition`:**
    - bar 1 is C99.5 with `rvol 3`;
    - separately, bar 1 is O=H=L=C=100.5 with `rvol 3`.
    - Both cases: E1 equals E0, with no error.
  - No separate "stop only rises" test. A bar that survives the stop check always has its
    low above the stop, so a new ignition low or pivot low is never lower than the stop.
    `max` is defensive and stays in the code.
  - **`test_reconfirmation_raises_to_pivot_low`.** Stop 90. Ranges stay under 1.5 ATR and
    `rvol` stays 1, so no bar is an ignition bar. This holds in every E2 and E3 fixture.

    | Bar | H | L | C (= O) |
    |---|---|---|---|
    | 0 | 100 | 99 | 99.5 |
    | 1 | 105 | 104 | 104.5 |
    | 2 | 104 | 103 | 103.5 |
    | 3 | 103 | 102 | 102.5 |
    | 4 | 103.5 | 102.5 | 103 |
    | 5 | 106 | 105 | 105.5 |
    | 6 | 106 | 101.9 (O 104) | — |

    Expected: E2 → `exit=6`, `'ratchet'`, at 102 (the pivot low of bars 2–4).
  - **`test_reconfirmation_needs_three_rest_sessions`:** rest of only bars 2–3, breakout at
    bar 4 (H106), and bar 5 has L101.9. Expected: E2 is not stopped at bar 5.
  - **`test_reconfirmation_repeats`:**
    - Continue the first E2 case, but bar 6 has L104.
    - Bars 6–8 have highs ≤ 106 and lows 104, 103.5 and 104.5.
    - Bar 9 has H107.
    - Bar 10 has L103.4 and O105. Expected: exit at bar 10, at 103.5.
  - **`test_adaptive_trail_switches_after_extension`:**
    - Bar 1: C105 with `ema10[1] = 102` (105 ≥ 102 + 2).
    - Bar 2: C103 with `ema10[2] = 103.5` and `ema20[2] = 100`.
    - Expected: E3 → `exit=3`, `'trail'`. E0 is not exited at bar 3.
  - **`test_adaptive_trail_inactive_without_extension`:** bar 1 has C103 with
    `ema10[1] = 102`. Expected: E3 equals E0.
  - **`test_combined_equals_each_part_when_others_inactive`:** in each of the E1, E2 and
    E3 fixtures above, `exit_trade(..., 'E4')` equals that part's result.
  - **`test_wedge_drop_needs_close_below_both_emas`:** bar 2 has C101 with
    `ema20[2] = 101.5` and `ema10[2] = 100.5`. Expected:
    - E0 exits at bar 3, `'trail'`;
    - `wedge_drop` does not exit at bar 3.
  - **`test_time_cap_for_every_rule`:** 33 flat bars (O=H=L=C=100, bar 0 at 100), stop 95.
    Expected: every rule in `RULES` → `exit=31`, `'time'`.
  - **`test_open_and_skipped`:**
    - Three flat bars → `'open'`, with NaN `ret`.
    - Entry 95.2 against stop 95 with ATR 1 → `'skipped'`.
  - **`test_unknown_rule_raises`:** `ValueError`.

- [ ] **Step 2: Run the tests and verify they fail.**

  Run: `cd DataMiner && PYTHON=/Users/yuz/bin/conda/envs/miner/bin/python test/run.sh test_kell_exits`

  Expected: ERROR, `ImportError: cannot import name 'exit_trade'`.

- [ ] **Step 3: Implement** `ExitBars`, `exit_bars`, `ExitResult`, `exit_trade`, `RULES`,
  `DECIDED` and the constants in `_kell_research.py`, following the algorithm above.
  Update the module docstring with one line on exits.

- [ ] **Step 4: Run the tests and verify they pass.**

  Run: `PYTHON=... test/run.sh test_kell_exits test_kell_research test_kell_book test_swing_kell`

  Expected: OK. The earlier 53 tests plus the new ones all pass.

- [ ] **Step 5: Commit.**

  `git add DataMiner/dataminer/swing/_kell_research.py DataMiner/test/test_kell_exits.py`

  Message: `feat(kell): exit simulator for the book's sell rules (E0-E4)`

### Task 2: `paired_verdicts`

**Files:**
- Modify: `DataMiner/dataminer/swing/_kell_research.py`
- Test: `DataMiner/test/test_kell_exits.py`

**Interfaces:**
- Consumes: `clustered_mean`, `holm` from the same module; `DECIDED` from Task 1.
- Produces: `def paired_verdicts(d: DataFrame, alpha: float = 0.10, min_changed: int = 30) -> DataFrame`.
  - **Input:** one row per (universe, stage, rule, trade). Columns are `universe`, `stage`,
    `rule`, `date` (Timestamp), `ticker` and `dr` (net R(rule) − net R(E0)). Only rules in
    `DECIDED` are used.
  - **Output:** one row per (stage, rule) with these columns:
    - `dr_design`, `dr_mid`, `dr_explored`, `dr_fresh`, and `t_design` … `t_fresh`
      (month-clustered);
    - `changed_mid` (count of `dr != 0` in mid);
    - `t_pool` and `p` (one-sided `stats.norm.sf(t_pool)` over design+mid rows,
      month-clustered; `p = 1.0` when not finite);
    - `holm` (bool, over all output rows);
    - `verdict`: `'ADOPT'`, `'reject'` or `'too few to judge'`;
    - `failed` (list of failed check names);
    - `chosen` (bool): for each stage, `True` on the ADOPT row with the largest pooled mean
      ΔR.
  - **Checks:** `design>0`, `mid>0`, `explored|fresh>0` (any present universe > 0) and
    `Holm`. `changed_mid < min_changed` gives `'too few to judge'`.

- [ ] **Step 1: Write the failing tests.**

  Synthetic frame, `rng(3)`:
  - Dates are month-ends 2005–2020, so there are more than 100 months.
  - Each universe has 400 trades per (stage, rule).
  - `dr` = shift + N(0, 0.3).

  The tests:
  - `test_clear_gain_is_adopted_and_chosen`: shift +0.10 everywhere for `wedge_pop`/`E1`,
    and 0 elsewhere. Expected: that row is `'ADOPT'` and `chosen`. Every other row is
    `'reject'` and not chosen.
  - `test_negative_mid_rejects`: shift +0.10 except −0.10 in `mid`. Expected: `'reject'`,
    with `'mid>0'` in `failed`.
  - `test_few_changed_trades_too_few_to_judge`: in mid, only 20 rows are non-zero.
    Expected: `'too few to judge'`.
  - `test_holm_uses_all_eight`: eight rows whose `p` values are known. Expected: `holm`
    matches `holm(dict_of_p, 0.10)`.
  - `test_missing_universe_or_stage_is_nan_not_error`: drop `fresh` and every
    `ema_crossback` row. Expected: it returns rows for `wedge_pop` only, with
    `dr_fresh` NaN and no exception.

- [ ] **Step 2: Run the tests and verify they fail.**

  Run: `PYTHON=... test/run.sh test_kell_exits`

  Expected: ImportError for `paired_verdicts`.

- [ ] **Step 3: Implement** `paired_verdicts` as specified.

- [ ] **Step 4: Run the tests and verify they pass.** Run the same four modules as Task 1.
  Expected: OK.

- [ ] **Step 5: Commit.**

  Message: `feat(kell): paired exit verdicts with Holm over eight decisions`

### Task 3: runner `exit_rules.py`

**Files:**
- Create: `DataMiner/examples/kell_validation/exit_rules.py`

**Interfaces:**
- Consumes:
  - `validate.START`, `validate.frames` and `validate.universe`;
  - `kell_frame`, `relative_strength_rank`, `market_uptrend`, `kell_trade_exits` and
    `one_at_a_time`;
  - `exit_bars`, `exit_trade`, `RULES`, `trade_r` and `net_r`;
  - `cost_per_side` from `dataminer.momentum`.
- Produces two pickles: `~/miner-data/research/kell_exits/exits_{which}{suffix}.pkl` and
  `..._realistic.pkl`.
  - **Paired file.** One row per (trade, rule), with columns `universe`, `stage`, `rule`,
    `ticker`, `date`, `i`, `ret`, `risk`, `net_r`, `exit`, `reason`, `hold`
    (= `exit − i`) and `dv`.
  - **Realistic file.** One row per (rule, trade taken under that rule's one-at-a-time),
    with the same columns.

What the runner does:

- **Frames.** Production frames: `kell_frame(raw, market_ok=market_uptrend(spx), rs_rank=ranks[t], market_close=spx)`.
- **Signals.** `wedge_pop | ema_crossback`, with `date >= START`.
- **Initial stop.** The `stop` column.
- **Trade set.** `one_at_a_time(signals, kell_trade_exits(kf, cost=0)[1])`.
- **Rules.** Each taken trade goes through every rule in `RULES`.
- **Unfinished trades.** A trade whose result under any rule is `'open'` or `'skipped'` is
  dropped from the paired file, for all rules.
- **E0 parity.** E0 must equal `trade_r` on every trade (`assert` max abs difference < 1e-12).
- **Realistic check.** For each rule:
  - compute `exit_trade` on every signal bar;
  - build the exits array, with −1 when unfinished;
  - apply `one_at_a_time`;
  - store the finished trades.
- **Usage:** `python exit_rules.py design|mid|explored|fresh [--limit N] [--out DIR]`.
- **Print:** tickers and seconds, plus mean net R per (stage, rule).

- [ ] **Step 1: Write the script** as described.
- [ ] **Step 2: Smoke run.**

  Run: `cd DataMiner/examples/kell_validation && PYTHONPATH=../.. /Users/yuz/bin/conda/envs/miner/bin/python exit_rules.py design --limit 40`

  Expected:
  - the E0 parity assert passes;
  - two pickles are written, with the `_limit40` suffix;
  - the printed E0 mean R is finite;
  - every rule has the same paired trade count per stage.
- [ ] **Step 3: Check Review Focus 4.**

  In a one-liner over the realistic pickle, every (rule) group has `reason` in
  {stop, ratchet, trail, time}, with no `open` or `skipped`. Its E0 trade count equals the
  paired E0 count, plus the trades dropped as unfinished under other rules.
- [ ] **Step 4: Commit.** Message: `feat(kell): exit-rules research runner (paired + realistic)`.

### Task 4: analysis `exit_analyze.py`

**Files:**
- Create: `DataMiner/examples/kell_validation/exit_analyze.py`

**Interfaces:**
- Consumes: the Task 3 pickles; `paired_verdicts`, `clustered_mean` and `DECIDED`.
- Produces: printed report sections, in order.
  1. **Per rule × stage × universe:**
     - n, mean R(E0), mean R(rule), ΔR (t), median ΔR;
     - % changed, mean hold, R per hold session, win rate, % ≥ 3R;
     - ΔR by sub-period (00–12, 13–19, 20–26).
  2. **Verdicts:** the `paired_verdicts` table.
  3. **Ticker-clustered cross-check:** pooled design+mid ΔR t, clustered by ticker.
  4. **Realistic check:** n, mean R and total R per rule × stage × universe.
  5. **Diagnostics:** `wedge_drop` and `ema10`, as ΔR vs E0 and the count of changed exit
     days; exit-reason shares per rule.

  Usage: `python exit_analyze.py [--suffix _limit40] [--out DIR]`. It reads whichever
  universes exist.

- [ ] **Step 1: Write the script.**
- [ ] **Step 2: Run it on the smoke output.**

  Run: `PYTHONPATH=../.. /Users/yuz/bin/conda/envs/miner/bin/python exit_analyze.py --suffix _limit40`

  Expected:
  - all five sections print;
  - with only `design` present, the verdicts read "too few to judge", or `reject` with
    `mid>0` failed;
  - there is no exception.
- [ ] **Step 3: Commit.** Message: `feat(kell): exit-rules analysis and verdicts`.

**Gate:** the whole-branch independent review runs here. Fix its Critical and Important
findings before Task 5.

### Task 5: full run and write-up (after the review is clean)

**Files:**
- Modify: `docs/plans/2026-12-01-kell-stages.md` (append the section `## Exits test (2026-12-06)`)

- [ ] **Step 1: Run all four universes,** in the background, with no timeout:
  `for u in design mid explored fresh; do python exit_rules.py $u; done`

  Expected: four paired and four realistic pickles. Each run passes the E0 parity assert.
- [ ] **Step 2: Run** `python exit_analyze.py > ~/miner-data/research/kell_exits/analysis_2026-12-06.txt`.
- [ ] **Step 3: Write the results section**, in the style of the 12-05 section:
  - the rules table with ΔR design / mid / explored / fresh, pooled t and verdict;
  - the realistic check;
  - holding time and R per session;
  - caveats;
  - what is proposed for production. A proposal only: no code change.
- [ ] **Step 4: Commit.** Message: `docs(kell): exits test results`.
