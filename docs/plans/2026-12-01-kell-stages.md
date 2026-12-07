# Oliver Kell price-cycle stages (2026-12-01)

## Why

A review of the existing implementation found these problems:

- `WedgePop` (`_wedge_pop.py`) detects only a cross back above EMA10/20.
- It has a loose volume test: any volume spike within 22 days.
- It requires falling ATR on the pop day itself.
- It has no wedge detection: the `WedgeConfig` fields are unused.
- It has no trend context.

Stored `wedge_status` pops on S&P 500 names (2000–2026) did no better than random entries.
The averages were +0.07% vs 0.00% per trade, using a Kell-style exit (stop at the pop low,
trail on EMA10). Wedge drops lost money as shorts.

## Method

- **Stages as explicit daily rules.** Parameters were taken from Kell's descriptions, not
  fitted.
- **Execution model, shared by every setup and baseline**:
  - entry at the next open, 5 bp per side;
  - intraday stop;
  - after a close below the trail, sell at the next open;
  - time cap.
- **Baseline**: random uptrend days with a 1.25 ATR stop and the same exits.
- **Design period**: 2000–2014 (S&P 500 + NDX current members).
- **Hold-out period**: 2015–2026. Every variant was reported, not just the winners.
- **Third check**: 1,793 current Russell 2000 names outside the S&P 500 and NDX. This
  universe was never used for design, and the rules were frozen before it was run.

## Results

Lift is the average return per trade minus the baseline, with an EMA20 trail and a
30-session cap unless noted.

| Stage | Design lift | Hold-out lift | Russell 2000 lift (se) | Verdict |
|---|---|---|---|---|
| Wedge Pop: wedge + pop on ≥2× volume + uptrend | +0.61% | +0.50% | +0.31% (0.11) | **ship** |
| EMA Crossback | +0.15% | +0.17% | +0.36% (0.06) | **ship** |
| Wedge Pop with ATR contraction before the pop | +1.15% | −0.37% | — | rejected (overfit) |
| Base n Break | +0.10% | +0.10% | — | rejected (≈ baseline) |
| Exhaustion Extension as an exit (close ≥ 3 ATR over EMA10) | worse | worse | — | rejected |

- The pop-volume threshold behaves monotonically in both periods: lift rises from
  1.2× to 1.5× to 2×. This matches Kell's emphasis on pop volume.
- Wider trails (SMA50, 60 sessions) give larger lifts, but they hold for months.
  EMA20 over 30 sessions fits short-term swing trading and Kell's own 10/20 EMA
  management.
- The production backtest (`python -m dataminer.swing.backtest --kell`) on
  S&P 500 + NDX gives these returns per trade:
  - baseline +0.13%;
  - Wedge Pop +0.78% (by period: +0.71%, +1.14% and +0.50%, against a baseline of
    +0.04%, +0.20% and +0.17% for 2000–12, 2013–19 and 2020–now);
  - EMA Crossback +0.30%.
- About 30–35% of trades are winners: this is trend following, where the gains come
  from a few large trades.
- Caveats:
  - The universes are today's members, so they carry survivorship bias. The useful
    numbers are the lifts over the matched baseline.
  - Wedge Pop lift was positive in 18 of 27 years. EMA Crossback is weaker on large
    caps (14 of 27 years) but strong on small caps.
  - The production CLI on 1,892 Russell 2000 names (`--kell --indexes iwm`) returns
    these figures per trade:

    | | All | 2000–12 | 2013–19 | 2020–now |
    |---|---|---|---|---|
    | Baseline | +0.03% | −0.02% | +0.02% | +0.07% |
    | Wedge Pop | +0.30% | −0.08% | +0.72% | +0.43% |
    | EMA Crossback | +0.35% | +0.39% | +0.26% | +0.37% |

    For small caps, Wedge Pop shows no edge before 2013; its edge comes from 2013 onward.

## Filters added after the deep study (2026-12-01)

Two findings held on S&P 500 + NDX in 2000–14, in 2015–26, and on unseen Russell 2000
names:

- **Market filter.** Take both stages only while ^SPX closes above its 200-day SMA.
  - Below that line neither stage beat the baseline. On Russell 2000 names the lift
    was −0.01% to −0.11%.
  - The Kell sleeve's 2008 return went from −42.6% to −0.8%. Its max drawdown for
    2000–14 went from −53% to −28%.
- **RS filter.** Take EMA Crossback only for the top 20% by relative strength.
  - For that group the lift was +0.37% in 2000–14 and +0.61% in 2015–26 on
    Russell 2000 names (3–4 standard errors). For everyone else it was about 0.
  - Wedge Pop RS buckets were not significant on small caps, so Wedge Pop has no RS
    filter.
- **Ordering.** Volume ranks setups within a stage. Lift rose with volume in every
  test set: Russell 2000 EMA Crossback gained +1.2% to +1.7% above 3× volume.

The production CLI with both filters returns these figures per trade. The lift is
measured against the baseline with the same market filter.

| | Universe | Avg | Lift | 2000–12 | 2013–19 | 2020–now |
|---|---|---|---|---|---|---|
| Wedge Pop | S&P 500 + NDX | +0.89% | +0.74% | +1.01% | +1.18% | +0.34% |
| Wedge Pop | Russell 2000 | +0.43% | +0.39% | +0.14% | +0.78% | +0.37% |
| EMA Crossback | S&P 500 + NDX | +0.56% | +0.41% | +0.40% | +0.45% | +0.86% |
| EMA Crossback | Russell 2000 | +0.76% | +0.72% | +1.02% | +0.44% | +0.79% |

