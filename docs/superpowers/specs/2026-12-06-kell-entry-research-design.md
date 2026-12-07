# Kell entry research on survivorship-free data — design

Date: 2026-12-06. Branch `kell-pit-data` (from `kell-loose-exits` at 6e1ab93, unmerged). Revision 8, after eight Codex
reviews.

## Intent

The user wants to raise returns by improving the entry conditions and patterns. The 2026-12-06 fund evaluation found:

- The Kell signal's edge over random same-day uptrend stocks is small, about 0.1R.
- The headline results are inflated by survivorship, because every research universe is made of *current* index
  members.

So "better" means a larger **lift over matched controls under the same exit**. It does not mean a larger raw R. That
lift must hold on point-in-time (PIT) data that includes stocks which later left the index or were delisted.

## Three stages

| Stage | Data | Decides |
|---|---|---|
| 1. Explore | Mongo bars, signal date < 2018-03-01, trade closed before 2018-05-01; design + explored + mid | which features are picked; written once to `entry_picks.json` |
| 2. Retrospective replication | Databento PIT sets, signal date 2018-05-01 → 2026-05-31 | which picks go to stage 3; also measures the survivorship gap |
| 3. Forward holdout | signals dated after the freeze, untouched | adoption: the filtered policy vs the unfiltered one |

**Why stage 2 cannot be the adoption gate.** The 2018-2026 outcomes are not untouched.

- Whole-strategy results on current members were already seen, in the loose-exits test and the fund evaluation.
- Relative-volume lift was measured on overlapping outcomes. See `docs/plans/2026-12-01-kell-stages.md`, around line
  300.
- So F3 (signal-day volume) is **not an independent replication** in stage 2. It is reported, but it cannot pass on
  stage 2 alone.

**What may be read in the stage-2 data before the freeze:** counts only. That covers coverage, identity, splits,
calendar and E0 parity. Nothing returns-based.

## Data

**Bars.** Bought 2026-12-06, user-approved, about $54.

- Databento `ohlcv-1d`, ALL_SYMBOLS, XNYS.PILLAR + XNAS.ITCH, 2018-05 → 2026-11.
- Stored in `~/miner-data/daily/<dataset>/<YYYY-MM>.dbn.zst` and `.symbology.json`.
- All 206 stored months decode completely and carry mappings.
- **What a bar is.**
  - It covers one UTC calendar day on one venue, extended hours included.
  - Prices are raw, not split-adjusted.
- **Each venue carries most US stocks.** Both feeds have every S&P member.
- **Measured on 2025-03 S&P members, venue bar vs the consolidated regular-session bar:**

  | Field | Days off by > 0.5% |
  |---|---|
  | open | 23.5% |
  | close | 9.8% |
  | low | 10% (6.2% of days below the regular-session low by > 0.5%) |

**Official auction prices.** These need the user's approval, about $55.5.

- Databento `statistics` for both venues, stored in `~/miner-data/daily/<dataset>.statistics/`.
- They give each venue's official opening and closing auction prices.
- An auction runs only on the primary listing venue, so the same records also give a dated primary-listing map.

**Membership.**

- The S&P 500 PIT list from github.com/fja05680/sp500, commit a2430f2 (to 2026-09), stored in
  `~/miner-data/pit/sp500_fja05680/`.
- 99.9% of list rows from 2018-05 onward match a Databento symbol in their month. The four unmatched tickers are
  CPRI, KDP, WYND and LHX.

**Trading days.** Only days open in Mongo `trade_calendar` (XNYS) are kept; XNAS has weekend-dated records.

**Tooling.** Validation needs the `zstd` executable (Homebrew) for the frame-integrity check.

**These files are never deleted or moved.** The fetcher resumes and validates. Switch keys with
`DATABENTO_KEY_FILE`. A dated backup goes in `~/miner-data/backups/`.

## Stage-2 price conventions: proxies, labelled as such

**Timing.**

- A signal is known when its bar is complete.
- With `statistics`, the official close is used, and the bar's high/low/volume are the venue's full UTC day.
- Entry is at the next session's official open.
- In the fallback (no `statistics`):
  - entry is at the next UTC bar's venue `open`, which may be a pre-market print;
  - the signal uses the venue `close`.
  Results are labelled "proxy fills".

**Stops.**

