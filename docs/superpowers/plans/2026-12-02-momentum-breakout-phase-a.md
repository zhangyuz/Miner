# Momentum Breakout Phase A (Daily-Bar Screen) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build the pure-function rules layer for PRD momentum breakout (data audit, features, SCAN, SETUP, daily-proxy trade and portfolio simulation, validation), run the pre-registered train → validation → final study, and produce a veto / no-veto verdict. Ship the daily watchlist email only if not vetoed.

**Architecture:** New package `DataMiner/dataminer/momentum/`. Only `_audit.py` reads MongoDB (read-only); every other module is a pure function over pandas frames. A frozen Parquet snapshot feeds all research runs. The runner lives in `DataMiner/examples/momentum_validation/`. Tasks 1–11 are research; Task 12 (watchlist task + email in MinerService) is executed only after a "not vetoed" verdict and user approval.

**Tech Stack:** Python 3.14 (dev, conda `miner`) with 3.12 compatibility; pandas, numpy, pymongo/mongoengine, pyarrow (Parquet), PyYAML; unittest via `<Pkg>/test/run.sh`; Celery (MinerService, 3.12 in production).

**Spec:** `docs/superpowers/specs/2026-12-02-momentum-breakout-design.md` (approved v2, D1–D3). PRD: `docs/superpowers/specs/2026-12-02-momentum-breakout-prd.md`.

## Global Constraints

- The rules layer `DataMiner/dataminer/momentum/` must run on Python 3.12 and 3.14 and must not import `nautilus_trader`.
- Tests never connect to production MongoDB (127.0.0.1:27017). Use the disposable test DB (`DataMiner/test/market_data/_mongo.py`, port 27028) or synthetic frames. Research runs may read production Mongo read-only.
- No writes to production MongoDB without explicit user approval. This covers the SPY/QQQ backfill (Task 8) and deploying Task 12.
- Do not deploy `minerservice` between 17:00 ET and the end of the daily chain. Check `celery inspect active` first. After a deploy, prune the Docker build cache.
- Never read or commit `Deploy/.env`. Never print secrets.
- tick = 0.01 USD. Entry-side prices use `round_up_tick`; Emax and stops use `round_down_tick`. Every price the rules emit passes through `_prices.py`.
- The research window is 2010-01-01 to 2026-11-30. The split is 60/20/20 by time. Embargo = 126 trading days. Each trade belongs to the segment of its entry date.
- Cost per side by 50-day average dollar volume: ≥$50M 5 bp; $10–50M 15 bp; $2–10M 30 bp; <$2M 60 bp. "2× cost" doubles every tier.
- The final segment runs exactly once. `experiments.yaml` and `MomentumConfig` are frozen before the validation segment runs.
- Phase A may only veto (spec §6.6). Reports and emails never present phase-A expected R as validated performance.
- Commits go on branch `feat/momentum-breakout`. End commit messages with the session's attribution lines.

## Review Focus

1. **A 10:1 split inside a feature window** (e.g. NVDA 2024-06-10). Expected: R_n, SMA, ADR and SETUP pivots are continuous across the split; the $5 floor and ADDV use the price as traded that day. Test: Task 3 `test_split_inside_window_is_continuous`.
2. **Early years with fewer than 100 eligible names.** Expected: RS is NaN, no candidates, no crash. Test: Task 2 `test_rs_needs_100_names`.
3. **A holiday or missing bar inside a lookback window.** Expected: any signal whose window spans a missing session is invalid; no forward fill. Test: Task 3 `test_missing_session_invalidates_window`.
4. **Duplicate documents for one (ticker, date).** Expected: the audit flags them and keeps the most recently inserted one, chosen by ObjectId time. Test: Task 3 `test_duplicate_rows_flagged_latest_kept`.
5. **A position still open on the last bar of a segment or the sample.** Expected: marked to the boundary close, reported separately, still blocks re-entry. Test: Task 6 `test_open_at_end_marked_and_blocks`.

---

### Task 0: Python 3.14 development environment

**Files:**
- None in the repo. The old env is kept as `miner312` for 3.12 compatibility runs.

**Interfaces:**
- Produces: conda env `miner` on Python 3.14, used by every later task. `miner312` remains at 3.12.11.

- [ ] **Step 1: Record the baseline on the current env**

Run each command and save its last line (the test count and OK/FAILED):
```
PY=/Users/yuz/bin/conda/envs/miner/bin/python
PYTHON=$PY DataMiner/test/run.sh 2>&1 | tail -3
PYTHON=$PY MinerService/test/run.sh 2>&1 | tail -3
PYTHON=$PY MinerMCP/test/run.sh 2>&1 | tail -3
```
Expected: each suite prints `OK` (skips allowed). Save the counts to `scratchpad/py314-baseline.txt`.

- [ ] **Step 2: Create the 3.14 env and install workspace deps (MinerTrader excluded)**

```
conda create -n miner314 python=3.14 -y
NEW=/Users/yuz/bin/conda/envs/miner314/bin/python
uv pip install --python $NEW ./Detonator ./DataMiner ./MarketBreadth ./MinerWorkers ./BrowserScraper ./MinerService ./Maintainer ./MinerMCP pyarrow pyyaml
```
Expected: install succeeds. If any dependency has no 3.14 wheel and fails to build, stop and report the package to the user. Do not drop it silently. `pyqlib`, `lightgbm` and `cvxpy` are intentionally not installed.

- [ ] **Step 3: Run the same suites on 3.14**

Same three commands with `PY=$NEW`. Expected: the same test counts and `OK` as the baseline.

- [ ] **Step 4: Swap names**

