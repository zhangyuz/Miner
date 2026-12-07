# Kell Portfolio Overlay Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Test whether Kell signals improve a 12-1 momentum portfolio (variants A/B/C vs B0). Explore on Mongo
pre-2018; confirm on survivorship-free Databento S&P 500 data, 2019-05 to 2025-11. Measure the survivorship gap on
the same confirm data.

**Architecture:**
- **Pure library modules** under `DataMiner/dataminer/pit/`:
  - venue readers;
  - security panel (primary feed, identity, splits);
  - a day-by-day portfolio engine driven by a strategy callback;
  - strategies;
  - performance statistics.
- **Thin runners** under `DataMiner/examples/pit_data/` read Mongo (read-only) and `~/miner-data`, and write to
  `~/miner-data/research/kell_overlay/`.

**Tech Stack:** Python 3 (conda env `miner`), numpy, pandas, databento, pymongo (runners only), unittest.

**Spec:** `docs/superpowers/specs/2026-12-06-kell-portfolio-overlay-design.md` (rev 3). It refers to
`docs/superpowers/specs/2026-12-06-kell-entry-research-design.md` (rev 8) for these sections: *Stage-2 price
conventions*, *Splits*, *Security identity*.

## Global Constraints

- **Tests.**
  - Tests never touch Mongo, Redis or the network. Never run `test_wedge_pop.py` or `test_ishare_scraper.py`.
  - Run from `DataMiner/`: `conda run -n miner python -m unittest test.<module>`.
- **Holdout.** No price dated on or after 2025-12-01 is read for confirm returns. The loader drops those days, and a
  test pins it.
- **Explore window.** Explore uses Mongo bars dated before 2018-05-01 only. Positions are closed at the 2018-04-30
  close.
- **Fixed parameters** (no search):
  - N = 20;
  - candidate set for B = 40;
  - signal look-back = 20 sessions;
  - C weight 2;
  - monthly rebalance;
  - regime: ^SPX close < SMA200 → cash;
  - eligibility: ≥ 252 sessions and close ≥ $5;
  - 12-1 score: close[t−21] / close[t−252] − 1.
- **Costs.** `dataminer.momentum.cost_per_side(dv50)` on every traded notional.
- **Statistics.**
  - Sharpe = mean / std × √12 of monthly returns, rf = 0.
  - Paired stationary block bootstrap: mean block 6 months, 10,000 draws, seed 20261206.
  - Holm at 10% across the confirmed variants.
- **Write-once outputs.** The frozen files are never overwritten (`write_picks` semantics):
  - `overlay_gate.json`;
  - `reuse_rulings.json`;
  - `confirm_result.json`.
- **No change to anything outside the branch:** no production, alert, deploy or purchase change. Purchased data in
  `~/miner-data/{minute,daily}` is read-only.

## Review Focus

1. **Undefined auction prices.** A Nasdaq auction record with a NaN price must never make Nasdaq the primary feed, or
   supply a price.
2. **Holdout leakage.** No row on or after 2025-12-01 survives loading. No explore computation sees a bar dated on or
   after 2018-05-01.
3. **Delistings.** A position whose security's bars end is sold at the last close, never carried at a stale price or
   dropped. The zero-payoff stress sells it at 0.
4. **Variant A, entry day.** Only the close is checked against the stop on the entry day. On later days a low ≤ stop
   fills at min(stop, open).
5. **Splits.** Prices before a split are divided by the ratio and volumes multiplied. A detected split on a departed
   name is reported both adjusted and unadjusted.

---

### Task 1: Venue readers (`_venue.py`)

**Files:**
- Create: `DataMiner/dataminer/pit/_venue.py`
- Test: `DataMiner/test/test_pit_venue.py`. Reuse `real_dbn` from `test/test_pit_daily.py` to build real DBN bytes.

**Interfaces:**
- Produces:
  - `read_bars(dbn_path, sym_path) -> DataFrame[symbol, day, open, high, low, close, volume]`
    - `day` is the UTC date of the bar (a `datetime.date`).
  - `read_auctions(dbn_path, sym_path) -> DataFrame[symbol, day, auc_open, auc_close]`
    - Uses `stat_type` 1 and 11 only, with a defined price only.
    - `day` is the America/New_York date of `ts_event`.
    - Takes the last record per (instrument, day, stat).
  - `load_feed(root, dataset, start: date, end: date) -> DataFrame[feed, symbol, day, open, high, low, close, volume, auc_open, auc_close]`
    - Covers the months in [start, end) and outer-joins bars and auctions on (symbol, day).
    - Drops days ≥ `HOLDOUT = date(2025, 12, 1)`.
  - `symbol_at(mapping, instrument_id, day) -> str | None`: the interval lookup, d0 ≤ day < d1.