- The venue low can include pre-market and after-hours trades, so it may come before the entry or after the close.
- Primary: a stop is hit when the venue low ≤ stop, and it fills at min(stop, that day's open). The label is
  "proxy stops".
  - On the entry day the stop is active only after the fill, and the intraday path is unknown. So only the close is
    checked that day, and it fills at the close.
- Sensitivity:
  - a stop is hit only when the official (or venue) close ≤ stop, and it fills at that close;
  - on the entry day only the close is checked.
- A pick whose stage-2 verdict flips between the two is "not replicated".

**Terminal outcomes.**

- If a security's bars end while a trade is open, the trade exits at its last close, with the reason `ended`. A
  stress test uses a payoff of zero (no recovery); the SIVB-type case is a halt with no realisable price.
- Such trades are never dropped. Controls are treated the same way.
- A pick whose verdict flips between the bounds is "not replicated".
- Trades still open at the end of the data are dropped and counted.

## Stage-2 universes

**U2 `sp500`** is the primary replication. Every member is a common stock.

- Membership is an as-of join: the last list row dated on or before the signal date. The list has gaps, for
  example 2018-04-24 → 2018-05-03.
- Trades keep their full path after the name leaves the index.

**U1 `liquid`** is a mixed-security sensitivity. It is **not part of any gate**.

- Each day: securities ranked 1-1500 by 50-session mean primary-venue dollar volume, with close ≥ $5 and ≥ 252
  sessions of history.
- Non-common shares are excluded with today's nasdaqtrader directories (ETF flag) and symbol patterns: warrants,
  units, rights and preferreds.
- That exclusion uses future information. It drops surviving ETFs but keeps departed ones, such as delisted ETNs.
- The share of U1 signals from departed names with no classification is reported.
- U1 is also reported restricted to securities known to be common stock: in the directories as non-ETF, or ever an
  S&P member.

## Signals, trades and lift (frozen comparison, used in stages 1 to 3)

**Signals.** Production `kell_frame` at commit 6e1ab93, wedge pop | crossback.

- The market filter uses `^SPX` closes from Mongo.
- The RS rank is computed within the universe on each day.
- The production RS-line filter is on.

**Trades.**

- Entry at the next session's open. If that session has no bar, or no required open price, the signal is skipped
  and counted. With `statistics`, the required open is the official opening price.
- **Tradable fill** (all stages, signals and controls alike):
  - The production skip rule (`MIN_RISK_ATR`) is decided on the opening print.
  - Taking a trade is modelled as a marketable order sent right after the open. It fills at open ×
    (1 + `cost_per_side`): one extra cost side of slippage on top of the round-trip cost.
  - So no fill uses the very auction price that decided eligibility.
- The production skip rule (`MIN_RISK_ATR`) applies.
- The production stop applies.
- The primary exit is E0 (EMA20 / 30 sessions).
- `sma50/120` is a diagnostic.

**Taking trades.** One trade per security at a time (`one_at_a_time`), on the **unfiltered** signal set. A filter
*labels* these fixed trades as kept or dropped; this is the research endpoint of stages 1 and 2. Stage 3 replays the
filtered policy itself, where dropping a trade can admit a later signal.

**Outcome.** Net R = (return − 2 × `cost_per_side(50-session dollar volume)`) / risk.

**Controls**, the same procedure as the 2026-12-06 fund evaluation:

- Candidates are every same-day, same-universe security that:
  - is in an uptrend (close > SMA200, SMA50 > SMA200);
  - is not signalling;
  - has RS within ±0.10 of the signal's;
  - has ≥ 252 sessions of history.
- They are sorted by symbol, then shuffled with `numpy.random.default_rng(zlib.crc32(f'{ticker}{date:%Y-%m-%d}'.encode('utf-8')))`.
- In that order, each is traded with the signal's stop distance in ATR and the same exit.
- The first 10 that produce a finished trade are used. Controls skipped by the `MIN_RISK_ATR` rule are passed over.
- Lift = signal net R − mean control net R.
- A signal with no usable control is excluded from lift and counted.

**Inference.**

- Block bootstrap over trading dates: 40-session blocks (E0 holds at most 31 sessions), 10,000 draws, one-sided.
- Sensitivity with 20- and 60-session blocks. For `sma50/120`, 130-session blocks.

## Candidate features

Each feature is measured with information up to the signal bar's close. A signal without the full window is excluded
from that feature's test and counted.

| # | Feature | Hypothesis |
|---|---|---|
| F1 | close / max(high over 252 sessions, signal bar included) | near highs = better |
| F2 | mean volume of the 5 sessions before the signal ÷ mean of the 50 sessions before the signal | quiet before = better |
| F3 | signal-day volume ÷ mean of the 50 sessions before the signal | higher = better (not independent in stage 2) |
| F4 | abs(signal-day open ÷ prior close − 1) | smaller absolute gap = better |
| F5 | (close − low) ÷ (high − low); 0.5 when high = low | near high = better |
| F6 | close ÷ close 126 sessions earlier − 1 | stronger trend = better |
| F7 | sessions since the last bar whose high was the 252-session high | short base = better |
| F8 | share of same-sector names above SMA50 | stage 1 only; the sector is missing for delisted names |

## Decision rules

**Stage 1 (pick).**

- Quintiles use cutoffs from the pooled explore distribution; ties go to the lower quintile.
- A feature is picked if both of these hold:
  - the lift is monotone in the hypothesised direction across quintiles, in each of design and explored;
  - the pooled favourable-2-vs-other-3 difference has bootstrap p < 0.025.
- The decision is made on stages pooled; per-stage results are reported.
- If a quintile is empty in design or in explored, monotonicity is "inconclusive" and the feature is not picked.
- The filter keeps the 2 *favourable* quintiles in the hypothesised direction. For F2, F4 and F7 these are the 2
  lowest.
- Frozen in `entry_picks.json`, written once: direction, cutoffs, commit hash and freeze date.

**Stage 2 (replicate; triage only).** Each pick's frozen stage-1 cutoffs are applied as absolute feature values:
kept means in the 2 favourable quintiles. For each pick on U2:

- p₁ tests that kept lift > dropped lift;
- p₂ tests that kept lift > 0;
- the pick's p is max(p₁, p₂), with Holm over the picks at 10%;
- the estimate must be ≥ 0.10R, the pre-declared minimum worthwhile difference;
- the verdict must hold under every sensitivity:
  - the close-only stop rule;
  - the zero-payoff stress;
  - detected splits left as real moves;
  - the run without rename-linked names;
  - 20- and 60-session blocks.

U1 is reported beside it and decides nothing.

A pick that passes goes to stage 3. Rough power: U2 has about 1,800-1,900 signals, of which about 190 are pops. At 80%
power, the detectable difference is about 0.3R for crossbacks and 0.9R for pops. A null result is reported as
inconclusive, not as "no effect".

**Stage 3 (forward holdout).** This spec fixes the gate. Execution details go in a separate
`forward_protocol.md`/`.json`, which is written once.

That protocol **must pass an independent review before the first enrolled signal**. It must freeze:

- **Policy.** The frozen production signal pipeline with the E0 exit. The filter is the conjunction of the stage-2
  passes, using their frozen cutoffs. If nothing passes stage 2, there is no stage 3.
- **Universe.** Point-in-time: on each signal date, the union of the Mongo `index_tickers` snapshots (spx, ndx, iwm,
  iwd, iwf).
  - For each index, the latest snapshot with `as_of_date` ≤ the signal date.
  - The roster is archived in the write-once forward log at signal time.
- **One price basis for everything.** Point-in-time and unadjusted as of the signal date, or explicitly adjusted.
  Stops and ATR are converted into executable price units at entry. Mongo yfinance bars are adjusted, so they are not
  mixed with raw venue prints without conversion.
- **Execution.**
  - The order latency after the open and the paper-fill rule, timestamped from an executable quote or bar.
  - The stop is active only after the fill.
- **Coverage.**
  - Every position and every attempted control needs equivalent regular-session coverage on the actual session
    calendar, early closes included.
  - Missing bars come from one frozen source; buying them needs the user's approval.
  - Otherwise the trade is unresolved.
- **Terminal outcomes.** Primary R uses documented economic proceeds: merger consideration or delisting proceeds.
  The last close is a fallback. A zero-payoff stress is reported separately.

**The gate itself is fixed here.**

- **Enrollment.** Signals dated from the freeze date through freeze + 12 calendar months. Every enrolled trade, under
  both policies, is followed to its exit. The evaluation runs once, after the last enrolled trade has exited. No
  interim looks at returns; counts are allowed.
- **Pass.** Both of these, with a paired bootstrap over 40-session date blocks (covering E0's 31-session horizon):
  - the fixed-cohort kept-minus-dropped lift is ≥ 0.10R, with one-sided p < 0.10;
  - the policy replay difference (filtered mean lift per trade − unfiltered) is > 0, with a one-sided 90% lower
    bound > 0. The pass margin is 0.
  The verdict must also hold under the zero-payoff stress.
- **Unresolved trades.** If any enrolled trade or any attempted control is unresolved, the verdict is
  "inconclusive".
- **Precedence.** For stage 3, the reviewed protocol's execution rules replace the shared stage-1/2 fill and stop
  proxies.

**Bootstrap rule (all stages).**

- A required group that is empty before resampling makes the result "inconclusive". The groups are kept, dropped,
  and each replay policy's trades.
- A draw in which a required group is empty is redrawn. The share of redrawn draws is reported; above 1%, the result
  is "inconclusive".

**Logging.** The job reads data and writes logs only. There is no production change. Adoption is the user's decision.

## Survivorship gap (a stage-2 deliverable)

- Rerun U2's whole strategy with an identical pipeline, except that membership is the **frozen current roster**: the
  latest Mongo `spx` snapshot, dated in the report.
  - The roster is keyed by security identity, not ticker. Each roster ticker is mapped back through the linked
    renames, so today's `META` includes `FB` before the rename.
  - A roster name whose history cannot be linked is counted.
- **Report:**
  - raw net R and lift for both rosters, with paired bootstrap intervals;
  - a split of the PIT-only names into continuing former members and delisted names.

## Splits

- **Surviving names:** verified dates and ratios from Mongo `stock_splits`.
- **Departed names:**
  - A detector flags overnight moves matching a common ratio (2, 3, 4, 5, 10, 1.5, 1/2 … 1/50) within 3%, with
    volume moving reciprocally.
  - Its recall and false-positive rate are measured on the surviving names first.
  - Stage 2 is reported both ways: detected events adjusted, and left as real moves. A pick must pass both ways.
- No name is dropped and no history is cut for an unexplained jump.
- **Adjustment.** Prices are divided by the ratio backward from the event, and volumes multiplied. Stops and ATR come
  from the adjusted series.

## Security identity

- A bar is resolved by (feed, instrument_id, UTC date) inside the symbology interval [d0, d1).
- The primary feed per security-day is the feed with that day's auction records. In the fallback, it is the feed
  with the larger volume over the 20 completed sessions ending the session before the fill day (never the
  fill day itself).
- A security's history is the chain of its symbol's segments on the primary feed. A **listing transfer does not
  break the chain**: the same symbol continues on the other feed with close-to-open within 20% (e.g. WMT, NYSE →
  Nasdaq). Open trades and static-roster identity carry across it, and each transfer is listed in the audit.
- The chain breaks only when one of these happens:
  - there is a gap of more than 10 sessions;
  - a symbol in the reuse list changes hands.
- **The reuse list.** Symbols whose series has an unexplained overnight move above 3× or below 1/3× are listed with
  their dates. Each one is reviewed and ruled "reuse" or "real move" in a frozen file, before any return is read; the
  reviewer sees price and volume only. Example of a reuse: `META` was an ETF before Meta Platforms.
- **Renames.** Renames such as FB→META are linked when one symbol ends on day t and another starts on day t+1 on the
  same feed with close-to-open within 5%.
  - Links are price-based, not dated security IDs (none are available without a paid purchase), so stage 2 is also
    reported without the linked names. A pick must pass both ways.
- Membership is joined on (symbol, date), the ticker in force that day.
- **Audit counts are reported:**
  - unmatched member-days (target < 2%);
  - reuse rulings;
  - linked renames;
  - members with less than 252 sessions of history.

## Non-goals and anti-goals

- No production, alert or deploy change. Stage 3 is a read-and-log research job.
- No re-testing of rejected rules:
  - the 2026-12-05 book rules;
  - ATR contraction;
  - Base n' Break;
  - Reversal Extension.
- The momentum holdout stays unused.
- No data purchase beyond `statistics` without the user's approval. If `statistics` is declined, stage 2 runs on the
  labelled fallback.

## Left to the builder

- File layout under `dataminer/pit/` and `examples/pit_data/`.
- Bootstrap implementation details.
- The common-stock symbol patterns.
- How stage 3 is scheduled; locally is fine.