```
conda rename -n miner miner312
conda rename -n miner314 miner
/Users/yuz/bin/conda/envs/miner/bin/python -V     # Python 3.14.x
/Users/yuz/bin/conda/envs/miner312/bin/python -V  # Python 3.12.11
```
No commit; this changes the environment only.

---

### Task 1: Package skeleton, config and tick prices

**Files:**
- Create: `DataMiner/dataminer/momentum/__init__.py`, `DataMiner/dataminer/momentum/_config.py`, `DataMiner/dataminer/momentum/_prices.py`
- Test: `DataMiner/test/test_momentum_prices.py`

**Interfaces:**
- Produces:
  - `MomentumConfig`: frozen dataclass. Fields and defaults:
    - `min_price=5.0`, `min_addv=5_000_000.0`, `min_history=127`, `min_universe=100`;
    - `rs_windows=(21, 63, 126)`, `rs_min=0.98`, `adr_min=0.04`;
    - `base_min=10`, `base_max=42`, `impulse_min=0.30`, `impulse_min_days=3`;
    - `max_pullback=0.25`, `max_contraction=0.75`, `ma_touch=1.03`, `ma_hold=0.97`;
    - `pivot_min_of_high=0.95`, `max_early_break=1.02`;
    - `emax_pct=0.005`, `emax_adr_frac=0.2`;
    - `reduce_day=4`, `reduce_frac=0.4`, `trend_sma=10`;
    - `watchlist_max=50`, `price_basis_version=1`.
  - `config_hash(cfg: MomentumConfig) -> str`: sha256 of sorted-key JSON of `dataclasses.asdict`, first 16 hex characters.
  - `round_up_tick(x: float, tick: float = 0.01) -> float` and `round_down_tick(x: float, tick: float = 0.01) -> float`: use `decimal` or integer cents so that 50.11 stays 50.11.
  - `trigger_price(pivot: float) -> float` = `round_up_tick(pivot + 0.01)`.
  - `emax_price(t: float, adr20: float, cfg) -> float` = `round_down_tick(min(t*(1+cfg.emax_pct), t + cfg.emax_adr_frac*adr20*t))`.

- [ ] **Step 1: Write the failing tests**

```python
class TestPrices(TestCase):
    def test_tick_rounding_exact(self):
        self.assertEqual(round_up_tick(50.101), 50.11)
        self.assertEqual(round_up_tick(50.11), 50.11)
        self.assertEqual(round_down_tick(50.36055), 50.36)
        self.assertEqual(round_down_tick(48.99), 48.99)

    def test_prd_entry_example(self):  # PRD §06 example: P=50, ORH unused in phase A
        cfg = MomentumConfig()
        self.assertEqual(trigger_price(50.10), 50.11)
        self.assertEqual(emax_price(50.11, 0.05, cfg), 50.36)

    def test_config_hash_stable_and_sensitive(self):
        a, b = MomentumConfig(), MomentumConfig()
        self.assertEqual(config_hash(a), config_hash(b))
        self.assertNotEqual(config_hash(a), config_hash(dataclasses.replace(a, rs_min=0.97)))
        self.assertEqual(len(config_hash(a)), 16)
```

- [ ] **Step 2: Run and see them fail**

Run: `PYTHON=/Users/yuz/bin/conda/envs/miner/bin/python DataMiner/test/run.sh test_momentum_prices`
Expected: FAIL (ImportError: `dataminer.momentum`).

- [ ] **Step 3: Implement `_config.py`, `_prices.py` and the `__init__.py` exports**

- [ ] **Step 4: Run and see them pass**

Same command. Expected: OK.

- [ ] **Step 5: Commit** — `feat(momentum): config, config hash and tick price helpers`

---

### Task 2: Features

**Files:**
- Create: `DataMiner/dataminer/momentum/_features.py`
- Test: `DataMiner/test/test_momentum_features.py`

**Interfaces:**
- Consumes: none.
- Produces:
  - `add_features(bars: DataFrame, cfg) -> DataFrame`.
    - Input columns: `open, high, low, close, volume` (split-adjusted to sample end), `raw_close, raw_volume`.
    - Adds: `r21, r63, r126` (C_t/C_{t−n} − 1), `adr20` (mean of H/L − 1 over 20 bars), `atr14` (Wilder; first value is the simple mean of the first 14 TR), `tr`, `addv20` (mean of raw_close × raw_volume over 20 bars), `sma10, sma20, sma50`.
    - Any window containing NaN yields NaN. Never fill with zero.
  - `rs_percentile(returns: DataFrame, min_n: int) -> DataFrame`:
    - Rows are dates, columns are tickers.
    - Per row: ascending average rank, `(rank−1)/(N−1)` over non-NaN names; ties share the average rank.
    - Rows with N < `min_n` are all NaN.

- [ ] **Step 1: Write the failing tests**

```python
def test_rs_direction_and_ties(self):
    r = pd.DataFrame([[0.10, 0.50, 0.30, 0.30]], columns=list('ABCD'))
    p = rs_percentile(r, min_n=2).iloc[0]
    self.assertEqual(p['B'], 1.0)          # strongest -> 1
    self.assertEqual(p['A'], 0.0)
    self.assertAlmostEqual(p['C'], p['D'])  # tie -> same average rank
    self.assertAlmostEqual(p['C'], (2.5 - 1) / 3)

def test_rs_needs_100_names(self):
    r = pd.DataFrame(np.random.default_rng(0).normal(size=(3, 99)))
    self.assertTrue(rs_percentile(r, min_n=100).isna().all().all())

def test_atr_wilder_seed(self):
    # 15 bars with TR known: first ATR = mean(first 14 TR), next = (prev*13 + tr)/14
    ...  # build bars with high-low = 1..15, flat closes; assert atr14 at bar 13 == 7.5, bar 14 == (7.5*13+15)/14

def test_adr_and_addv_exact(self):
    # constant H/L = 1.05 -> adr20 == 0.05; raw_close*raw_volume == 1e6 -> addv20 == 1e6
    ...

def test_nan_inside_window_propagates(self):
    # a NaN close at bar 30 -> r21 NaN for bars 30..50 that include it; never 0
    ...
```