- [ ] **Step 1: Write the failing tests.**
  - `test_read_bars_maps_symbols_by_interval`: two intervals for one id map to two symbols.
  - `test_auction_nan_price_dropped`: a stat 11 record with an undefined price yields no `auc_close`.
  - `test_auction_last_record_wins`: two stat 1 records on one day give the later price.
  - `test_auction_day_is_new_york_date`: a close at 2025-03-05 21:00 UTC → 2025-03-05.
  - `test_load_feed_drops_holdout`: months reaching into 2025-12 produce no day ≥ 2025-12-01.
  - `test_unrelated_stat_types_ignored`: a stat 16 record is not read.
- [ ] **Step 2: Run the tests.**
  Run: `conda run -n miner python -m unittest test.test_pit_venue`. Expected: ImportError.
- [ ] **Step 3: Implement.**
  - Read files with `databento.DBNStore.from_file(...).to_df(map_symbols=False)`.
  - The symbology JSON is `{symbol: [{'d0','d1','s'}]}`. Invert it to id → [(d0, d1, symbol)].
- [ ] **Step 4: Run the tests.** Expected: OK.
- [ ] **Step 5: Commit.** "feat(pit): venue bar and auction readers"

### Task 2: Security panel — primary feed, identity, splits (`_panel.py`)

**Files:**
- Create: `DataMiner/dataminer/pit/_panel.py`
- Test: `DataMiner/test/test_pit_panel.py`

**Interfaces:**
- Consumes: `load_feed` frames from Task 1.
- Produces:
  - `primary(feeds) -> DataFrame[symbol, day, feed, open, high, low, close, volume, official_open, official_close]`
    - **Primary feed.** The feed with a priced auction (close first, then open). Otherwise, the feed with the
      larger volume summed over the symbol's previous 20 sessions on each feed (shift 1). A tie goes to XNYS.PILLAR.
    - **Prices.** `open` = `auc_open`, else the venue open; `close` = `auc_close`, else the venue close. The flags say
      which.
    - **High and low.** high = max(venue high, open, close); low = min(venue low, open, close).
  - `chains(panel, sessions, reuse) -> panel + 'sid'`
    - `sid` = `f"{symbol}@{first day:%Y%m%d}"`.
    - A new sid starts when:
      - the gap is more than 10 sessions;
      - the day is in `reuse[symbol]`;
      - the feed changes with |open / previous close − 1| > 0.20.
    - `sessions` is the sorted list of trading days.
  - `link_renames(panel) -> dict[new_sid, old_sid]`
    - A sid ending on session t is linked to one starting on session t+1 on the same feed, when
      |open / close − 1| ≤ 0.05 **and that candidate pair is the only one**. Ambiguous cases are counted, not
      linked.
    - The **history** of a linked sid is prepended (warm-up and open positions carry across). Membership still
      joins on (symbol, day).
  - `jumps(panel, explained) -> DataFrame[symbol, day, ratio]`
    - Overnight open / previous close is > 3 or < 1/3, within a sid, and not in `explained` (split days).
  - `SPLIT_RATIOS = (2, 3, 4, 5, 10, 1.5, 1/2, 1/3, 1/4, 1/5, 1/8, 1/10, 1/15, 1/20, 1/25, 1/30, 1/50)`
  - `detect_splits(sid_frame) -> list[(day, k)]`
    - The price falls by k, i.e. open_t / close_{t−1} = 1/k within 3%.
    - Volume moves reciprocally: median volume over the 10 sessions from t, divided by the median over the 10
      sessions before t, lies in [k/2, 2k].
  - `adjust(sid_frame, events) -> sid_frame`
    - Prices before each event day are divided by k; volumes are multiplied by k.

