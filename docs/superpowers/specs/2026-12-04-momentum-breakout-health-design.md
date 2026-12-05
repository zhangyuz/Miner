# Momentum program v2 — trade only when breakouts are working (2026-12-04, approved)

Follows `2026-12-04-qullamaggie-source-review.md`, candidate 1. Approved by the user on 2026-12-04 ("好的 开始吧").

## Intent

His rule is that "individual/group stock action trumps all": you size up when breakouts work and stop when they
fail. Our index gate (SPY+QQQ > SMA50 and SPY SMA20 rising) failed Holm, and it is slow. This program tests
whether gating new entries on how recent breakouts are *actually doing* adds value to the chosen rule.

## Evidence status

The walk-forward months 2020-07..2025-11, the former confirmatory tier included, have all been seen. In v2
every one of them is **development evidence**. The only confirmation is the unused holdout (2025-12..2026-11),
run once, after a freeze the user approves.

## Hypotheses (pre-registered, nothing tuned)

1. **health** (primary): breakout health at the close of day d is the mean mark-to-market net R, at d's close,
   of every B0 breakout (entered on matching 1-minute bars, as the rule itself trades; no filter, no index
   gate) whose entry day lies in the last 20 sessions up
   to d. Closed trades count at their realised R. New entries signalled on d are allowed only if health > 0.
   With no such breakouts the gate is closed. Positions already held are unaffected (the gate only skips entries,
   as the existing regime gate does).
2. **qqq_fast** (comparison): at the close of d, QQQ SMA10 > SMA20, and both are above their own values 5
   sessions earlier (the 5-session slope convention of the existing regime gate).

Both are causal: they use only closes up to the signal day; the entry is the next session.

## Test

- Same snapshot, grid, folds, plateau selection and minute data as v1; no new purchase.
- Each gate is added alone to each fold's chosen point; compared with the same point ungated ('none').
- Months: **all** walk-forward months (both former tiers).
- Metrics: R per trade (as v1) and **R per month** (sum of net R in the month, zero-trade months count as 0).
  The decision metric is R per month, because a gate that cuts trades can raise R per trade while lowering
  the total. Paired monthly block bootstrap; one-sided p; Holm over the 2 gates at α = 0.05.
- Per-environment (bull/bear/range) R per month is reported for each arm.

## Decision bar

Freeze candidate only if the gate passes Holm on R per month, and its R per month is not below the ungated
rule's in bear or range months. The freeze and the holdout each still need the user's go-ahead.

## Non-goals

No new axes, no threshold or window tuning, no portfolio sizing, no other candidates from the source review.

## Builder calls (mine)

- v2 lives in its own registry (`program_v2.yaml`) and output directory; v1 files and results are untouched.
- Registry gains optional `filter_test: {months: all|confirmatory, metric: per_trade|per_month}`; defaults
  reproduce v1 exactly.
- Health is computed once per universe from B0 setups over the whole sample (one extra setup search).

## Amendment (2026-12-04, before any health result was usable)

The first build measured health on daily-bar entries. The daily proxy puts the stop just under the open, so
88% of those entries were stopped on day one at about −1R; health sat at −1 on most days and the gate was open
on 1.1% of days (no trades). That is a measurement defect, not a market reading: health now uses only B0
entries resolved on matching 1-minute bars (already bought, as B0 is a grid point). Window, threshold and
everything else are unchanged. The qqq_fast result of that first run was seen and is unaffected.