- [ ] **Step 2: Run and see them fail.** `DataMiner/test/run.sh test_momentum_features` → FAIL (ImportError).
- [ ] **Step 3: Implement `add_features` and `rs_percentile`** (use `rank(axis=1, method='average')`).
- [ ] **Step 4: Run and see them pass.** Expected: OK.
- [ ] **Step 5: Commit** — `feat(momentum): PRD §04 features and ascending RS percentile`

---

### Task 3: Data audit and frozen snapshot

**Files:**
- Create: `DataMiner/dataminer/momentum/_audit.py`
- Test: `DataMiner/test/test_momentum_audit.py`. The pure functions use synthetic frames. The Mongo reader test uses `market_data._mongo.TestDatabase` and is skipped when the test DB is unavailable, following `MinerMCP/test/test_server.py`.

**Interfaces:**
- Consumes: `MomentumConfig`.
- Produces:
  - `read_raw_docs(db, tickers, start: date, end: date) -> DataFrame`
    - The only DB access. Read-only `find` on `ticker_daily_info` with `interval == '1d'`.
    - Columns: `ticker, date, open, high, low, close, volume, dividends, stock_splits, fetched_at`. `fetched_at` comes from the ObjectId `generation_time` and is the `available_at` proxy.
    - Also returns latest `quoteType` and `sector` per ticker as `attrs['quote_type']` and `attrs['sector']` dicts. These come from the newest doc that has the field, falling back to the `ticker` collection for sector.
  - `audit_frame(raw: DataFrame, calendar: pd.DatetimeIndex) -> tuple[DataFrame, DataFrame]`. Returns `(clean, issues)`.
    - `issues` has columns `ticker, date, code`.
    - Codes:
      - `ohlc_invalid`: fails H≥max(O,C), L≤min(O,C), prices > 0 or volume ≥ 0;
      - `bad_tick`: |close / median(prev 5 and next 5 closes)| ≥ 5 or ≤ 0.2 with no split within ±1 session;
      - `duplicate`: same ticker and date; the latest `fetched_at` is kept;
      - `missing_session`: a calendar session absent between a ticker's first and last bar;
      - `restore_failed`.
  - `restore_prices(clean: DataFrame) -> DataFrame`. Per ticker, adds:
    - `raw_open, raw_high, raw_low, raw_close, raw_volume`: Yahoo's dividend and split adjustment undone per bar, using the events in (date, fetched_at] (algorithm below);
    - `open, high, low, close, volume`: raw values split-adjusted to the last date in the frame. No dividend adjustment.
    - Ranges that cannot be restored are dropped and logged as `restore_failed`.
  - `write_snapshot(frame: DataFrame, issues: DataFrame, path: Path) -> str`: writes Parquet and returns the sha256 of the file bytes.
  - `read_snapshot(path: Path) -> DataFrame`.
  - `valid_window(dates: pd.DatetimeIndex, calendar: pd.DatetimeIndex, end: Timestamp, n: int) -> bool`: True only if the n sessions ending at `end` are all present.

Restore algorithm. The signature and tests do not determine it, so it is fixed here.

```
For each event date e with split ratio s_e > 0: m_e = 1 / s_e.
For each dividend d_e > 0:                      m_e = 1 - d_e / close[e-1]   (stored close of the prior session)
For a bar on date d fetched at F:               factor(d) = Π m_e over events with d < e <= F.date()
raw_price(d) = stored_price(d) / factor(d);     raw_volume(d) = stored_volume(d) * Π_{splits in (d, F]} s_e
Split-only to sample end L:                     price(d) = raw_price(d) * Π_{splits s in (d, L]} 1/s ;  volume(d) = raw_volume(d) * Π s
```

- [ ] **Step 1: Write the failing tests**

```python
def test_split_inside_window_is_continuous(self):
    # raw path: 1000 -> 1010 across a 10:1 split on day 5; stored as Yahoo would after a fetch on day 9
    ...  # assert restored 'close' (split-adj) day4->day5 change ~ +1%, raw_close day5 == 101.0, raw_close day4 == 1000.0

def test_bar_fetched_before_split_not_double_adjusted(self):
    # bar for day 3 fetched on day 3 (before the day-5 split) -> factor 1 -> raw == stored
    ...

def test_dividend_factor_restores_raw(self):
    # stored = raw * (1 - 1/100) for bars before ex-date when fetched after it -> restored raw within 1e-9
    ...

def test_duplicate_rows_flagged_latest_kept(self):
    ...  # two docs same (ticker,date), different fetched_at -> one row kept (later), issue code 'duplicate'

def test_bad_tick_without_split_isolated(self):
    ...  # one close x100 with no split -> 'bad_tick', bar removed from clean

def test_missing_session_invalidates_window(self):
    cal = pd.bdate_range('2024-01-01', periods=30)
    dates = cal.delete(10)
    self.assertFalse(valid_window(dates, cal, cal[20], 21))
    self.assertTrue(valid_window(dates, cal, cal[29], 15))

def test_snapshot_roundtrip_and_hash(self):
    ...  # write -> read equal; hash stable for identical frames

@skipUnless(available(), 'test MongoDB not running')
def test_read_raw_docs_from_test_db(self):
    ...  # seed 3 docs incl. quoteType on the latest only -> attrs['quote_type']['X'] == 'EQUITY'
```