The filtered baseline averages +0.15% per trade on S&P 500 + NDX and +0.04% on
Russell 2000. EMA Crossback signals fall by about 55–60%.

## Victory in Stock Trading: more techniques tested (2026-12-02)

Each technique was written as a rule from public summaries and interviews. The
parameters came from those sources and were registered before any data was run.
Every rule was tested on S&P 500 + NDX in 2000–14 and 2015–26, and on Russell 2000
names in the same two periods. "Lift" is the gain over a matched baseline.

| # | Technique | Rule | Result | Decision |
|---|---|---|---|---|
| H1 | Reversal Extension | low ≥ 10% (and 7%) below EMA10, reversal bar on ≥1.5× volume, stop at the low | −1.05% S&P hold-out; negative in 3 of 4 sets, worst in bear markets | rejected |
| H2 | Scale out into the 2nd exhaustion extension | sell 50% at the 2nd close ≥ 5% above EMA10, stop to cost | lower return in all 8 stage × set cells | rejected |
| H3 | Breakeven stop | stop to entry after +1R | lower return in all 8 cells | rejected |
| H4 | Leaders at new RS highs | RS line (close / ^SPX) at a 50-session high | Wedge Pop: better in all 4 sets (+0.20, +2.28, +0.61, +0.24 pts over pops without), wide errors; EMA Crossback: inconsistent | **rank + ▲ marker for Wedge Pop** |
| H5 | Market cycle on the index | ^SPX above EMA10 and EMA20, instead of or with the 200-day SMA | no consistent gain | rejected |
| H6 | Liquidity | close ≥ $10, 50-day dollar volume ≥ $20M | on Russell 2000 the edge sits in illiquid names (liquid: about 0) | no filter; do not extend Kell to small caps |
| H7 | Cycle sequence (add on the crossback after a pop) | EMA Crossback within 30 sessions after a Wedge Pop | not significant | rejected |

Production CLI on S&P 500 + NDX, market filter on:

- Wedge Pops at an RS-line high: +1.58% per trade, 43% winners (n = 723).
- Other Wedge Pops: +0.67% per trade.
- By period, at an RS-line high vs not:
  - 2000–12: +0.57% vs +1.14%;
  - 2013–19: +2.22% vs +0.77%;
  - 2020–now: +2.18% vs −0.20%.

The marker therefore ranks setups and does not filter them. Keep watching it with
`--kell`.

## Implementation

- `DataMiner/dataminer/swing/_kell.py` holds the rules, trade simulation and live
  position tracking. The scanner, the backtest and the email all use it.
- `scan()` adds `kell_setups`, `kell_positions` and `kell_market` (`up`, `down` or
  `unavailable`). New setups are withheld unless the current ^SPX bar is above its
  200-day SMA.
- The daily swing email gains a Kell section:
  - setups, with stop, risk %, volume and RS;
  - exits due (closed below EMA20, time limit, stopped);
  - one line listing holdings and their R since entry.
- Kell tickers are published in `swing:pullback:latest` (`kell`) and show as `kell` in
  the Vegas "Swing list" column.
- The legacy `WedgePop` (`wedge_status`, used by StkGuru and the API) and the Gemini
  analysis are unchanged. Replacing them is a separate decision.

## Independent review fixes (2026-12-02)

An independent review (Codex, read-only) found gaps between the backtest and what the
email can execute. Fixed:

- **Time exit.** After the 30th session the trade is sold at the next open, like the
  EMA20 trail. Before, the backtest used that session's close, which an after-close
  email cannot act on.
- **One trade per ticker.** The backtest ignores signals while a trade on the ticker
  is open, as the daily tracking already did. Baselines follow the same rule.
- **First touch.** An EMA Crossback needs the first EMA10 touch since the last ≥ 2 ATR
  extension bar. Before, only yesterday's low was checked, so a second touch counted.
- **Last bar.** The vectorised backtest now checks the stop on the last bar.
- **Operations:**
  - The mail is marked sent only after SMTP accepts it.
  - A stale ^SPX bar blocks only new setups; open trades are still tracked.
  - Members with no bars count as missing data.
  - `--kell` fails without ^SPX instead of switching the market filter off.
  - The email labels risk % as measured from the signal close.

Same data and periods, 2000–2026, per trade after 5 bp per side. Lift is measured
against the market-filtered baseline:

| Universe | Setup | n before → after | avg % before → after | lift before → after |
|---|---|---|---|---|
| S&P 500 + NDX | Wedge Pop | 2952 → 2921 | 0.89 → 0.93 | +0.74 → +0.76 |
| S&P 500 + NDX | EMA Crossback | 12909 → 6292 | 0.56 → 0.69 | +0.41 → +0.52 |
| Russell 2000 ex SPX/NDX | Wedge Pop | 10717 → 10528 | 0.43 → 0.37 | +0.39 → +0.31 |
| Russell 2000 ex SPX/NDX | EMA Crossback | 33131 → 14756 | 0.76 → 0.88 | +0.72 → +0.82 |

The first-touch rule halves the Crossbacks and raises their average in both universes.
The one exception is Russell 2000 in 2013–19: 0.44% → 0.29%, still above its baseline.

