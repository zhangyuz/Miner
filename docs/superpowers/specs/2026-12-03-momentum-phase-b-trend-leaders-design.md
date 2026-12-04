# Momentum breakout — Phase B: trend leaders (SUPERSEDED by 2026-12-03-momentum-research-program-design.md)

Date: 2026-12-03 · Builds on Phase A (`docs/plans/2026-12-03-momentum-phase-a-results.md`,
spec `docs/superpowers/specs/2026-12-02-momentum-breakout-design.md`, which stays authoritative for
everything this document does not change).

## Intent and why

The user believes the breakout works on **growth stocks in strong uptrends**, not on any stock that happens to
form a base. Phase A took every name above $5 with ADR ≥ 4%, a 30% prior move and RS in the top 2%; the main rule
lost money on train (−0.35R) and the best entry variant (break of the 30-minute opening range) was only break-even.
Phase B asks one question: **restricted to price-defined trend leaders, does the breakout with the opening-range
entry make money?**

"Growth stock" is defined by price, not fundamentals (user's choice, option A): it needs no new data, uses only
information known at the signal-day close, and matches how the method's author screens (top 1–2% by 1/3/6-month
gain, stocks in stage-2 uptrends). The user's first idea, Russell 1000 Growth membership, was dropped: no
point-in-time membership exists locally (only since 2025-06), today's list is survivor-biased, and those names are
the low-volatility end of the universe.

## Goals

- Pre-register one main rule = Phase A setup + **trend-leader filter** + the **method as its author describes it**:
  opening-range-high entry, no index filter (user decision, 2026-12-03, after comparing Phase A with the method).
- Test it once per segment under a written promotion bar; keep the final segment untouched unless the user says go.
- Report the effect size and its interval honestly, including how much statistical power the sample has.

## Non-goals

- Fundamental growth data (EPS/sales; option B) — later, only if A shows a direction.
- Reconstructing Russell index membership (option C).
- Industry-group strength, earnings filters, portfolio changes, live trading, the watchlist email (Phase A Task 12).
- Re-tuning exits: Phase A showed exits are not the problem.

## Anti-goals (a failure even if it "works")

- Any filter that uses information after the signal-day close (today's index lists, future fundamentals).
- Choosing thresholds by looking at train results. Thresholds below are fixed now, before any Phase B run.
- More than three registered Phase B rules. Train has already absorbed ~16 Phase A trials.

## The trend-leader filter (all on signal day t, close of t)

A scan candidate must also satisfy all of:

1. `close > SMA50 > SMA200`
2. SMA200 rising: `SMA200[t] > SMA200[t−21]`
3. `close ≥ 0.75 × highest high of the last 252 sessions` (within 25% of the 52-week high)
4. `close ≥ 1.30 × lowest low of the last 252 sessions`

The existing RS rule (top 2% on any of the 1/3/6-month returns), ADR ≥ 4%, the $5 floor, liquidity and the setup
rules (impulse ≥ 30%, base 10–42 sessions, pivot) are unchanged. The filter needs 252 present sessions of history
(no forward fill; a missing session inside the window makes the name ineligible that day, as in Phase A).

## Entry and exits — the method as described

- Entry: minute-resolved break of the **30-minute opening range high** (the author's "first 60-minute candle",
  09:30–10:00) and of the pivot: trigger T' = max(pivot trigger, ORH + tick), fill at max(T', open of the fill
  minute). Opening above the pivot is allowed; the stock is bought when it then breaks the opening range.
- **No index regime filter** (the author uses none).
- Kept from Phase A, as realism limits rather than method changes: the Emax cap (no fill more than
  max(0.5%, 0.2 × ADR) above T'), the gap rule (never bound in Phase A), risk ≤ ADR20.
- Stop = low of day before the fill minute − tick; sell 40% on holding day 4 if in profit and move the stop to
  break-even; trail the rest with the 10-day MA, exit at the next open after the first close below. Unchanged.
- RVOL is not used.

## Registry (Phase B, version 4) — exactly three rules

| name | what | why |
|---|---|---|
| `main` | trend filter + method entry (ORH30, trigger fill, no regime filter) | the hypothesis |
| `no_trend_filter` | method entry without the trend filter | isolates the filter's effect (paired difference) |
| `trend_daily_entry` | trend filter + Phase A main entry (any minute, fill at Emax), no regime filter | isolates the entry's effect |

The Phase B **base config** is the method entry (`orh_minutes=30`, `fill=trigger`) and the registry's main regime is
`off`, so controls (donchian_20/55, rs_trend, plus `rs_trend` restricted to trend leaders) are simulated with the
same entry and regime as `main` — like with like. Only `trend_daily_entry` overrides the entry.

## Data

- Rebuild the snapshot with the restoration-failure exclusion (Phase A final-review fix); same universe, read-only
  Mongo. The new snapshot hash is recorded; Phase A results stay tied to the old one.
- Minute bars: existing XNAS store; buy any new entry days within a **$5** cap (expected < $1, since trend
  leaders are a subset of Phase A setups; remaining approved budget $1.93 of the $45 → **needs the user's OK for
  any spend above $1.93**).
- Every run records the minute-data digest and fallback count.
- Guard on guarded segments (validation, final), fixed now: refuse if any entry day was **never bought**; and refuse
  if any of the three registered rules has **< 95% of its trades resolved from minute bars**. Trades on the daily
  fallback (vendor has no bars, or bars disagree with the daily bar) stay in the statistics with their pessimistic
  daily entry and are reported. Controls are descriptive and not guarded.

## Evaluation and promotion

- Segments unchanged (2018-05 start, 60/20/20, 126-session embargo). Train has been mined in Phase A, so the
  Phase B train run is **descriptive only**: it is reported, but it neither promotes nor vetoes.
- After the train run the registry is frozen (user approval), then **validation runs once**.
- Promotion bar on validation: `main` lo95 > 0 **and** `main − no_trend_filter` paired diff > 0 (point estimate)
  **and** main at 2× costs mean > 0.
- The Phase A `few_trades` veto (≥ 300 trades) is replaced by a **power report**: the smallest mean R the
  segment could detect (half-width of the bootstrap interval). With ~25 trades a year, validation (~1.7 years)
  will likely have < 50 trades; the report says so plainly rather than vetoing by count.
- Final segment: only after validation passes and the user says go; runs once; **same three-part bar** as
  validation. Phase A's paired comparisons with donchian and rs_trend are still reported, but do not gate.
- The verdict logic (`veto()` and the report's verdict line) for this bar is coded and tested before the freeze.

## Constraints (carried from Phase A)

Read-only production Mongo for research; tests on port 27028; no secrets printed or committed; Databento spend
within approved budget; no deploys; freeze/validation/final each need the user's go-ahead; Python 3.14 and 3.12
both green; TDD, CRAP < 10, mutation testing, small commits.

## What's left to the builder

- Where the filter lives (scan stage vs setup stage) and how features are named (`sma200`, `hi252`, `lo252`).
- How the power figure is computed and shown, as long as it is the bootstrap half-width in R.
- Wiring a per-rule universe filter into the registry (`config: {trend_filter: true}` is the natural shape).