- [ ] **Step 2: Run and see them fail.** `DataMiner/test/run.sh test_momentum_audit` → FAIL (ImportError).
- [ ] **Step 3: Implement `_audit.py`.**
- [ ] **Step 4: Run and see them pass.** Expected: OK; the DB test is skipped if 27028 is down.
- [ ] **Step 5: Build the real snapshot (read-only on production)**

Add `DataMiner/examples/momentum_validation/build_snapshot.py`:
- Universe: every ticker in any `index_tickers` document, plus `^SPX`, `SPY`, `QQQ`.
- Date range: 2009-01-01 to 2026-11-30. The extra year before 2010 is for 127-day warm-up.
- Calendar: `trade_calendar` sessions with `is_open` for us/XNYS.
- Output: the snapshot to `~/miner-data/momentum/snapshot-<hash>.parquet`, with `issues` and a JSON summary: counts per issue code, and the share of dollar volume dropped by `restore_failed`.

Run: `/Users/yuz/bin/conda/envs/miner/bin/python DataMiner/examples/momentum_validation/build_snapshot.py`
Expected: prints the snapshot path, its hash and the issue counts. Coverage is reported as `untestable (no point-in-time universe)`.

- [ ] **Step 6: Spot-check restoration against Yahoo raw prices**

Add `DataMiner/examples/momentum_validation/check_restore.py`:
- Sample 30 tickers with splits or dividends after 2015.
- Fetch from Yahoo with `auto_adjust=False`.
- Report the median and max absolute error of `raw_close` vs the Yahoo `Close`.

Expected: median error < 0.5%. Write the result into the snapshot summary. If the median is ≥ 0.5%, stop and report to the user before Task 4.

- [ ] **Step 7: Commit** — `feat(momentum): data audit, raw-price restoration and frozen snapshot`

---

### Task 4: SCAN

**Files:**
- Create: `DataMiner/dataminer/momentum/_scan.py`
- Test: `DataMiner/test/test_momentum_scan.py`

**Interfaces:**
- Consumes: `add_features`, `rs_percentile`, `valid_window`, `MomentumConfig`.
- Produces:
  - `eligible(panel: dict[str, DataFrame], quote_type: dict[str, str], day: Timestamp, cfg) -> list[str]`. SCAN-01, keeping a ticker only if:
    - quote type is `EQUITY`, and a missing quote type rejects;
    - `raw_close ≥ 5` on `day`;
    - `addv20 ≥ 5e6`;
    - at least 127 valid sessions;
    - a valid 127-session window ending on `day`.
  - `scan_day(panel, quote_type, day, cfg) -> DataFrame`. One row per candidate with columns `ticker, rs21, rs63, rs126, rs_max, adr20, close, sma20`.
    - RS is computed over the `eligible` set only.
    - Keep `rs_max ≥ 0.98`, `adr20 ≥ 0.04`, `close ≥ sma20` and `sma20 > sma20 five sessions earlier`.
    - Return empty when the eligible count is below `min_universe`.

- [ ] **Step 1: Write the failing tests**

```python
def test_union_of_rs_windows(self):  # leads only on r21 -> kept
def test_rejects_missing_quote_type(self):
def test_price_floor_uses_raw_close(self):  # split-adj close 4.0 but raw_close 40.0 -> eligible
def test_sma20_must_rise_over_5_sessions(self):
def test_empty_when_universe_below_100(self):
def test_rs_computed_on_eligible_set_only(self):  # an ineligible monster return does not push others' RS down
```
Each test builds a panel of 120 synthetic tickers with `ohlcv()`-style frames. Copy that helper from `test_swing_kell.py` into `DataMiner/test/momentum_fixtures.py` so the other momentum tests can reuse it.

- [ ] **Step 2: Run and see them fail.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run and see them pass.**
- [ ] **Step 5: Commit** — `feat(momentum): SCAN-01/02 universe and strength filter`

---

### Task 5: SETUP (consolidation detection, score, watchlist)

**Files:**
- Create: `DataMiner/dataminer/momentum/_setup.py`
- Test: `DataMiner/test/test_momentum_setup.py`

**Interfaces:**
- Consumes: `add_features` columns, `MomentumConfig`, `scan_day` output rows.
- Produces:
  - `@dataclass(frozen=True) Setup`: `ticker, t, b, p, q, h_p, l_q, impulse, pullback, contraction, pivot, score, setup_id`.
  - `detect_setup(bars: DataFrame, t: int, rs_max: float, cfg) -> tuple[Setup | None, list[str]]`. Returns the best setup over b = 10…42 and, when none passes, the rejection reasons. Reason codes: `no_window, impulse, impulse_days, pullback, contraction, higher_lows, ma_support, pivot, early_break`.
  - `setup_id(ticker: str, p_date, q_date, price_basis_version: int) -> str`: sha256 of `f"{ticker}|{p_date:%Y-%m-%d}|{q_date:%Y-%m-%d}|{v}"`, first 16 hex characters. In phase A the ticker is the instrument id.
  - `build_watchlist(candidates: DataFrame, setups: list[Setup], cfg) -> tuple[DataFrame, DataFrame]`. Returns `(watchlist, rejected)`:
    - `watchlist` holds at most 50 rows, ordered by score desc, then shorter b, then more recent p, then ticker;
    - `rejected` holds every other candidate with its reason (including `truncated`).

Rules, verbatim from PRD SETUP-01/02. Indices are positional, B = [p+1, t], b = t − p.