- [ ] **Step 1: Write the failing tests.**
  - `test_primary_ignores_unpriced_auction`
    - On XNAS, the auction rows have NaN prices (dropped by Task 1, so absent) and the volume is larger.
    - On XNYS, there is a priced close.
    - Expected: XNYS is primary, and `official_close` is True.
  - `test_primary_fallback_uses_prior_20_sessions_volume`
    - Same-day volume is higher on feed X, but the prior 20 sessions are higher on Y. Expected: Y.
  - `test_high_low_cover_official_prices`
  - `test_chain_breaks_on_gap_over_10_sessions`, and does not break at a gap of exactly 10.
  - `test_chain_breaks_on_reuse_day`
  - `test_listing_transfer_keeps_chain`: a feed change within 20% keeps the same sid.
  - `test_rename_linked_only_when_unique`
  - `test_detect_split_two_for_one`: price halves and volume doubles → (day, 2).
  - `test_price_halving_without_volume_is_not_a_split`
  - `test_adjust_divides_prices_and_multiplies_volume_before_event`
  - `test_jumps_skip_explained_days`
- [ ] **Step 2: Run the tests.** Run: `conda run -n miner python -m unittest test.test_pit_panel`. Expected:
  ImportError.
- [ ] **Step 3: Implement.** Keep the functions pure on DataFrames. Group by symbol or sid with sorted days.
- [ ] **Step 4: Run the tests.** Expected: OK.
- [ ] **Step 5: Commit.** "feat(pit): primary feed, security identity chains, split detection"

### Task 3: Portfolio engine (`_portfolio.py`)

**Files:**
- Create: `DataMiner/dataminer/pit/_portfolio.py`
- Test: `DataMiner/test/test_pit_portfolio.py`

**Interfaces:**
- Produces:
  - `Market`: a dataclass of aligned day × sid float arrays `open, high, low, close, cost` plus `days`, `sids`.
    - `cost` = `cost_per_side(dv50)`.
    - `last[j]` = the index of sid j's last bar.
  - `Order(sid: int, weight: float | None, stop: float | None = None)`
    - `weight` = target fraction of equity, from the prior close. None = sell all.
  - `run(market, decide, zero_payoff=False) -> Result`
    - `decide(t, book) -> list[Order]` is called after the close of day t. `book` holds sid → (shares,
      entry_day, stop) and `equity`.
    - **Orders fill at the open of t+1:**
      - sells first, at open × (1 − cost);
      - then buys and trims to the target weight of the equity at the close of t, at open × (1 ± cost).
    - **Stops.** On the entry day, a close ≤ stop exits at close × (1 − cost). On later days, a low ≤ stop exits at
      min(stop, open) × (1 − cost).
    - **Delisting.** On day `last[j]`, the position is sold at that close × (1 − cost), or at 0 with `zero_payoff`.
    - **End.** Everything is sold at the final close.
  - `Result`:
    - `equity` (pd.Series by day);
    - `trades` (DataFrame: sid, entry_day, exit_day, entry_px, exit_px, reason);
    - `turnover` (traded notional / average equity per year);
    - `invested` (average invested share).

- [ ] **Step 1: Write the failing tests.**
  - `test_buy_fills_next_open_with_cost`
  - `test_rebalance_trims_to_target_weight`
  - `test_stop_entry_day_checks_close_only`: on the entry day, low < stop < close → still held.
  - `test_stop_later_day_fills_min_stop_open`: a gap below the stop fills at the open.
  - `test_delisted_position_sold_at_last_close`, and at 0 with `zero_payoff`.
  - `test_cash_when_no_orders`: equity stays flat.
  - `test_equity_identity`: equity = cash + Σ shares × close every day.
- [ ] **Step 2: Run the tests.** Run: `conda run -n miner python -m unittest test.test_pit_portfolio`. Expected:
  ImportError.
- [ ] **Step 3: Implement.** Use a plain loop over days.
- [ ] **Step 4: Run the tests.** Expected: OK.
- [ ] **Step 5: Commit.** "feat(pit): day-by-day long-only portfolio engine with stops, delistings, costs"

### Task 4: Strategies and performance (`_overlay.py`, `_perf.py`)

**Files:**
- Create: `DataMiner/dataminer/pit/_overlay.py`
- Create: `DataMiner/dataminer/pit/_perf.py`
- Test: `DataMiner/test/test_pit_overlay.py`
- Test: `DataMiner/test/test_pit_perf.py`

