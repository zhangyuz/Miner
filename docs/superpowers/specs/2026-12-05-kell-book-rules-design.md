# Kell stages: align the definitions with *Victory in Stock Trading* (design, 2026-12-05)

## Why

A read of the book (Kell 2021, "Ebb & Flow of the Market", rules A–U, and the worked
examples) against `dataminer/swing/_kell.py` found five gaps. The user approved testing all
five (2026-12-05). Signals serve short-term swing trading, judged against matched
same-day controls ([[vegas-signals-swing-purpose]]).

| # | Book | Production today |
|---|---|---|
| 1 | A Wedge Pop is the first reclaim of the 10/20 EMA after a decline or reversal extension: the start of a trend (TSLA E off the 200 SMA, ZM L off the 50 SMA) | needs an established uptrend: close > SMA200 and SMA50 > SMA200 |
| 2 | Rule J: the 10/20 EMA tighten before the pop | not checked |
| 3 | An EMA Crossback is the first retest of the EMAs *after a Wedge Pop / reclaim* (rule M). A pullback inside a running trend is an "EMA Pullback", "not really a step in the cycle", with lower odds the more extended the trend | first EMA10 touch after any ≥ 2 ATR extension inside a stacked trend: the book's Pullback |
| 4 | After the 2nd extension from the daily EMA10 the trend is late; the 3rd is rarer and later still | no notion of trend stage |
| 5 | Price ≥ $10, ≥ 1M shares a day; caution while QQQ is below its 20 EMA | no price/volume floor; market filter ^SPX > SMA200 |

## Goals, non-goals, anti-goals

- Goal: measure, with rules fixed in this document before any run, whether each book rule
  improves the lift of Kell signals over matched controls, and adopt only the ones that do.
- Non-goal: exits and trade management (ignition-bar stops, adaptive 10/20 trail). Those are
  the next round. Exits stay exactly as production: stop intraday, close < EMA20 or the
  30th session → next open.
- Non-goal: Base n' Break, weekly/monthly timeframes, fundamentals.
- Anti-goal: tuning a threshold after seeing results. Every number below is fixed now; a
  variant that fails is reported, not re-tuned.

## Test sets

All 2000–2026 data in the three earlier universes has been used to shape the current rules,
so the verdict needs a new set.

- `design`: S&P 500 + NDX (current members). Shaped every earlier rule.
- `explored`: Russell 2000 ex SPX/NDX. Used to pick the market and RS filters.
- `fresh`: names in an index list in 2025–26 but in none today. Used for the 12-02 verdict.
- **`mid` (verdict set): the 510 current IWD/IWF members that are in none of SPX, NDX, IWM**
  — Russell 1000 mid caps. No Kell research has read them. (The momentum program read
  R1000 Growth names for a different strategy; Kell signals were never computed on them.)

Period 2000-01-01 → last bar; sub-periods 2000–12, 2013–19, 2020–26 as before.

## Measurement (unchanged from the 12-02 validation)

`examples/kell_validation/validate.py` method:

- One trade per ticker at a time, production entry and exits.
- Controls: up to 10 other tickers on the same date, in an uptrend, not signalling, RS within ±0.10,
  same stop distance in ATR, same exits. Lift = net return − mean net control return.
- Costs per side by 50-day dollar volume (5 / 15 / 30 / 60 bp).
- Standard errors clustered by calendar month.

Additions agreed 2026-12-05:

- **Outcome in R as well as %.** R = (exit − entry) / (entry − stop), net of costs, for
  signals and controls alike. Adoption uses R; % is reported beside it.
- **Regression cross-check.** Over every eligible signal and control row of a universe:
  `R ~ signal + rs + stop_atr + atr_pct` with date fixed effects, standard errors
  clustered two-way by date and ticker. The signal coefficient is reported beside the
  matched-control lift. Matched control stays the primary estimator (comparable with
  12-02).
- **Dose-response.** For each continuous measure (EMA gap percentile, extension count,
  pop volume ratio, RS rank, distance from SMA200 in ATR) the signals are cut into
  quintiles per universe and the lift per quintile is reported with a Spearman trend test.
  Diagnostic only: quintiles never choose a threshold.
- **Common signal days.** When two definitions are compared, one-trade-at-a-time is
  applied to each definition on its own, and the comparison is also reported on the bars
  where both fire versus where only one fires.

One change, needed by gap 1: bottoming pops are not in an uptrend, so their controls come
from the same date's non-signalling names *without* the uptrend requirement, matched on RS
and stop distance as before. Uptrend pops keep uptrend controls.

## The rules (fixed here)

Notation as in `_kell.py`. `ATR` Wilder 14. "Reclaim" = `cross_up` = close above EMA10
and EMA20 after the previous close was below either.