| Rule | Definition |
|---|---|
| H_p | max of H over [p−4, p] and must equal H[p]; ties go to the most recent bar |
| q | argmin of L over [max(t−62, p−30), p−1], ties most recent. Empty range → `no_window` |
| Impulse | I = H_p / L_q − 1 ≥ 0.30, and p − q ≥ 3 |
| Pullback | D = 1 − min(L_B)/H_p ≤ 0.25 and min(L_B) ≤ H_p |
| Contraction | K = mean(TR, last 5 of B) / mean(TR, first 5 of B) ≤ 0.75. Denominator ≤ 0 → reject `contraction` |
| Higher lows | min(L, second half) > min(L, first half). With odd b, the midpoint goes to the second half |
| MA support | in the last 5 bars, at least 3 with L ≤ 1.03 × max(SMA10, SMA20) and C ≥ 0.97 × the same MA |
| Pivot | P = max(H_B); P ≥ 0.95 H_p, P ≥ C_t, (P − C_t)/C_t ≤ ADR20 |
| No early break | max(H_B) ≤ 1.02 × H_p |
| Score | 30·RSmax + 20·clip((I−0.3)/0.7) + 20·clip(1−D/0.25) + 20·clip(1−K) + 10·clip(1−(P−C_t)/(C_t·ADR20)) |

- [ ] **Step 1: Write the failing tests**

```python
def test_textbook_base_passes(self):  # build: 40% impulse over 15 bars, 20-bar base with contracting ranges, lows rising, riding SMA10
def test_each_gate_rejects_with_reason(self):  # one fixture per code: impulse, impulse_days, pullback, contraction, higher_lows, ma_support, pivot, early_break
def test_thresholds_are_inclusive(self):  # D == 0.25 passes; K == 0.75 passes; I == 0.30 passes; max(H_B) == 1.02*H_p passes
def test_zero_tr_denominator_rejects(self):
def test_odd_length_midpoint_in_second_half(self):
def test_score_formula_exact(self):  # rs=1, I=1.0, D=0, K=0, P==C_t -> 100.0 ; rs=0.98, I=0.3, D=0.25, K=0.75 -> 30*0.98 + 0 + 0 + 5 + 10
def test_best_b_tie_breaks_shorter_then_recent(self):
def test_watchlist_cap_and_rejected_truncated(self):  # 60 setups -> 50 kept, 10 rejected with 'truncated'
def test_setup_id_stable(self):
```

- [ ] **Step 2: Run and see them fail.**
- [ ] **Step 3: Implement.** Loop over b in Python and vectorise inside each b. Optimise only if Task 10 runtime exceeds 2 h.
- [ ] **Step 4: Run and see them pass.**
- [ ] **Step 5: Commit** — `feat(momentum): SETUP-01/02/03 consolidation detection and watchlist`

---

### Task 6: Single-trade daily proxy simulation

**Files:**
- Create: `DataMiner/dataminer/momentum/_sim.py`
- Test: `DataMiner/test/test_momentum_sim.py`

**Interfaces:**
- Consumes: `Setup`, `trigger_price`, `emax_price`, `round_down_tick`, the cost-tier function below.
- Produces:
  - `cost_per_side(dollar_vol: float | np.ndarray) -> float | np.ndarray`: the Global Constraints tiers. Move it from `kell_validation/validate.py` to `dataminer/momentum/_costs.py` and have Kell import it from there.
  - `@dataclass Trade` with fields:
    - `ticker, setup_id, signal_date, entry_date, entry_price, stop0, shares_frac`;
    - `exits: list[tuple[date, float, float, str]]`, one entry per (date, price, fraction, reason), with reason in `stop | reduce | trend | open_at_end`;
    - `r_net: float`, `r_gross: float`, `open_at_end: bool`, `cost_side: float`.
  - `simulate_trade(bars: DataFrame, setup: Setup, cfg, stop_mode: str = 'open', cost_mult: float = 1.0, end: Timestamp | None = None) -> Trade | None`.
    - `stop_mode='open'` is the main rule; `stop_mode='low'` is the sensitivity variant.
    - `None` means no entry: the entry table says no trade, or the stop was too wide.

Behaviour (spec §6.4). D is the bar after `setup.t`; all prices are in raw (t-scale) terms converted by `k = raw_close_t / close_t`.

| Case | Result |
|---|---|
| Open_D ≥ T, or Open_D > C_t·(1+ADR20), or High_D < T, or D is a half-day | no trade |
| otherwise | entry = Emax; S = round_down_tick(Open_D) − 0.01 (`'open'`) or round_down_tick(Low_D) − 0.01 (`'low'`) |
| (Emax − S)/Emax > ADR20 | no trade |
| Entry day, `'open'` mode, Low_D ≤ S | stopped at S (minus slippage) the same day |

Exits on later bars, in this priority order:
1. **Stop:** Low ≤ stop → fill min(stop, Open) × (1 − cost_side).
2. **Day-4 reduce, once:** at the close of holding day 4 (entry day = 1), if C > entry, sell 40% at the next open. Before reducing, if that open is ≤ stop, the whole position stops at the open instead and no reduction happens. After the reduction, stop = max(stop, round_down_tick(entry)). If day 4 is not in profit, never reduce.
3. **Trend:** any close (entry day included) with C < SMA10 → sell all at the next open. This overrides a pending reduction.
4. **End of data or `end`:** mark at that close, `open_at_end=True`.

R accounting: `R0 = Emax − S + 2·cost_side·Emax`; `r_net = Σ fraction·(exit − entry)/R0 − costs`, with `cost_side × cost_mult` applied per side on entry and on each exit.

Half-day sessions come from `trade_calendar`: a session whose `close − open` is under 6.5 h. Pass them in as `half_days: set[date]` (keyword argument, default empty).

- [ ] **Step 1: Write the failing tests**