**Interfaces:**
- Consumes: Task 3 `Market`, `Order` and `run`.
- Produces (`_overlay.py`):
  - `momentum(close) -> ndarray`: the 12-1 score, NaN before 252 bars.
  - `month_ends(days) -> set[int]`: the last session index of each month.
  - `strategy(name, market, member, signal, stop, regime_on, n=20) -> decide`
    - `name` is one of B0, A, B, C, K.
    - `member`, `signal`: day × sid bool arrays. `stop`: day × sid float, the Kell stop on signal days.
    - `regime_on`: a day bool array.
    - **Eligibility** on day t: member, ≥ 252 bars, close ≥ 5, and a finite score.
    - **B0.** At a month end: if the regime is off, sell all; else target the top n at 1/n each.
    - **B.** At a month end, from the top 40: names with a signal in t−19..t first (by score), then the rest; hold
      the top n.
    - **C.** The B0 holdings. Names with a signal in t−19..t get weight 2, the others 1, normalised.
    - **A.**
      - At a month end: S = the top n. Holdings not in S are sold, and everything is sold if the regime is off.
      - On every day t: for a name in the current S that is not held, with signal[t] and the regime on → buy at
        weight 1/n with stop[t].
    - **K.** On every day: an eligible signal with a free slot (fewer than n held) → buy at 1/n with stop[t].
      - Exit: the E0 trail, so a close < ema20 sells the next open, plus a 30-session cap.
      - It needs the `ema20` array: `strategy(..., ema20=...)`.
      - Signals are taken in descending RS order when slots are short.