1. **Wedge Pop, book context (`wedge_pop_book`)** = production pop (wedge drift, reclaim,
   close in the upper half, volume ≥ 2× 50-day average, RS line at a 50-session high,
   market filter) **without** `close > SMA200 and SMA50 > SMA200`, and with
   **first reclaim**: no reclaim in the previous 10 sessions. Groups reported: `pop
   uptrend` (meets the old trend rule = today's pops, minus repeats) and `pop bottoming`
   (does not).
2. **EMA convergence (`ema_tight`)**, a tag on Wedge Pops: on the bar before the pop,
   `gap = |EMA10 − EMA20| / ATR` is in the bottom 20% of the same stock's previous 250
   sessions (percentile against its own history, Kell: "each stock has its own
   personality") and smaller than 10 sessions earlier.
3. **EMA Crossback, book (`crossback_book`)**: a reclaim (`cross_up` with close in the upper
   half; no volume requirement) within the previous 15 sessions; every low from the bar
   after that reclaim through yesterday stayed above EMA10 (today is the first touch); today's low ≤ EMA10 and close > EMA20; RS top 20%
   and market filter as production; stop as production `min(low, EMA20) − 0.25 ATR`. Today's
   rule is reported alongside, renamed `ema_pullback`. A bar that is both counts in both
   groups for the comparison (they are judged separately, not combined).
4. **Trend stage (`extensions`)**, a tag on every signal: the number of extension episodes
   since the last close below SMA50. An episode starts on a close ≥ EMA10 + 2 ATR and ends
   when a low touches EMA10. Groups: `early` (0–1 episodes before the signal) and `late`
   (≥ 2).
5. **Book filters**, tags on every signal:
   - `liquid_book`: close ≥ $10 and 50-day average share volume ≥ 1,000,000.
   - `qqq_ok`: QQQ close > its EMA20 on the signal date. To compare it as a *replacement*
     for ^SPX > SMA200, signals are generated with the market filter off and grouped by
     each filter.
6. **Robust pop volume (`rvol_median`)**: pop volume ≥ 2× the *median* of the previous 50
   sessions, instead of the mean. Compared as a replacement for the mean-based pop.

## Adoption rules (fixed here)

A change is adopted into production only if all of these hold:

- the group it keeps beats the group it replaces or drops (lift difference in R > 0) in
  `design` **and** in `mid`;
- the same sign holds in at least one of `explored` / `fresh`;
- the kept group's `mid` lift is > 0;
- **significance**: the difference pooled over `design` + `mid` (month-clustered) has a
  one-sided p-value that survives a Holm correction over the 7 decisions below at a
  family-wise 10%. A sign-only rule would adopt a useless change about 19% of the time
  (½ · ½ · ¾), about one false adoption in 7 decisions.

Applied as:

| Change | Kept group | Compared with |
|---|---|---|
| 1 bottoming pops | `pop bottoming` | `pop uptrend` must also stay > 0; adopt = add bottoming pops when their lift > 0 and ≥ half the uptrend pops' lift in design and mid |
| 2 EMA convergence filter | pops with `ema_tight` | pops without |
| 3 Crossback after reclaim | `crossback_book` | `ema_pullback` (today's rule) |
| 4 late-trend filter | `early` | `late` (both stages pooled; per stage reported) |
| 5a liquidity floor | `liquid_book` | not liquid (both stages pooled; per stage reported) |
| 5b QQQ filter | signals with `qqq_ok` | signals with ^SPX > SMA200 |
| 6 median pop volume | `rvol_median` pops | mean-based pops |

For change 1 the pooled test is on the bottoming pops' own lift (> 0), not on a difference.
Groups with fewer than 30 `mid` signals are reported as "too few to judge"
and not adopted.

## Approaches considered

- **Research script over pure rule functions (chosen).** New rule functions in
  `dataminer/swing/_kell_book.py` with hermetic tests; a new
  `examples/kell_validation/book_rules.py` reuses the validate.py measurement. Production
  `kell_frame` is untouched until a change is adopted. Cost: one more module.
- Flags on `kell_frame`: rejected. It would put research branches into the production path
  that the scanner, email and tracking share.
- Change production first and backtest: rejected. It replaces the old rules before there is
  evidence, and loses the side-by-side comparison.

## Constraints

- Read-only production Mongo for research ([[mongo-direct-read-for-research]]); tests use
  no Mongo.
- No production change, deploy, or email change without the user's approval of the results.
- Python 3.14 env `miner`; pandas 3.
- The momentum holdout (2025-12..2026-11) is not touched by this work: it belongs to the
  momentum program. Kell's `mid` set is a different universe.

## Left to the builder

File layout inside the research script, output table format, caching of loaded frames;
numba for the trade loop only if a full run takes longer than about 30 minutes.