```python
def test_open_at_or_above_T_no_trade(self):
def test_gap_above_adr_no_trade(self):
def test_fill_at_emax_when_crossing(self):
def test_stop_too_wide_rejected(self):  # (Emax-S)/Emax == ADR20 + 0.001 -> None; == ADR20 -> trade
def test_same_day_stop_out_in_open_mode(self):
def test_low_mode_no_same_day_stop(self):
def test_day4_reduce_once_and_breakeven(self):
def test_day4_not_profitable_never_reduces(self):  # profitable on day 6 -> still no reduction
def test_gap_below_stop_on_reduce_morning_stops_all(self):
def test_trend_exit_next_open_overrides_reduce(self):
def test_stop_gap_fills_at_open(self):
def test_open_at_end_marked_and_blocks(self):  # open_at_end True, exits[-1].reason == 'open_at_end'
def test_cost_mult_doubles_costs(self):
def test_half_day_no_entry(self):
```

- [ ] **Step 2: Run and see them fail.**
- [ ] **Step 3: Implement `_costs.py` and `_sim.py`; update `kell_validation/validate.py` to import `cost_per_side`.**
- [ ] **Step 4: Run the new tests plus the Kell tests.** `DataMiner/test/run.sh test_momentum_sim test_swing_kell` → OK.
- [ ] **Step 5: Commit** — `feat(momentum): daily-proxy entry/stop/exit simulation (spec §6.4)`

---

### Task 7: Portfolio simulation

**Files:**
- Create: `DataMiner/dataminer/momentum/_portfolio.py`
- Test: `DataMiner/test/test_momentum_portfolio.py`

**Interfaces:**
- Consumes: `Trade`, `Setup`, `cost_per_side`, `add_features` (`atr14`, `adv20` = mean raw volume over 20 sessions; add it to `add_features` in this task).
- Produces:
  - `@dataclass(frozen=True) PortfolioLimits`, with spec §6.5 values:
    - `risk_per_trade=0.0025`, `max_name_notional=0.10`, `max_gross=0.60`, `max_positions=8`, `max_heat=0.015`;
    - `max_group_notional=0.25`, `max_group_heat=0.0075`, `stress_portfolio=0.06`;
    - `adv_frac=0.001`, `daily_loss_stop=0.01`, `dd_freeze=0.05`, `freeze_days=20`.
  - `regime_ok(spy: DataFrame, qqq: DataFrame, day) -> bool`: SPY close > SMA50 and QQQ close > SMA50 on the prior close, and SPY SMA20_t ≥ SMA20_{t−5}.
  - `run_portfolio(candidates_by_day: dict[date, list[tuple[Setup, Trade]]], sectors: dict[str, str], spy, qqq, limits, start_equity: float = 100_000.0, use_regime: bool = True) -> PortfolioResult`.
  - `PortfolioResult`: `equity: Series`, `fills: DataFrame`, `skipped: DataFrame` (columns `date, ticker, reason`), `stats: dict`.

Rules:
- **Order:** each day, candidates by score desc.
- **Sizing:** Q = floor(min of these terms):
  - risk·Ebase/d;
  - name·Ebase/Emax;
  - cash/Emax;
  - 0.001·ADV20;
  - remaining heat/d;
  - remaining group notional/Emax;
  - remaining group heat/d;
  - remaining gross/Emax;
  - remaining stress budget/unit stress loss.

  Here d = Emax − S + c and Ebase = min(open equity, current equity). Unit stress loss = Emax × max(0.10, 2·ATR14/Emax).
- **Skip reasons:** each skip records one of `regime, positions, heat, group, gross, stress, cash, adv, min_qty, holding, frozen, daily_loss`.
- **One position per ticker:** reject with `holding` while a position (including `open_at_end`) is open.
- **Unknown sector:** reject with `group`.
- **Daily loss:** equity down ≥1% from the prior close → no new entries that day (`daily_loss`).
- **Drawdown freeze:** drawdown from the high-water mark ≥5% → `frozen` for 20 sessions, then resume. Report the number of freezes.
- **Not modelled, listed in `stats['not_modelled']`:** `0.05×minute volume` and `settlement`.

- [ ] **Step 1: Write the failing tests**

```python
def test_sizing_takes_minimum_term(self):  # PRD §08 example: E=100k, Emax=50.36, S=48.99, c=0.08 -> 172 shares
def test_max_positions_and_heat(self):
def test_group_limits_and_unknown_sector(self):
def test_stress_budget_binds(self):
def test_one_position_per_ticker(self):
def test_daily_loss_blocks_entries(self):
def test_drawdown_freeze_20_sessions(self):
def test_regime_filter_toggle(self):
def test_not_modelled_listed(self):
```

- [ ] **Step 2: Run and see them fail.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run and see them pass.**
- [ ] **Step 5: Commit** — `feat(momentum): portfolio simulation with PRD §08 limits (spec §6.5)`

---

### Task 8: SPY and QQQ daily data

**Files:**
- Modify: `MinerService/minerservice/tasks.py:149-153` (`update_us_idxs_daily_info_task`)
- Test: `MinerService/test/test_tasks.py`

**Interfaces:**
- Produces: daily bars for `SPY` and `QQQ` in `ticker_daily_info`, updated by the existing chain step.

- [ ] **Step 1: Write the failing test.** Patch `MarketDataShovel.update_ticker_daily_info`, call the task, and assert the called tickers are exactly `['^SPX', '^NDX', '^RUT', 'SPY', 'QQQ']`. Follow the existing mocking style in `test_tasks.py`.
- [ ] **Step 2: Run and see it fail.** `PYTHON=... MinerService/test/run.sh test_tasks` → FAIL.
- [ ] **Step 3: Add `& mds.update_ticker_daily_info('SPY') & mds.update_ticker_daily_info('QQQ')`.**
- [ ] **Step 4: Run and see it pass.**
- [ ] **Step 5: Commit** — `feat(daily): fetch SPY and QQQ daily bars with the index step`
- [ ] **Step 6: Backfill (production write; ask the user first).** With approval, run inside the `minerservice` container:

