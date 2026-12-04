# Momentum breakout — research program (replaces the Phase B trend-leaders design)

Date: 2026-12-03 · Supersedes `2026-12-03-momentum-phase-b-trend-leaders-design.md` and its plan. Phase A
(`docs/plans/2026-12-03-momentum-phase-a-results.md`) stays as the record of what was tried.

## Intent and why

The user's method, in their words: faithfully reproduce the original strategy as a baseline; parameterize the
strategy's flexible rules; verify one at a time that each added filter creates incremental return; validate out of
sample across market environments; only then run the validated strategy with independent risk control on
production infrastructure.

Phase A mixed these steps: its "main rule" carried limits the author never uses (index filter, touch-anywhere
entry, Emax cap), so a loss could not be blamed on the method or on our additions. This program separates them.
Out-of-sample testing is **walk-forward** (user decision, option a), because the fixed chronological split puts
every bear market (2018 Q4, 2020, 2022) inside the training data.

## The source

The method as described on qullamaggie.com (quoted by the user, 2026-12-03): leaders = top 1–2% by 1-, 3- and
6-month gain; a 30–100%+ move in the past 1–3 months over days to weeks; an orderly pullback with higher lows and a
tightening range, 2 weeks to 2 months, surfing the rising 10/20-day (sometimes 50-day) MA; entry on the opening-range
high (1-, 5- or 60-minute candle; the first 60-minute candle is 09:30–10:00); stop at the low of the day, no wider
than ADR/ATR; sell 1/3–1/2 after 3–5 days and move the stop to break-even; trail the rest with the 10- or 20-day MA,
exit on the first close below.

## Step 1 — Baseline B0 (faithful)

Everything the source states, at the centre of each stated range, and nothing it does not state:

| rule | B0 value |
|---|---|
| leaders | RS top 2% on any of 21/63/126 sessions |
| prior move | ≥ 30% within the last 62 sessions, ≥ 3 sessions long |
| consolidation | 10–42 sessions, higher lows, range contraction, MA surfing (Phase A gates) |
| entry | break of the 5-minute opening range high and of the pivot; fill at the trigger price; opening above the pivot allowed |
| stop | low of day before the fill minute − tick; width ≤ ADR20 |
| partial | sell 40% on holding day 4 if in profit; stop to break-even |
| trail | first close below the 10-day MA, exit next open |
| **not in B0** | index regime filter, ADR ≥ 4% floor, Emax cap, gap rule, RVOL, trend-leader filter |

Kept because no real account can avoid them: $5 price floor, $5M average dollar volume, round-trip costs as in
Phase A, minute data (Nasdaq venue) with the daily fallback reported.

## Step 2 — Flexible rules as parameters (pre-registered grid)

| parameter | values | source range |
|---|---|---|
| `orh_minutes` | 1, 5, 30 | 1/5/60-minute candle |
| `reduce_day` | 3, 4, 5 | after 3–5 days |
| `reduce_frac` | 1/3, 1/2 | 1/3 to 1/2 |
| `trend_sma` | 10, 20 | 10- or 20-day |
| `rs_min` | 0.98, 0.99 | top 1–2% |
| `impulse_min` | 0.30, 0.50 | 30–100%+ |

144 combinations, all reported. Selection inside each walk-forward training window is by **plateau**, not peak: the
chosen point maximises the median mean-R over itself and its grid neighbours (points differing in one parameter by
one step). Ties go to B0's value.

## Step 3 — Filters, one at a time

Each filter is added alone to the step-2 rule chosen in each fold: index regime (SPY and QQQ), ADR ≥ 4%, Emax cap,
gap rule, RVOL ≥ 1.5 (closed minutes only), trend leader (close > SMA50 > SMA200, SMA200 rising over 21 sessions,
close ≥ 0.75 × 252-session high and ≥ 1.30 × 252-session low). A filter **creates incremental return** only if the
walk-forward out-of-sample paired difference (rule + filter − rule, same months resampled) has lo95 > 0. Filters
that pass are then combined once and the combination is tested the same way. Order effects are avoided by testing
each filter against the same rule, never on top of another candidate.

## Step 4 — Walk-forward out of sample, by market environment

- Sample 2018-05-01 … 2026-11-30. **Final holdout: the last 12 months (2025-12-01 … 2026-11-30)**, untouched until
  the user says go, run once.
- Walk-forward on the rest: anchored (expanding) training window, 6-month test windows, 63-session embargo between
  training end and test start, first test window starting 2020-07-01 (≥ 2 years of training) → 11 test windows to
  2025-11-30.
- Out-of-sample result = the concatenated test-window trades; month-block bootstrap as in Phase A.
- **Market environment** of each month, from SPY at the prior month end: bull = SPY above a rising SMA200;
  bear = below a falling SMA200; range = otherwise. Results are reported per environment.
- Honest caveat recorded in every report: test windows before 2023-07 lie in Phase A's training segment, which was
  looked at; only 2023-07 onwards and the final holdout are fresh.
- Pass bar for promotion to step 5: concatenated OOS lo95 > 0, mean at 2× costs > 0, and the mean positive in at
  least two of the three environments. Same bar on the final holdout. Power (bootstrap half-width) always reported.

## Step 5 — Risk and production (separate design, later)

Only a rule that passes step 4 and the final holdout goes on. Independent risk control (position sizing, portfolio
heat, daily loss stop, kill switch) and production infrastructure (live data, IB paper trading first, monitoring)
get their own design then. Out of scope here.