Still open, from the same review. Treat the lifts above as exploratory until these are
done:

- **Survivorship.** The backtest uses today's index members.
- **Baseline matching.** The baseline is not matched on RS, stop distance or date.
- **Out-of-sample status.** Russell 2000 was used to choose the filters, so it is no
  longer out of sample.
- **Costs.** 5 bp per side is low for illiquid small caps.
- **Wedge Pop definition.** It does not test for a converging wedge.

## Frozen-rule validation (2026-12-02)

This follows the review's validation points. The rules were frozen at `945e454`, and
the criteria were written down before the run in
`DataMiner/examples/kell_validation/validate.py`.

- **Universes:**
  - *design*: S&P 500 + NDX.
  - *explored*: Russell 2000 names outside SPX/NDX. These were already used to choose
    the filters.
  - *fresh*: names that appear in some index list from 2025–26 but in none today:
    Russell 1000 mid caps and names dropped from an index. No earlier research used
    them. 467 of the 492 have no bars after October 2026, so this set leans the opposite
    way from survivorship.
- **Controls.** Each signal gets up to 10 other uptrend stocks on the same day, with RS
  within ±0.10 and the same stop distance in ATR. They are traded with the same rules.
  Lift = signal minus the mean of its controls.
- **Costs.** Per side, by 50-day average dollar volume:
  - at least $50M: 5 bp;
  - $10–50M: 15 bp;
  - $2–10M: 30 bp;
  - under $2M: 60 bp.
- **Standard errors.** Clustered by month.
- **Pass rule.** Fresh lift > 0 with t ≥ 2, and positive in at least 2 of the 3 periods.

| Group | design lift (t) | explored lift (t) | fresh lift (t) | fresh by period 00–12 / 13–19 / 20–26 |
|---|---|---|---|---|
| Wedge Pop | +0.59 (3.8) | +0.02 (0.1) | +0.04 (0.1) | −0.13 / −0.16 / +0.43 |
| EMA Crossback | +0.42 (3.6) | +0.49 (2.6) | +0.39 (1.3) | +0.63 / +0.25 / +0.35 |
| Wedge Pop ▲ (RS-line high) | +1.17 (3.5) | +0.14 (0.3) | +1.80 (1.6) | −0.69 / +1.95 / +3.91 |
| Wedge Pop without ▲ | +0.41 (2.2) | −0.00 (0.0) | −0.30 (−1.2) | −0.03 / −0.59 / −0.24 |
| Converging-wedge pops | +0.74 (3.0) | −0.32 (−1.9) | −0.05 (−0.1) | |
| Other pops | +0.47 (2.7) | +0.36 (1.9) | +0.14 (0.3) | |

Verdict against the pass rule:

- **Neither stage passes.**
  - The EMA Crossback is positive in every universe and every period, with
    +0.4–0.5% lift. It misses t ≥ 2 on the fresh set (t = 1.3, n = 3261).
  - The Wedge Pop has no edge outside the design set once the controls are matched.
    The earlier Russell 2000 lift (+0.3%) came from comparing against unmatched
    baselines. Only ▲ pops stay positive on the fresh set, and they are not
    significant.
- **Converging wedge.** Pre-registered adoption rule: adopt only if it beats the other
  pops in both design and fresh. It beats them in design but not in fresh, so it is not
  adopted. The production Wedge Pop stays defined as "a drift into the EMAs, then a
  volume reclaim". It does not test for a strict wedge.
- **What changes.** The email now presents Kell setups as candidates to review and quotes
  these validated numbers. Making ▲ a filter for Wedge Pops, rather than a ranking, is
  supported by every non-design set. That would be a change chosen after seeing the
  fresh data, so it is left as a decision rather than applied.
- **Survivorship.** Index-membership history only goes back to 2025, so 2000–2024
  membership cannot be rebuilt. The same-day controls come from the same universe,
  which cancels the part of the bias shared by all of its names. The fresh set adds
  dropped names.

## Decision: Wedge Pop only at an RS-line high (2026-12-02)

At the user's request, a Wedge Pop now needs the RS line (close / ^SPX) at a 50-session
high. Before, the ▲ marker only ranked pops; now it filters them.

- **Where the rule lives.** `kell_frame` applies it. The scan, the position tracking and
  the backtest therefore all see the same pops, and the email no longer tracks or
  reports exits for pops it never listed.
- **Monitoring.** `evaluate_kell` keeps a "wedge_pop without RS-line high (not emailed)"
  row so the dropped pops can still be watched.
- **Evidence.** This is a post-hoc choice, made after seeing the fresh-universe results,
  so those results no longer test it. Every set outside S&P 500 + NDX supports it:
  - Wedge Pops without ▲: Russell 2000 0.00%; fresh names −0.30%; S&P 500 + NDX
    2020–26 −0.41%.
  - ▲ pops: +1.17% in design and +1.80% on fresh names (t = 1.6).
- **Next test.** It can only be judged on data that arrives from now on.

## Book rules test (2026-12-05)

The definitions were checked against the book itself (*Victory in Stock Trading*, 2021).

- **Rules and pass criteria.** All rules and adoption criteria were fixed before any run in
  `docs/superpowers/specs/2026-12-05-kell-book-rules-design.md`.
- **Verdict universe.** `mid` = the 480 of 510 current Russell 1000 names outside
  SPX/NDX/IWM with at least 400 bars. No Kell research had read them.