```
python -c "from dataminer import MarketDataShovel as M; m=M.get_instance(); print(m.update_ticker_daily_info('SPY'), m.update_ticker_daily_info('QQQ'))"
```
Expected: `True True`; counts of SPY/QQQ docs > 6000. Deploying the task change follows the deploy window rule.

---

### Task 9: Validation library

**Files:**
- Create: `DataMiner/dataminer/momentum/_validate.py`
- Test: `DataMiner/test/test_momentum_validate.py`

**Interfaces:**
- Consumes: `Trade`, `PortfolioResult`.
- Produces:
  - `segments(sessions: pd.DatetimeIndex, embargo: int = 126) -> dict[str, tuple[Timestamp, Timestamp]]`. Keys `train`, `validation`, `final`. Splits 2010-01-01..2026-11-30 at 60/20/20 by session count, then removes `embargo` sessions at the start of validation and final.
  - `assign_segment(trades: list[Trade], segs) -> DataFrame`: columns `segment, entry_date, r_net, open_at_end, month`. A trade belongs to the segment containing its entry date. Trades whose entry falls in an embargo gap are dropped. Open trades crossing the segment end are marked at the boundary close and flagged `open_at_end`.
  - `block_bootstrap(r: DataFrame, n_boot: int = 10_000, seed: int = 0) -> dict`. Resamples calendar months with replacement, all trades of a month together. Returns `mean, lo95, hi95, months, trades`, using percentile intervals.
  - `paired_diff(main: DataFrame, control: DataFrame, n_boot: int = 10_000, seed: int = 0) -> dict`. Uses the same resampled months for both; reports the mean difference and its percentile interval.
  - `donchian_signals(panel, n: int) -> dict[str, list[int]]`: close above the prior n-day high. Feeds `simulate_trade` via a `Setup` with `pivot = prior n-day high`.
  - `matched_controls(trades, panel, scans) -> DataFrame` — descriptive only (never in `veto`): for each main trade, same-day scan names without a setup, RS within ±0.10, entered at next open with the same stop distance in ADR units and the same exits; columns `ticker, entry_date, r_net, matched_to`.
- `rs_trend_signals(panel, scans) -> dict`: SCAN candidates without the SETUP gates. Pivot = max(H) over the prior 10 sessions.
  - `veto(final: dict, final_2x: dict, vs_donchian: dict, vs_rs_trend: dict) -> list[str]`. Returns the triggered rule codes:
    - `few_trades` (trades < 300 or active months < 24);
    - `negative_ci` (hi95 ≤ 0);
    - `nonpositive_mean` (mean ≤ 0);
    - `cost_2x` (2× mean ≤ 0);
    - `no_gain_vs_donchian` (diff mean ≤ 0);
    - `no_gain_vs_rs_trend`.

    An empty list means not vetoed.

- [ ] **Step 1: Write the failing tests**

```python
def test_segments_60_20_20_with_embargo(self):
def test_trade_in_embargo_dropped(self):
def test_bootstrap_resamples_whole_months(self):  # all-identical months -> lo95 == hi95 == mean
def test_bootstrap_deterministic_seed(self):
def test_paired_diff_uses_same_months(self):
def test_matched_controls_same_day_rs_band(self):
def test_veto_rules_each_trigger(self):  # one dict per rule, boundary: mean == 0 -> 'nonpositive_mean'; trades == 300 & months == 24 -> not 'few_trades'
def test_veto_empty_when_all_pass(self):
```

- [ ] **Step 2: Run and see them fail.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run and see them pass.**
- [ ] **Step 5: Commit** — `feat(momentum): segments, month-block bootstrap, controls and veto rules`

---

### Task 10: Experiment registry and runner

**Files:**
- Create: `DataMiner/examples/momentum_validation/experiments.yaml`, `DataMiner/examples/momentum_validation/run.py`, `DataMiner/examples/momentum_validation/report.py`
- Test: `DataMiner/test/test_momentum_runner.py` (guard logic only, synthetic snapshot)

**Interfaces:**
- Consumes: all previous tasks.
- Produces: the CLI `run.py --snapshot PATH --segment {train,validation,final}`. It writes `~/miner-data/momentum/runs/<segment>-<config_hash>/report.md` and `trades.parquet`.

`experiments.yaml` content (frozen before the validation segment):
- `main`: the default config, `stop_mode: open`, regime on.
- `controls`: `donchian_20`, `donchian_55`, `rs_trend`, `spy_buy_hold`, `cash`.
- `ablations`: `regime_off`, `regime_spy_only`, `regime_qqq_only`, `no_reduce`, `trend_sma20`, `no_gap_rule`, `stop_low`.
- `cost_mult`: `[1, 2]`.
- `n_boot: 10000`, `seed: 0`.
- `deferred_to_phase_b`: `[rvol, orh_pivot_double_confirm, earnings_filter]`.

Runner guards:
- **Validation and final need a frozen registry:** they refuse to run unless `experiments.yaml` and the config hash match the values recorded in `~/miner-data/momentum/registry.lock`. The lock is written by `run.py --freeze`, which itself refuses if `validation` results already exist.
- **Final runs once:** it refuses if `runs/final-*` exists. It then writes `final.done` with the snapshot hash, the git commit and the result of `veto()`.