## Goals / non-goals / anti-goals

- Goals: a faithful baseline; every parameter and filter judged out of sample; honest power reporting.
- Non-goals: fundamentals, new vendors, live trading, the watchlist email.
- Anti-goals: choosing anything by looking at test windows or the final holdout; adding parameters or filters after
  the first walk-forward run (any addition is a new registry version with its own record).

## Constraints (carried)

Read-only production Mongo; tests on port 27028; secrets never printed or committed; Databento spend only within
user-approved budgets ($1.93 left of the $45; B0 drops the ADR floor, so new entry days are likely — estimate
first, ask before buying); freeze and final need the user's go-ahead; Python 3.14 and 3.12 green; TDD, CRAP < 10,
mutation testing, small commits.

## Left to the builder

Module layout for the walk-forward driver; how the grid is evaluated efficiently (setups depend only on
`rs_min`/`impulse_min`, so 4 setup sets × 36 simulation settings); report layout, as long as every grid point, every
filter and every environment appears.

## Resolutions after independent review (2026-12-03; these override the sections above where they differ)

Two reviews: a fresh Claude builder check and Cursor Agent (gpt-6.2-sol-high). Calls made by the executor, for the
user to check:

1. **Evidence tiers.** Dates up to 2023-07-31 were inspected in Phase A, so walk-forward test windows before
   2023-08 are **development** (reported, never decisive). **Confirmatory** evidence = test windows from 2023-08 to
   2025-11 plus the final holdout. Every report labels the tier.
2. **Fill without Emax.** Fill = max(T, open of the fill minute), uncapped (a stop-market order). The stop-width check
   (≤ ADR20) is measured from that fill. The entry minute's own low counts against the position (unchanged). The
   Emax cap in step 3 is "skip if fill > T × (1 + max(0.5%, 0.2 × ADR))".
3. **Minute coverage.** Grid and filter comparisons use only setups whose entry day has minute bars matching the
   daily bar; both arms of every comparison use the same setup set. Daily-proxy trades are counted and reported
   separately, never mixed into ORH or RVOL evidence.
4. **B0 on the grid.** B0 = `orh 5, reduce_day 4, reduce_frac 1/2, trend_sma 10, rs_min 0.98, impulse 0.30` (a grid
   point). Reduction: day-4 close above entry → sell at the day-5 open (Phase A timing, now stated).
5. **Plateau rule, fully specified.** A grid cell needs ≥ 20 completed training trades, else it is ineligible and
   excluded from neighbourhoods. Neighbours = cells differing in one parameter by one step. Score = median mean-R
   over the cell and its eligible neighbours. Ties → fewest parameters different from B0 → lowest grid index.
6. **Fold ownership and purging.** A trade belongs to the window containing its signal day. Training selection uses
   only trades whose exit is on or before the training cutoff; test trades are held to their real exit (no
   boundary marking), so large winners are kept. Learned inputs (RVOL volume profile, venue ADV) are fitted per fold
   on data up to its cutoff; a test proves that changing post-cutoff data cannot change a fold's selection.
7. **Multiple testing.** The six step-3 filters are judged with Holm's correction at 5% on the confirmatory windows;
   the combination is exploratory. Step 2 has no significance test: plateau selection only.
8. **Outcomes: pass / fail / inconclusive.** The step-4 bar replaces Phase A's veto (no 300-trade gate). It is
   judged over all calendar months in the tier, zero-trade months included. An environment counts only with ≥ 6
   months and ≥ 15 trades; "positive in two environments" becomes "positive in every counted environment, and at
   least two counted"; fewer than two counted → **inconclusive**. Also reported, not gating: R per calendar month,
   result without the top 2 trades, donchian_20 and rs_trend walk-forward controls, bootstrap half-width.
9. **Holdout point.** Before the holdout: re-select by plateau on all data to 2025-11-30 minus the embargo; filters =
   those passing Holm on the confirmatory windows. Frozen with the registry; no other choice afterwards.
10. **Fold calendar.** Training starts 2018-05-01; first test window 2020-07-01; windows are calendar half-years
    (Jan–Jun, Jul–Dec); the last pre-holdout window is 2025-07-01 … 2025-11-30 (5 months), stated as such.
11. **Interpretations labelled.** Our translations of the quote — "any of 1/3/6-month top 2%", the 25% pullback
    ceiling, pivot gates, the rising-SMA20 scan gate, MA surfing as proximity to max(SMA10, SMA20) — are listed in
    every report as interpretations, not quotes.

## User decisions (2026-12-04)

12. **Minute-data budget:** more budget approved. Executor's reading: estimate first; buy up to **$15** for this
    program without asking again; above $15, ask.
13. **Survivorship:** accepted. The universe stays today's index names; every report states that results are
    conditional on the retained universe (no point-in-time membership, delisted names absent), holdout included.
14. **Budget, revised (2026-12-04):** the user accepts any price for the program's minute data ("接受任何价格
    直接跑吧"); purchases run without a further estimate step (a technical cap of $1000 per invocation remains).
15. **No freeze (2026-12-04):** after the development run (confirmatory inconclusive, development fail, no edge over
    the daily controls) the user chose not to freeze ("不冻结"). The holdout 2025-12-01..2026-11-30 stays unused and
    reserved for a revised rule. Next: research Qullamaggie's own material for improvements.