- Produces (`_perf.py`):
  - `monthly(equity) -> Series` of month returns.
  - `summary(equity, bench_equity) -> dict`: cagr, vol, sharpe, maxdd, beta, alpha_ann, years.
  - `sharpe_diff_test(mv, mb, draws=10000, block=6, seed=20261206) -> {'diff','p','lo','hi'}`
    - A paired stationary bootstrap (Politis–Romano, geometric block lengths with mean 6) of Sharpe(V) −
      Sharpe(B0).
    - p = (1 + #{diff* ≤ 0}) / (1 + draws); lo and hi bound a 90% interval.
  - `holm(pvals: dict, alpha=0.10) -> dict[name, bool]`.

- [ ] **Step 1: Write the failing tests.**
  - `test_momentum_skips_last_month`
  - `test_month_ends`
  - `test_b0_holds_top_n_equal_weight`
  - `test_regime_off_goes_to_cash`
  - `test_ineligible_under_5_dollars`
  - `test_b_prefers_recent_signal_within_top_40`
  - `test_c_doubles_signalled_weight`
  - `test_a_buys_only_selected_on_signal`
  - `test_a_sells_deselected_at_rebalance`
  - `test_k_respects_slot_limit`
  - `test_sharpe_and_maxdd_known_series`
  - `test_sharpe_diff_detects_better_series`, and is null on identical series (p > 0.4).
  - `test_bootstrap_reproducible`
  - `test_holm_step_down`
- [ ] **Step 2: Run the tests.** Run:
  `conda run -n miner python -m unittest test.test_pit_overlay test.test_pit_perf`. Expected: ImportError.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run the tests.** Expected: OK.
- [ ] **Step 5: Commit.** "feat(pit): momentum overlay strategies and portfolio statistics"

### Task 5: Explore run and gate (`examples/pit_data/overlay_explore.py`)

**Files:**
- Create: `DataMiner/examples/pit_data/overlay_explore.py`
- Modify: `DataMiner/dataminer/pit/_overlay.py`: add `gate(sharpes: dict) -> dict` (which variants reach confirm).
- Test: add `test_gate` to `test/test_pit_overlay.py`.

**Interfaces:**
- Consumes: Tasks 3–4, `validate.frames`, today's `spx` roster (`index_tickers`), `kell_frame`,
  `relative_strength_rank`, `market_uptrend`.

**Behaviour:**
- **Data.**
  - The universe is today's `spx` roster. Bars are truncated before 2018-05-01.
  - The member mask is all True. This is the stated survivorship bias.
- **Signals.** Production `kell_frame` signals, with the market filter, the RS rank within the roster, and the
  RS line.
- **Run.** B0, A, B, C and K, plus the ^SPX benchmark.
- **Outputs, written to `~/miner-data/research/kell_overlay/`:**
  - `explore_report.txt`: the summary per strategy, calendar years, turnover, invested share, and A's fill rate;
  - `overlay_gate.json`, write-once.
- **Gate.** A variant reaches confirm when its explore Sharpe ≥ B0's.

- [ ] **Step 1: Write the failing test.** `test_gate`: `{'B0': 1.0, 'A': 1.2, 'B': 0.9, 'C': 1.0}` → A and C pass.
- [ ] **Step 2: Run the test.** Expected: FAIL (no `gate`).
- [ ] **Step 3: Implement `gate`.** Run the test. Expected: OK.
- [ ] **Step 4: Write the runner and run it.** Read the report. Check:
  - the last equity day ≤ 2018-04-30;
  - every strategy has trades.
- [ ] **Step 5: Commit the code.** Then append the explore results to the research log. Commit:
  "feat(kell): overlay explore run and frozen gate".

### Task 6: Confirm data build and audit (`examples/pit_data/overlay_data.py`)

**Files:**
- Create: `DataMiner/examples/pit_data/overlay_data.py`

**Subcommands:**
- **`build`**
  - Load both feeds over 2018-05..2025-11 (Task 1).
  - Apply `primary` and `chains` with an empty reuse list.
  - Restrict to the symbols that are ever S&P members in the fja list, joined on (symbol, day). Map BRK.B and BF.B
    between '.' and ' '.
  - **Mongo match.** A sid is matched to the Mongo ticker of the same symbol ('.' → '-') when the median absolute
    difference of daily close-to-close returns, over the overlap, is < 0.2%.
  - **Splits.**
    - Matched sids use Mongo `stock_splits` events.
    - Unmatched sids use `detect_splits`.
    - Report the detector's recall and false-positive rate on the matched sids.
  - **Jumps.** List `jumps` to `reuse_candidates.csv`.
  - **Volume.** Matched sids use Mongo consolidated volume for dv50. Unmatched sids use venue volume × the day's
    median ratio.
  - Write `panel.parquet` and `audit.txt`. The audit covers:
    - unmatched member-days (target < 2%);
    - linked renames and ambiguous ones;
    - reuse candidates;
    - proxy fills;
    - detector recall and false positives;
    - members with fewer than 252 sessions.
- **`freeze`**
  - Write `reuse_rulings.json` (write-once) from the reviewed candidates.
  - Rulings are made from price and volume only. Each ruling is recorded with its reason.
  - Rebuild the chains with the rulings and rewrite `panel.parquet`.

- [ ] **Step 1: Run `build`.** Read `audit.txt`. Unmatched member-days must be < 2%; otherwise, find the cause before
  going on.
- [ ] **Step 2: Rule on the candidates and run `freeze`.** Record each ruling's reason in the ledger.
- [ ] **Step 3: Commit.** "feat(kell): survivorship-free S&P 500 confirm panel build and audit"

### Task 7: Confirm run, survivorship gap, report (`examples/pit_data/overlay_confirm.py`)

**Files:**
- Create: `DataMiner/examples/pit_data/overlay_confirm.py`
- Modify: `DataMiner/dataminer/pit/_overlay.py`: add `verdict(rows) -> dict`, the four-condition rule plus
  robustness.
- Test: add `test_verdict_*` to `test/test_pit_overlay.py`. Cover each condition failing alone, and a robustness
  flip → "not automatable".

**Behaviour:**
- **Run.** B0, the gated variants, K and the ^SPX benchmark on `panel.parquet`.
  - The first decision is 2019-04-30. Returns are measured 2019-05-01 to 2025-11-28.
  - Kell signals come from `kell_frame` on the adjusted panel, with the RS rank among the day's members.
- **Sensitivities:**
  - splits left unadjusted;
  - linked renames excluded;
  - zero payoff;
  - close-only stops for A.
- **Survivorship gap.** Rerun every strategy with today's roster as the member mask over the same days. Report each
  metric as PIT minus today's roster.
- **Outputs:**
  - `confirm_report.md`;
  - `confirm_result.json`, write-once.
- **Write-up.** Append the result to `docs/plans/2026-12-01-kell-stages.md`.

- [ ] **Step 1: Write the failing `test_verdict_*` tests.** Run them. Expected: FAIL.
- [ ] **Step 2: Implement `verdict`.** Run the tests. Expected: OK.
- [ ] **Step 3: Write the runner and run it.** Read the report. Check that the last return day is 2025-11-28.
- [ ] **Step 4: Commit.** Commit the code, then the write-up: "feat(kell): overlay confirm run, verdict, survivorship
  gap".