Report:
- **Cover:** PRD §13 "data / strategy / portfolio" items not satisfied (survivorship before 2025-03-18, dividend-adjusted source restored, 99% coverage untestable, no earnings filter, intraday rules untested, not-modelled portfolio limits). Also the snapshot hash, config hash and commit.
- **Body:** RESEARCH-04 metrics, grouped by year, regime, sector, ADR bucket and liquidity tier; bootstrap and paired-difference intervals; the matched-control table, marked descriptive only.
- **Last line:** `VERDICT: VETOED (<codes>)` or `VERDICT: NOT VETOED — proceed to phase B (paper); not a PRD §13 acceptance`.

- [ ] **Step 1: Write the failing tests**

```python
def test_validation_refuses_without_lock(self):
def test_freeze_refuses_after_validation_results(self):
def test_final_runs_once(self):
def test_report_cover_lists_unmet_prd_items(self):
def test_verdict_line_format(self):
```

- [ ] **Step 2: Run and see them fail.**
- [ ] **Step 3: Implement `run.py`, `report.py`, `experiments.yaml`.**
- [ ] **Step 4: Run and see them pass.**
- [ ] **Step 5: Run the momentum tests on Python 3.12 too.** `PYTHON=/Users/yuz/bin/conda/envs/miner312/bin/python DataMiner/test/run.sh test_momentum_prices test_momentum_features test_momentum_audit test_momentum_scan test_momentum_setup test_momentum_sim test_momentum_portfolio test_momentum_validate test_momentum_runner` → OK.
- [ ] **Step 6: Commit** — `feat(momentum): experiment registry, guarded runner and report`

---

### Task 11: Run the study (user checkpoints)

**Files:**
- Create: `docs/plans/2026-12-xx-momentum-phase-a-results.md` (summary only; no trade lists)

- [ ] **Step 1: Train run.** `python DataMiner/examples/momentum_validation/run.py --snapshot <path> --segment train`. Expected: a report with the main rule, controls and ablations. Share the summary with the user. Rule or parameter changes are allowed only now, and each one goes into the registry.
- [ ] **Step 2: Freeze, with user approval.** `run.py --freeze`. Commit `experiments.yaml` and the config: `chore(momentum): freeze phase-A registry <hash>`.
- [ ] **Step 3: Validation run.** `--segment validation`. Report it to the user. No changes after this point.
- [ ] **Step 4: Final run, once, after the user says go.** `--segment final`. Expected: the verdict line.
- [ ] **Step 5: Write the results doc and commit.** `docs(momentum): phase-A results and verdict`

---

### Task 12: Watchlist task and email (only if NOT VETOED and the user approves)

**Files:**
- Create: `DataMiner/dataminer/models/_momentum_watchlist.py` (mongoengine model `MomentumWatchlist`, collection `momentum_watchlist`), `MinerService/minerservice/services/momentum_watchlist.py`, `MinerService/minerservice/utils/momentum_email.py`
- Modify: `MinerService/minerservice/tasks.py:305-346` (chain), `DataMiner/dataminer/models/__init__.py`
- Test: `MinerService/test/test_momentum_watchlist.py`

**Interfaces:**
- Consumes: `read_raw_docs`, `audit_frame`, `restore_prices`, `scan_day`, `detect_setup`, `build_watchlist`, `config_hash`, `send_email` (returns bool).
- Produces:
  - `MomentumWatchlist`: fields `signal_id` (unique; = sha256(`ticker|session|setup_id|config_hash`)[:16]), `session_date`, `ticker`, `pivot`, `trigger`, `emax`, `stop_hint`, `adr20`, `rs_max`, `score`, `setup_id`, `config_hash`, `created_at`.
  - `run_daily(as_of: date | None = None) -> dict` in the service. It returns `{'emailed': bool, 'count': int}`, or `{'error': ...}` / `{'skipped': 'stale data'}`, mirroring `swing_pullback.run_daily`.
  - Celery tasks `momentum_watchlist_task` and `momentum_watchlist_retry_task(as_of, attempt)`: 30-minute retries, 4 attempts, a loud failure on the last attempt (copy the swing retry pattern).

Rules:
- **Chain position:** insert `momentum_watchlist_task.si()` right after `update_iw_daily_ma_task.si()` (`tasks.py:341`), before wedge pop.
- **Failure handling:** a failure retries only this task; it never raises into the chain.
- **Stale data:** if any watched universe's latest bar is not the session date, skip with `stale data` and schedule a retry.
- **Email (Chinese):**
  - **Subject:** "动量突破候选 {date}".
  - **Body:** rows with P/T/Emax/建议止损/ADR/RS/评分.
  - **Fixed footer:** "候选，不是订单。阶段 A 仅做否决性粗筛，未否决不代表策略有效；实际表现以纸单统计为准。"
  - **Never** include the phase-A expected R.

- [ ] **Step 1: Write the failing tests**

```python
def test_writes_watchlist_with_signal_id(self):        # FakeDB / mongomock-free: patch model save
def test_failed_send_schedules_retry(self):
def test_stale_data_skips_and_retries(self):
def test_email_footer_and_no_expected_r(self):
def test_chain_places_task_after_iw_ma(self):
```

- [ ] **Step 2: Run and see them fail.** `MinerService/test/run.sh test_momentum_watchlist`
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run the full MinerService suite.** `MinerService/test/run.sh` → OK.
- [ ] **Step 5: Commit** — `feat(momentum): daily watchlist task and email (phase A not vetoed)`
- [ ] **Step 6: Deploy with user approval, outside the 17:00 ET → chain-end window.** Check `celery inspect active` first, then `MINER_ENV=/Users/yuz/proj/quant/Miner/Deploy/.env ./deploy.sh`, then `docker builder prune -af`. Verify the beat schedule and that the 3 nodes are online.