- **Measurement.** As on 12-02: matched same-day controls and liquidity costs. Outcomes are
  in R. The difference test is month-clustered and pools design+mid, with Holm over 7
  decisions at 10%. A date-fixed-effects regression, clustered by date and ticker, is the
  cross-check.
- **Scripts:**
  - `examples/kell_validation/book_rules.py` reproduces `validate.py`'s lift exactly on a
    40-name sample;
  - `examples/kell_validation/book_analyze.py` makes the decisions.
- **Outputs** are in `~/miner-data/research/kell_book/`.

**Every change was rejected.**

| # | Book rule | Effect in R: design / mid / explored / fresh | pooled t | Verdict |
|---|---|---|---|---|
| 1 | Wedge Pop without the uptrend requirement (bottoming pops; first reclaim) | bottoming pops' own lift: −0.05 / +0.19 / +0.19 / −0.09 | 0.5 | reject: negative on design; below half the uptrend pops' lift |
| 2 | EMA10/20 converging before the pop (gap in the stock's own bottom 20%) | −0.19 / +0.05 / +0.02 / +0.37 | −0.6 | reject |
| 3 | Crossback = first EMA10 touch within 15 sessions of a reclaim (vs today's "pullback after an extension") | −0.06 / +0.03 / −0.03 / −0.00 | −0.9 | reject |
| 4 | Early in the trend (< 2 extension episodes) vs late | +0.04 / +0.04 / +0.01 / +0.02 | 0.8 | reject (Holm): right sign everywhere, too small to separate from noise |
| 5a | Price ≥ $10 and ≥ 1M shares/day | −0.12 / −0.12 / −0.01 / +0.14 | −2.0 | reject: the liquid names do *worse* (as H6 found) |
| 5b | QQQ > EMA20 instead of ^SPX > SMA200 | −0.01 / +0.02 / −0.01 / −0.02 | −0.1 | reject: no difference |
| 6 | Pop volume vs the 50-day median instead of the mean | −0.01 / −0.04 / +0.01 / −0.03 | −0.9 | reject |

Per stage (report only), early − late: Wedge Pops +0.25 / −0.08 / +0.44 / −0.35 (few late
pops; the signs flip), Crossbacks +0.02 / +0.02 / −0.00 / +0.03. Liquid − illiquid
Crossbacks: −0.11 (t −2.0) / −0.14 (t −2.0) / −0.00 / +0.16.

Dose-response (diagnostic): no measure shows a consistent trend in both design and mid. The
EMA gap, the extension count, RS and distance from SMA200 are all flat. Pop volume rises with
lift on `mid` (rho +0.12, p 0.04) but not on design. Lift in R is heavy-tailed (the median
lift is negative for every definition), so the averages come from a minority of large winners.

**The current production rules hold up on the unseen `mid` names.** This is the first
out-of-sample read of the rules as they ship: the Wedge Pop needs an RS-line high, and the
Crossback needs RS in the top 20%.

| Universe | Wedge Pop: n, lift R (t), lift % | EMA Crossback: n, lift R (t), lift % |
|---|---|---|
| design | 719, +0.25 (3.4), +1.18% | 6554, +0.09 (3.5), +0.39% |
| **mid** | **530, +0.16 (1.9), +1.41%** | **4798, +0.06 (1.3), +0.14%** |
| explored | 1518, +0.08 (1.6), +0.42% | 15115, +0.08 (3.7), +0.43% |
| fresh | 386, +0.15 (1.5), +1.78% | 3531, +0.07 (1.9), +0.39% |

- The Wedge Pop is positive in all three periods on `mid`: +0.19, +0.14 and +0.16 R. The
  fixed-effects regression gives t = 2.0 on `mid`.
- The Crossback is positive on `mid` but weak. It is negative in 2013–19 (−0.07 R).
- Both stay positive in every universe.

What this means:

- The production stages already capture what the book's rules add. The book's literal
  definitions (rule J, rule M, the liquidity floor, the QQQ line) do not improve them on any
  universe that was not used to write them.
- The book's strongest claim, that late-trend entries do worse, shows the right sign
  everywhere but is too small to act on (about +0.03 R).

Caveats:

- `mid` is today's members, so it carries survivorship bias. The same-day controls come from
  the same universe and cancel the shared part.
- Decisions 3 and 5b compare overlapping signal sets. In decision 6, `pop_median` contains
  every `pop_book` trade, so that test rests on the 40–60 pops only the median rule adds. The overlap tables are in the
  analysis output.

No production change follows from this test. The next candidates are the book's exits:
ignition-bar stops, the reconfirmation stop, and the adaptive 10/20 EMA trail.

## Exits test (2026-12-06)

The book's sell rules were tested on the production trades. The entry and the initial stop
were kept, and only the exit changed.

- **Rules and pass criteria.** All rules and adoption criteria were fixed before any run in
  `docs/superpowers/specs/2026-12-06-kell-exits-design.md`. The decision metric is average
  net R per trade.
- **Measurement.** Each trade is compared with itself under E0 (paired ΔR,
  month-clustered). Holm runs over 8 decisions (4 rules × 2 stages) at 10%.
- **Scripts:** `examples/kell_validation/exit_rules.py` and `exit_analyze.py`. E0 reproduces
  `trade_r` exactly on every trade.
- **Outputs** are in `~/miner-data/research/kell_exits/`.

**Every rule was rejected.** No rule beats the production exit (stop, then close < EMA20 →
next open, 30-session cap) in any universe and stage where it would need to.

| Stage | Rule | ΔR design / mid / explored / fresh | pooled t | Verdict |
|---|---|---|---|---|
| Wedge Pop | E1 ignition-bar stop | −0.02 / −0.10 / −0.05 / −0.07 | −2.1 | reject |
| Wedge Pop | E2 reconfirmation stop | −0.01 / −0.00 / −0.01 / −0.00 | −0.6 | reject |
| Wedge Pop | E3 adaptive 10/20 trail | −0.04 / −0.08 / −0.01 / −0.02 | −2.5 | reject |
| Wedge Pop | E4 all three | −0.07 / −0.11 / −0.06 / −0.08 | −2.8 | reject |
| EMA Crossback | E1 | −0.04 / +0.03 / −0.04 / −0.06 | −0.5 | reject |
| EMA Crossback | E2 | −0.01 / +0.00 / −0.01 / −0.02 | −0.2 | reject |
| EMA Crossback | E3 | −0.01 / −0.01 / −0.01 / −0.02 | −2.4 | reject |
| EMA Crossback | E4 | −0.04 / +0.03 / −0.05 / −0.07 | −0.5 | reject |

All four universes pooled (net R per trade; hold = sessions from the signal to the exit):

| | Wedge Pop R | hold | ≥ 3R | EMA Crossback R | hold | ≥ 3R |
|---|---|---|---|---|---|---|
| E0 (production) | +0.110 | 15.4 | 6.3% | +0.035 | 12.5 | 6.4% |
| E1 | +0.055 | 11.6 | 4.8% | +0.004 | 10.4 | 5.2% |
| E2 | +0.102 | 14.7 | 5.9% | +0.027 | 11.9 | 6.0% |
| E3 | +0.080 | 12.8 | 5.2% | +0.024 | 11.8 | 6.0% |
| E4 | +0.035 | 10.2 | 4.0% | −0.000 | 9.8 | 4.9% |
| plain EMA10 trail (diagnostic) | +0.063 | 11.3 | 4.5% | −0.053 | 6.2 | 2.5% |

What this means:

- **Tighter stops cut the large winners more than they save on losers.** Each rule raises the
  win rate by at most about 2 points, but the share of ≥ 3R trades falls. Because lift is
  heavy-tailed, the average falls with it.
- **R per holding session does not improve either.** The shorter holds do not make up for
  the lost R. The realistic check (one trade per ticker under each rule's own exits) gives
  lower total R for every rule. For example, total R on Wedge Pop: E0 338, E2 316, E3 240,
  E1 161, E4 102.
- **E2 (Darvas ratchet) is nearly harmless,** at about −0.005 R. It rarely fires inside a
  30-session hold.
- **The Wedge Drop exit is the same as production.** Its exit day differed on 0 of 6,371
  design Crossbacks and on 0.3% of design Pops.

The independent review of the code found no critical or important issues. The minor ones
are listed in the ledger. Two concern the trade set:

- signals are cut at 2000-01-01 before one-trade-at-a-time;
- the unfinished-trade drop also covers the diagnostics.

Neither matters on the full run: no trades were dropped.

No production change follows from this test. The exit stays as it ships. Together with H2
(scale out) and H3 (breakeven stop) from 12-02, every book exit tested so far loses to the
plain EMA20 trail.

## Loose exits test (2026-12-06)

Spec: `docs/superpowers/specs/2026-12-06-kell-loose-exits-design.md`. Code:
`dataminer/swing/_kell_loose.py`, `examples/kell_validation/loose_exits.py` and `loose_analyze.py`.
Output: `~/miner-data/research/kell_loose_exits/` (`analysis_explore.txt`, `analysis_confirm.txt`,
`picks.json`).

**Setup.**

- **Exits.** Two trails: `ema20` (production) and `sma50`, which sells on a close below
  min(EMA20, SMA50). Four holding caps: 30, 60, 120 or none. Horizons are A = 60, B = 120 and
  C = no cap.
- **Picks.** Made on design + explored, and frozen in `picks.json` before mid + fresh were read.
- **Verdict.** Run on mid + fresh. Signals run 2000-01-01 … 2026-05-31.
- **Parity.** E0 matches `trade_r` exactly in all four universes.
- **Pops below SMA50.** Pops closing below SMA50 at the signal are rare: 16 of 3,156.
- **Dropped trades.** E0 trades left unfinished under some exit were dropped from every exit:
  0 in design, explored and mid, and 25 in fresh. All 25 are names whose data ends in 2025–26
  (they left their index), so they are not caused by the END cut-off.

**Picks.** `sma50` won for every horizon and stage. On the pooled design + explored data, its ΔR
was +0.13 to +0.23R, against ≈ 0 for `ema20` with a longer cap. On its own, a longer cap does
almost nothing. EMA20 ends about 90% of trades before the 30th session, and about 99% before
the 60th.

**Verdicts** (mid + fresh, Holm over 6 at 10%):

| Horizon | Crossback ΔR mid / fresh (t pooled) | Verdict | Pop ΔR mid / fresh (t pooled) | Verdict |
|---|---|---|---|---|
| A sma50/60 | +0.18 / +0.11 (3.8) | **ADOPT** | +0.07 / +0.15 (1.0) | reject (Holm) |
| B sma50/120 | +0.23 / +0.19 (4.3) | **ADOPT** | +0.04 / +0.14 (0.9) | reject (Holm) |
| C sma50/none | +0.22 / +0.18 (4.2) | **ADOPT** | +0.04 / +0.14 (0.9) | reject (Holm) |

The pop ΔR is positive in all four universes, but there are few pops (356 changed in mid), so it
is not significant.

**Horizon policies.** These are realistic: one trade per ticker at a time, both stages.
Values are E0 → B.

| Universe | Trades/yr | Mean R | Total R | Hold (sessions) | R/session | Open positions (mean / p95) |
|---|---|---|---|---|---|---|
| design | 261 → 232 | 0.17 → 0.42 | 1,198 → 2,590 | 13 → 28 | .013 → .015 | 14 / 34 → 26 / 58 |
| explored | 589 → 530 | 0.00 → 0.16 | 52 → 2,186 | 13 → 25 | .000 → .006 | 30 / 82 → 53 / 141 |
| mid | 190 → 169 | 0.07 → 0.30 | 358 → 1,323 | 13 → 27 | .006 → .011 | 10 / 26 → 18 / 45 |
| fresh | 143 → 127 | 0.00 → 0.11 | −11 → 356 | 13 → 25 | .000 → .004 | 7 / 21 → 13 / 34 |

- **B and C are almost the same.** Only ~1.5% of trades reach the 120-session cap.
- **A** keeps about 75–80% of B's gain in R.
- **What it costs.** The win rate falls by 2–3 points and the median trade falls from about
  −0.5R to −1.0R, because the initial stop now ends ~57% of trades instead of ~30%. The holding
  time doubles, and the number of open positions nearly doubles (1.8–1.9×).
- **Significance.** Month-clustered t ignores trades that span adjacent months, so the p-values
  are somewhat optimistic. At t ≈ 4 this does not change the crossback verdicts.
- **Trade frequency falls only ~10%.** Most of the drop in trade count will have to come from
  the entries, for example by dropping or tightening crossbacks.

No production change was made. Switching the trail, the cap, the email and the tracking is the
user's decision.

## Entry features stage 1 (2026-12-06)

**Setup.**

- Spec: `docs/superpowers/specs/2026-12-06-kell-entry-research-design.md` (rev 8). Plan:
  `docs/superpowers/plans/2026-12-06-kell-entry-stage1.md`.
- Data: Mongo bars truncated to dates before 2018-05-01. Signals dated before 2018-03-01, every trade exited before
  2018-05-01.
- Universes: design, explored and mid.
- Trades: production signals, E0 exit, a tradable fill (open × (1 + cost)), and frozen matched controls.
- Outputs: `~/miner-data/research/kell_entry/`. `entry_picks.json` was frozen at commit fcc699f.

**Counts.**

| Universe | Trades | No control | NaN |
|---|---|---|---|
| design | 4,305 | 0 | — |
| explored | 7,908 | 8 | F1 3, F7 3 |
| mid | 2,763 | 0 | — |

- The last signal is 2018-02-28 and the last exit 2018-04-06.
- The mean lift of all signals is +0.090R. The sma50/120 diagnostic is +0.131R.
- An F7 bug, NaN when the 252-session high fell before bar 252, was fixed before the analysis.

**Result.** Each row is the favourable-2 vs other-3 lift difference, pooled, with a 40-session date-block bootstrap:

| Feature | Diff (R) | p | Monotone design / explored | Picked |
|---|---|---|---|---|
| F1 close / 252-high (+) | −0.048 | 0.94 | no / no | no |
| F2 pre-signal volume dry-up (−) | −0.029 | 0.82 | no / no | no |
| F3 signal-day RVOL (+) | **+0.082** | **0.009** | no / no | no |
| F4 abs gap (−) | +0.023 | 0.22 | no / no | no |
| F5 close location (+) | −0.023 | 0.76 | no / no | no |
| F6 126-day return (+) | +0.017 | 0.33 | no / no | no |
| F7 sessions since high (−) | −0.019 | 0.71 | no / no | no |
| F8 sector breadth (+, report-only) | +0.018 | 0.31 | — | — |

**Verdict: no feature passes stage 1, so stages 2 and 3 have nothing to replicate.**

- **F3, RVOL.** The pooled difference is significant: crossbacks +0.081, p 0.012; sma50/120 +0.107. The quintile path
  is not monotone in design or explored. F3 is the RVOL dose response already known from 2026-12-05.
- **F1, nearness to the high.** It points the opposite way to the hypothesis in all three universes: signals far
  from the 252-day high did better. This is an observation only. Using it would need a new pre-registered test.
- **The quintile lifts are noisy.** Per-cell n is 400 to 2,000, and adjacent quintiles differ by about ±0.1R. A
  monotone path across 5 cells is a strict bar at this noise level. It was pre-declared, and it was not relaxed after
  seeing the data.

## Portfolio overlay — explore (2026-12-06)

**Setup.**

- Spec: `docs/superpowers/specs/2026-12-06-kell-portfolio-overlay-design.md` (rev 3). Plan:
  `docs/superpowers/plans/2026-12-06-kell-portfolio-overlay.md`.
- Universe: today's S&P 500 roster, 470 names with bars. It is survivorship-biased, as stated in the spec.
- Data: Mongo bars, split- and dividend-adjusted. Decisions from 2000-01-03; every position is closed at the
  2018-04-30 close.
- The gate is frozen in `~/miner-data/research/kell_overlay/overlay_gate.json` (commit 16df329).

| Strategy | CAGR | Sharpe | MaxDD | Invested | Trades/yr |
|---|---|---|---|---|---|
| B0 12-1 momentum, top 20, SMA200 regime | 19.5% | **0.98** | −32% | 63% | 58 |
| A Kell timing + stop | 1.5% | 0.26 | −20% | 14% | 20 |
| B Kell ranking (top 40, recent signal first) | 19.4% | 0.90 | −30% | 63% | 68 |
| C Kell weighting (2× signalled) | 18.5% | 0.94 | −32% | 63% | 58 |
| K pure Kell, 20 slots, E0 exit | 4.0% | 0.48 | −19% | 42% | 187 |
| ^SPX price index | 3.3% | 0.30 | −57% | — | — |

**Gate: no variant reaches B0's Sharpe, so the pre-registered result is "no overlay".**

**What drove each result.**

- **A.** Only 12% of the selected names gave a Kell signal within their month, so A held cash 86% of the time.
- **B and C.** They tilt toward names with a recent signal. That tilt cost Sharpe (−0.08 and −0.04).
- **K.** It sits well below B0 even on this biased roster.

**What happens next.**

- Confirm still runs B0, K and SPX on the survivorship-free S&P 500 data, for the survivorship gap. The verdict is
  fixed at "no overlay" whatever confirm shows.
- Per the user's priority, Kell falls back to alerts for manual trading. A follow-up spec will decide which alerts are
  worth taking.

## Portfolio overlay — confirm and survivorship gap (2026-12-06)

**Setup.**

- Data: Databento official auction opens and closes. Membership is the fja S&P 500 point-in-time list (668 symbols
  ever, unmatched member-days 0.03%).
- Window: first decision 2019-04-30; returns 2019-05-01 to 2025-11-28 (6.6 years); price return. Nothing on or after
  2025-12-01 was read.
- Outputs: `~/miner-data/research/kell_overlay/` — `confirm_report.md`, `confirm_result.json` (commit f3ecedf),
  `audit.txt`, `reuse_rulings.json`.

**Verdict (pre-registered): no overlay.** No Kell variant passed the explore gate, so Kell does not become an
automated portfolio strategy. It stays an alert source for manual trading.

| Strategy | CAGR | Sharpe | MaxDD | Same strategy on today's roster (CAGR / Sharpe) |
|---|---|---|---|---|
| B0 12-1 momentum, top 20, SMA200 regime | 6.5% | 0.49 | −28% | 21.7% / 1.05 |
| K pure Kell, 20 slots, E0 exit | 4.1% | 0.41 | −14% | 6.3% / 0.58 |
| ^SPX price index | 13.7% | 0.85 | −34% | — |

**Survivorship gap: today's roster inflates the result by 15.1 points of CAGR for B0 and 2.2 for K.** These are the
PIT run minus the today's-roster run, on the same bars.

- **B0 Sharpe falls from 1.05 to 0.49.** With today's roster, the backtest buys future index members during their
  run-ups before inclusion: MRNA, CRWD and DDOG in 2020; APP, COIN, HOOD and DELL in 2024.
- **K Sharpe falls from 0.58 to 0.41.** The pure Kell portfolio loses about 0.17 Sharpe to the bias.
- **Neither strategy beats the S&P 500 price index once the bias is removed.**

**Sensitivities.**

- **Zero payoff for the 4 delistings B0 held:** B0's Sharpe falls to 0.28.
- **Linked renames excluded:** B0 0.47, K 0.40.

**Data findings.**

- **Mongo never applied five 2025 splits:** FAST 2:1, IBKR 4:1, ORLY 15:1, NFLX 10:1, NKTR 1:15 reverse. In
  `ticker_daily_info` these names show −50% to −93% (or +1450%) moves on their split days, and production
  indicators on them are distorted. Not fixed here: a production data change needs the user's decision.
- **Mongo `stock_splits` is unreliable as a split source.** It lists spin-offs as fractional splits and misses some
  real splits. The confirm panel instead derives adjustments from Mongo's adjusted closes, persistent level shifts
  only, and applies the rulings above.

### Correction after the final self-review: the $5 floor (2026-12-06)

**The bug.** The floor compared the split-adjusted close. Mongo's history therefore put NVDA, AAPL, AMZN, NFLX and
AVGO under $5 for years: 6.8% of explore month-end name-days, 181 names. The floor now uses the traded close.
Explore has no traded close in Mongo, so it runs with no floor; these are S&P names.

**Re-run results.** The frozen files are untouched; the re-run writes the `*_fix` files.

- **Explore, corrected:**
  - B0 Sharpe 1.155, B 1.185, C 1.114, A 0.645.
  - **B now reaches the gate.** The corrected gate is frozen in `overlay_gate_fix.json` (commit f62440c).
- **Confirm for B, corrected:**

| Strategy | CAGR | Sharpe | MaxDD |
|---|---|---|---|
| B0 | 6.5% | 0.49 | −28.5% |
| B Kell ranking | 6.1% | 0.45 | −31.3% |
| ^SPX | 13.7% | 0.85 | −33.9% |

- **B fails all four conditions:**
  - Sharpe difference −0.035, one-sided p 0.70, 90% interval [−0.15, +0.08];
  - drawdown 2.8 pp deeper than B0;
  - below SPX.
- B0 and K are unchanged by the correction.

**Verdict: still no overlay.**

## Kell signal edge on survivorship-free S&P 500 data (2026-12-07)

Spec: `docs/superpowers/specs/2026-12-07-kell-pit-edge-design.md`, rev 6. It went through six Codex reviews; round 6
was cut off by Codex's usage limit, so a self-review stood in for it. Panel v2 is in
`~/miner-data/research/kell_panel_v2/`. Results are in `~/miner-data/research/kell_edge/`: `edge_report.md`, the
write-once `edge_result.json` and `manifest_c218f9a176ad.json`. The report header says "rev 3"; it was a stale
label, since fixed in code.

**Verdict (pre-registered): inconclusive.**

- **Window and sample.**
  - Signals 2019-05-01 to 2025-10-14.
  - 1,851 PIT trades, each matched to up to 10 controls (18,503 controls in all).
  - No unresolved trades and no signals without controls.
  - 99.5% of entries filled at the official open.

| Measure | Value |
|---|---|
| Mean lift (40-session blocks) | **+0.086R** |
| 90% interval, 40-session blocks | [−0.0003, +0.178] |
| Lower bound, 60-session blocks | +0.008 |
| Lower bound, 90-session blocks | +0.018 |
| Close-only stops: mean lift | +0.059R |
| Close-only stops: lower bound | −0.027 |

- **Why the test was inconclusive.** The point estimate clears 0.05R. The lower bound at the primary block length
  (40) touches zero, and the close-stop stress fails. "No worthwhile edge" is ruled out because the upper bound is
  0.178.
- **Recovery stress.** Identical to the primary run: no signal trade was open when its series ended.

**Raw net R per trade, after costs.**

| Universe | Signals | Controls | Lift |
|---|---|---|---|
| PIT | +0.108R | +0.021R | +0.086R |
| Today's roster | +0.210R | +0.072R | +0.137R |

**Survivorship gap (PIT minus roster).**

- Raw R: **−0.10R**, interval [−0.17, −0.04].
- Lift: −0.05R, interval [−0.11, +0.01].
- So half of the raw R measured on today's roster is survivorship, and part of the lift is too.

**Where the edge comes from.**

| Stage | Trades | Lift |
|---|---|---|
| EMA crossback | 1,771 | +0.094R |
| Wedge pop | 80 | −0.10R |

| Later membership | Trades | Lift |
|---|---|---|
| Still a member on 2025-11-28 | 1,635 | +0.107R |
| Left the index, still trading | 104 | −0.15R |

- Lift was positive in every year except 2022 (n=48).

**Reading.**

- There is no proof that the alert's edge survives survivorship.
- The best estimate is still positive, about +0.09R per trade over a random comparable stock and about +0.11R in
  absolute terms. That is small: roughly 0.1 of the risk per trade, before slippage beyond the modelled costs.
- Wedge pops show no edge.

**Panel v2 findings that also affect the v1 (overlay) results.** These were found during the v2 work and were not
re-run for the overlay:

- v1 had 32 duplicate implied events, and its venue flip-flops created about 67 spurious implied events.
- Two XNYS sessions (2023-05-24 and 2025-07-23) were missing for every stock.
- Mongo matching missed BRK.B and BF.B.
- The JEC/J splice carried a false −15% jump.
- New index members lacked an RS rank for 63 sessions.
- FLT/CPAY, FISV/FI, CBS/VIAC and DISCA/WBD were unlinked.
- The CZR ticker reuse was not ruled.

The Codex final review of the overlay also lists engine issues: auction-sized orders, end-of-day cost tiers, a cash
first month, and sensitivities that reuse the main p-value. Its verdict ("no overlay") had a wide margin (B0 Sharpe
0.49 vs SPX 0.85), but it has not been re-verified on panel v2.

## Overlay v2 rerun (2026-12-07) — still "no overlay"

Spec `docs/superpowers/specs/2026-12-07-kell-overlay-v2-design.md` rev 2 (engine fixes from the Codex final review and
Codex review 2; panel v2; Mongo split repair applied the same day, so explore reads corrected history). Results in
`~/miner-data/research/kell_overlay_v2/` (explore_report_v2.txt, overlay_gate_v2.json, confirm_report_v2.md,
confirm_result_v2.json; v1 files untouched).

- Explore (today's spx roster, 2000-02..2018-04, no $5 floor): Sharpe B0 1.15, A 0.64, B 1.19, C 1.11, K 0.60,
  SPX 0.32. Gate: B only (as v1).
- Confirm (PIT S&P 500, returns 2019-06-03..2025-11-28): Sharpe B0 0.45, B 0.42, K 0.37, SPX 0.93. CAGR B0 5.8%,
  B 5.6%, K 3.6%, SPX 15.1%. B − B0 Sharpe −0.02 (p 0.63). Zero-payoff and renames-excluded scenarios: no overlay.
- Survivorship gap (PIT minus today's roster): B0 −19.7 pts CAGR (today's roster B0 25.6%, Sharpe 1.11), K −6.1 pts.
- Proxy fills below 1% for every strategy; no conservative-cost fills in confirm.

Verdict unchanged from v1: no Kell overlay on momentum, and the explore Sharpes are survivorship-inflated.
